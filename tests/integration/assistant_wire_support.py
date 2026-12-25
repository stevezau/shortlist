"""The MCP wire harness: a real app on loopback fakes, driven through the public SDK.

Shared by the assistant SDK tests.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

import httpx
import httpx2
from fastapi import FastAPI
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

import shortlist
from shortlist.engine.provider_calls import ProviderCall
from shortlist.server.assistant_auth import Capability, GrantConstraints, GrantPreset
from shortlist.server.assistant_auth.types import ASSISTANT_CAPABILITIES, GrantContext
from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer
from shortlist.server.catalogs.settings import get_settings_catalog
from shortlist.server.db.models import Collection, CollectionAudience, Theme, User
from shortlist.server.main import create_app
from shortlist.server.services.watch_stream import WatchStream
from shortlist.server.settings_store import SettingsStore
from tests.assistant_grants import find_grant_for_client, replace_grant_authority
from tests.fakes.fake_plex import (
    FakePlexState,
    make_fake_plex,
    make_fake_plextv,
    redirect_plextv,
    seed_state,
)
from tests.fakes.fake_tmdb import make_fake_tmdb
from tests.seeded_install import OWNER_ACCOUNT_ID, seed_install
from tests.uvicorn_thread import UvicornThread

CLIENT_ID = "mcp-wire-matrix"

REGISTERED_TOOLS = frozenset(
    {
        "shortlist_get_instance",
        "shortlist_get_setup_status",
        "shortlist_start_connection",
        "shortlist_get_connection_status",
        "shortlist_check_connection",
        "shortlist_get_guide",
        "shortlist_describe_settings",
        "shortlist_get_configuration",
        "shortlist_get_choices",
        "shortlist_list_people",
        "shortlist_get_person_row_settings",
        "shortlist_list_libraries",
        "shortlist_list_templates",
        "shortlist_list_rows",
        "shortlist_get_row",
        "shortlist_list_themes",
        "shortlist_get_theme",
        "shortlist_list_seasons",
        "shortlist_search_titles",
        "shortlist_plan_configuration",
        "shortlist_plan_theme",
        "shortlist_plan_setup",
        "shortlist_plan_row",
        "shortlist_plan_requests",
        "shortlist_plan_maintenance",
        "shortlist_plan_schedule",
        "shortlist_plan_run",
        "shortlist_preview_row",
        "shortlist_plan_people",
        "shortlist_plan_season",
        "shortlist_get_change",
        "shortlist_apply_change",
        "shortlist_get_operation",
        "shortlist_cancel_operation",
        "shortlist_list_runs",
        "shortlist_get_run_report",
        "shortlist_get_activity",
        "shortlist_list_requests",
        "shortlist_diagnose",
    }
)


@dataclass
class McpWire:
    url: str
    credential: str
    calls: set[str] = field(default_factory=set)
    _held: tuple | None = field(default=None, repr=False)

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[Client]:
        headers = {"Authorization": f"Bearer {self.credential}"}
        async with (
            httpx2.AsyncClient(headers=headers) as http,
            Client(streamable_http_client(self.url, http_client=http), mode="auto") as session,
        ):
            yield session

    def schemas(self) -> dict[str, dict]:
        """Read the actual public tools/list schema clients use to construct nested requests."""

        async def run() -> dict[str, dict]:
            async with self._session() as session:
                listed = await session.list_tools()
                return {tool.name: tool.input_schema for tool in listed.tools}

        return asyncio.run(run())

    @contextmanager
    def persistent(self) -> Iterator[McpWire]:
        """Hold one SDK session open for the block, so repeated calls skip the handshake and tool listing."""
        loop = asyncio.new_event_loop()
        ready = threading.Event()
        holder: dict = {}

        async def host() -> None:
            holder["stop"] = asyncio.Event()
            async with self._session() as session:
                listed = await session.list_tools()
                holder["registered"] = {tool.name for tool in listed.tools}
                holder["session"] = session
                ready.set()
                await holder["stop"].wait()

        thread = threading.Thread(target=lambda: loop.run_until_complete(host()), daemon=True)
        thread.start()
        try:
            assert ready.wait(30), "the SDK session did not open"
            assert holder["registered"] == REGISTERED_TOOLS
            self._held = (loop, holder["session"])
            yield self
        finally:
            self._held = None
            if "stop" in holder:
                loop.call_soon_threadsafe(holder["stop"].set)
            thread.join(30)
            loop.close()

    async def _call_all(self, session, cases: list[tuple[str, dict | None]]) -> dict[str, dict]:
        results = {}
        for name, request in cases:
            result = await session.call_tool(name, {} if request is None else {"request": request})
            assert not result.is_error, (name, result.content)
            assert result.structured_content is not None, name
            self.calls.add(name)
            results[name] = result.structured_content
        return results

    def exercise(self, cases: list[tuple[str, dict | None]]) -> dict[str, dict]:
        """Make real SDK calls and return only structured tool data."""
        if self._held is not None:
            loop, session = self._held
            return asyncio.run_coroutine_threadsafe(self._call_all(session, cases), loop).result()

        async def run() -> dict[str, dict]:
            async with self._session() as session:
                listed = await session.list_tools()
                assert {tool.name for tool in listed.tools} == REGISTERED_TOOLS
                return await self._call_all(session, cases)

        return asyncio.run(run())

    def expect_error(self, name: str, request: dict | None, *, code: str | None = None, message: str = "") -> str:
        """Make a schema/policy-negative SDK call and return the refusal's text.

        The MCP server also answers ``is_error`` for an unhandled exception, so the bare crash text is rejected:
        a tool that crashes has not refused anything.
        """

        async def run() -> str:
            async with self._session() as session:
                result = await session.call_tool(name, {} if request is None else {"request": request})
                assert result.is_error, (name, result.structured_content)
                text = "".join(getattr(block, "text", "") for block in result.content)
                assert_refusal(name, text)
                if code is not None:
                    assert f'"code": "{code}"' in text, text
                assert message in text, text
                return text

        return asyncio.run(run())


def assert_refusal(name: str, text: str) -> None:
    """Fail when an error result is what the MCP server says about an unhandled exception."""
    assert text != f"Error executing tool {name}", f"{name} crashed instead of refusing"


def _idle_watch_stream(app: FastAPI) -> tuple[WatchStream, asyncio.Task]:
    """A playback listener that never runs: its health writes would change the settings every plan hashes."""
    watch_stream = WatchStream(app.state.sessions, app.state.run_service.build_context)
    app.state.watch_stream = watch_stream
    return watch_stream, asyncio.get_running_loop().create_task(asyncio.sleep(0))


@contextmanager
def loopback_app(tmp_path: Path, monkeypatch) -> Iterator[tuple[FastAPI, str, FakePlexState]]:
    """A new, never set up app serving MCP, with only loopback fakes around it.

    Its scheduler is paused and its playback listener never runs, so no job or setting changes under a test.

    Yields:
        The app, its base URL, and the state behind the fake Plex and TMDB.
    """
    assert Path(shortlist.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[2])
    servers: list[UvicornThread] = []
    # Bound now and handed to the app's server: the port is in the app's environment before the app exists, and a
    # port that was only looked up could be taken by another worker in between.
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        state = seed_state()
        for fake in (make_fake_plex(state), make_fake_plextv(state), make_fake_tmdb(state)):
            servers.append(UvicornThread(fake).start())
        pms, plex_tv, tmdb = servers
        state.pms_url = pms.url
        redirect_plextv(monkeypatch, plex_tv.url)
        monkeypatch.setenv("SHORTLIST_MCP_URL", f"{url}/mcp")
        monkeypatch.delenv("APP_BASE_PATH", raising=False)
        monkeypatch.setattr("shortlist.server.main._start_watch_stream", _idle_watch_stream)
        app = create_app(config_dir=tmp_path)
        # After create_app, which first imports the assistant modules: they copy tmdb.API when imported, and must
        # copy the real address, the one a grant approves.
        monkeypatch.setattr("shortlist.engine.clients.tmdb.API", tmdb.url)
        servers.append(UvicornThread(app, sock=sock, log_level="error", access_log=False).start())
        # The half-hourly privacy sync queued a Job mid-test on dev CI (00:30 UTC), breaking the job-count asserts.
        app.state.scheduler.pause()
        yield app, url, state
    finally:
        for server in reversed(servers):
            server.stop()
        sock.close()


@contextmanager
def _wire_app(
    tmp_path: Path,
    monkeypatch,
    *,
    configured_provider: bool = True,
    capabilities: frozenset[Capability] = ASSISTANT_CAPABILITIES,
) -> Iterator[tuple[McpWire, object, FakePlexState]]:
    """A set-up app with one row and theme, and an SDK connection holding `capabilities`."""
    provider_calls: list[ProviderCall] = []

    def record_provider_call(_controls, call: ProviderCall) -> None:
        provider_calls.append(call)
        raise AssertionError(f"a paid provider request was about to be sent: {call}")

    # Every module that sends a billable request imports provider_call by name.
    for module in (
        "shortlist.engine.clients.search",
        "shortlist.engine.curator.anthropic",
        "shortlist.engine.curator.google",
        "shortlist.engine.curator.openai",
        "shortlist.server.services.poster_service",
    ):
        monkeypatch.setattr(f"{module}.provider_call", record_provider_call)

    with loopback_app(tmp_path, monkeypatch) as (app, url, state):
        app.state.matrix_provider_calls = provider_calls
        with app.state.sessions() as session:
            store = SettingsStore(session, app.state.secrets)
            seed_install(session, store, state, plex_token="synthetic-owner-token", tmdb_key="synthetic-tmdb-key")
            if configured_provider:
                store.set("curator.provider", "openai")
                store.set("curator.api_key", "synthetic-provider-key")
            session.flush()
            first_person = session.query(User).order_by(User.id).first()
            session.add(Theme(id=20, slug="matrix-theme", name="Matrix theme", media=["movie"], genres=["Drama"]))
            session.flush()
            session.add(
                Collection(
                    id=10,
                    slug="matrix-row",
                    name="Matrix row",
                    audience="subset",
                    library_keys=["1"],
                    enabled=False,
                    theme_id=20,
                )
            )
            session.add(CollectionAudience(collection_id=10, user_id=first_person.id))
            session.commit()
        repository = app.state.assistant_auth.repository
        grant = repository.create_grant(
            owner_account_id=OWNER_ACCOUNT_ID,
            client_id=CLIENT_ID,
            name="Disposable MCP wire matrix",
            preset=GrantPreset.OWNER_AUTOMATION,
            capabilities=capabilities,
            constraints=GrantConstraints(
                destination_ids=frozenset({"https://api.openai.com/v1", "https://api.themoviedb.org/3"}),
                setting_groups=frozenset(item.group.value for item in get_settings_catalog()),
                include_future_rows=True,
                include_future_people=True,
                include_future_libraries=True,
                max_provider_calls=4,
            ),
        )
        credential = repository.issue_local_credential(grant.grant_id).take()
        yield McpWire(url=f"{url}/mcp", credential=credential), app, state


def _idempotency(name: str) -> str:
    return f"mcp-wire-matrix-{name}".replace("_", "-")


def _apply(wire: McpWire, change_id: str, name: str) -> dict:
    return wire.exercise([("shortlist_apply_change", {"change_id": change_id, "idempotency_key": _idempotency(name)})])[
        "shortlist_apply_change"
    ]["data"]


def _approve_owner_change(wire: McpWire, app, change_id: str) -> None:
    cookie = session_serializer(app.state.session_secret).dumps({"account_id": OWNER_ACCOUNT_ID})
    with httpx.Client(
        base_url=wire.url.removesuffix("/mcp"),
        cookies={SESSION_COOKIE: cookie},
        headers={CSRF_HEADER: "1"},
    ) as owner:
        approved = owner.post(f"/api/assistant/changes/{change_id}/approve")
    assert approved.status_code == 200, approved.text
    assert approved.json()["authorization"] == {"can_apply": True, "approved": True}


def _wait_for_operation(wire: McpWire, operation_id: str, timeout_s: float = 60) -> dict:
    """Wait for the operation's run and its owed jobs, never merely its launch job."""
    deadline = time.monotonic() + timeout_s
    last: dict | None = None
    while time.monotonic() < deadline:
        last = wire.exercise([("shortlist_get_operation", {"operation_id": operation_id})])["shortlist_get_operation"][
            "data"
        ]
        if last["status"] in {"completed", "failed", "cancelled", "outcome_unknown", "partially_applied"}:
            return last
        time.sleep(0.1)
    raise AssertionError(f"operation {operation_id} did not settle: {last}")


