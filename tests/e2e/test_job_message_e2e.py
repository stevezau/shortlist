"""E2E: the message that a job has started goes away by itself, and is clear of the buttons at the bottom of a page."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from shortlist.server.db.models import RequestCandidate
from shortlist.server.db.session import make_engine, make_session_factory
from tests.db_helpers import disposing_engine
from tests.e2e.conftest import ShortlistApp

pytestmark = pytest.mark.e2e

LOAD = 20_000
WIDTHS = (390, 768, 1024, 1440)


def _open_with_a_message(page: Page, path: str, ended: Callable[[], bool] = lambda: False) -> Locator:
    """Open ``path`` and wait for the message of a job that started while it was open and runs until ``ended``."""
    polls = 0

    def one_more_job_each_time(route: Route) -> None:
        # The first answer is only history to the page. A job that first shows up in a later one gets a message.
        nonlocal polls
        polls += 1
        job = {"kind": "backup.take", "status": "running", "attempts": 1, "max_attempts": 3, "detail": ""}
        job |= {"error": None, "payload": {}, "result": {}, "created_at": "2026-01-01T00:00:00Z", "started_at": None}
        jobs = [{**job, "id": n, "finished_at": None} for n in range(1, min(polls, 2) + 1)]
        if ended():
            jobs[-1]["status"] = "done"
        route.fulfill(content_type="application/json", body=json.dumps(jobs))

    page.route(re.compile(r"/api/system/jobs\?"), one_more_job_each_time)
    page.goto(path)
    message = page.locator("[data-sonner-toast][data-mounted=true]")
    expect(message).to_be_visible(timeout=LOAD)
    return message


def _open_with_a_message_that_stays(page: Page, path: str) -> Locator:
    """The same, with the message held in its place for measuring: its time stands still in a hidden tab."""
    message = _open_with_a_message(page, path)
    page.evaluate(
        """() => {
            Object.defineProperty(document, "hidden", { value: true });
            document.dispatchEvent(new Event("visibilitychange"));
        }"""
    )
    _wait_until_still(message)
    return message


def _wait_until_still(message: Locator) -> None:
    """It slides up from below its place, and the layer it is in slides across when the window's width changes."""
    message.evaluate(
        """el => Promise.all([el, el.closest("[data-sonner-toaster]")]
            .flatMap((part) => part.getAnimations())
            .map((animation) => animation.finished))"""
    )


def _overlap(a: Locator, b: Locator) -> bool:
    one, two = a.bounding_box(), b.bounding_box()
    assert one and two
    return (
        one["x"] < two["x"] + two["width"]
        and two["x"] < one["x"] + one["width"]
        and one["y"] < two["y"] + two["height"]
        and two["y"] < one["y"] + one["height"]
    )


def test_it_goes_away_while_the_job_is_still_running_and_another_says_how_it_ended(page: Page, app: ShortlistApp):
    ended = False
    message = _open_with_a_message(page, "/rows/suggested", lambda: ended)
    expect(message).to_contain_text("…")

    expect(message).to_have_count(0, timeout=8_000)
    ended = True
    expect(message).to_have_attribute("data-type", "success", timeout=LOAD)


def test_it_can_be_closed_while_the_job_is_still_running(page: Page, app: ShortlistApp):
    message = _open_with_a_message(page, "/rows/suggested")
    message.get_by_role("button", name="Close toast").click()
    expect(message).to_have_count(0, timeout=2_000)


def test_it_does_not_cover_the_button_that_ends_a_page(page: Page, app: ShortlistApp):
    message = _open_with_a_message_that_stays(page, "/rows/suggested")
    button = page.get_by_role("button", name="Show me real titles")
    expect(button).to_be_visible(timeout=LOAD)

    # From a window the page scrolls in to one with room to spare, which moves the button up from the edge.
    # Not at 768: beside the sidebar there is no room for the message and the button next to each other.
    covered = []
    for width in (390, 1024, 1440):
        for height in range(480, 721, 20):
            page.set_viewport_size({"width": width, "height": height})
            _wait_until_still(message)
            page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
            if _overlap(message, button):
                covered.append((width, height))
    assert covered == []


def test_it_does_not_cover_the_save_bar(page: Page, app: ShortlistApp):
    message = _open_with_a_message_that_stays(page, "/rows/new/full")
    bar = page.get_by_role("region", name="Unsaved changes")
    expect(bar).to_be_visible(timeout=LOAD)

    covered = []
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 720})
        _wait_until_still(message)
        if _overlap(message, bar):
            covered.append(width)
    assert covered == []


def test_it_does_not_cover_the_actions_for_ticked_requests(page: Page, app: ShortlistApp):
    app.put_settings({"requests.enabled": True})
    with disposing_engine(make_engine(Path(app.config_dir))) as engine, make_session_factory(engine)() as session:
        session.add(RequestCandidate(tmdb_id=9999, media_type="movie", title="Some film", status="pending", demand=2))
        session.commit()
    message = _open_with_a_message_that_stays(page, "/requests")
    page.get_by_role("checkbox", name=re.compile("1 waiting")).check()
    bar = page.get_by_role("group", name="Actions for the selected titles")
    expect(bar).to_be_visible(timeout=LOAD)

    covered = []
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 720})
        _wait_until_still(message)
        if _overlap(message, bar):
            covered.append((width, bar.bounding_box()))
    assert covered == []
