"""E2E: Row in Plex from its one button to the row on Plex, and a movie night from its page to the row ending (#291)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ShortlistApp
from tests.e2e.e2e_support import add_missing_pick, share_a_media_folder
from tests.fakes.fake_plex import FakePlexState

pytestmark = pytest.mark.e2e

LOAD = 20_000
RUN = 90_000


def test_row_in_plex_is_turned_on_built_for_one_person_only_and_turned_off(
    page: Page, app: ShortlistApp, reset_fake_plex: FakePlexState, tmp_path: Path
):
    media = share_a_media_folder(reset_fake_plex, tmp_path)
    clips = media / ".shortlist-clips"
    add_missing_pick(app, "sarah", 990001, "Far Away")

    # 1. One button finds the folder, adds the row, makes the clip and then builds the row.
    page.goto("/settings/requests#trailers")
    section = page.locator("#trailers")
    section.get_by_role("button", name="Turn on", exact=True).click(timeout=LOAD)
    expect(section.get_by_role("button", name="Turn off and remove the clips")).to_be_visible(timeout=LOAD)
    app.wait_for(
        lambda: any("add to your Watchlist" in c.title for c in reset_fake_plex.collections.values()),
        "the row never reached Plex",
        RUN / 1000,
    )
    assert len(list(clips.rglob("*.mp4"))) == 1
    assert app.api_ok("GET", "/api/trailers").json()["last"]["problems"] == []
    assert str(clips / "films") in reset_fake_plex.sections[1].locations

    # 2. It is delivered to the person it was chosen for, and nobody else can see it.
    built = [c for c in reset_fake_plex.collections.values() if "add to your Watchlist" in c.title]
    assert len(built) == 1
    assert [reset_fake_plex.item(key).title for key in built[0].item_keys] == ["Far Away"]
    # Promoting it to Home is the last thing a run does.
    app.wait_for(lambda: built[0].rating_key in app.collection_hubs_as(201), "it never reached their Home", RUN / 1000)
    assert built[0].rating_key not in app.collection_hubs_as(202)

    # 3. Turning it off takes the clip, its folder and the libraries' extra folder away again.
    section.get_by_role("button", name="Turn off and remove the clips").click()
    page.get_by_role("button", name="Turn off and remove", exact=True).click()
    app.wait_for(lambda: not clips.exists(), "the clips folder is still there", 90)
    assert reset_fake_plex.sections[1].locations == [str(media / "films")]
    assert reset_fake_plex.sections[2].locations == [str(media / "tv")]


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
