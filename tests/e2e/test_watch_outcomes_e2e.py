"""E2E: watched vs finished, in a real browser against the real API.

The unit suites can prove the numbers. Only this layer can prove the PAGE: that the pair renders,
that the split bar never draws a segment wider than the bar containing it, and that adding a second
number to a line already tight on a phone did not push the dashboard sideways.

    .venv/bin/python -m pytest tests/e2e/test_watch_outcomes_e2e.py -m e2e --no-cov -n0
"""

from __future__ import annotations

import re
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import ShortlistApp
from tests.fakes.fake_plex import FakeHistoryEntry

pytestmark = pytest.mark.e2e

PHONE = {"width": 390, "height": 844}


def hold_still(page: Page) -> None:
    """Switch off transitions so a bar or card is measured at its final size, not mid-animation."""
    page.add_style_tag(content="*, *::before, *::after { animation: none !important; transition: none !important; }")


def verdict(page: Page):
    """The verdict card — the headline counts, whatever they are wrapped in.

    Found by `data-testid`, never by class. This used to be `div.rounded-lg.border` filtered on the
    word "Finished", which was `StatTile`'s class list: replacing the six tiles with one card broke
    six assertions here and NOTHING reported it, because `web/dist` was a day stale and the whole
    e2e run was exercising the previous dashboard. A styling change must not be able to do that.
    """
    return page.get_by_test_id("verdict")


def watched_count(page: Page):
    return page.get_by_test_id("verdict-watched")


def finished_count(page: Page):
    return page.get_by_test_id("verdict-finished")


def seed_outcomes(app: ShortlistApp) -> None:
    """Picks covering every cell of the matrix, across two rows and two libraries.

    Written straight to SQLite because there is no API that sets `finished_at` — it is stamped by the
    nightly reconcile from Plex's own counts, and the point here is the RENDERING of a state the
    server can legitimately be in, not the route that produces it.
    """
    now = datetime.now(UTC)
    db = app.config_dir / "shortlist.db"
    # Create the second row through the REAL API, not a raw INSERT. `collections` has 27 NOT NULL
    # columns whose defaults live in Python, so a hand-written INSERT fails the constraint — and an
    # `INSERT OR IGNORE` swallows that failure, leaving the row absent and the test asserting
    # against the deleted-row branch instead. (Cost me a red run; leaving the reason here.)
    created = app.api("POST", "/api/collections", json={"name": "My Faves"})
    assert created.status_code == 201, created.text
    faves_slug = created.json()["slug"]

    rows = [
        # (tmdb, rating_key, media_type, slug, library, delivered_ago, watched_ago, finished_ago)
        # The ratingKey is a REAL item in the fake library (movies 101+, shows 301+). A delivered pick is
        # always matched to one, and the dashboard now draws its poster from that key — a key for no item
        # 404s like a title deleted from Plex, which is a different case from the one this seeds.
        (901, 101, "movie", "picked", "Movies", 20, 18, 18),  # film: watched == finished
        (902, 102, "movie", "picked", "Movies", 20, 17, 17),
        (903, 103, "movie", "picked", "Movies", 20, None, None),  # never opened
        (904, 301, "show", faves_slug, "TV Shows", 20, 16, None),  # credited on one episode
        (905, 302, "show", faves_slug, "TV Shows", 20, 15, None),
        (906, 303, "show", faves_slug, "TV Shows", 20, 14, 3),  # series seen out
    ]
    with closing(sqlite3.connect(db)) as con, con:
        uid = con.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()[0]
        for tmdb, rating_key, media, slug, library, d_ago, w_ago, f_ago in rows:
            con.execute(
                "INSERT INTO picks (user_id, tmdb_id, media_type, rating_key, rank, collection_slug, "
                "section_key, library, title, reason, sources, affinity, created_at, watched_at, finished_at) "
                "VALUES (?,?,?,?,1,?,?,?,?,'','',1.0,?,?,?)",
                (
                    uid,
                    tmdb,
                    media,
                    rating_key,
                    slug,
                    "1" if media == "movie" else "2",
                    library,
                    f"Title {tmdb}",
                    (now - timedelta(days=d_ago)).strftime("%Y-%m-%d %H:%M:%S"),
                    None if w_ago is None else (now - timedelta(days=w_ago)).strftime("%Y-%m-%d %H:%M:%S"),
                    None if f_ago is None else (now - timedelta(days=f_ago)).strftime("%Y-%m-%d %H:%M:%S"),
                ),
            )
        con.commit()


