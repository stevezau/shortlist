"""E2E: a trailer row from its settings to the row on Plex, and a movie night from its page to the row ending (#291)."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ShortlistApp
from tests.fakes.fake_plex import FakePlexState

pytestmark = pytest.mark.e2e

LOAD = 20_000
RUN = 90_000


def _missing(app: ShortlistApp, username: str, tmdb_id: int, title: str) -> None:
    """Something a run found for this person that no library has."""
    user_id = app.users_by_name()[username]["id"]
    with sqlite3.connect(app.config_dir / "shortlist.db", timeout=30) as db:
        db.execute(
            "INSERT INTO missing_picks (user_id, tmdb_id, media, title, year, rating, votes, score, genres, seen_at) "
            "VALUES (?, ?, 'movie', ?, 2024, 8.1, 5000, 1.0, '[]', datetime('now'))",
            (user_id, tmdb_id, title),
        )


@pytest.fixture
def trailer_library(reset_fake_plex: FakePlexState, tmp_path: Path) -> Path:
    folder = tmp_path / "trailer-films"
    folder.mkdir()
    section = reset_fake_plex.add_section(3, "movie", "Trailers")
    section.locations, section.disk = ["/data/trailers/films"], str(folder)
    return folder


def test_a_trailer_row_is_set_up_checked_prepared_and_built_for_one_person_only(
    page: Page, app: ShortlistApp, reset_fake_plex: FakePlexState, trailer_library: Path
):
    app.put_settings({"requests.enabled": True, "requests.watchlist_mode": "wait"})
    _missing(app, "sarah", 990001, "Far Away")

    # 1. The settings: the folders, then the check that sets the empty folder up.
    page.goto("/settings/requests")
    section = page.locator("#trailers")
    section.get_by_label("Film trailers folder, as Shortlist sees it").fill(str(trailer_library))
    section.get_by_label("The same folder, as Plex sees it").first.fill("/data/trailers/films")
    section.get_by_role("button", name="Save folders").click()
    expect(section.get_by_role("button", name="Check")).to_be_enabled(timeout=LOAD)
    section.get_by_role("button", name="Check").click()
    expect(section.get_by_text("Films: ready")).to_be_visible(timeout=LOAD)

    # 2. The row, from its template.
    page.goto("/rows")
    page.get_by_role("button", name="Add a row").click()
    page.get_by_label("Starting point").get_by_text("Trailers to ask for").click()
    page.get_by_role("button", name="Add row").click()
    expect(page).to_have_url(re.compile(r"/rows/\d+$"), timeout=LOAD)
    expect(page.get_by_role("link", name="Set up the trailer libraries")).to_be_visible(timeout=LOAD)
    row = next(c for c in app.api_ok("GET", "/api/collections").json() if c["trailer_row"])

    # 3. Preparing writes the clip, which the fake server scans into its library.
    page.goto("/settings/requests")
    page.locator("#trailers").get_by_role("button", name="Prepare trailers now").click()
    expect(page.get_by_text("Trailers on disk: 1 film, 0 TV.")).to_be_visible(timeout=60_000)
    assert len(list(trailer_library.rglob("*.mp4"))) == 1
    assert app.api_ok("GET", "/api/trailers").json()["last"]["problems"] == []

    # 4. The run delivers it to the person it was chosen for, and nobody else can see it.
    run = app.api_ok("POST", "/api/runs", json={"collection_ids": [row["id"]]}).json()
    assert app.wait_for_run(run["run_id"])["status"] == "ok"
    built = [c for c in reset_fake_plex.collections.values() if "add to your Watchlist" in c.title]
    assert len(built) == 1
    titles = [reset_fake_plex.item(key).title for key in built[0].item_keys]
    assert titles == ["Far Away"]
    assert built[0].rating_key in app.collection_hubs_as(201)
    assert built[0].rating_key not in app.collection_hubs_as(202)

    # 5. The trailer library is offered to no other row.
    listed = app.api_ok("GET", "/api/system/libraries").json()
    assert "Trailers" not in str(listed)


def test_a_movie_night_is_previewed_created_for_two_people_and_ended(
    page: Page, app: ShortlistApp, reset_fake_plex: FakePlexState
):
    page.goto("/rows")
    page.get_by_role("button", name="Add a row").click()
    page.get_by_role("link", name="Movie night together").click()
    for name in ("sarah", "mike"):
        page.get_by_role("list", name="Who is watching").get_by_role("button", name=name).click()
    page.get_by_role("button", name="Preview", exact=True).click()
    films = page.get_by_role("list", name="Films")
    expect(films.get_by_role("listitem").first).to_be_visible(timeout=RUN)
    assert not reset_fake_plex.collections

    page.get_by_role("button", name="Create row").click()
    expect(page).to_have_url(re.compile(r"/rows/\d+$"), timeout=LOAD)
    app.wait_for(
        lambda: any(c.title.startswith("Movie night") for c in reset_fake_plex.collections.values()),
        "the row never reached Plex",
        90,
    )
    row = next(c for c in app.api_ok("GET", "/api/collections").json() if c["movie_night"])
    built = next(c for c in reset_fake_plex.collections.values() if c.title.startswith("Movie night"))
    # Neither of them has seen anything in it.
    seen = {entry.rating_key for entry in reset_fake_plex.history if entry.account_id in (201, 202)}
    assert built.item_keys and not seen & set(built.item_keys)

    app.api_ok("DELETE", f"/api/collections/{row['id']}")
    app.wait_for(
        lambda: not any(c.title.startswith("Movie night") for c in reset_fake_plex.collections.values()),
        "the ended row is still on Plex",
        60,
    )
