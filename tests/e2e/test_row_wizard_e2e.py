"""E2E: "Choose your rows" on a server that is already set up, from the Rows page to the rows on Plex."""

from __future__ import annotations

import copy
import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ShortlistApp, build_real_rows
from tests.fakes.fake_plex import FakePlexState

pytestmark = pytest.mark.e2e

LOAD = 20_000
RUN = 90_000


def _rows(app: ShortlistApp) -> dict[str, bool]:
    """Every row the server has, and whether it is switched on."""
    return {row["slug"]: row["enabled"] for row in app.api_ok("GET", "/api/collections").json()}


def _show_titles(page: Page) -> None:
    """From the Rows page to the second screen, asking for a new show to start as well."""
    page.goto("/rows")
    page.get_by_role("button", name="Suggest rows").click()
    page.get_by_role("checkbox", name="A new show to start").check()
    page.get_by_role("button", name="Show me real titles").click()
    expect(page.get_by_role("heading", name=re.compile(r"^This is what .+ would see$"))).to_be_focused(timeout=LOAD)
    page.get_by_label("Person").select_option(label="sarah")
    expect(page.get_by_text("Working out these rows")).to_have_count(0, timeout=RUN)


def test_suggested_rows_show_real_titles_and_reach_plex_only_when_accepted(
    page: Page, app: ShortlistApp, reset_fake_plex: FakePlexState
):
    state = reset_fake_plex
    build_real_rows(app)
    before_rows = _rows(app)
    before_plex = copy.deepcopy(state.collections)
    before_filters = {key: copy.deepcopy(user.filters) for key, user in state.users.items()}

    _show_titles(page)

    # Real titles from sarah's own dry run, for rows that are made but switched off, and nothing on Plex.
    preview = page.get_by_role("list", name="Rows preview")
    more_tv = preview.get_by_role("listitem").filter(has=page.get_by_role("heading", name=re.compile("More TV")))
    titles = [text for text in more_tv.first.get_by_role("listitem").all_inner_texts() if text.strip()]
    library = {title.title for title in (*state.movies.values(), *state.shows.values())}
    assert titles and set(titles) <= library, titles
    made = {slug: on for slug, on in _rows(app).items() if slug not in before_rows}
    assert made and not any(made.values()), made
    assert state.collections == before_plex
    assert {key: user.filters for key, user in state.users.items()} == before_filters

    # Leaving takes the rows made here away again.
    page.get_by_role("link", name="Rows", exact=True).last.click()
    expect(page.get_by_role("button", name="Suggest rows")).to_be_visible(timeout=LOAD)
    app.wait_for(lambda: _rows(app) == before_rows, lambda: f"rows left behind: {_rows(app)}")
    for job in app.api_ok("GET", "/api/system/jobs").json():
        assert app.wait_for_job(job["id"])["status"] == "done", job
    assert state.collections == before_plex
    assert {key: user.filters for key, user in state.users.items()} == before_filters

    # Accepted, they are switched on and built.
    _show_titles(page)
    page.get_by_role("button", name="Put these rows on Plex").click()
    expect(page).to_have_url(re.compile(r"/runs/\d+$"), timeout=LOAD)
    run = app.wait_for_run(int(page.url.rsplit("/", 1)[1]))
    assert run["status"] in ("ok", "warning") and run["dry_run"] is False, run
    added = {slug: on for slug, on in _rows(app).items() if slug not in before_rows}
    assert len(added) == len(made) and all(added.values()), added
    on_plex = [row for row in state.collections.values() if "shortlist_sarah" in {x.lower() for x in row.labels}]
    assert any("More TV" in row.title for row in on_plex), [row.title for row in state.collections.values()]