class TestTheDashboardShowsBothNumbers:
    def test_the_finished_count_renders_beside_watched(self, page: Page, app: ShortlistApp):
        seed_outcomes(app)
        page.goto("/")

        expect(watched_count(page)).to_be_visible(timeout=20_000)
        expect(finished_count(page)).to_be_visible()

    def test_the_api_and_the_page_agree_on_the_split(self, page: Page, app: ShortlistApp):
        """5 watched (2 films + 3 series), 3 finished (2 films + 1 series seen out)."""
        seed_outcomes(app)

        overall = app.api("GET", "/api/report?window=30").json()["overall"]

        assert overall["watched"] == 5, overall
        assert overall["finished"] == 3, overall

        page.goto("/")
        expect(verdict(page)).to_be_visible(timeout=20_000)
        expect(watched_count(page)).to_have_text("5")
        expect(finished_count(page)).to_have_text("3")

    def test_each_row_line_carries_its_own_finished_count(self, page: Page, app: ShortlistApp):
        """The whole point, on one screen: the movie row finished everything it landed, the TV row
        finished one of three. Before the split these two lines were indistinguishable."""
        seed_outcomes(app)
        page.goto("/")
        expect(watched_count(page)).to_be_visible(timeout=20_000)

        # "Who's watching" opens on people; the per-row lines are one switch away.
        page.get_by_role("button", name="By row").click()
        body = page.locator("body")
        expect(body).to_contain_text(re.compile(r"2 watched · 2 finished"))
        expect(body).to_contain_text(re.compile(r"3 watched · 1 finished"))

    def test_no_console_errors_with_the_split_rendered(self, page: Page, app: ShortlistApp):
        seed_outcomes(app)
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        # Every data request the page makes, tracked from before it asks. A console error from one that
        # resolves after the tiles render would otherwise land after the assertion. The SSE stream never
        # finishes, so it is not counted.
        in_flight: set = set()

        def track(request) -> None:
            if "/api/" in request.url and not request.url.endswith("/api/events"):
                in_flight.add(request)

        page.on("request", track)
        page.on("requestfinished", in_flight.discard)
        page.on("requestfailed", in_flight.discard)

        with page.expect_response(lambda r: "/api/report?" in r.url, timeout=20_000):
            page.goto("/")
        verdict(page).wait_for(timeout=20_000)
        expect(watched_count(page)).to_be_visible()
        page.get_by_role("button", name="By row").click()
        expect(page.locator("body")).to_contain_text("2 watched · 2 finished")
        deadline = time.monotonic() + 10
        while in_flight and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert not in_flight, f"requests still pending: {[r.url for r in in_flight]}"

        assert not errors, errors


