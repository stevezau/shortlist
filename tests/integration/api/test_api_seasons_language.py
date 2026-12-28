"""`row.language` and the seasons (#335): choosing Danish calls Christmas "Jul" in every row that names its season."""

from __future__ import annotations

import threading
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from shortlist.server.services.rows import title_clashes
from shortlist.server.services.runs import context_builder
from shortlist.server.services.themes import season_changes
from tests.integration.api.api_collections_context_support import row_spec
from tests.integration.api.api_seasons_support import create, rename, row, season


def _speak(client: TestClient, language: str):
    return client.put("/api/settings", json={"values": {"row.language": language}})


def _preset(client: TestClient, key: str) -> dict:
    return next(preset for preset in client.get("/api/seasons/presets").json() if preset["key"] == key)


def _add_preset(client: TestClient, key: str) -> dict:
    preset = _preset(client, key)
    body = {name: preset[name] for name in ("name", "emoji", "rule", "lead_days", "after_days", "tags", "genre")}
    r = client.post("/api/seasons", json=body | {name: preset[name] for name in ("preset", "excluded_genres", "picks")})
    assert r.status_code == 201, r.text
    return r.json()


def _names(client: TestClient) -> dict[str, str]:
    return {listed["slug"]: listed["name"] for listed in client.get("/api/seasons").json()}


def test_the_built_ins_take_their_names_in_it_and_a_run_titles_rows_with_them(client: TestClient, monkeypatch) -> None:
    monkeypatch.setattr(context_builder, "local_now", lambda: datetime(2026, 12, 10, 12, 0))
    seasonal = row(client, "{season_emoji} {season} · Udvalgt til dig", ["christmas"])

    assert _speak(client, "da").status_code == 200

    assert _names(client) == {"valentines": "Valentinsdag", "halloween": "Halloween", "christmas": "Jul"}
    jul = season(client, "christmas")
    assert (jul["original_name"], jul["used_by"][0]["name"]) == (None, "🎄 Jul · Udvalgt til dig")
    assert row_spec(client, seasonal["slug"]).season.name == "Jul"


def test_going_back_to_english_puts_every_name_back(client: TestClient) -> None:
    _add_preset(client, "easter")
    before = _names(client)

    _speak(client, "da")
    _speak(client, "de")
    assert _names(client) == {
        "valentines": "Valentinstag",
        "halloween": "Halloween",
        "easter": "Ostern",
        "christmas": "Weihnachten",
    }

    assert client.put("/api/settings", json={"values": {}, "resets": ["row.language"]}).status_code == 200
    assert _names(client) == before


def test_a_ready_made_season_already_added_follows_it_and_keeps_its_rows(client: TestClient) -> None:
    easter = _add_preset(client, "easter")
    seasonal = row(client, "{season} picks", [easter["slug"]])

    _speak(client, "da")

    after = season(client, easter["slug"])
    assert after == {
        **easter,
        "name": "Påske",
        "used_by": [{"id": seasonal["id"], "name": "Påske picks"}],
    }


def test_a_ready_made_season_is_offered_and_added_under_its_name_in_it(client: TestClient) -> None:
    _speak(client, "da")

    offered = _preset(client, "new_years_eve")

    assert (offered["label"], offered["name"]) == ("New Year's Eve", "Nytårsaften")
    assert _add_preset(client, "new_years_eve")["name"] == "Nytårsaften"
    assert _preset(client, "anzac_day")["name"] == "Anzac Day", "a name with no translation stays"


def test_a_name_the_owner_typed_stays(client: TestClient) -> None:
    rename(client, "christmas", "Yule")
    easter = _add_preset(client, "easter")
    own = create(client, name="Thanksgiving")
    renamed = {**easter, "name": "Egg Day"}
    body = {key: renamed[key] for key in ("name", "emoji", "rule", "lead_days", "after_days", "tags", "genre")}
    assert client.put(f"/api/seasons/{easter['slug']}", json=body).status_code == 200

    _speak(client, "es")

    names = _names(client)
    assert (names["christmas"], names[easter["slug"]], names[own["slug"]]) == ("Yule", "Egg Day", "Thanksgiving")
    assert season(client, "christmas")["original_name"] == {"name": "Navidad", "emoji": "🎄"}


