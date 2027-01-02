"""Mobile audit: no page or dialog may scroll sideways on a phone.

Horizontal overflow is the mobile bug you cannot see on a laptop and users cannot un-see: the page
rocks left-right on every scroll, content sits off-screen, and nothing about it shows up in a
desktop screenshot. It is also invisible to a component test, because it only emerges when real
content meets a real viewport.

So this drives the REAL app at a phone viewport and asks the browser directly: is anything wider
than the screen. Findings are reported per route with the actual offending element, not just a
pass/fail.

    .venv/bin/python -m pytest tests/e2e/test_mobile_audit.py -m e2e --no-cov -n0
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from playwright.sync_api import Browser, BrowserContext, Page, expect
from playwright.sync_api import Error as PlaywrightError

from tests.e2e.conftest import ShortlistApp, build_real_rows
from tests.e2e.e2e_support import NO_MOTION_CSS, sideways_overflow

pytestmark = pytest.mark.e2e

#: iPhone 14/15 logical viewport — the narrowest mainstream phone still worth designing for. A page
#: that survives 390 survives nearly every Android too.
PHONE = {"width": 390, "height": 844}

#: iPhone SE (1st gen) / iPhone 5.
NARROW = {"width": 320, "height": 568}

#: Routes known to be wider than 320px (the dashboard's per-row counts by 13px, the row editor's two
#: stat tiles by 60px). Fixing them is a layout decision, not a containment fix, so at that width they
#: are expected failures.
OVERFLOWS_AT_320 = frozenset({"dashboard", "row edit"})

_APP_TSX = Path(__file__).resolve().parents[2] / "web" / "src" / "App.tsx"

#: Every route a user can reach after setup: (label, the path as App.tsx declares it, the address
#: visited, text that shows it rendered). "" is the index route. `{row}`, `{run}` and `{user}` are
#: filled from the app under test.
ROUTES: list[tuple[str, str, str, str]] = [
    ("dashboard", "", "/", "picked|watched|run"),
    ("rows", "rows", "/rows", "Picked for You"),
    ("new row", "rows/new", "/rows/new", "What this row will look like"),
    ("new row, every option", "rows/new/full", "/rows/new/full", "Add a row"),
    ("movie night", "rows/movie-night", "/rows/movie-night", "Who is watching"),
    ("choose your rows", "rows/suggested", "/rows/suggested", "Who uses your server?"),
    ("row edit", "rows/:id", "/rows/{row}", "Schedule|Audience|Name"),
    ("row rename", "rows/:id/rename", "/rows/{row}/rename", "name|Rename"),
    ("users", "users", "/users", "sarah"),
    ("privacy", "privacy", "/privacy", "Privacy"),
    ("user detail", "users/:id", "/users/{user}", "Because you watched|sarah"),
    ("watching account", "watching-account", "/watching-account", "You see everyone"),
    ("library", "library", "/library", "films and|read your libraries"),
    ("runs", "runs", "/runs", "People"),
    ("run detail", "runs/:id", "/runs/{run}", "ROWS BUILT|DURATION|Run #"),
    ("trace", "runs/:id/trace/:userId", "/runs/{run}/trace/{user}", "Run #"),
    # The seeded server has no shared row, so this is the page's "not in this run" state; the trace
    # itself is the same component as the per-person one above.
    ("row trace", "runs/:id/trace/row/:rowSlug", "/runs/{run}/trace/row/picked", "shared rows"),
    ("requests", "requests", "/requests", "request"),
    ("activity jobs", "activity", "/activity?tab=jobs", "Schedules|job|Backup"),
    ("activity history", "activity", "/activity?tab=history", "job|run|history"),
    ("activity log", "activity", "/activity?tab=log", "log|level"),
    ("activity changes", "activity", "/activity?tab=changes", "Plex|change"),
    ("issue", "issue", "/issue", "Have an issue"),
    ("assistant access", "assistant-access", "/assistant-access", "AI assistants"),
    ("settings", "settings/:tab?", "/settings", "Connections"),
    ("settings email", "settings/:tab?", "/settings/requests#email", "Titles to request"),
    ("settings titles to ask for", "settings/:tab?", "/settings/requests#trailers", "Titles to ask for"),
    ("settings defaults", "settings/:tab?", "/settings/defaults", "Where picks come from"),
    ("settings requests intro", "settings/:tab?", "/settings/requests", "What you can turn on"),
    ("settings requests", "settings/:tab?", "/settings/requests#requests", "Find missing titles"),
    ("settings which titles", "settings/:tab?", "/settings/requests#request-titles", "Which titles"),
    ("settings download options", "settings/:tab?", "/settings/requests#request-downloads", "Download options"),
    ("settings system", "settings/:tab?", "/settings/system", "Advanced|API access|Danger"),
    ("uninstall", "settings/uninstall", "/settings/uninstall", "Uninstall|remove"),
    ("replace server", "settings/replace-server", "/settings/replace-server", "Plex lists no other server"),
]

#: Declared routes the sweep does not visit.
NOT_SWEPT = frozenset(
    {
        "login",  # signed out
        "setup",  # test_the_wizard_does_not_scroll_sideways_on_a_phone
        "assistant/consent",  # reached from an assistant's OAuth request: test_assistant_access_e2e
        "assistant/changes/:changeId",  # needs a change an assistant has proposed: test_assistant_access_e2e
        "sharing",  # these five only redirect
        "jobs",
        "logs",
        "schedule",
        "tools",
        "*",  # not found
    }
)


def _still_context(context: BrowserContext) -> BrowserContext:
    """Switch off motion on every page of `context`; `reduced_motion` covers only what honours the query."""
    context.add_init_script(
        "document.addEventListener('DOMContentLoaded', () => {"
        f"const s = document.createElement('style'); s.textContent = '{NO_MOTION_CSS}'; document.head.append(s); }});"
    )
    return context


def _phone_options(width: int) -> dict:
    return {
        "viewport": {"width": width, "height": PHONE["height"]},
        "is_mobile": True,
        "has_touch": True,
        "reduced_motion": "reduce",
    }


def _phone(browser: Browser, app: ShortlistApp, *, width: int = PHONE["width"]) -> BrowserContext:
    """A phone-sized context signed in as the owner: without the session every route bounces to /login."""
    return _still_context(app.owner_context(browser, **_phone_options(width)))


def _audit(page: Page, label: str, path: str, wait: str) -> list:
    page.goto(path)
    try:
        # Scoped to <main>, and that scope is load-bearing: the nav rail (`AppShell`) and the Settings
        # jump list (`SectionsWithJumps`) stay in the DOM while hidden on a phone, so an unscoped match
        # lands on a link that never becomes visible. Visible matches only: a collapsed panel can hold
        # the text in the DOM, hidden, ahead of the visible one.
        page.locator("main").get_by_text(re.compile(wait, re.I)).locator("visible=true").first.wait_for(timeout=8000)
        # The text above is often a heading that renders before the rows under it. Measuring while a
        # skeleton still stands in for them would read "no overflow" before the content that could
        # overflow exists.
        expect(page.locator("main .animate-pulse.bg-muted")).to_have_count(0, timeout=8000)
    except (PlaywrightError, AssertionError) as error:
        raise AssertionError(f"{label} ({path}) never finished rendering /{wait}/, so it was not measured") from error
    return sideways_overflow(page)


def _report(findings: dict[str, list], kind: str) -> str:
    lines = []
    for label, items in findings.items():
        lines.append(f"\n  {label}:")
        for item in items:
            lines.append(f"    {item}")
    return f"{kind} on {len(findings)} route(s):" + "".join(lines)


def test_every_route_app_tsx_declares_is_swept_or_excused() -> None:
    declared = {"", *re.findall(r'\bpath="([^"]+)"', _APP_TSX.read_text())}

    assert declared - NOT_SWEPT == {route for _, route, _, _ in ROUTES}


@pytest.mark.parametrize("width", [PHONE["width"], NARROW["width"]], ids=["390px", "320px"])
def test_no_page_scrolls_sideways_on_a_phone(browser: Browser, app: ShortlistApp, width: int) -> None:
    build_real_rows(app)  # real rows, picks and history, so pages carry real-length content
    ids = {
        "row": app.row("picked")["id"],
        "run": app.api_ok("GET", "/api/runs").json()[0]["id"],
        "user": app.users_by_name()["sarah"]["id"],
    }
    context = _phone(browser, app, width=width)
    page = context.new_page()
    overflow: dict[str, list] = {}
    try:
        for label, _, path, wait in ROUTES:
            if found := _audit(page, label, path.format(**ids), wait):
                overflow[label] = found
    finally:
        context.close()

    if width == NARROW["width"]:
        overflow = {label: found for label, found in overflow.items() if label not in OVERFLOWS_AT_320}
    assert not overflow, _report(overflow, "HORIZONTAL OVERFLOW")


def test_the_wizard_does_not_scroll_sideways_on_a_phone(browser: Browser, fresh_app: ShortlistApp) -> None:
    """Setup is the first thing anyone sees, and plenty of people will run it from the sofa."""
    context = _still_context(browser.new_context(base_url=fresh_app.url, **_phone_options(PHONE["width"])))
    page = context.new_page()
    try:
        overflow = _audit(page, "wizard", "/setup", "Shortlist|Welcome|Get started")
        assert not overflow, _report({"wizard": overflow}, "HORIZONTAL OVERFLOW")
    finally:
        context.close()


def test_the_mobile_drawer_opens_and_covers_the_nav(browser: Browser, app: ShortlistApp) -> None:
    """The sidebar is hidden below `md`, so the drawer is the ONLY way to navigate on a phone. If it
    fails to open, every page past the dashboard is unreachable — the worst mobile failure there is."""
    context = _phone(browser, app)
    page = context.new_page()
    try:
        page.goto("/")
        page.get_by_role("button", name="Open menu").click()
        # Scoped to the drawer, not the page. Unscoped, ANY link reading "Rows" satisfied this —
        # and the dashboard behind the drawer now has one (the health strip's Rows chip), so the
        # assertion would have passed with the drawer stuck shut.
        drawer = page.get_by_role("dialog", name="Main menu")
        drawer_links = drawer.get_by_role("link")
        drawer_links.first.wait_for(timeout=4000)
        labels = [t.strip() for t in drawer_links.all_inner_texts() if t.strip()]
        assert any("Rows" in t for t in labels), f"drawer opened without the main nav: {labels}"
        overflow = sideways_overflow(page)
        assert not overflow, _report({"drawer open": overflow}, "HORIZONTAL OVERFLOW")
    finally:
        context.close()


#: (label, route, the control that opens it, text proving it opened). Dialogs are the blind spot a
#: route sweep cannot reach: they mount over the page, size themselves independently of it, and a
#: footer of buttons is exactly the shape that runs off a narrow screen. `{row}` is the first row's
#: id: a row's three dialogs open from its editor (the title actions and the Danger zone), not the list.
DIALOGS: list[tuple[str, str, str | re.Pattern[str], str]] = [
    ("rename a row", "/rows/{row}", "Rename on Plex…", "Rename|name"),
    ("delete a row", "/rows/{row}", re.compile(r"^Delete "), "Delete|permanently|for good"),
    ("remove a row from Plex", "/rows/{row}", re.compile(r"^Remove .* from Plex$"), "Remove|Plex"),
    ("run selected rows", "/runs", "Run selected rows…", "Run|rows|select"),
]


@pytest.mark.parametrize("width", [PHONE["width"], NARROW["width"]], ids=["390px", "320px"])
def test_no_dialog_scrolls_sideways_on_a_phone(browser: Browser, app: ShortlistApp, width: int) -> None:
    """Open each confirm/edit dialog and measure it.

    Dialogs are `w-full max-w-lg`, so the panel itself cannot overflow — but its CONTENTS can, and a
    dialog that scrolls sideways can put its confirm button out of reach with no way to scroll to it
    on a touch screen. Nothing else in this file opens one.
    """
    build_real_rows(app)
    row_id = app.row("picked")["id"]
    context = _phone(browser, app, width=width)
    page = context.new_page()
    overflow: dict[str, list] = {}
    try:
        for label, path, opener, proof in DIALOGS:
            page.goto(path.format(row=row_id))
            try:
                page.get_by_role("button", name=opener).first.click()
                # Scoped to the dialog for the same reason the route sweep scopes to <main>: matched
                # against the whole page, "Run|rows|select" hits the nav rail's own "Runs"/"Rows"
                # links, which are in the DOM but hidden below `md`.
                dialog = page.get_by_role("dialog")
                dialog.get_by_text(re.compile(proof, re.I)).first.wait_for()
                expect(dialog.locator(".animate-pulse.bg-muted")).to_have_count(0)
            except (PlaywrightError, AssertionError) as error:
                raise AssertionError(f"{label} ({path}) did not open or finish rendering /{proof}/") from error
            if found := sideways_overflow(page):
                overflow[label] = found
            page.keyboard.press("Escape")
    finally:
        context.close()

    assert not overflow, _report(overflow, "HORIZONTAL OVERFLOW (dialogs)")
