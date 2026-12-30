"""E2E: the picks email's own HTML template, through the real SPA against fake Plex.

No test here presses a send button, and the schedule stays off, so nothing reaches a mail server.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ShortlistApp
from tests.e2e.e2e_support import LOAD, set_up_email

pytestmark = pytest.mark.e2e

#: Enough lines that the preview, and so the page, is taller than the window.
TALL = "".join(f"<p>Line {number} of my email</p>" for number in range(40))


def _open_look(page: Page) -> None:
    page.route("https://image.tmdb.org/**", lambda route: route.abort())
    page.goto("/settings/requests#email")
    page.get_by_role("tab", name="Look").click(timeout=LOAD)


def test_writing_a_template_shows_its_mistake_and_keeps_the_fix(app: ShortlistApp, page: Page):
    set_up_email(app)
    _open_look(page)
    editor = page.get_by_role("textbox", name="HTML")
    email = page.frame_locator("#email iframe")
    save = page.get_by_role("button", name="Save email")

    page.get_by_role("radio", name="Own template").check()
    expect(editor).to_have_value(re.compile(r"\{\{"), timeout=LOAD)
    expect(email.locator("body")).not_to_be_empty(timeout=LOAD)

    editor.fill("<p>{{ titel }}</p>")
    expect(page.get_by_role("button", name="Line 1")).to_be_visible(timeout=LOAD)
    expect(save).to_be_disabled()

    editor.fill("<p>My own email</p>")
    expect(email.get_by_text("My own email")).to_be_visible(timeout=LOAD)
    expect(save).to_be_enabled()
    save.click()
    expect(save).to_be_hidden(timeout=LOAD)

    page.reload()
    page.get_by_role("tab", name="Look").click(timeout=LOAD)
    expect(editor).to_have_value("<p>My own email</p>", timeout=LOAD)


@pytest.mark.parametrize(
    "opening",
    [
        '<body style="margin:0;padding:16px;min-height:100vh">',
        '<style>html,body{height:100%}</style><body style="padding:16px">',
        '<body style="height:100vh;margin:0">',
    ],
    ids=["min-height-100vh", "height-100-percent", "height-100vh"],
)
def test_a_template_sized_by_the_window_keeps_one_height_and_the_scroll_position(
    app: ShortlistApp, page: Page, opening: str
):
    set_up_email(app)
    app.put_settings({"email.template_mode": "own", "email.template": f"<html>{opening}{TALL}</body></html>"})
    # One column, so the preview alone decides how far the page scrolls.
    page.set_viewport_size({"width": 1000, "height": 600})
    _open_look(page)
    page.get_by_role("button", name="Preview", exact=True).click()
    frame = page.locator("#email iframe")
    expect(page.frame_locator("#email iframe").get_by_text("Line 39 of my email")).to_be_visible(timeout=LOAD)

    height = frame.evaluate("node => node.getBoundingClientRect().height")
    page.wait_for_timeout(1500)
    assert frame.evaluate("node => node.getBoundingClientRect().height") == height
    # As tall as its forty lines, and no taller than they need.
    assert 1000 < height < 3000

    page.mouse.wheel(0, 100_000)
    page.wait_for_function("() => window.scrollY > 600")
    before = page.evaluate("window.scrollY")
    # A picture arriving inside the email measures it again.
    frame.evaluate("node => node.contentDocument.body.dispatchEvent(new Event('load'))")
    page.wait_for_timeout(200)
    assert page.evaluate("window.scrollY") == before
    assert frame.evaluate("node => node.getBoundingClientRect().height") == height
