"""`row.language` and the rows an owner already has (#335): one still named by Shortlist follows the language."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import Collection
from shortlist.server.services import jobs


@pytest.fixture
def renames(monkeypatch) -> list[dict]:
    """The Plex renames each saved change queues."""
    found: list[dict] = []
    enqueue = jobs.enqueue_in_session

    def record(session, kind, payload=None, **kwargs):
        if kind == "assistant.converge":
            found.extend(step["payload"] for step in payload["steps"] if step["kind"] == "row.rename")
        return enqueue(session, kind, payload, **kwargs)

    monkeypatch.setattr(jobs, "enqueue_in_session", record)
    return found


def _speak(client: TestClient, language: str, **values):
    return client.put("/api/settings", json={"values": {"row.language": language} | values})


def _add(client: TestClient, name: str, **fields) -> dict:
    created = client.post("/api/collections", json={"name": name} | fields)
    assert created.status_code == 201, created.text
    return created.json()


def _names(client: TestClient) -> list[str]:
    return [row["name"] for row in client.get("/api/collections").json()]


def test_rows_shortlist_named_follow_the_language_and_typed_names_stay(client: TestClient, renames: list[dict]):
    ready = _add(client, "🎯 Because you watched {top_seed}")
    shared = _add(client, "👥 Popular {library_name} on this server", build="shared")
    _add(client, "Sunday films")
    before = _names(client)

    assert _speak(client, "da").status_code == 200

    assert _names(client) == [
        "✨ Udvalgt til dig: {library_name}",
        "🎯 Fordi du så {top_seed}",
        "👥 Populært på denne server: {library_name}",
        "Sunday films",
    ]
    assert {r["slug"]: (r["build"], r["old_template"], r["new_template"]) for r in renames} == {
        "picked": ("per_person", "✨ {library_name} Picked for You", "✨ Udvalgt til dig: {library_name}"),
        ready["slug"]: ("per_person", "🎯 Because you watched {top_seed}", "🎯 Fordi du så {top_seed}"),
        shared["slug"]: (
            "shared",
            "👥 Popular {library_name} on this server",
            "👥 Populært på denne server: {library_name}",
        ),
    }

    _speak(client, "de")
    _speak(client, "en")
    assert _names(client) == before


def test_a_row_named_in_another_language_than_the_last_one_follows_too(client: TestClient):
    """A server that chose Danish before its rows followed the language still has their English names."""
    _speak(client, "da")
    _add(client, "🌱 New {library_name} to try")

    _speak(client, "de")

    assert "🌱 Neu zum Ausprobieren: {library_name}" in _names(client)


def test_a_name_sent_with_the_language_is_kept(client: TestClient):
    assert _speak(client, "da", **{"row.name_template": "Til dig: {library_name}"}).status_code == 200

    assert _names(client) == ["Til dig: {library_name}"]


def test_a_movie_night_keeps_its_name(client: TestClient, renames: list[dict]):
    night = _add(client, "🍿 Tonight's {library_name}", build="shared")
    with client.app.state.sessions() as session:
        session.get(Collection, night["id"]).movie_night = True
        session.commit()

    _speak(client, "da")

    assert "🍿 Tonight's {library_name}" in _names(client)
    assert night["slug"] not in {rename["slug"] for rename in renames}


def test_a_language_that_names_a_row_like_another_is_refused_and_changes_nothing(
    client: TestClient, renames: list[dict]
):
    _add(client, "🌱 New {library_name} to try")
    _add(client, "🌱 Nyt at prøve: Film")
    before = _names(client)

    refused = _speak(client, "da")

    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "In Danish, the row “🌱 New {library_name} to try” is “🌱 Nyt at prøve: {library_name}”, and another row "
        "already has that name. Rename one of them, then choose Danish again."
    )
    assert (_names(client), renames) == (before, [])
    assert client.get("/api/settings").json()["row.language"] == "en"


def test_saving_the_same_language_renames_nothing(client: TestClient, renames: list[dict]):
    _speak(client, "da")
    _add(client, "🌱 New {library_name} to try")
    renames.clear()

    _speak(client, "da")

    assert renames == []
    assert "🌱 New {library_name} to try" in _names(client)
