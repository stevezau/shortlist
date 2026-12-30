"""One optional MCP resource server within the existing application lifespan."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
from contextlib import asynccontextmanager
from functools import partial
from urllib.parse import urlsplit

from loguru import logger
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from shortlist import __version__
from shortlist.server.assistant.adapters.settings import SettingsAdapter
from shortlist.server.assistant.adapters.theme import ThemeAdapter
from shortlist.server.assistant.address import (
    ADDRESS_KEY,
    URL_ENV,
    settings_for_address,
    settings_from_environment,
)
from shortlist.server.assistant.changes import ChangeService
from shortlist.server.assistant.guides import SERVER_INSTRUCTIONS
from shortlist.server.assistant.tools import register_tools
from shortlist.server.assistant_auth.runtime import AssistantAuthSettings, build_assistant_auth_runtime
from shortlist.server.services.local_effects import apply_local_steps
from shortlist.server.settings_store import SettingsStore


def build_change_service(state) -> ChangeService:
    """Wire the closed domain registry; each adapter has a strict typed intent."""
    from shortlist.server.assistant.adapters.maintenance import MaintenanceAdapter
    from shortlist.server.assistant.adapters.request import RequestAdapter
    from shortlist.server.assistant.adapters.row import RowAdapter
    from shortlist.server.assistant.adapters.run import ConfiguredRunAdapter
    from shortlist.server.assistant.adapters.setup import SetupAdapter
    from shortlist.server.assistant.people_seasons import PeopleAdapter, SeasonsAdapter

    adapters = [
        SettingsAdapter(state.secrets),
        ThemeAdapter(state.secrets),
        PeopleAdapter(state.secrets),
        SeasonsAdapter(state),
        RowAdapter(state),
        RequestAdapter(state),
        MaintenanceAdapter(state),
        ConfiguredRunAdapter(state),
        SetupAdapter(state),
    ]
    return ChangeService(
        state.sessions,
        {adapter.kind: adapter for adapter in adapters},
        apply_local=partial(apply_local_steps, state),
    )


def build_mcp_server(state, settings: AssistantAuthSettings) -> tuple[MCPServer, object]:
    """Build the official SDK resource server and its stateless HTTP application."""
    server = MCPServer(
        "Shortlist",
        title="Shortlist assistant",
        version=__version__,
        instructions=SERVER_INSTRUCTIONS,
        description="Set up and manage private Plex recommendation rows through scoped, reviewed changes.",
        auth=AuthSettings(
            issuer_url=settings.issuer,
            resource_server_url=settings.resource,
            required_scopes=["instance.read"],
            validate_token_resource=True,
        ),
        token_verifier=state.assistant_auth.token_verifier,
    )
    register_tools(server, state)
    parsed = urlsplit(settings.resource)
    transport = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        max_request_body_size=524_288,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[parsed.netloc],
            allowed_origins=[f"{parsed.scheme}://{parsed.netloc}"],
        ),
    )
    return server, transport


class AssistantAccess:
    """Assistant access while the app runs, so that an address saved in the app needs no restart."""

    def __init__(self, state) -> None:
        self._state = state
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()
        self._serving: asyncio.Task | None = None
        self._close()

    def _close(self) -> None:
        self._state.assistant_auth = None
        self._state.assistant_transport = None

    async def reload(self) -> None:
        """Serve the address in force now, or nothing when there is none or it can't be used."""
        async with self._lock:
            await self._end()
            self._state.assistant_configuration_error = None
            try:
                settings = await asyncio.to_thread(self._settings)
            except ValueError as error:
                self._state.assistant_configuration_error = str(error)
                logger.error("Assistant access is off: its address can't be used")
                return
            if settings.enabled:
                await self._begin(settings)

    async def close(self) -> None:
        async with self._lock:
            await self._end()

    def _settings(self) -> AssistantAuthSettings:
        base_path = self._state.base_path
        if os.environ.get(URL_ENV, "").strip():
            return settings_from_environment(os.environ, base_path=base_path)
        with self._state.sessions() as session:
            address = SettingsStore(session, self._state.secrets).get(ADDRESS_KEY, "")
        return settings_for_address(address, base_path=base_path)

    async def _begin(self, settings: AssistantAuthSettings) -> None:
        self._stop.clear()
        ready = asyncio.get_running_loop().create_future()
        self._serving = asyncio.create_task(self._serve(settings, ready))
        await ready

    async def _end(self) -> None:
        self._close()
        if self._serving is not None:
            self._stop.set()
            await self._serving
            self._serving = None

    async def _serve(self, settings: AssistantAuthSettings, ready: asyncio.Future) -> None:
        """Hold the SDK's session manager open. It has to be left by the task that entered it, so it gets its own."""
        state = self._state
        try:
            hash_key = hmac.new(
                state.session_secret.encode(), b"shortlist-assistant-credential-hashes-v1", hashlib.sha256
            ).digest()
            state.assistant_auth = build_assistant_auth_runtime(
                sessions=state.sessions, credential_hash_key=hash_key, settings=settings
            )
            server, transport = build_mcp_server(state, settings)
            async with server.session_manager.run():
                state.assistant_transport = transport
                ready.set_result(None)
                await self._stop.wait()
        except Exception as error:
            self._close()
            if ready.done():
                logger.exception("Assistant access stopped")
            else:
                ready.set_exception(error)


@asynccontextmanager
async def assistant_lifespan(app):
    """Serve assistants for as long as the app runs, and stop before the database pool closes."""
    state = app.state
    # Built with or without MCP: the Ask Shortlist panel plans and applies through it.
    state.assistant_changes = build_change_service(state)
    state.assistant_access = AssistantAccess(state)
    await state.assistant_access.reload()
    try:
        yield
    finally:
        await state.assistant_access.close()


class AssistantEndpoint:
    """Reserve /mcp ahead of the SPA, including when the feature is disabled."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        transport = getattr(self.app.state, "assistant_transport", None)
        if transport is None:
            response = JSONResponse({"error": "assistant_access_disabled"}, status_code=503)
            await response(scope, receive, send)
            return
        await transport(scope, receive, send)