def test_an_english_name_typed_under_another_language_is_kept_until_it_is_put_back(client: TestClient) -> None:
    _speak(client, "da")

    typed = rename(client, "christmas", "Christmas").json()
    back = rename(client, "christmas", typed["original_name"]["name"]).json()

    assert (typed["name"], typed["original_name"]) == ("Christmas", {"name": "Jul", "emoji": "🎄"})
    assert (back["name"], back["original_name"]) == ("Jul", None)


def test_a_new_emoji_alone_leaves_the_name_following_the_language(client: TestClient) -> None:
    rename(client, "christmas", "Christmas", "🎅")

    _speak(client, "da")

    christmas = season(client, "christmas")
    assert (christmas["name"], christmas["emoji"]) == ("Jul", "🎅")
    assert christmas["original_name"] == {"name": "Jul", "emoji": "🎄"}


@pytest.mark.parametrize(("english", "danish"), [("Christmas", "Jul"), ("Easter", "Påske")])
def test_a_language_that_gives_two_seasons_one_name_is_refused_and_changes_nothing(
    client: TestClient, english: str, danish: str
) -> None:
    """For a built-in, named as it is read, and for a ready-made season, whose stored name is rewritten."""
    _add_preset(client, "easter")
    create(client, name=danish)
    before = _names(client)

    r = _speak(client, "da")

    assert (r.status_code, r.json()["detail"]) == (
        422,
        f"In Danish, “{english}” is “{danish}”, and you already have a season with that name. "
        "Rename it, then choose Danish again.",
    )
    assert client.get("/api/settings").json()["row.language"] == "en"
    assert _names(client) == before


@pytest.mark.parametrize(
    ("slug", "english", "danish"), [("christmas", "Christmas", "Jul"), ("easter", "Easter", "Påske")]
)
def test_a_language_that_titles_a_row_like_another_is_refused_and_changes_nothing(
    client: TestClient, slug: str, english: str, danish: str
) -> None:
    _add_preset(client, "easter")
    row(client, "{season} picks", [slug])
    assert client.post("/api/collections", json={"name": f"{danish} picks"}).status_code == 201
    before = _names(client)

    r = _speak(client, "da")

    assert r.status_code == 422
    assert r.json()["detail"].startswith(f"In Danish, “{english}” is “{danish}”. This season would title")
    assert f"“{danish} picks”" in r.json()["detail"]
    assert client.get("/api/settings").json()["row.language"] == "en"
    assert _names(client) == before


def test_two_changes_at_once_leave_every_season_in_the_last_one(client: TestClient, monkeypatch) -> None:
    """The second has to see what the first saved, or a ready-made season keeps the first one's name for good."""
    easter = _add_preset(client, "easter")
    _speak(client, "da")
    saving = threading.Event()
    use_language = season_changes.use_language_in_session

    def slowly(session, secrets, old: str):
        titles = use_language(session, secrets, old)
        if not saving.is_set():
            saving.set()
            time.sleep(0.5)
        return titles

    monkeypatch.setattr(season_changes, "use_language_in_session", slowly)
    first = threading.Thread(target=_speak, args=(client, "de"))
    first.start()
    assert saving.wait(5)
    assert _speak(client, "es").status_code == 200
    first.join(5)

    names = _names(client)
    assert (names["christmas"], names[easter["slug"]]) == ("Navidad", "Pascua")


def test_a_change_reads_what_each_row_is_titled_once(client: TestClient, monkeypatch) -> None:
    """Every ready-made season is checked against every row while the database is locked."""
    for key in ("easter", "mothers_day", "new_years_eve"):
        _add_preset(client, key)
    row(client, "{season} picks", ["christmas"])
    row(client, "{season} nights", ["christmas"])
    read: list[str] = []
    row_title_keys = title_clashes.row_title_keys

    def counted(session, collection, secrets, *, catalogue):
        read.append(collection.slug)
        return row_title_keys(session, collection, secrets, catalogue=catalogue)

    monkeypatch.setattr(title_clashes, "row_title_keys", counted)

    assert _speak(client, "da").status_code == 200
    assert read and len(read) == len(set(read))


@pytest.mark.parametrize("language", ["", "xx", "da-DK", None, 5])
def test_a_language_there_are_no_names_for_is_refused(client: TestClient, language) -> None:
    assert _speak(client, language).status_code == 422
