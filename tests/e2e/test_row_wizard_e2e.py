"""E2E: "Choose your rows" on a server that is already set up, from the Rows page to the rows on Plex."""

from __future__ import annotations

import copy
import json
import re

import pytest
from playwright.sync_api import Page, Route, expect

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


@pytest.mark.parametrize("width", [390, 1024, 1440])
def test_a_job_message_does_not_cover_the_button_at_the_bottom(page: Page, app: ShortlistApp, width: int):
    """Its spinner stays up for as long as the job runs, so a covered button is out of reach for minutes."""
    polls = 0

    def one_more_job_each_time(route: Route) -> None:
        # The first answer is only history to the page. A job that first shows up in a later one gets a message.
        nonlocal polls
        polls += 1
        job = {
            "kind": "backup.take",
            "status": "running",
            "attempts": 1,
            "max_attempts": 3,
            "detail": "",
            "error": None,
        }
        job |= {"payload": {}, "result": {}, "created_at": "2026-01-01T00:00:00Z", "started_at": None}
        jobs = [{**job, "id": n, "finished_at": None} for n in range(1, min(polls, 2) + 1)]
        route.fulfill(content_type="application/json", body=json.dumps(jobs))

    page.route(re.compile(r"/api/system/jobs\?"), one_more_job_each_time)
    page.set_viewport_size({"width": width, "height": 720})
    page.goto("/rows/suggested")
    button = page.get_by_role("button", name="Show me real titles")
    expect(button).to_be_visible(timeout=LOAD)
    message = page.locator("[data-sonner-toast][data-mounted=true]")
    expect(message).to_be_visible(timeout=LOAD)

    # From a window the page scrolls in to one with room to spare, which moves the button up from the edge.
    covered = []
    for height in range(480, 721, 20):
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
        over, under = message.bounding_box(), button.bounding_box()
        assert over and under
        apart = (
            over["x"] + over["width"] <= under["x"]
            or under["x"] + under["width"] <= over["x"]
            or over["y"] + over["height"] <= under["y"]
            or under["y"] + under["height"] <= over["y"]
        )
        if not apart:
            covered.append(height)
    assert covered == []
