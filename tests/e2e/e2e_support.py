"""Page helpers more than one e2e module uses. The app-side ones (API calls, waits) are on `ShortlistApp`."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from playwright.sync_api import Locator, Page, expect

from tests.e2e.conftest import ShortlistApp, build_real_rows
from tests.fakes.fake_plex import DEMO_REQUESTABLE, FakePlexState

LOAD = 20_000

#: `DEMO_REQUESTABLE`'s poster: the path the email asks TMDB for, and the file `scripts/fetch_demo_posters.py` saves.
REQUESTABLE_POSTER_PATH = "/1ho0d4LNZw3Y0voeKmSvPSgJOJ2.jpg"
REQUESTABLE_POSTER = Path(__file__).parent / "assets" / "posters" / f"tmdb-{DEMO_REQUESTABLE[0]}.jpg"

#: How far past the viewport edge counts as overflow. Sub-pixel layout rounding routinely produces
#: fractions of a pixel; 2px keeps those out of the report without hiding anything a user would see.
SLOP = 2

#: Transitions and animations off, so a panel is never measured mid-slide.
NO_MOTION_CSS = "*, *::before, *::after { animation: none !important; transition: none !important; }"

# The QUESTION is "does this page scroll sideways" — the thing a user actually feels. The element
# list is diagnostics for when the answer is yes, not the verdict itself.
#
# Two ways an element can be wider than the screen without being a bug, and both must be excluded or
# the report is noise: a wide table inside an `overflow-x: auto` wrapper is a design decision, and
# anything under `overflow: hidden` (which is what Tailwind's `truncate` sets) is visually clipped —
# its bounding box is still full width, but nothing scrolls. Only unclipped overflow reaches the user.
_PAGE_WIDTHS = """
() => {
  const doc = document.documentElement;
  return {
    scrollWidth: doc.scrollWidth,
    clientWidth: doc.clientWidth,
    overflowBy: doc.scrollWidth - doc.clientWidth,
  };
}
"""

_WIDE_ELEMENTS = """
() => {
  const docWidth = document.documentElement.clientWidth;
  const scrollable = (el) => {
    for (let p = el.parentElement; p; p = p.parentElement) {
      const o = getComputedStyle(p).overflowX;
      if (o === 'auto' || o === 'scroll' || o === 'hidden' || o === 'clip') return true;
    }
    return false;
  };
  const out = [];
  for (const el of document.querySelectorAll('body *')) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const style = getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none') continue;
    // Fixed/absolute off-screen panels (a closed drawer) are parked deliberately.
    if (style.position === 'fixed' && r.right <= 0) continue;
    if (r.right <= docWidth + SLOP && r.left >= -SLOP) continue;
    if (scrollable(el)) continue;
    out.push({
      tag: el.tagName.toLowerCase(),
      cls: (el.getAttribute('class') || '').slice(0, 120),
      left: Math.round(r.left),
      right: Math.round(r.right),
      width: Math.round(r.width),
      text: (el.textContent || '').trim().slice(0, 60),
    });
  }
  // Innermost first: the deepest element is the actual culprit, its ancestors just inherit the width.
  return out.slice(-8);
}
""".replace("SLOP", str(SLOP))


def sideways_overflow(page: Page) -> list:
    """Empty when the page does not scroll sideways; otherwise by how much, then the elements doing it."""
    widths = page.evaluate(_PAGE_WIDTHS)
    if widths["overflowBy"] <= SLOP:
        return []
    return [
        f"page scrolls {widths['overflowBy']}px past {widths['clientWidth']}px",
        *page.evaluate(_WIDE_ELEMENTS),
    ]


def hold_still(page: Page) -> None:
    """Switch off transitions on the page that is open, so it is measured at its final size."""
    page.add_style_tag(content=NO_MOTION_CSS)


def open_row_requests(page: Page) -> None:
    """The default per-person row's editor, at its Requests section (every section is always rendered)."""
    page.goto("/rows")
    expect(page.get_by_role("heading", name="Rows", exact=True)).to_be_visible(timeout=LOAD)
    page.get_by_role("button", name=re.compile(r"^More actions for ")).first.click()
    page.get_by_role("menuitem", name="Edit", exact=True).click()
    expect(page.get_by_role("heading", level=1, name=re.compile(r"✨ .+ Picked for You$"))).to_be_visible(timeout=LOAD)
    expect(page.locator("section#requests")).to_be_visible()


def pick_row_kind(page: Page, kind: str) -> None:
    """From the Rows page: "Add a row", then the kind tile whose name starts with `kind`."""
    page.get_by_role("button", name="Add a row").click()
    page.get_by_role("group", name="Kinds of row", exact=True).get_by_role(
        "button", name=re.compile(rf"^{re.escape(kind)}")
    ).click()


def pick_new_list_cadence(page: Page) -> None:
    """On the add-a-row screen's AI tile: a new list every few days, not one list to keep."""
    page.get_by_role("radio", name=re.compile(r"^New list every")).check()


