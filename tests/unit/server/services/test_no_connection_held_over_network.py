"""No database connection is held while something on the network is being waited for.

The pool is small (`db/session.py`), so a slow Plex, webhook or AI provider holding one each would stall every
other request.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from shortlist.engine.library.table import LibraryTable
from shortlist.server.api import settings as settings_api
from shortlist.server.db.models import Collection, Server, User
from shortlist.server.services import jobs, notify
from shortlist.server.services.email.ready import ready_for
from shortlist.server.services.runs import context_builder as cb
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.setup import workflow as setup_workflow
from shortlist.server.services.sse import EventBus
from shortlist.server.services.themes import theme_rotation
from shortlist.server.services.themes.theme_author import ThemeAuthorError
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services.email.ready_support import deliver, film


@pytest.fixture
def held(seeded_sessions: sessionmaker) -> Callable[[], int]:
    """How many connections are checked out right now."""
    out = [0]
    engine = seeded_sessions.kw["bind"]
    event.listen(engine, "checkout", lambda *_: out.__setitem__(0, out[0] + 1))
    event.listen(engine, "checkin", lambda *_: out.__setitem__(0, out[0] - 1))
    return lambda: out[0]


@pytest.fixture
def box(seeded_sessions: sessionmaker, tmp_path: Path) -> SecretBox:
    box = SecretBox(tmp_path)
    with seeded_sessions() as session:
        store = SettingsStore(session, box)
        store.set("plex.url", "http://pms:32400")
        store.set("plex.token", "tok")
        store.set("tmdb.apikey", "k")
        store.set("searxng.url", "http://search.invalid")
        store.set("notify.webhook.enabled", True)
        store.set("notify.webhook.url", "http://hook.invalid/x")
        store.set("notify.webhook.events", ["update.available"])
        session.add(Server(machine_id="m1", url="http://pms:32400", owner_account_id=1))
        session.add(User(id=1, plex_account_id=100, username="sarah", slug="sarah", user_type="shared"))
        session.commit()
    return box


@pytest.fixture
def state(seeded_sessions: sessionmaker, box: SecretBox) -> SimpleNamespace:
    return SimpleNamespace(sessions=seeded_sessions, secrets=box)


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch, held: Callable[[], int]) -> list[tuple[str, int]]:
    """Stand in for the network, recording how many connections were held at each call."""
    calls: list[tuple[str, int]] = []

    def record(what: str, result: object = None) -> object:
        calls.append((what, held()))
        return result

    def plex(*_args, **_kwargs) -> MagicMock:
        client = MagicMock(machine_id="m1")
        client.sections.side_effect = lambda: record("sections", [])
        return record("plex", client)

    monkeypatch.setattr(cb, "PlexClient", plex)
    monkeypatch.setattr(setup_workflow, "PlexClient", plex)
    monkeypatch.setattr(cb, "PlexTvClient", lambda *a, **k: MagicMock())
    monkeypatch.setattr(cb, "ShareTokenWatchSource", lambda *a, **k: MagicMock(fetch=lambda _: record("history", [])))
    monkeypatch.setattr(notify.httpx, "post", lambda *a, **k: record("webhook", MagicMock(status_code=200)))
    monkeypatch.setattr(notify, "check_for_update", lambda _: record("releases"))
    monkeypatch.setattr(
        "shortlist.engine.clients.search.SearxngClient.ping", lambda _: record("search", "ok"), raising=True
    )
    return calls


def _free(seen: list[tuple[str, int]], *expected: str) -> None:
    assert [what for what, _ in seen] == list(expected)
    assert [count for _, count in seen] == [0] * len(expected)


class TestPlexReads:
    @pytest.fixture
    def builder(self, seeded_sessions, box) -> cb.ContextBuilder:
        return cb.ContextBuilder(seeded_sessions, box, EventBus())

    @pytest.mark.parametrize("build", ["build", "build_plex_only"])
    def test_a_context_connects_before_it_reads(self, builder, seen, build):
        getattr(builder, build)(dry_run=True)

        _free(seen, "plex")

    def test_the_season_editors_reader(self, builder, seen):
        assert builder.build_plex_reader() is not None

        _free(seen, "plex")

    def test_one_persons_history(self, builder, seen):
        builder.user_history(1)

        _free(seen, "plex", "history")

    def test_a_profile_read_gives_back_the_callers_connection(self, builder, seeded_sessions, seen):
        with seeded_sessions() as session:
            assert session.get(User, 1) is not None
            builder.profile_with_history(session, 1)

        _free(seen, "plex", "history")


def test_what_a_person_can_see_is_asked_for_their_email(seeded_sessions, box, held, tmp_path):
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section("1", "held", [film(1)])
    deliver(SimpleNamespace(sessions=seeded_sessions), 100, [1])
    calls: list[tuple[str, int]] = []

    def record(what: str, result: object) -> object:
        calls.append((what, held()))
        return result

    reader = SimpleNamespace(sections=lambda: record("libraries", [SimpleNamespace(key=1)]), close=lambda: None)
    plex = SimpleNamespace(as_account=lambda _: reader, visible_to=lambda _, keys: record("visible", set(keys)))
    history = SimpleNamespace(server_token_for=lambda _: record("token", "t"))
    ctx = SimpleNamespace(plex=plex, history_source=history)

    with seeded_sessions() as session:
        found = ready_for(session, table, session.get(User, 1), 3, ctx=ctx)

    assert [ready.title.rating_key for ready in found.titles] == [1001]
    _free(calls, "token", "libraries", "token", "visible")


def test_the_setup_library_read(seeded_sessions, box, seen):
    with seeded_sessions() as session:
        setup_workflow.read_setup_libraries(session, box)

    _free(seen, "plex", "sections")


def test_sending_a_webhook(state, seen):
    jobs._HANDLERS["notify.send"](state, {"item": notify.sample_item()})

    _free(seen, "webhook")


def test_the_update_check(seeded_sessions, box, seen):
    notify._check_update(seeded_sessions, "1.0.0")

    _free(seen, "releases")


@pytest.mark.parametrize(("service", "call"), [("notify", "webhook"), ("searxng", "search")])
def test_a_connection_test(state, seen, service, call):
    request = SimpleNamespace(app=SimpleNamespace(state=state))

    assert asyncio.run(settings_api.test_connection(service, request))["ok"] is True

    _free(seen, call)


def test_writing_a_theme(seeded_sessions, box, held, monkeypatch):
    """Both the history read and the AI call can take a minute."""
    with seeded_sessions() as session:
        row = Collection(slug="night", name="Night", theme_mode="explore")
        session.add(row)
        session.commit()
        row_id = row.id
    counts: dict[str, int] = {}

    def index(*_args, **_kwargs):
        counts["library"] = held()

    def profile_for(session, user_id):
        session.get(User, user_id)
        return SimpleNamespace()

    def author(**_kwargs):
        counts["ai"] = held()
        raise ThemeAuthorError("no")

    monkeypatch.setattr(theme_rotation, "library_index", index)

    with seeded_sessions() as session, pytest.raises(ThemeAuthorError):
        theme_rotation.author_for_person(
            session,
            sessions=seeded_sessions,
            secrets=box,
            collection=session.get(Collection, row_id),
            user_id=1,
            author=author,
            tools=theme_rotation.AuthoringTools(curator=MagicMock(), tmdb=MagicMock(), plex=MagicMock()),
            profile_for=profile_for,
        )

    assert counts == {"library": 0, "ai": 0}
