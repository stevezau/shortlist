"""The Titles to ask for row through the API: what it has on file, what it found, and turning it on and off."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from shortlist.engine.models import MediaType
from shortlist.server.db.models import Job, MissingPick, TrailerFile, User
from shortlist.server.services import jobs
from shortlist.server.services.trailers import setup
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.folder import SharedFolder
from shortlist.server.settings_store import SettingsStore


@pytest.fixture
def connected(client, monkeypatch):
    monkeypatch.delenv("SHORTLIST_DRY_RUN", raising=False)
    monkeypatch.setattr(client.app.state.run_service, "build_context", lambda **_: MagicMock())
    monkeypatch.setattr(jobs, "drain_in_background", lambda *_: None)
    monkeypatch.setattr(jobs, "drain_kind_in_background", lambda *_: None)
    return client


def _switch_on(client) -> None:
    with client.app.state.sessions() as session:
        trailer_state.update_in_transaction(
            session,
            on=True,
            folder={"local": "/media/.shortlist-clips", "plex": "/data/.shortlist-clips"},
            libraries={"movie": "1"},
            names={"movie": "Movies"},
            waiting=2,
        )
        session.commit()


def test_the_status_counts_clips_on_disk_and_says_when_a_preparation_is_under_way(client):
    with client.app.state.sessions() as session:
        for tmdb_id, media, state in (
            (1, "movie", "ready"),
            (2, "movie", "new"),
            (3, "movie", "failed"),
            (4, "movie", "later"),
            (5, "show", "gone"),
        ):
            session.add(TrailerFile(tmdb_id=tmdb_id, media=media, section_key="3", folder=str(tmdb_id), state=state))
        session.commit()

    status = client.get("/api/trailers").json()
    assert (status["films"], status["shows"], status["preparing"], status["last"]) == (2, 0, False, None)


@pytest.mark.parametrize("kind", ["trailers.choose", "trailers.prepare"])
def test_the_status_says_clips_are_on_their_way_from_the_choice_of_titles_on(client, kind):
    with client.app.state.sessions() as session:
        session.add(Job(kind=kind, status="queued", payload={}))
        session.commit()

    assert client.get("/api/trailers").json()["preparing"] is True


def test_the_status_says_whether_rows_have_found_missing_titles(client):
    assert client.get("/api/trailers").json()["missing_on_file"] is False

    with client.app.state.sessions() as session:
        user = session.query(User).filter_by(username="sarah").one()
        session.add(MissingPick(user_id=user.id, tmdb_id=1, media="movie", title="Far Away"))
        session.commit()

    assert client.get("/api/trailers").json()["missing_on_file"] is True


def test_the_status_names_the_libraries_and_folder_while_on_and_says_clips_are_going_once_off(client):
    _switch_on(client)

    status = client.get("/api/trailers").json()
    assert (status["on"], status["libraries"], status["folder"]) == (True, ["Movies"], "/media/.shortlist-clips")
    assert status["waiting"] == 2 and status["removing"] is False

    with client.app.state.sessions() as session:
        trailer_state.update_in_transaction(session, on=False)
        session.commit()
    status = client.get("/api/trailers").json()
    assert (status["on"], status["libraries"], status["removing"]) == (False, [], True)
    assert status["paused"] is False
    with client.app.state.sessions() as session:
        SettingsStore(session).set("paused_all", True)
        session.commit()
    assert client.get("/api/trailers").json()["paused"] is True


@pytest.mark.parametrize("shared", [[SharedFolder("/media", "/data")], []])
def test_what_was_found_is_told_with_a_folder_to_share_only_when_none_is(connected, monkeypatch, shared):
    look = setup.Look(
        libraries={MediaType.MOVIE: [("1", "Movies")], MediaType.SHOW: []},
        chosen={MediaType.MOVIE: "1"},
        shared=shared,
        to_share="/data",
        needs=["Switch on Empty trash"],
    )
    asked = {}
    monkeypatch.setattr(setup, "look", lambda _state, _ctx, **given: asked.update(given) or look)

    found = connected.get("/api/trailers/setup", params={"folder": "/typed"}).json()

    assert asked == {"given": "/typed"}
    assert found == {
        "films": [{"key": "1", "title": "Movies"}],
        "shows": [],
        "film_library": "1",
        "show_library": None,
        "folder": "/media" if shared else "",
        "to_share": "" if shared else "/data",
        "needs": ["Switch on Empty trash"],
    }


def test_turning_on_passes_the_chosen_libraries_and_folder(connected, monkeypatch):
    asked = {}
    monkeypatch.setattr(setup, "turn_on", lambda _state, _ctx, **given: asked.update(given) or [])

    response = connected.post("/api/trailers/on", json={"film_library": "1", "show_library": None, "folder": "/typed"})

    assert response.status_code == 200, response.text
    assert asked["libraries"] == {MediaType.MOVIE: "1"} and asked["given"] == "/typed"
    assert asked["emails"] is False
    connected.post("/api/trailers/on", json={"film_library": "1", "emails": True})
    assert asked["emails"] is True


def test_only_turning_on_starts_choosing_titles_at_once(connected, monkeypatch):
    started = []
    monkeypatch.setattr(setup, "turn_on", lambda *_args, **_given: [])
    monkeypatch.setattr(setup, "turn_off", lambda *_args, **_given: [])
    monkeypatch.setattr(jobs, "drain_kind_in_background", lambda _state, kind: started.append(kind))

    assert connected.post("/api/trailers/off").status_code == 200
    assert started == []
    connected.post("/api/trailers/on", json={"film_library": "1"})

    assert started == ["trailers.choose"]


def test_the_status_says_whether_people_can_be_emailed(client):
    assert client.get("/api/trailers").json()["email_account"] is False
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        for key, value in {"email.server": "127.0.0.1", "email.from_address": "films@example.org"}.items():
            store.set(key, value)
        session.commit()
    assert client.get("/api/trailers").json()["email_account"] is True


def test_turning_on_answers_with_what_stands_in_the_way(connected, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise setup.NotReady("Plex keeps deleted titles.")

    monkeypatch.setattr(setup, "turn_on", refuse)

    response = connected.post("/api/trailers/on", json={"film_library": "1"})

    assert (response.status_code, response.json()["detail"]) == (409, "Plex keeps deleted titles.")


def test_turning_off_switches_it_off_and_queues_the_removal(connected):
    _switch_on(connected)

    response = connected.post("/api/trailers/off")

    assert response.status_code == 200, response.text
    assert (response.json()["on"], response.json()["removing"], response.json()["preparing"]) == (False, True, True)


def test_safe_mode_refuses_to_turn_off(connected, monkeypatch):
    _switch_on(connected)
    monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")

    response = connected.post("/api/trailers/off")

    assert (response.status_code, response.json()["detail"]) == (409, setup.SAFE_MODE)
    assert connected.get("/api/trailers").json()["on"] is True
