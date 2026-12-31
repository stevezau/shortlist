"""E2E: the words and own HTML templates of the three emails, through the real SPA against fake Plex.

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
#: The heights the preview has over its next 60 drawn frames. One that grew with itself would do so within a few.
HEIGHTS = """node => new Promise(done => {
  const heights = [];
  const look = () => {
    heights.push(node.getBoundingClientRect().height);
    if (heights.length < 60) requestAnimationFrame(look); else done([...new Set(heights)]);
  };
  requestAnimationFrame(look);
})"""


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
    ("kind", "name", "switch", "standard", "button"),
    [
        ("asked", "We got your request", "Email people when we get their request", "we got your request", 0),
        ("arrived", "Ready to watch", "Email them when it\u2019s ready to watch", "is ready to watch", 1),
    ],
)
def test_an_email_about_a_request_has_its_own_switch_words_and_template(
    app: ShortlistApp, page: Page, kind: str, name: str, switch: str, standard: str, button: int
):
    set_up_email(app)
    page.goto("/settings/requests#email")
    which = page.get_by_role("radiogroup", name="Which email")
    email = page.frame_locator("#email iframe")
    save = page.get_by_role("button", name="Save email")
    editor = page.get_by_role("textbox", name="HTML")

    which.get_by_role("radio", name=name).check(timeout=LOAD)
    expect(email.get_by_role("heading", name=standard)).to_be_visible(timeout=LOAD)
    expect(email.get_by_text("A sample film (2024)")).to_be_visible()
    expect(email.get_by_role("link", name="Watch on Plex")).to_have_count(button)

    page.get_by_role("switch", name=switch).check()
    page.get_by_role("textbox", name="Headline").fill("Good news {user}")
    expect(email.get_by_role("heading", name=re.compile("^Good news [a-z]+$"))).to_be_visible(timeout=LOAD)

    page.get_by_role("tab", name="Look").click()
    page.get_by_role("radio", name="Own template").check()
    expect(editor).to_have_value(re.compile(r"\{\{ headline \}\}"), timeout=LOAD)
    editor.fill("<h1>{{ headline }}</h1><p>From my template</p>")
    expect(email.get_by_text("From my template")).to_be_visible(timeout=LOAD)
    save.click()
    expect(save).to_be_hidden(timeout=LOAD)

    saved = app.api_ok("GET", "/api/settings").json()
    assert saved[{"asked": "email.on_request", "arrived": "email.on_ready"}[kind]] is True
    assert (saved[f"email.{kind}_heading"], saved[f"email.{kind}_template_mode"]) == ("Good news {user}", "own")
    other = "arrived" if kind == "asked" else "asked"
    assert not saved[f"email.{other}_heading"] and saved[f"email.{other}_template_mode"] == "standard"
    assert not saved["email.heading"] and saved["email.template_mode"] == "standard"

    page.reload()
    expect(email.get_by_text("Watch on Plex").first).to_be_visible(timeout=LOAD)  # Picks comes first, as it was
    expect(email.get_by_text("From my template")).to_have_count(0)
    which.get_by_role("radio", name=name).check()
    expect(page.get_by_role("switch", name=switch)).to_be_checked()
    expect(email.get_by_text("From my template")).to_be_visible(timeout=LOAD)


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

    heights = frame.evaluate(HEIGHTS)
    assert len(heights) == 1
    height = heights[0]
    # As tall as its forty lines, and no taller than they need.
    assert 1000 < height < 3000

    page.mouse.wheel(0, 100_000)
    page.wait_for_function("() => window.scrollY > 600")
    before = page.evaluate("window.scrollY")
    # A picture arriving inside the email measures it again.
    frame.evaluate("node => node.contentDocument.body.dispatchEvent(new Event('load'))")
    assert frame.evaluate(HEIGHTS) == [height]
    assert page.evaluate("window.scrollY") == before


@pytest.mark.parametrize("width", [320, 768, 1024])
def test_the_choices_keep_their_words_inside_their_boxes(app: ShortlistApp, page: Page, width: int):
    set_up_email(app)
    page.set_viewport_size({"width": width, "height": 900})
    _open_look(page)

    for name in ("Which email", "Design"):
        choices = page.get_by_role("radiogroup", name=name)
        expect(choices).to_be_visible(timeout=LOAD)
        spilled = choices.evaluate(
            """group => [...group.querySelectorAll("label")].flatMap(box => [...box.querySelectorAll("span")]
              .filter(words => words.getBoundingClientRect().right > box.getBoundingClientRect().right)
              .map(words => words.textContent))"""
        )
        assert spilled == [], name
