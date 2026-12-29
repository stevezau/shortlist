"""`row.language` and the rows an owner already has (#335): one still named by Shortlist follows the language."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import Collection
from shortlist.server.services import jobs


@pytest.fixture
def renames(monkeypatch) -> list[dict]:
    """The Plex renames each saved change queues. `scope` is what each is called under Changes on Plex."""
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


def _titled(client: TestClient, name: str, title: str) -> dict:
    """A row whose title on Plex was changed there, apart from its name."""
    added = _add(client, name)
    with client.app.state.sessions() as session:
        session.get(Collection, added["id"]).name_template = title
        session.commit()
    return added


def _title(client: TestClient, row: dict) -> str:
    return next(one["name_template"] for one in client.get("/api/collections").json() if one["id"] == row["id"])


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

    assert {rename["scope"] for rename in renames} == {"settings.language"}

    _speak(client, "de")
    _speak(client, "en")
    assert _names(client) == before


def _poster_title(client: TestClient, row_id: int) -> str:
    return next(row["poster"]["title"] for row in client.get("/api/collections").json() if row["id"] == row_id)


def _text_poster(title: str) -> dict:
    return {"mode": "text", "title": title, "subtitle": "{user}", "style": ""}


def test_a_poster_that_carries_the_rows_name_follows_it(client: TestClient, renames: list[dict]):
    name = "🎯 Because you watched {top_seed}"
    same = _add(client, name, poster=_text_poster(name))
    own = _add(client, "Sunday films", poster=_text_poster("Film club"))
    picked = client.get("/api/collections").json()[0]
    default = {"name": picked["name"], "poster": _text_poster("✨ {library_name} Picked for You")}
    assert client.patch(f"/api/collections/{picked['id']}", json=default).status_code == 200

    assert _speak(client, "da").status_code == 200

    assert _poster_title(client, picked["id"]) == "✨ Udvalgt til dig: {library_name}"
    assert _poster_title(client, same["id"]) == "🎯 Fordi du så {top_seed}"
    assert _poster_title(client, own["id"]) == "Film club"

    renamed = {"name": "Friday films", "name_template": "Friday films"}
    for row, body in ((same, renamed), (own, {"name": "Sunday club", "name_template": "Sunday club"})):
        assert client.patch(f"/api/collections/{row['id']}", json=body).status_code == 200
    assert client.put("/api/settings", json={"values": {"row.name_template": "Fresh"}}).status_code == 200

    assert _poster_title(client, picked["id"]) == "Fresh"
    assert _poster_title(client, same["id"]) == "Friday films"
    assert _poster_title(client, own["id"]) == "Film club"


def test_a_ready_made_title_kept_apart_from_the_row_name_is_translated(client: TestClient, renames: list[dict]):
    """The title is what the next run writes, so it can't stay in English."""
    added = _titled(client, "Fresh picks", "🌱 New {library_name} to try")

    _speak(client, "da")

    assert _title(client, added) == "🌱 Nyt at prøve: {library_name}"
    assert "Fresh picks" in _names(client)
    assert {r["slug"]: (r["old_template"], r["new_template"]) for r in renames}[added["slug"]] == (
        "🌱 New {library_name} to try",
        "🌱 Nyt at prøve: {library_name}",
    )


def test_a_typed_title_stays_when_the_row_name_is_ready_made(client: TestClient, renames: list[dict]):
    added = _titled(client, "🌱 New {library_name} to try", "Try these")

    _speak(client, "da")

    assert _title(client, added) == "Try these"
    assert added["slug"] not in {rename["slug"] for rename in renames}


def test_a_row_named_in_another_language_than_the_last_one_follows_too(client: TestClient):
    """A server that chose Danish before its rows followed the language still has their English names."""
    _speak(client, "da")
    _add(client, "🌱 New {library_name} to try")

    _speak(client, "de")

    assert "🌱 Neu zum Ausprobieren: {library_name}" in _names(client)


def test_a_name_sent_with_the_language_is_kept(client: TestClient, renames: list[dict]):
    assert _speak(client, "da", **{"row.name_template": "Til dig: {library_name}"}).status_code == 200

    assert _names(client) == ["Til dig: {library_name}"]
    assert [(rename["new_template"], rename["scope"]) for rename in renames] == [
        ("Til dig: {library_name}", "settings.rename")
    ]


def test_a_name_reset_with_the_language_goes_back_to_the_built_in_one(client: TestClient, renames: list[dict]):
    client.put("/api/settings", json={"values": {"row.name_template": "Til dig: {library_name}"}})
    renames.clear()

    saved = client.put("/api/settings", json={"values": {"row.language": "da"}, "resets": ["row.name_template"]})

    assert saved.status_code == 200
    assert _names(client) == ["✨ {library_name} Picked for You"]
    assert [rename["scope"] for rename in renames] == ["settings.rename"]


def test_a_default_row_name_typed_before_is_kept(client: TestClient, renames: list[dict]):
    client.put("/api/settings", json={"values": {"row.name_template": "Til dig: {library_name}"}})
    renames.clear()

    _speak(client, "da")

    assert (_names(client), renames) == (["Til dig: {library_name}"], [])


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


def test_a_language_that_names_the_default_row_like_another_is_refused(client: TestClient, renames: list[dict]):
    _add(client, "✨ Udvalgt til dig: Film")
    before = _names(client)

    refused = _speak(client, "da")

    assert refused.status_code == 422
    assert "“✨ Udvalgt til dig: {library_name}”" in refused.json()["detail"]
    assert (_names(client), renames) == (before, [])
    assert client.get("/api/settings").json()["row.language"] == "en"


def test_saving_the_same_language_renames_nothing(client: TestClient, renames: list[dict]):
    _speak(client, "da")
    _add(client, "🌱 New {library_name} to try")
    renames.clear()

    _speak(client, "da")

    assert renames == []
    assert "🌱 New {library_name} to try" in _names(client)