def replace_wire_authority(
    app: FastAPI,
    *,
    without: frozenset[Capability] = frozenset(),
    add_destinations: frozenset[str] = frozenset(),
    **constraint_changes: object,
) -> GrantContext:
    """Replace what the harness's own grant may do, keeping everything not named here."""
    repository = app.state.assistant_auth.repository
    grant = find_grant_for_client(repository, CLIENT_ID)
    constraints = replace(grant.constraints, **constraint_changes)
    if add_destinations:
        constraints = replace(constraints, destination_ids=constraints.destination_ids | add_destinations)
    return replace_grant_authority(
        repository,
        grant.grant_id,
        capabilities=grant.capabilities - without,
        constraints=constraints,
        expected_revision=grant.revision,
    )


def _constrained_wire(wire, app, *, capabilities=ASSISTANT_CAPABILITIES):
    repository = app.state.assistant_auth.repository
    grant = repository.create_grant(
        owner_account_id=OWNER_ACCOUNT_ID,
        client_id="pagination-scope-client",
        name="Pagination scope test",
        preset=GrantPreset.INSPECT,
        capabilities=capabilities,
        constraints=GrantConstraints(
            row_ids=frozenset({10, 12}), library_keys=frozenset({"1"}), setting_groups=frozenset({"system"})
        ),
    )
    return McpWire(wire.url, repository.issue_local_credential(grant.grant_id).take())


def _call(wire, name: str, body: dict) -> dict:
    """One tool call over the wire, returning its data."""
    return wire.exercise([(name, body)])[name]["data"]