def sync_and_open_history(page: Page, app: ShortlistApp, user_slug: str = "sarah") -> None:
    """Pull the watched set (which is what carries the ratings), then open that person's history.

    The sync is the `sync.watched` job the nightly schedule runs, not a hand-built call.
    """
    page.goto("/")
    # The same endpoint the Jobs page's "Sync watch history" button calls, issued from the browser
    # context so it carries the real session cookie and CSRF header. Driving the button itself would
    # make every assertion after it hostage to the Jobs page's layout, which is not what is under test.
    response = page.request.post(f"{app.url}/api/report/sync", headers={"x-shortlist-csrf": "1"})
    assert response.ok, f"the watch sync did not start: {response.status} {response.text()}"
    job = app.wait_for_job(response.json()["job_id"])
    assert job["status"] == "done", f"the watch sync failed: {job['error']}"

    page.goto("/users")
    page.get_by_role("link", name=re.compile(user_slug, re.IGNORECASE)).first.click()
    # "Watched", not "Watch History": the tab holds what they did with Shortlist's picks as well as
    # their whole Plex history.
    page.get_by_role("tab", name="Watched", exact=True).click(timeout=LOAD)


def add_missing_pick(
    app: ShortlistApp,
    username: str,
    tmdb_id: int,
    title: str,
    year: int = 2024,
    media: str = "movie",
    poster_path: str = "",
) -> None:
    """Something a run found for this person that no library has."""
    user_id = app.users_by_name()[username]["id"]
    with closing(sqlite3.connect(app.config_dir / "shortlist.db", timeout=30)) as db, db:
        db.execute(
            "INSERT INTO missing_picks "
            "(user_id, tmdb_id, media, title, year, rating, votes, score, genres, seen_at, poster_path) "
            "VALUES (?, ?, ?, ?, ?, 8.1, 5000, 1.0, '[]', datetime('now'), ?)",
            (user_id, tmdb_id, media, title, year, poster_path),
        )


def set_up_email(app: ShortlistApp) -> None:
    """Real rows, one title to request, and email connected, so Settings can preview sarah's email."""
    app.put_settings({"requests.enabled": True, "requests.watchlist_mode": "wait"})
    build_real_rows(app)  # first: a run drops the titles it did not find again
    add_missing_pick(app, "sarah", *DEMO_REQUESTABLE, poster_path=REQUESTABLE_POSTER_PATH)
    app.put_settings(
        {
            "email.provider": "gmail",
            "email.from_address": "alex@example.com",
            "email.password": "abcdefghijklmnop",
            "email.ready_count": 3,
            "email.count": 1,
        }
    )
    job = app.api_ok("POST", "/api/system/jobs", json={"kind": "library.index"}).json()
    assert app.wait_for_job(job["id"])["status"] == "done"


def open_email_preview(page: Page) -> Locator:
    """Settings, at the email preview; returns the email's card, which is drawn inside the preview's frame. TMDB's
    poster is served from disk."""
    assert REQUESTABLE_POSTER.is_file(), f"{REQUESTABLE_POSTER} is missing: run scripts/fetch_demo_posters.py"
    page.route(
        f"https://image.tmdb.org/t/p/w154{REQUESTABLE_POSTER_PATH}",
        lambda route: route.fulfill(path=REQUESTABLE_POSTER, content_type="image/jpeg"),
    )
    page.goto("/settings/requests#email")
    email = page.frame_locator("#email iframe")
    expect(email.get_by_text("Watch on Plex").first).to_be_visible(timeout=LOAD)
    expect(email.get_by_text("Open in Plex").first).to_be_visible(timeout=LOAD)
    return email.locator("body > div")


def wait_for_images(element: Locator) -> None:
    """Until every image in `element` is drawn. Posters load lazily, so one below the fold photographs blank.

    One that fails to load is swapped for a placeholder by the app, which takes it out of this list.
    """
    element.evaluate(
        """async node => {
            const images = () => [...node.querySelectorAll('img')]
            images().forEach(image => { image.loading = 'eager' })
            const deadline = Date.now() + 20000
            while (!images().every(image => image.complete && image.naturalWidth > 0)) {
                if (Date.now() > deadline) throw new Error('an image never loaded')
                await new Promise(resolve => setTimeout(resolve, 50))
            }
            await Promise.all(images().map(image => image.decode()))
        }"""
    )


def share_a_media_folder(server: FakePlexState, tmp_path: Path) -> Path:
    """Put the film and TV libraries in folders that both the fake server and Shortlist can open, for Row in Plex.

    Returns:
        The folder around the two libraries, where the clips folder goes.
    """
    media = tmp_path / "media"
    for key, name in ((1, "films"), (2, "tv")):
        folder = media / name
        folder.mkdir(parents=True)
        server.sections[key].locations = [str(folder)]
    server.mounts = {str(media): str(media)}
    return media
