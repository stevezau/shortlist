"""Capture README/marketing screenshots of the real UI against the fake-Plex harness.

Skipped in CI (writes only when SHOTS_DIR is set). Regenerate with:
    SHOTS_DIR=docs/images .venv/bin/python -m pytest tests/e2e/test_screenshots.py -m e2e --no-cov -n0
Fake data: the users are sarah/mike/jess/kid and nobody real watched anything. The library names real
films and shows so the screens look like what an owner would actually see — see `DEMO_MOVIES` in
`tests/fakes/fake_plex.py`, and `scripts/fetch_demo_posters.py` for the cover art.

Shots are captured at 2x device scale: the docs site renders them at half their pixel width, so a
1x capture looks soft on every laptop sold in the last decade.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFilter
from playwright.sync_api import Browser, Page, Route, expect

from shortlist.engine.curator.base import AgentTurn, ToolCall
from shortlist.server.assistant import ask_routes
from tests.e2e.agent_support import PROMPT, FakeAgent
from tests.e2e.capture import shot_path, skip_unless_capturing, stack
from tests.e2e.conftest import ShortlistApp, block_plex_popup, build_real_rows
from tests.e2e.e2e_support import (
    open_email_preview,
    pick_new_list_cadence,
    pick_row_kind,
    set_up_email,
    wait_for_images,
)
from tests.fakes.fake_plex import FakePlexState

pytestmark = pytest.mark.e2e

LOAD = 20_000
VIEWPORT = {"width": 1440, "height": 950}


def _retina_page(browser: Browser, app: ShortlistApp, *, authenticated: bool = True) -> Iterator[Page]:
    context = browser.new_context(base_url=app.url, viewport=VIEWPORT, device_scale_factor=2)
    if authenticated:
        context.add_cookies([app.session_cookie()])
    page = context.new_page()
    page.set_default_timeout(60_000)
    yield page
    context.close()


@pytest.fixture
def shot_page(browser: Browser, app: ShortlistApp) -> Iterator[Page]:
    yield from _retina_page(browser, app)


@pytest.fixture
def fresh_shot_page(browser: Browser, fresh_app: ShortlistApp) -> Iterator[Page]:
    yield from _retina_page(browser, fresh_app, authenticated=False)


#: Tallest a docs-site capture may be, in px at 2x: 1400 CSS px, the old full-page cap.
MAIN_ONLY_MAX_HEIGHT = 2800


def _is_main_only(name: str) -> bool:
    """The docs site shows these at 665 CSS px, where the nav rail would only shrink the content."""
    return name.startswith("preview-") or name == "templates.webp"


def _shot(page: Page, name: str) -> None:
    """Write one capture as WebP.

    These are UI text over real cover art, and each format is bad at one half of that: PNG stores
    the posters losslessly and costs 4x, JPEG rings around the small type. WebP is better at both —
    `user-detail` measures 828KB as a PNG, 387KB as a JPEG and 187KB here. The tour on the home page
    loads four of these, so it is the difference between a 2.2MB landing page and a 600KB one.

    Playwright only writes PNG or JPEG, so the encode goes through Pillow.
    """
    out = shot_path(name)
    target = page.locator("main") if _is_main_only(name) else page
    image = Image.open(io.BytesIO(target.screenshot())).convert("RGB")
    if _is_main_only(name) and image.height > MAIN_ONLY_MAX_HEIGHT:
        # A long page (the row editor runs past 4,500 CSS px) would fill several screens of the guide.
        image = _fade_bottom(image.crop((0, 0, image.width, MAIN_ONLY_MAX_HEIGHT)))
    image.save(out, "WEBP", quality=88, method=6)


def _crop(page: Page, path: str, name: str, size: tuple[int, int], *, width: int, wait: str) -> None:
    """Write a fixed-size crop of the top of `<main>`, for docs pages that set the image's width and height.

    `width` is the viewport width in CSS pixels. Below 640 the nav rail is a top bar, so a narrow crop
    takes the top of the whole page instead.
    """
    page.set_viewport_size({"width": width, "height": 950})
    page.goto(path)
    expect(page.locator("main").get_by_text(re.compile(wait, re.I)).locator("visible=true").first).to_be_visible(
        timeout=LOAD
    )
    page.wait_for_timeout(1200)
    png = page.screenshot() if width < 640 else page.locator("main").screenshot()
    image = Image.open(io.BytesIO(png)).convert("RGB")
    target_w, target_h = size
    keep_h = min(image.height, round(image.width * target_h / target_w))
    image = image.crop((0, 0, image.width, keep_h)).resize(size, Image.LANCZOS)
    image.save(shot_path(name), "WEBP", quality=88, method=6)


README_SIZE = (1920, 1200)  # 16:10, so every README image has the same shape
README_PAD = 72
README_RADIUS = 24  # 12px at 1x
README_FADE = 120  # px at 2x: the bottom of a cut-off crop fades into the page colour


def _framed(content: Image.Image) -> Image.Image:
    """Put `content` on a dark-neutral backdrop with rounded corners, a 1px border and a soft shadow.

    The backdrop is opaque so the set looks the same on GitHub's light and dark themes.
    """
    width, height = README_SIZE
    inner = (width - 2 * README_PAD, height - 2 * README_PAD)
    card = content.convert("RGB").resize(inner, Image.LANCZOS)
    mask = Image.new("L", inner, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, *inner), README_RADIUS, fill=255)

    backdrop = Image.new("RGB", README_SIZE, "#0b0b0d")
    gradient = Image.linear_gradient("L").resize(README_SIZE)
    backdrop = Image.composite(Image.new("RGB", README_SIZE, "#16161a"), backdrop, gradient)

    shadow = Image.new("L", README_SIZE, 0)
    ImageDraw.Draw(shadow).rounded_rectangle(
        (README_PAD, README_PAD + 16, width - README_PAD, height - README_PAD + 16), README_RADIUS, fill=150
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(28))
    backdrop = Image.composite(Image.new("RGB", README_SIZE, "#000000"), backdrop, shadow)

    # Border: a 2px (1 CSS px) ring just outside the card, drawn lighter than the backdrop.
    ring = Image.new("L", README_SIZE, 0)
    ImageDraw.Draw(ring).rounded_rectangle(
        (README_PAD - 2, README_PAD - 2, width - README_PAD + 1, height - README_PAD + 1), README_RADIUS + 2, fill=255
    )
    full_mask = Image.new("L", README_SIZE, 0)
    full_mask.paste(mask, (README_PAD, README_PAD))
    ring = ImageChops.subtract(ring, full_mask)
    ring = ring.point(lambda v: v * 0.25)  # white at 25%: visible on the dark backdrop without a hard line
    backdrop = Image.composite(Image.new("RGB", README_SIZE, "#ffffff"), backdrop, ring)

    backdrop.paste(card, (README_PAD, README_PAD), mask)
    return backdrop


def _fade_bottom(image: Image.Image) -> Image.Image:
    """Fade the last `README_FADE` px into the page colour, so a crop through the content looks deliberate."""
    background = Image.new("RGB", image.size, image.getpixel((8, image.height - 8)))
    mask = Image.new("L", image.size, 0)
    mask.paste(Image.linear_gradient("L").resize((image.width, README_FADE)), (0, image.height - README_FADE))
    return Image.composite(background, image, mask)


def _readme_shot(page: Page, path: str, name: str, *, wait: str) -> None:
    """Write a framed 16:10 README image of `<main>` (no nav rail).

    The viewport is tall so `<main>` shows everything; the crop takes a 16:10 window from the top, and fades
    out if it cuts the content short.
    """
    page.set_viewport_size({"width": 1280, "height": 1700})
    page.goto(path)
    expect(page.locator("main").get_by_text(re.compile(wait, re.I)).locator("visible=true").first).to_be_visible(
        timeout=LOAD
    )
    page.wait_for_timeout(1500)
    image = Image.open(io.BytesIO(page.locator("main").screenshot())).convert("RGB")
    window = round(image.width * README_SIZE[1] / README_SIZE[0])
    cut = image.crop((0, 0, image.width, min(image.height, window)))
    if window < image.height:
        cut = _fade_bottom(cut)
    _framed(cut).save(shot_path(name), "WEBP", quality=86, method=6)


def _fit_viewport(page: Page, *, tight: bool = False) -> None:
    """Shrink the viewport to the height of the page's own content.

    The fake harness has four people and one row, so most screens fill well under the 950px design
    height. Captured at a fixed height they come out 40% empty, which reads as an empty *product*
    rather than a small test fixture. Measuring `<main>` and cropping to it fixes that for every
    page at once, instead of hand-tuning a height per shot.
    """
    # `main` is flex-1, so its own height is always the viewport's — measuring it just returns what
    # we started with. The lowest leaf element that actually renders text is the real content edge;
    # the padding allowance covers the card border and padding those leaves sit inside.
    measured = page.evaluate(
        """() => {
            const main = document.querySelector('main');
            if (!main) return null;
            let bottom = 0;
            for (const el of main.querySelectorAll('*')) {
                if (el.childElementCount || !el.textContent.trim()) continue;
                // What a closed section holds still has a place on the page.
                if (!el.checkVisibility()) continue;
                const r = el.getBoundingClientRect();
                if (r.height > 0) bottom = Math.max(bottom, r.bottom);
            }
            // A sibling of <main> is the nav rail; the wizard renders <main> on its own.
            return bottom ? {height: Math.ceil(bottom + 48), hasRail: main.parentElement.children.length > 1} : null;
        }"""
    )
    if measured:
        # The nav rail pins its account block to the bottom with mt-auto, so below roughly 860px the
        # nav items collide with it and the shot looks like a broken app. Sparse pages therefore keep
        # some empty space on the right — better than a mangled sidebar. Pages with no rail (the
        # wizard) have nothing to collide and can crop as tightly as their content allows.
        floor = 860 if measured["hasRail"] and not tight else 560
        page.set_viewport_size({"width": VIEWPORT["width"], "height": max(floor, min(int(measured["height"]), 1400))})
        page.wait_for_timeout(500)


def _capture(page: Page, path: str, *names: str, wait: str | None = None) -> None:
    """Open `path` and write one capture under each of `names`.

    Several screens are shown twice — once in the README's set, once in the docs' "Development
    preview" gallery — and the two must be the same picture, so they come from one capture.
    """
    page.set_viewport_size(VIEWPORT)  # reset: the previous shot may have resized to fit its content
    page.goto(path)
    if wait is not None:
        # A wait that never matches stops the capture: the alternative is saving whatever is on screen
        # over a committed docs image. Scoped to <main>: the nav rail's own links ("Runs", "Requests")
        # would otherwise satisfy a wait meant for the page's content.
        expect(page.locator("main").get_by_text(re.compile(wait, re.I)).locator("visible=true").first).to_be_visible(
            timeout=LOAD
        )
    page.wait_for_timeout(1200)
    main_only = [name for name in names if _is_main_only(name)]
    if main_only:
        _fit_viewport(page, tight=True)
        for name in main_only:
            _shot(page, name)
        page.set_viewport_size(VIEWPORT)
        page.wait_for_timeout(500)
    if len(main_only) < len(names):
        _fit_viewport(page)
        for name in names:
            if name not in main_only:
                _shot(page, name)


def _seed_history(app: ShortlistApp) -> None:
    """Give the install a few weeks of watching, so the dashboard shows what an owner sees later.

    `build_real_rows` leaves one night's picks that nobody has watched, so the dashboard's headline
    section read "Nothing watched yet", the watch sync "not started" and the next run "Not scheduled".
    This stamps the run's own picks as watched over the last ~30 days (some finished), backdates when
    they were delivered so "time to watch" has something to average, switches the live watch listener
    on, and gives the row a nightly cron. Written through the ORM, on the rows a run really made.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from shortlist.server.db.models import PickRow, utcnow
    from shortlist.server.services.watching.stream import STREAM_CONNECTED_KEY
    from shortlist.server.settings_store import SettingsStore

    now = utcnow()
    users = app.users_by_name()
    engine = create_engine(f"sqlite:///{app.config_dir / 'shortlist.db'}")
    try:
        with Session(engine) as session:
            # (share of a person's picks watched, share of those finished): sarah and mike are the
            # regulars, jess dips in now and then, the kid account watches little.
            habits = {"sarah": (0.8, 0.6), "mike": (0.7, 0.5), "jess": (0.5, 0.4), "kid": (0.35, 0.5)}
            for name, (watched_share, finished_share) in habits.items():
                picks = session.query(PickRow).filter(PickRow.user_id == users[name]["id"]).order_by(PickRow.rank).all()
                watched = picks[: max(1, round(len(picks) * watched_share))]
                for i, pick in enumerate(watched):
                    # Spread across the last 30 days; delivery precedes the watch by 1-9 days.
                    watched_at = now - timedelta(days=1 + (i * 29) // max(1, len(watched)), hours=(i * 7) % 11)
                    pick.created_at = watched_at - timedelta(days=1 + (i * 5) % 9)
                    pick.watched_at = watched_at
                    if i < round(len(watched) * finished_share):
                        pick.finished_at = watched_at
                        pick.max_percent = 100
                    else:
                        pick.max_percent = 35 + (i * 13) % 50
            store = SettingsStore(session)
            store.set(STREAM_CONNECTED_KEY, (now - timedelta(days=12)).isoformat())
            store.set("report.watch_synced_at", (now - timedelta(hours=6)).isoformat())
            session.commit()
    finally:
        engine.dispose()
    row = app.row("picked")
    app.api_ok("PATCH", f"/api/collections/{row['id']}", json={"name": row["name"], "schedule": "30 2 * * *"})


#: Titles for the Requests inbox. Real films and a real show, none of them in the fake library — the
#: inbox is titles the library does NOT have. No poster path: the inbox would fetch TMDB's image host,
#: and no capture may touch the network, so each draws its placeholder tile.
DEMO_REQUESTS = (
    ("movie", 666277, "Past Lives", 2023, 7.8, 3, ["sarah", "jess", "mike"], "Columbus"),
    ("movie", 840430, "The Holdovers", 2023, 7.7, 2, ["sarah", "mike"], "Lady Bird"),
    ("show", 126308, "Shōgun", 2024, 8.6, 2, ["mike", "jess"], "Severance"),
    ("movie", 915935, "Anatomy of a Fall", 2023, 7.7, 1, ["sarah"], "Parasite"),
)


def _seed_requests(app: ShortlistApp) -> None:
    """Turn Requests on with Radarr and Sonarr set up, and put four titles in the inbox.

    The seeded install has none, so the Requests screen was an empty state — which says nothing
    about Send, Delete and Reject sitting beside each title. Written through the ORM so every
    column's default applies, exactly as a run would leave the row.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from shortlist.server.db.models import RequestCandidate

    settings = {
        "requests.enabled": True,
        "requests.radarr.url": "http://radarr.invalid",
        "requests.radarr.apikey": "demo-key",
        "requests.sonarr.url": "http://sonarr.invalid",
        "requests.sonarr.apikey": "demo-key",
    }
    app.put_settings(settings)
    engine = create_engine(f"sqlite:///{app.config_dir / 'shortlist.db'}")
    try:
        with Session(engine) as session:
            for media, tmdb_id, title, year, rating, demand, wanters, seed in DEMO_REQUESTS:
                row = "✨ TV Shows Picked for You" if media == "show" else "✨ Movies Picked for You"
                session.add(
                    RequestCandidate(
                        tmdb_id=tmdb_id,
                        media_type=media,
                        title=title,
                        year=year,
                        rating=rating,
                        vote_count=2400,
                        demand=demand,
                        wanters=wanters,
                        why=[
                            {"user": user, "row": row, "seed": seed, "source": "tmdb", "row_slug": "picked"}
                            for user in wanters
                        ],
                        row_slug="picked",
                        status="pending",
                    )
                )
            session.commit()
    finally:
        engine.dispose()


#: Three more row DEFINITIONS for rows.png, copied verbatim from the production templates in
#: web/src/lib/rows/row-templates.ts (`because-you-watched`, `seen-it-already`, `popular-here`) so the
#: shot shows templates people can actually pick, not an invented fixture shape. The shared one is
#: there for its badge, not its picks: this page lists row DEFINITIONS and nothing runs after they
#: are created — which matters, because sarah's and mike's watch sets are disjoint by fixture
#: design, so no title in this library would clear that row's `min_watchers`.
EXTRA_ROWS = (
    {
        "name": "🎯 Because you watched {top_seed}",
        "build": "per_person",
        "max_seeds": 1,
        "recent_count": 3,
        "media": "movie",
        "size": 20,
        "refresh_days": 1,
        "seed_window": 1,
    },
    {
        "name": "☕ {library_name} you've already seen",
        "build": "per_person",
        "rewatch": True,
        "watched_pct": 1,
        "refresh_days": 11,
        "size": 15,
        # Two of the four rows carry a poster, and two deliberately do not. Every row on this page
        # used to show the same empty dashed placeholder, which reads as a broken page rather than
        # as a feature nobody has switched on — and it hid the row-poster feature entirely. Showing
        # both states says which it is.
        "poster": {"mode": "text", "title": "Seen it?", "subtitle": "Worth another look"},
    },
    {
        "name": "👥 Popular {library_name} on this server",
        "build": "shared",
        "min_watchers": 3,
        "size": 20,
        "poster": {"mode": "text", "title": "Popular here", "subtitle": "What everyone is watching"},
    },
)


def _healthy_watch_sync(route: Route) -> None:
    """Show the watch sync as live: the test app's listener has no Plex socket and reports itself down."""
    response = route.fetch()
    report = response.json()
    sync = report.get("watch_sync") or {}
    sync["live_down_since"] = None
    sync["live_since"] = sync.get("live_since") or sync.get("last") or datetime.now(UTC).isoformat()
    report["watch_sync"] = sync
    route.fulfill(response=response, json=report)


@skip_unless_capturing
def test_capture_app_screenshots(shot_page: Page, app: ShortlistApp) -> None:
    build_real_rows(app)  # a real run against the fake server, so the pages have rows/picks/history

    sarah = app.users_by_name()["sarah"]["id"]
    run_id = app.api("GET", "/api/runs").json()[0]["id"]
    default_row = app.row("picked")
    _seed_history(app)
    shot_page.route(re.compile(r"/api/report(\?|$)"), _healthy_watch_sync)

    # The fake server carries a managed account with a parental preset ("kid"), which Plex will not
    # filter — so this run finishes "OK with warnings", the state the run and privacy screens exist
    # to explain. Nothing here stages it; it is what the fixture's server really is.
    _capture(shot_page, "/", "dashboard.webp", "preview-dashboard.webp", wait="Last run")
    _capture(shot_page, f"/users/{sarah}", "user-detail.webp", wait="Because you watched")
    _capture(shot_page, "/users", "users.webp", "preview-users.webp", wait="sarah")
    _capture(shot_page, "/runs", "runs.webp", wait="People")
    _capture(shot_page, f"/runs/{run_id}?user=sarah", "run-detail.webp", wait="Because you watched")
    _capture(shot_page, f"/runs/{run_id}", "preview-run-live.webp", wait="can see everyone else")
    _capture(shot_page, f"/rows/{default_row['id']}", "preview-row-editor.webp", wait="Rename on Plex")
    _capture(shot_page, "/privacy", "preview-privacy.webp", wait="Read from plex.tv")
    _capture(shot_page, "/activity?tab=changes", "preview-activity.webp", wait="share|filter")
    _capture(shot_page, "/settings/connections", "settings.webp", "preview-settings.webp", wait="Plex")
    _seed_requests(app)
    _capture(shot_page, "/requests", "requests.webp", "preview-requests.webp", wait="Past Lives")

    # rows.png needs row VARIETY, and the seeded install has exactly one row, so it came out as one
    # card in an empty frame. The extra rows go in HERE rather than in `build_real_rows`, which is
    # shared with four other e2e files — three of them assert an exact collection count that a
    # second row per user would break. Captured last so every shot above still sees the same
    # single-row state it did before, and no committed image moves for a reason unrelated to it.
    # No second run needed: the Rows list renders `collections` rows, not delivered picks.
    for payload in EXTRA_ROWS:
        app.api_ok("POST", "/api/collections", json=payload)
    _capture(shot_page, "/rows", "preview-rows.webp", wait="Picked for You")
    _crop(shot_page, "/rows", "rows-crop.webp", (1560, 918), width=1280, wait="Picked for You")
    _crop(shot_page, "/rows", "rows-crop-sm.webp", (792, 836), width=396, wait="Picked for You")
    _crop(shot_page, f"/users/{sarah}", "user-detail-crop.webp", (1453, 1025), width=1280, wait="Because you watched")
    # The template gallery became the Add a row page, so templates.webp shows that page.
    _capture(shot_page, "/rows/new", "templates.webp", wait="What this row will look like")

    _readme_shot(shot_page, f"/users/{sarah}", "readme-picks.webp", wait="Because you watched")
    _readme_shot(shot_page, "/rows/new", "readme-add-row.webp", wait="What this row will look like")


def _save_element(page: Page, selector: str, name: str) -> None:
    """One card on a long settings page, on its own."""
    page.wait_for_timeout(1000)
    card = page.locator(selector)
    card.evaluate("node => { node.style.padding = '24px' }")  # so the picture has a margin
    wait_for_images(card)
    png = card.screenshot(animations="disabled")
    Image.open(io.BytesIO(png)).convert("RGB").save(shot_path(name), "WEBP", quality=88, method=6)


@skip_unless_capturing
def test_capture_movie_night_and_email_screenshots(shot_page: Page, app: ShortlistApp) -> None:
    set_up_email(app)

    page = shot_page
    page.goto("/rows/movie-night")
    for name in ("sarah", "mike"):
        page.get_by_role("list", name="Who is watching").get_by_role("button", name=name).click()
    page.get_by_role("button", name="Preview", exact=True).click()
    expect(page.get_by_role("list", name="Films").get_by_role("listitem").first).to_be_visible(timeout=LOAD)
    page.wait_for_timeout(1200)
    _fit_viewport(page)
    _shot(page, "movie-night.webp")

    page.set_viewport_size(VIEWPORT)
    card = open_email_preview(page)
    _save_element(page, "#email", "email.webp")
    png = card.screenshot(animations="disabled")
    Image.open(io.BytesIO(png)).convert("RGB").save(shot_path("email-request.webp"), "WEBP", quality=88, method=6)


@skip_unless_capturing
def test_capture_seasonal_row_screenshot(shot_page: Page, app: ShortlistApp) -> None:
    build_real_rows(app)
    page = shot_page
    page.goto("/rows")
    pick_row_kind(page, "Seasonal")
    page.get_by_role("link", name="Set every option yourself").click()
    expect(page.locator("li[data-season]")).to_have_count(3, timeout=LOAD)
    # Tall enough that nothing scrolls, so the save bar stays off the parts photographed.
    page.set_viewport_size({"width": 1100, "height": 3200})
    # Folded away: its ready-made seasons say "too few films" of this small demo library.
    page.locator("summary", has_text="Add more seasons").click()
    page.wait_for_timeout(1500)

    def part(*elements) -> Image.Image:
        boxes = [element.bounding_box() for element in elements]
        left, top = min(b["x"] for b in boxes) - 8, min(b["y"] for b in boxes) - 8
        right = max(b["x"] + b["width"] for b in boxes) + 8
        bottom = max(b["y"] + b["height"] for b in boxes) + 8
        png = page.screenshot(clip={"x": left, "y": top, "width": right - left, "height": bottom - top})
        return Image.open(io.BytesIO(png)).convert("RGB")

    name_box = page.get_by_label("Name", exact=True)
    seasons = page.get_by_role("heading", name="Seasons", exact=True)
    ticked = page.get_by_role("group", name="Seasons")
    when = page.get_by_role("heading", name="When this row shows").locator("..")
    name_label = page.get_by_text("Name", exact=True).first
    on_plex = page.locator("div.flow-root", has_text="On Plex")
    pieces = [part(name_label, name_box), part(on_plex), part(seasons, ticked), part(when)]
    stack(pieces, gap=24).save(shot_path("seasonal-row.webp"), "WEBP", quality=88, method=6)


@skip_unless_capturing
def test_capture_agent_row_screenshot(shot_page: Page, app: ShortlistApp, monkeypatch) -> None:
    agent = FakeAgent()
    monkeypatch.setattr("shortlist.server.services.runs.context_builder.make_curator", lambda provider, **_: agent)
    app.put_settings({"curator.provider": "anthropic", "curator.api_key": "sk-fake"})
    job = app.api_ok("POST", "/api/system/jobs", json={"kind": "library.index"}).json()
    assert app.wait_for_job(job["id"])["status"] == "done"

    page = shot_page
    page.goto("/rows")
    pick_row_kind(page, "AI row")
    pick_new_list_cadence(page)
    page.get_by_role("button", name="Continue").click()
    page.get_by_label("What should this row do?").fill(PROMPT)
    page.get_by_role("region", name="Try it").get_by_role("button", name="Try it", exact=True).click()
    expect(page.get_by_role("list", name="Titles").get_by_role("listitem")).to_have_count(8)
    page.set_viewport_size({"width": VIEWPORT["width"], "height": 1180})
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(1200)
    _shot(page, "agent-row.webp")


ASK_QUESTION = "Why did sarah get Whiplash?"


def _calls(name: str, arguments: dict) -> AgentTurn:
    return AgentTurn(text="", calls=(ToolCall(f"call-{name}", name, arguments),), stop="tools", raw=None)


class AskScript:
    """The AI behind the Ask panel: it looks sarah's pick up, then answers from what the look-up returned.

    The answer is built from the tool result, so the picture cannot give a reason Shortlist did not record.
    """

    supports_tools = True
    last_tokens = 900

    def __init__(self, sarah_id: int) -> None:
        self.sarah_id = sarah_id
        self.answer = ""

    def converse(self, system, conversation, tools, *, max_tokens: int = 8000) -> AgentTurn:
        if len(conversation) == 1:
            return _calls("shortlist_find_picks", {"person": "sarah", "title": "Whiplash"})
        found = json.loads(conversation[-1][0].text)
        (pick,) = [pick for pick in found.get("result", found)["picks"] if pick["in_the_row_now"]]
        self.answer = (
            f"Whiplash is in sarah's **{pick['row']}** row. The reason Shortlist recorded is "
            f"\u201c{pick['reason']}\u201d.\n\n[See sarah's rows](/users/{self.sarah_id})"
        )
        return AgentTurn(text=self.answer, calls=(), stop="done", raw=None)


@skip_unless_capturing
def test_capture_ask_shortlist_screenshot(shot_page: Page, app: ShortlistApp, monkeypatch) -> None:
    build_real_rows(app)
    sarah = app.users_by_name()["sarah"]["id"]
    script = AskScript(sarah)
    monkeypatch.setattr(ask_routes, "saved_curator", lambda *_args, **_kwargs: script)
    app.put_settings({"curator.provider": "anthropic", "curator.api_key": "sk-fake"})

    page = shot_page
    page.goto(f"/users/{sarah}")
    expect(page.locator("main").get_by_text("Because you watched").first).to_be_visible(timeout=LOAD)
    # The panel is as tall as the window and the conversation is short, so the window is too. The narrow rail
    # still fits in it.
    page.get_by_role("button", name="Collapse sidebar").click()
    page.set_viewport_size({"width": VIEWPORT["width"], "height": 620})
    page.evaluate("window.scrollTo(0, 0)")
    page.get_by_role("button", name="Ask Shortlist").click()
    panel = page.get_by_role("dialog", name="Ask Shortlist")
    panel.get_by_role("button", name="OK", exact=True).click()
    panel.get_by_label("Your question").fill(ASK_QUESTION)
    panel.get_by_role("button", name="Send").click()
    expect(panel.get_by_role("link", name="See sarah's rows")).to_be_visible(timeout=LOAD)
    assert "Because you watched GoodFellas" in script.answer
    page.wait_for_timeout(1200)
    _shot(page, "ask-shortlist.webp")


LIBRARY_REQUEST = "A tense thriller for tonight"

#: Films in the fake library that are thrillers, each with a reason that is true of the film.
THRILLERS = {
    "Se7en (1995)": "Two detectives hunt a killer who works through the seven deadly sins.",
    "Prisoners (2013)": "A father takes the search for his missing daughter into his own hands.",
    "Sicario (2015)": "An FBI agent is drawn into a shadowy operation against a drug cartel.",
    "No Country for Old Men (2007)": "A man who takes drug money is hunted by a relentless killer.",
    "Nightcrawler (2014)": "A freelance cameraman goes further and further for crime footage.",
    "Heat (1995)": "A detective and a master thief close in on each other.",
    "The Departed (2006)": "An undercover officer and a police mole race to unmask each other.",
    "Drive (2011)": "A getaway driver helps a neighbour and a robbery goes badly wrong.",
}


class ThrillerScript:
    """The AI behind Look further: it checks which thrillers the library holds, then lists those."""

    name = "anthropic"
    can_complete = True
    supports_tools = True
    last_tokens = 1200

    def converse(self, system, conversation, tools, *, max_tokens: int = 8000) -> AgentTurn:
        if len(conversation) == 1:
            return _calls("check_titles", {"names": list(THRILLERS)})
        ids = {title: i for i, title in re.findall(r"^(m\d+) \| ([^|]+?) \|", conversation[-1][0].text, re.MULTILINE)}
        return _calls(
            "build_row",
            {
                "name": "Tense tonight",
                "idea": "Thrillers that keep the pressure on.",
                "titles": [{"id": ids[title], "reason": reason} for title, reason in THRILLERS.items()],
            },
        )


def _installed_library(route: Route) -> None:
    """Show the library status as the Docker image would: the test app has no title model and no Plex socket."""
    response = route.fetch()
    status = response.json()
    route.fulfill(response=response, json={**status, "problem": None, "live": True, "ready": status["titles"]})


@skip_unless_capturing
def test_capture_library_screenshot(shot_page: Page, app: ShortlistApp, monkeypatch) -> None:
    script = ThrillerScript()
    monkeypatch.setattr("shortlist.server.services.runs.context_builder.make_curator", lambda provider, **_: script)
    app.put_settings({"curator.provider": "anthropic", "curator.api_key": "sk-fake"})
    job = app.api_ok("POST", "/api/system/jobs", json={"kind": "library.index"}).json()
    assert app.wait_for_job(job["id"])["status"] == "done"

    page = shot_page
    page.route(re.compile(r"/api/library/status$"), _installed_library)
    page.goto("/library?media=movie")
    page.get_by_role("searchbox").fill(LIBRARY_REQUEST)
    page.get_by_role("button", name="Search", exact=True).click()
    page.get_by_role("button", name="Look further").click()
    expect(page.get_by_role("list", name="Titles").get_by_role("listitem")).to_have_count(len(THRILLERS), timeout=LOAD)
    # Look further moves the page to its steps.
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(1200)
    _fit_viewport(page)
    _shot(page, "library.webp")


@skip_unless_capturing
def test_capture_trailer_settings_screenshot(
    shot_page: Page, app: ShortlistApp, reset_fake_plex: FakePlexState, tmp_path: Path
) -> None:
    folder = tmp_path / "films"
    folder.mkdir()
    section = reset_fake_plex.add_section(3, "movie", "Films to ask for")
    section.locations, section.disk = ["/data/clips/films"], str(folder)
    folders = {"trailers.movie_path": str(folder), "trailers.movie_plex_path": "/data/clips/films"}
    app.put_settings({**folders, "requests.enabled": True, "requests.watchlist_mode": "send_all"})

    shot_page.goto("/settings/requests#trailers")
    shot_page.locator("#trailers").get_by_text("Set it up", exact=True).click()
    shot_page.locator("#trailers").get_by_role("button", name="Check").click()
    expect(shot_page.get_by_text("Films: ready")).to_be_visible()
    # The folder is a temporary one on this machine: show what an owner would have typed.
    shot_page.locator("#trailers").get_by_role("textbox").first.evaluate("box => { box.value = '/clips/films' }")
    _save_element(shot_page, "#trailers", "trailers.webp")


@skip_unless_capturing
def test_capture_wizard_screenshot(fresh_shot_page: Page, fresh_app: ShortlistApp, fake_plex) -> None:
    """Two shots of the wizard: the welcome step, and the capability checklist on step 2.

    getting-started.md walks seven steps with no picture at all. Welcome alone shows the product
    exists; the Connect Plex checklist shows it verifying the reader's own server (version, Plex
    Pass, libraries) before they commit to anything, which is the part worth seeing in advance.
    Both come out of one browser context, so the second costs a few seconds and no extra fixture.
    """
    pms_url, _, _ = fake_plex
    page = fresh_shot_page
    block_plex_popup(page)

    page.goto("/setup")
    expect(page.get_by_role("heading", name="Welcome")).to_be_visible(timeout=LOAD)
    page.wait_for_timeout(1000)
    _fit_viewport(page)
    _shot(page, "wizard.webp")

    # The same sequence test_wizard_e2e.py::_connect_plex asserts, minus its assertions: if the
    # wizard's labels ever change, that test fails first and says so, and this capture breaks with
    # it for the same reason.
    page.get_by_role("button", name="Get started").click()
    expect(page.get_by_role("heading", name="Connect Plex")).to_be_visible()
    page.get_by_role("button", name="Sign in with Plex").click()
    expect(page.get_by_role("button", name="Sign in with Plex")).to_have_count(0, timeout=LOAD)
    expect(page.get_by_text(FakePlexState.friendly_name, exact=True).first).to_be_visible(timeout=LOAD)
    expect(page.locator("button", has_text=pms_url).first).to_be_enabled(timeout=LOAD)
    # The picker preselects the address that answered and runs the checks itself; "Run checks" now
    # lives under a closed "Advanced" section, so clicking it would wait for a button nobody sees.
    expect(page.get_by_text("Plex Pass active")).to_be_visible(timeout=LOAD)
    page.wait_for_timeout(500)
    _fit_viewport(page)
    _shot(page, "wizard-connect.webp")
