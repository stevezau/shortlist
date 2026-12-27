"""Movie night through the API: what is refused, what is saved, when it ends and when it is removed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.rows import movie_night as night
from shortlist.server.db.models import Collection, CollectionAudience, User
from shortlist.server.services import movie_night
from shortlist.server.services.agents import records
from shortlist.server.services.agents.lists import AgentTools
from shortlist.server.services.themes.season_catalogue import load_catalogue
from shortlist.server.settings_store import SettingsStore
from tests.unit.engine.agent.support import FILMS, ScriptedCurator, library_table, search

PICK = {"tmdb_id": 9020, "title": "Film", "year": 2020, "reason": "Nobody here has seen it"}


@pytest.fixture
def people(client: TestClient, monkeypatch) -> dict[str, int]:
    """Sarah and mike switched on, and no run really started."""

    async def start_run(**kwargs):
        return 41

    monkeypatch.setattr(client.app.state.run_service, "start_run", start_run)
    with client.app.state.sessions() as session:
        for user in session.query(User):
            user.enabled = True
        session.commit()
        return {user.username: user.id for user in session.query(User)}


def _make(client: TestClient, people: dict[str, int], **body):
    return client.post("/api/movie-nights", json={"user_ids": list(people.values()), "picks": [PICK], **body})


def test_making_one_saves_a_shared_row_for_those_people_and_its_list(client: TestClient, people):
    made = _make(client, people, ends="tonight")

    assert made.status_code == 201, made.text
    assert made.json()["run_id"] == 41
    [row] = [r for r in client.get("/api/collections").json() if r["id"] == made.json()["collection_id"]]
    assert (row["build"], row["audience"], row["movie_night"], row["media"], row["size"]) == (
        "shared",
        "subset",
        True,
        "movie",
        12,
    )
    assert sorted(row["audience_user_ids"]) == sorted(people.values())
    assert row["ends_at"] == made.json()["ends_at"]
    with client.app.state.sessions() as session:
        assert records.saved_films(session, row["id"]) == ((9020, "Nobody here has seen it"),)


def test_a_second_one_gets_its_own_name(client: TestClient, people):
    _make(client, people)

    assert _make(client, people).status_code == 201
    names = [r["name"] for r in client.get("/api/collections").json() if r["movie_night"]]
    assert sorted(names) == ["Movie night", "Movie night together"]


def test_an_ai_that_runs_out_of_steps_is_not_blamed_on_a_setting_a_movie_night_lacks(
    client: TestClient, people, monkeypatch, tmp_path
):
    never_builds = ScriptedCurator(*[search() for _ in range(movie_night._AI_STEPS)])
    monkeypatch.setattr(movie_night.lists, "agent_tools", lambda _state: AgentTools(curator=never_builds))
    monkeypatch.setattr(type(client.app.state.run_service), "library_table", library_table(tmp_path))
    films = tuple(night.NightTitle(n, title, 2020, 100, {"1": n}, 0.5, 0.5) for n, title in FILMS.items())
    monkeypatch.setattr(movie_night, "_night", lambda *_args: night.Night(titles=films))

    shown = client.post("/api/movie-nights/preview", json={"user_ids": list(people.values()), "mood": "cosy"}).json()

    assert (shown["message"], shown["titles"]) == ("The AI didn't finish a list. Try again.", [])
    assert never_builds.script == []


@pytest.mark.parametrize("route", ["/api/movie-nights/preview", "/api/movie-nights"])
@pytest.mark.parametrize("chosen", [["sarah"], ["sarah", "sarah"]])
def test_fewer_than_two_people_is_refused(client: TestClient, people, route, chosen):
    response = client.post(route, json={"user_ids": [people[name] for name in chosen]})

    assert response.status_code == 422


def test_someone_switched_off_cannot_be_chosen(client: TestClient, people):
    with client.app.state.sessions() as session:
        session.get(User, people["mike"]).enabled = False
        session.commit()

    assert _make(client, people).status_code == 422


def test_a_mood_without_an_ai_provider_is_refused(client: TestClient, people):
    response = client.post("/api/movie-nights/preview", json={"user_ids": list(people.values()), "mood": "funny"})

    assert response.status_code == 422
    assert "AI provider" in response.json()["detail"]


@pytest.mark.parametrize(
    ("ends", "day", "last_evening"),
    [
        ("tonight", None, datetime(2026, 12, 23)),
        ("sunday", None, datetime(2026, 12, 27)),
        ("next_sunday", None, datetime(2027, 1, 3)),
        ("date", datetime(2027, 1, 22).date(), datetime(2027, 1, 22)),
    ],
)
def test_a_movie_night_ends_at_six_the_morning_after_its_last_evening(ends, day, last_evening):
    wednesday = datetime(2026, 12, 23, 20, 0)

    ended = movie_night.ends_at_for(ends, day, wednesday).astimezone().replace(tzinfo=None)

    assert ended == last_evening + timedelta(days=1, hours=6)


@pytest.mark.parametrize("offset", [None, -1, 31])
def test_a_date_outside_the_next_thirty_days_is_refused(client: TestClient, people, offset):
    date = None if offset is None else (datetime.now() + timedelta(days=offset)).date().isoformat()

    assert _make(client, people, ends="date", date=date).status_code == 422


def test_the_end_can_be_moved_and_only_on_a_movie_night(client: TestClient, people):
    row_id = _make(client, people).json()["collection_id"]

    moved = client.patch(f"/api/movie-nights/{row_id}", json={"ends": "next_sunday"})

    assert moved.status_code == 200, moved.text
    assert client.patch("/api/movie-nights/99999", json={"ends": "tonight"}).status_code == 404


@pytest.mark.parametrize(
    "change",
    [{"audience": "everyone"}, {"build": "per_person"}, {"media": "both"}, {"agent_prompt": "Something else"}],
)
def test_its_people_and_films_cannot_be_edited(client: TestClient, people, change):
    row_id = _make(client, people).json()["collection_id"]

    response = client.patch(f"/api/collections/{row_id}", json={"name": "Movie night", **change})

    assert response.status_code == 422
    assert "movie night keeps" in response.json()["detail"]


@pytest.mark.parametrize("why", ["time", "people"])
def test_one_that_is_over_is_deleted(client: TestClient, people, why):
    row_id = _make(client, people).json()["collection_id"]
    with client.app.state.sessions() as session:
        assert movie_night.due(session) == []
        if why == "time":
            session.get(Collection, row_id).ends_at = datetime.now(UTC) - timedelta(minutes=1)
        else:
            session.get(User, people["mike"]).enabled = False
        session.commit()

    assert movie_night.end_due(client.app.state) == 1

    with client.app.state.sessions() as session:
        assert session.get(Collection, row_id) is None
        assert session.query(CollectionAudience).filter_by(collection_id=row_id).count() == 0


def test_in_safe_mode_one_that_is_over_waits(client: TestClient, people, monkeypatch):
    row_id = _make(client, people).json()["collection_id"]
    with client.app.state.sessions() as session:
        session.get(Collection, row_id).ends_at = datetime.now(UTC) - timedelta(minutes=1)
        session.commit()
    monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")

    assert movie_night.end_due(client.app.state) == 0

    with client.app.state.sessions() as session:
        assert session.get(Collection, row_id) is not None


def test_a_run_does_not_build_one_that_is_over(client: TestClient, people):
    row_id = _make(client, people).json()["collection_id"]
    builder = client.app.state.run_service._ctx

    def built() -> list[str]:
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            specs = builder._build_rows(session, store, catalogue=load_catalogue(session))
            return [spec.slug for spec in specs if spec.movie_night]

    assert len(built()) == 1
    with client.app.state.sessions() as session:
        session.get(Collection, row_id).ends_at = datetime.now(UTC) - timedelta(minutes=1)
        session.commit()
    assert built() == []


@pytest.mark.parametrize(
    ("mood", "unreadable", "change"),
    [
        ("", [], "Choose other people."),
        ("funny", [], "Clear the mood or choose other people."),
        ("", ["sarah"], "Try again, or choose other people."),
    ],
)
def test_a_movie_night_with_no_film_is_refused_and_no_row_is_made(
    client: TestClient, people, monkeypatch, mood, unreadable, change
):
    nothing = movie_night.Preview(message="Nothing qualifies.", unreadable=unreadable)
    monkeypatch.setattr(movie_night, "preview", lambda *_args: nothing)

    response = _make(client, people, picks=[], mood=mood)

    assert response.status_code == 422
    assert response.json()["detail"] == f"Nothing qualifies. {change}"
    assert not [r for r in client.get("/api/collections").json() if r["movie_night"]]


def test_one_made_without_a_preview_keeps_the_films_it_found_and_lists_them(client: TestClient, people, monkeypatch):
    monkeypatch.setattr(movie_night, "preview", lambda *_args: movie_night.Preview(titles=[PICK]))

    row_id = _make(client, people, picks=[]).json()["collection_id"]

    [row] = [r for r in client.get("/api/collections").json() if r["id"] == row_id]
    assert row["night_films"] == [{"title": "Film", "year": 2020}]