class TestTheRealSyncStampsTheRightColumn:
    """The full path, not a stub: a real watch-history sync reads the PMS as each person, caches
    their episode counts, and `reconcile_watched` decides which column each pick earns.

    Everything above this class seeds `finished_at` directly, which proves the REPORTING. Only this
    proves the thing that writes it — and it is the half that talks to Plex.
    """

    def _sync(self, app: ShortlistApp) -> None:
        started = app.api("POST", "/api/report/sync")
        assert started.status_code == 202, started.text
        job_id = started.json()["job_id"]
        # Polled from the jobs table rather than an endpoint: there is no `/api/jobs/{id}` route
        # (only the `/api/system/jobs` list), and the status column is what the worker writes anyway.
        for _ in range(300):
            with closing(sqlite3.connect(app.config_dir / "shortlist.db")) as con, con:
                row = con.execute("SELECT status, error FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row and row[0] in ("done", "error"):
                assert row[0] == "done", row
                return
            time.sleep(0.2)
        raise AssertionError("the sync job never finished")

    def _pick(self, app: ShortlistApp, uid: int, tmdb_id: int, media_type: str, title: str, *, rating_key: int) -> None:
        """Declare one title in the same confirmed delivery from two days ago.

        The independent delivery record establishes membership; the run is only diagnostic history.
        Reusing one run and collection key per library keeps every seeded title in that delivery.
        """
        from sqlalchemy.orm import Session

        from shortlist.server.db.models import Delivery, PickRow, Run, User
        from shortlist.server.db.session import make_engine
        from shortlist.server.services.watch_events import RowMembership
        from tests.watch_fixtures import personal_delivery

        delivered = datetime.now(UTC) - timedelta(days=2)
        library = "2" if media_type == "show" else "1"
        engine = make_engine(app.config_dir)
        try:
            with Session(engine) as session:
                user = session.get(User, uid)
                run = session.query(Run).order_by(Run.id.desc()).first()
                if run is None:
                    run = Run(trigger="schedule", started_at=delivered, finished_at=delivered, status="ok")
                    session.add(run)
                    session.flush()
                if session.get(Delivery, ("picked", user.slug, library)) is None:
                    session.add(
                        Delivery(
                            collection_slug="picked",
                            user_slug=user.slug,
                            library_key=library,
                            rating_key=900 + int(library),
                            title="Picked for You",
                            updated_at=delivered,
                        )
                    )
                session.add(
                    PickRow(
                        run_id=run.id,
                        user_id=uid,
                        tmdb_id=tmdb_id,
                        media_type=media_type,
                        rating_key=rating_key,
                        rank=1,
                        collection_slug="picked",
                        section_key=library,
                        library="TV Shows" if media_type == "show" else "Movies",
                        title=title,
                        sources="tmdb",
                        created_at=delivered,
                    )
                )
                personal_delivery(session, run.id, user_id=uid, library=library)
                assert RowMembership(session).visible_rows(user, {(tmdb_id, media_type)}, datetime.now(UTC)) == [
                    "picked"
                ]
                session.commit()
        finally:
            engine.dispose()

    def _stamps(self, app: ShortlistApp, title: str) -> tuple:
        with closing(sqlite3.connect(app.config_dir / "shortlist.db")) as con, con:
            return con.execute("SELECT watched_at, finished_at FROM picks WHERE title = ?", (title,)).fetchone()

    def test_a_finished_series_and_a_part_watched_one_land_in_different_columns(
        self, page: Page, app: ShortlistApp, reset_fake_plex
    ):
        """The distinction, end to end. Both shows are 'watched' as far as Plex's own flag goes —
        `unwatched=0` returns a series from its first episode — so only the episode counts separate
        them, and only this test drives the code that reads them."""
        state = reset_fake_plex
        sarah = state.users[201]
        # Show 301 = tmdb 7001, show 302 = tmdb 7002, both 10 episodes.
        state.history.append(FakeHistoryEntry(account_id=sarah.id, rating_key=301, viewed_at=int(time.time())))
        state.history.append(FakeHistoryEntry(account_id=sarah.id, rating_key=302, viewed_at=int(time.time())))
        state.watch_episodes(sarah.id, 302, 2)  # two episodes in, 8 to go

        with closing(sqlite3.connect(app.config_dir / "shortlist.db")) as con, con:
            uid = con.execute("SELECT id FROM users WHERE username = 'sarah'").fetchone()[0]
        self._pick(app, uid, 7001, "show", "Seen out", rating_key=301)
        self._pick(app, uid, 7002, "show", "Two episodes in", rating_key=302)

        self._sync(app)

        seen_out = self._stamps(app, "Seen out")
        partial = self._stamps(app, "Two episodes in")

        assert seen_out[0] is not None, "a finished series must be credited as watched"
        assert seen_out[1] is not None, "a finished series must be stamped finished"
        assert partial[0] is not None, "2 of 10 episodes IS a watch — Plex says so and so do we"
        assert partial[1] is None, "2 of 10 episodes is NOT finished — this is the whole feature"

    def test_a_watched_film_gets_both_columns_from_the_same_event(self, page: Page, app: ShortlistApp, reset_fake_plex):
        state = reset_fake_plex
        sarah = state.users[201]
        state.history.append(FakeHistoryEntry(account_id=sarah.id, rating_key=101, viewed_at=int(time.time())))

        with closing(sqlite3.connect(app.config_dir / "shortlist.db")) as con, con:
            uid = con.execute("SELECT id FROM users WHERE username = 'sarah'").fetchone()[0]
        self._pick(app, uid, 9001, "movie", "A film", rating_key=101)

        self._sync(app)

        watched, finished = self._stamps(app, "A film")
        assert watched is not None and finished is not None
        assert watched == finished, "a film has no middle state — one event, both columns"


class TestTheSplitBarsAreHonest:
    def test_no_finished_segment_is_wider_than_the_bar_it_sits_in(self, page: Page, app: ShortlistApp):
        """A segment overflowing its track is what a windowing bug looks like on screen: the numbers
        read as nonsense ("0 watched · 1 finished") and the bar silently clips instead of erroring."""
        seed_outcomes(app)
        page.goto("/")
        expect(watched_count(page)).to_be_visible(timeout=20_000)

        # Every split track on the page: children must fit inside their parent. The count is
        # asserted first so the overflow check below can never pass by measuring nothing.
        assert page.evaluate("() => document.querySelectorAll('[data-testid=split-bar]').length") > 0, (
            "no split track rendered at this viewport — the assertion below would be vacuous"
        )
        overflows = page.evaluate(
            """() => {
                const bad = [];
                for (const track of document.querySelectorAll('[data-testid=split-bar]')) {
                    const inner = [...track.children].reduce((s, c) => s + c.getBoundingClientRect().width, 0);
                    const outer = track.getBoundingClientRect().width;
                    if (outer > 0 && inner > outer + 1) bad.push({inner, outer, html: track.outerHTML.slice(0, 120)});
                }
                return bad;
            }"""
        )
        assert not overflows, overflows

    def test_no_trend_column_has_a_finished_segment_taller_than_itself(self, page: Page, app: ShortlistApp):
        """`seed_outcomes` alone puts every watch in ONE week, and the chart collapses to a single
        number below three weeks — so this assertion used to run against zero columns and could not
        fail. Spread the watches across four weeks, then refuse to pass if nothing rendered."""
        seed_outcomes(app)
        now = datetime.now(UTC)
        with closing(sqlite3.connect(app.config_dir / "shortlist.db")) as con, con:
            uid = con.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()[0]
            for n, weeks_back in enumerate((2, 3, 4, 5)):
                when = now - timedelta(weeks=weeks_back)
                con.execute(
                    "INSERT INTO picks (user_id, tmdb_id, media_type, rating_key, rank, collection_slug, "
                    "section_key, library, title, reason, sources, affinity, created_at, watched_at, finished_at) "
                    "VALUES (?,?, 'movie', ?, 1, 'picked', '1', 'Movies', ?, '', 'tmdb', 1.0, ?, ?, ?)",
                    (
                        uid,
                        7100 + n,
                        7100 + n,
                        f"Week {n}",
                        (when - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S"),
                        when.strftime("%Y-%m-%d %H:%M:%S"),
                        when.strftime("%Y-%m-%d %H:%M:%S"),
                    ),
                )
            con.commit()

        page.goto("/")
        expect(watched_count(page)).to_be_visible(timeout=20_000)
        expect(page.locator('[data-testid="trend-week"]').first).to_be_visible()
        hold_still(page)
        assert page.locator('[data-testid="trend-week"]').count() >= 3, (
            "the chart collapsed to its under-three-weeks form, so the check below measures nothing"
        )

        overflows = page.evaluate(
            """() => {
                const bad = [];
                for (const col of document.querySelectorAll('[data-testid="trend-week"]')) {
                    const inner = [...col.children].reduce((s, c) => s + c.getBoundingClientRect().height, 0);
                    const outer = col.getBoundingClientRect().height;
                    if (outer > 0 && inner > outer + 1) bad.push({inner, outer});
                }
                return bad;
            }"""
        )
        assert not overflows, overflows


class TestItStillFitsAPhone:
    def test_the_dashboard_does_not_scroll_sideways_with_both_counts(self, page: Page, app: ShortlistApp):
        """The per-row line was already the tightest thing on this page (the mobile audit measures it
        overflowing at 320px). Adding "· N finished" to it is exactly the change that could push the
        390px floor over, and that is invisible on a laptop."""
        seed_outcomes(app)
        page.set_viewport_size(PHONE)
        page.goto("/")
        expect(watched_count(page)).to_be_visible(timeout=20_000)
        hold_still(page)

        widths = page.evaluate(
            """() => {
                const doc = document.documentElement;
                const offenders = [];
                for (const el of document.querySelectorAll('body *')) {
                    const r = el.getBoundingClientRect();
                    if (r.width > 0 && r.right > doc.clientWidth + 1) {
                        offenders.push({
                            tag: el.tagName,
                            cls: (el.className || '').toString().slice(0, 70),
                            text: el.textContent.trim().slice(0, 45),
                            right: Math.round(r.right),
                        });
                    }
                }
                return {scroll: doc.scrollWidth, client: doc.clientWidth, offenders: offenders.slice(0, 5)};
            }"""
        )
        assert widths["scroll"] <= widths["client"] + 1, (
            f"the dashboard scrolls sideways at {PHONE['width']}px: "
            f"content is {widths['scroll']}px in a {widths['client']}px viewport. "
            f"Offenders: {widths['offenders']}"
        )

    def test_the_by_row_line_fits_its_card_on_a_narrow_laptop(self, page: Page, app: ShortlistApp):
        """1024px is where this broke, and neither 390 nor 1440 could see it.

        The two breakdown cards go side by side from `lg` (1024), so each is ~400px — and the By-row
        line is the widest thing on the page (name + library badge + two counts + bar). With the bar
        shown from `sm` it overflowed its own card and clipped off-screen. Found by screenshot, not
        by assertion, which is why this test now exists at this exact width.
        """
        seed_outcomes(app)
        page.set_viewport_size({"width": 1024, "height": 1000})
        page.goto("/")
        expect(page.get_by_text("By row", exact=True)).to_be_visible(timeout=20_000)
        hold_still(page)

        overflow = page.evaluate(
            """() => {
                const heading = [...document.querySelectorAll('*')]
                    .find(e => e.textContent.trim() === 'By row' && e.children.length === 0);
                const card = heading.closest('div.rounded-xl, div.rounded-lg, section') || heading.parentElement;
                const box = card.getBoundingClientRect();
                const bad = [];
                for (const el of card.querySelectorAll('*')) {
                    const r = el.getBoundingClientRect();
                    if (r.width > 0 && r.right > box.right + 1) {
                        bad.push({text: el.textContent.slice(0, 40), right: r.right, cardRight: box.right});
                    }
                }
                return bad;
            }"""
        )
        assert not overflow, f"By row content spills out of its card at 1024px: {overflow[:3]}"

        widths = page.evaluate(
            "() => ({scroll: document.documentElement.scrollWidth, client: document.documentElement.clientWidth})"
        )
        assert widths["scroll"] <= widths["client"] + 1, widths

    def test_the_verdict_does_not_overflow_on_a_phone(self, page: Page, app: ShortlistApp):
        """The counts and the two rates stack on a phone rather than squeezing into one row.

        Was written against the five stat tiles and their `div.rounded-lg` wrapper; it now measures
        the card that replaced them, by test id. Same property, and it is the property that matters:
        a headline you cannot read is not a headline."""
        seed_outcomes(app)
        page.set_viewport_size(PHONE)
        page.goto("/")
        expect(verdict(page)).to_be_visible(timeout=20_000)

        overflow = page.evaluate(
            """() => {
                const card = document.querySelector('[data-testid="verdict"]');
                const r = card.getBoundingClientRect();
                const n = document.querySelector('[data-testid="verdict-watched"]').getBoundingClientRect();
                return {
                    right: r.right,
                    width: r.width,
                    numberRight: n.right,
                    viewport: document.documentElement.clientWidth,
                };
            }"""
        )
        assert overflow["right"] <= overflow["viewport"] + 1, overflow
        assert overflow["numberRight"] <= overflow["viewport"] + 1, overflow
        assert overflow["width"] > 200, f"the verdict squeezed to {overflow['width']}px"
