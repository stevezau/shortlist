"""Movie night through the real app against the fake Plex: only the chosen people can see the row, it holds
nothing either of them has seen, and ending it takes it off Plex."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import MediaType
from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer
from shortlist.server.db.models import Collection, User
from shortlist.server.services import jobs, movie_night
from shortlist.server.services.agents import lists
from shortlist.server.settings_store import SettingsStore
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import _watch
from tests.integration.engine.engine_vs_fake_support import fakes as fakes
from tests.seeded_install import OWNER_ACCOUNT_ID, seed_install
from tests.shared_app import app_for
from tests.unit.engine.agent.support import ScriptedCurator, search


@pytest.fixture
def app_on_fake(fakes, tmp_path, monkeypatch, no_share_filter_waits):
    state, pms_url, _ = fakes
    state.pms_url = pms_url
    _watch(state, 202, 109)  # mike's one film; sarah has watched 101 to 108
    app = app_for(tmp_path)
    with TestClient(app) as client:
        with app.state.sessions() as session:
            store = SettingsStore(session, app.state.secrets)
            seed_install(session, store, state, plex_token=state.owner_token, tmdb_key="test-key")
            session.commit()
        cookie = session_serializer(app.state.session_secret).dumps({"account_id": OWNER_ACCOUNT_ID, "username": "o"})
        client.cookies.set(SESSION_COOKIE, cookie)
        client.headers[CSRF_HEADER] = "1"
        yield client, state


def _ids(client: TestClient, *names: str) -> list[int]:
    with client.app.state.sessions() as session:
        by_name = {u.username: u.id for u in session.query(User)}
    return [by_name[name] for name in names]


def _wait(condition, what: str, timeout_s: float = 90) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(0.1)


def _finished(client: TestClient, run_id: int) -> dict:
    _wait(lambda: client.get(f"/api/runs/{run_id}").json()["status"] in ("ok", "error", "aborted"), "run")
    _wait(lambda: not jobs._drain_lifecycle(client.app.state).tasks, "drains")
    return client.get(f"/api/runs/{run_id}").json()


def _night(state):
    return [c for c in state.collections.values() if c.title.startswith("Movie night")]


def _record_watched_reads(monkeypatch) -> list[MediaType]:
    """The kind of every library somebody's watched titles are read from, from now on."""
    read: list[MediaType] = []
    real = PlexClient.watched_titles

    def record(self, section_key, media_type, *args, **kwargs):
        read.append(media_type)
        return real(self, section_key, media_type, *args, **kwargs)

    monkeypatch.setattr(PlexClient, "watched_titles", record)
    return read


def test_a_preview_reads_no_collections(app_on_fake, monkeypatch):
    """Reading them costs one Plex request each, hundreds on a big server, and a preview uses none."""
    client, _state = app_on_fake
    monkeypatch.setattr(PlexClient, "owned_collections", lambda self: pytest.fail("read every collection"))

    shown = client.post("/api/movie-nights/preview", json={"user_ids": _ids(client, "sarah", "mike")})

    assert shown.status_code == 200, shown.text
    assert shown.json()["titles"]


def test_a_preview_reads_what_people_watched_in_film_libraries_only(app_on_fake, monkeypatch):
    client, _state = app_on_fake
    read = _record_watched_reads(monkeypatch)

    shown = client.post("/api/movie-nights/preview", json={"user_ids": _ids(client, "sarah", "mike")})

    assert shown.json()["titles"]
    assert set(read) == {MediaType.MOVIE}


def test_find_others_reads_nothing_again_and_repeats_no_film(app_on_fake, monkeypatch):
    client, _state = app_on_fake
    body = {"user_ids": _ids(client, "sarah", "mike")}
    first = [t["tmdb_id"] for t in client.post("/api/movie-nights/preview", json=body).json()["titles"]]
    read = _record_watched_reads(monkeypatch)

    others = client.post("/api/movie-nights/preview", json={**body, "skip": first})

    assert first and others.status_code == 200, others.text
    assert not {t["tmdb_id"] for t in others.json()["titles"]} & set(first)
    assert read == []


def test_a_preview_for_other_people_is_read_for_them(app_on_fake, monkeypatch):
    client, _state = app_on_fake
    client.post("/api/movie-nights/preview", json={"user_ids": _ids(client, "sarah", "mike")})
    read = _record_watched_reads(monkeypatch)

    others = client.post("/api/movie-nights/preview", json={"user_ids": _ids(client, "sarah", "jess")})

    assert others.status_code == 200, others.text
    assert read


def test_an_ai_that_runs_out_of_steps_is_not_blamed_on_a_setting_a_movie_night_lacks(app_on_fake, monkeypatch):
    client, _state = app_on_fake
    never_builds = ScriptedCurator(*[search() for _ in range(movie_night._AI_STEPS)])
    monkeypatch.setattr(lists, "saved_curator", lambda *_args, **_kwargs: never_builds)

    body = {"user_ids": _ids(client, "sarah", "mike"), "mood": "cosy"}
    shown = client.post("/api/movie-nights/preview", json=body).json()

    assert (shown["message"], shown["titles"]) == ("The AI didn't finish a list. Try again.", [])
    assert never_builds.script == []


def test_only_the_chosen_see_it_and_ending_it_removes_it(app_on_fake):
    client, state = app_on_fake

    made = client.post("/api/movie-nights", json={"user_ids": _ids(client, "sarah", "mike"), "ends": "tonight"})
    assert made.status_code == 201, made.text
    run = _finished(client, made.json()["run_id"])

    assert run["status"] == "ok", run
    [collection] = _night(state)
    held = {state.item(key).tmdb_id for key in collection.item_keys}
    assert len(held) >= 6
    assert not held & set(range(9001, 9010))
    label = next(name for name in collection.labels if "movienight" in name.lower().replace("_", "")).lower()
    for account, filtered in ((201, False), (202, False), (203, True)):
        assert (label in state.users[account].filters["filterMovies"].lower()) is filtered, account

    order = [(server, path, str(query)) for server, _method, path, query in state.writes]
    excluded = next(i for i, (server, path, query) in enumerate(order) if server == "plextv" and "203" in path)
    promoted = next(i for i, (_s, _p, query) in enumerate(order) if "'promotedToSharedHome': '1'" in query)
    assert excluded < promoted

    with client.app.state.sessions() as session:
        session.query(Collection).filter_by(id=made.json()["collection_id"]).update(
            {"ends_at": datetime.now(UTC) - timedelta(minutes=1)}
        )
        session.commit()
    assert client.post("/api/system/jobs", json={"kind": "movie_night.end"}).status_code in (200, 201, 202)

    _wait(lambda: not _night(state), "the row was not removed")
    assert made.json()["collection_id"] not in [row["id"] for row in client.get("/api/collections").json()]
