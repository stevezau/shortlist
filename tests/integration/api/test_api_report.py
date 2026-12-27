"""API contract tests: the dashboard report, its sync button and the deleted rows' history."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import Collection, Run, RunSharedRow, RunUser, SharedRowWatch, User
from shortlist.server.services.report_cache import invalidate_report_cache
from shortlist.server.services.report_service import HIT_WINDOW_DAYS
from tests.integration.api.api_runs_support import add_run, pick_row

REPORT_KEYS = {
    "window",
    "window_days",
    "since",
    "first_pick",
    "overall",
    "watch_sync",
    "coverage",
    "runs",
    "requests",
    "ever_watched",
    "trend_unit",
    "trend",
    "per_user",
    "per_row",
    "top_titles",
    "recent",
}


async def _noop_async(*_args, **_kwargs) -> None:
    """Stands in for the real watch sync, which would reach Plex."""


def seed_picks(client: TestClient, specs: list[tuple[int, int, int | None]]) -> int:
    """Seed picks as (tmdb_id, delivered_days_ago, watched_days_ago|None). Returns the user id."""
    with client.app.state.sessions() as session:
        uid = session.query(User).order_by(User.id).first().id
        run = add_run(session)
        now = datetime.now(UTC)
        session.add_all(
            [
                pick_row(
                    run,
                    uid,
                    tmdb_id,
                    collection_slug="picked",
                    created_at=now - timedelta(days=delivered_ago),
                    watched_at=None if watched_ago is None else now - timedelta(days=watched_ago),
                )
                for tmdb_id, delivered_ago, watched_ago in specs
            ]
        )
        session.commit()
    # Seeding bypasses the hooks that drop the report cache, so a report read earlier would be served stale.
    invalidate_report_cache()
    return uid


class TestReportApi:
    def test_effectiveness_report_counts_hits(self, client: TestClient):

        with client.app.state.sessions() as session:
            uid = session.query(User).order_by(User.id).first().id
            run = add_run(session)
            now = datetime.now(UTC)
            session.add_all(
                [
                    pick_row(run, uid, 1, collection_slug="picked", title="A", watched_at=now),
                    pick_row(run, uid, 2, rank=2, collection_slug="picked", title="B", watched_at=now),
                    pick_row(run, uid, 3, rank=3, collection_slug="picked", title="C"),
                ]
            )
            session.commit()

        body = client.get("/api/report").json()
        assert body["window"] == "30"  # the default window
        assert body["overall"]["delivered"] == 3
        assert body["overall"]["watched"] == 2
        assert body["per_row"][0]["slug"] == "picked" and body["per_row"][0]["watched"] == 2
        assert any(u["watched"] == 2 for u in body["per_user"])
        assert len(body["recent"]) == 2 and body["recent"][0]["row"]
        assert body["coverage"]["users_with_picks"] == 1
        assert body["coverage"]["users_watched"] == 1
        assert {t["title"] for t in body["top_titles"]} == {"A", "B"}  # the two watched titles
        assert body["runs"]["total"] >= 1
        # Delivered seconds ago, so nothing has had its 30 days — a rate here would be a lie.
        assert body["overall"]["landing"]["rate"] is None

    def test_report_payload_carries_every_key_the_dashboard_reads(self, client: TestClient):
        """The report is the largest shape this API returns and the dashboard reads nearly all of it,
        so a key the service stops returning is the likeliest way to blank out part of a page.
        Every level of it is pinned here — the top-level keys, each nested object, and one element of
        each list (which are empty, and therefore unassertable, until something has been watched)."""
        seed_picks(client, [(1, 2, 1), (2, 2, None)])

        body = client.get("/api/report?window=30").json()

        assert set(body) == REPORT_KEYS
        assert set(body["overall"]) == {
            "delivered",
            "watched",
            "watched_prev",
            "watched_delta",
            "finished",
            "bounced",
            "dropped",
            "avg_days_to_watch",
            "avg_days_to_watch_delta",
            "landing",
            "viewing_share",
        }
        # The dashboard's rate: of what people watched, how much their row was showing them.
        assert set(body["overall"]["viewing_share"]) == {"watched", "from_rows", "rate"}
        assert set(body["overall"]["landing"]) == {
            "delivered",
            "watched",
            "finished",
            "finished_rate",
            "rate",
            "cohort_from",
            "cohort_to",
            "matured_days",
        }
        # The LIVE listener is a separate mechanism from the scheduled sync and fails independently
        # of it — and it is the only source of a partial watch, so a dead socket costs the one signal
        # Plex's flag cannot give while every other number keeps looking healthy.
        assert set(body["watch_sync"]) == {"last", "next", "live_since", "live_down_since"}
        assert set(body["coverage"]) == {
            "users_enabled",
            "users_total",
            "users_with_picks",
            # Emitted, not derived: the UI cannot compute it from the two beside it, which count
            # differently-scoped populations.
            "users_idle",
            "users_watched",
            "users_watched_delta",
            "rows_enabled",
        }
        assert set(body["runs"]) == {
            "total",
            "in_window",
            "in_window_delta",
            "last_finished",
            "last_status",
            "errors_last",
        }
        assert set(body["requests"]) == {"sent", "pending", "watched_after_sent", "old_unwatched"}
        assert set(body["trend"][0]) == {"start", "watched", "finished"}
        assert set(body["per_user"][0]) == {
            # The address, not a display field: the dashboard links each name to that person's page,
            # and `slug` is not what `/users/:id` takes.
            "id",
            "username",
            "display_name",
            "slug",
            # False for someone disabled since; the dashboard tags them and leaves idle ones out.
            "enabled",
            "delivered",
            "watched",
            "finished",
        }
        assert set(body["per_row"][0]) == {
            "slug",
            "section_key",
            "library",
            "name",
            "deleted",
            "delivered",
            "watched",
            "finished",
        }
        # A title shown as a title: poster key, year and the first few watchers ride with the count.
        assert set(body["top_titles"][0]) == {
            "tmdb_id",
            "media_type",
            "title",
            "watchers",
            "rating_key",
            "year",
            "watcher_sample",
            "rows",
        }
        assert set(body["recent"][0]) == {
            # Null once someone has left the server: the watch stays on record, so the line still
            # renders — it just has nowhere to send you.
            "user_id",
            "username",
            "display_name",
            "title",
            "media_type",
            # For the poster and the look-up links.
            "tmdb_id",
            "rating_key",
            "year",
            "row",
            "library",
            "seed_title",
            "watched_at",
            # Whether they saw it OUT. `watched_at` is Plex's flag, which trips on a series' first
            # finished episode, so without this the feed reports "watched" for a show somebody
            # sampled one episode of — on the page that exists to report whether picks land.
            "finished_at",
        }
        # `all` is the branch with no previous period: the deltas and `since` go null, but not one
        # key may go missing with them.
        assert set(client.get("/api/report?window=all").json()) == REPORT_KEYS

    def test_report_window_excludes_what_falls_outside_it(self, client: TestClient):
        """The whole point of windowing: an old pick must stop dragging on today's numbers.

        Lifetime-cumulative was the bug — a pick can only ever be CREDITED within 30 days of
        delivery, but the old denominator kept it forever, so the figure measured install age.
        """
        seed_picks(
            client,
            [
                (1, 2, 1),  # delivered and watched inside every window
                (2, 200, 199),  # ancient: only "all" should see it
            ],
        )

        recent = client.get("/api/report?window=30").json()
        assert recent["overall"]["watched"] == 1
        assert recent["overall"]["delivered"] == 1

        lifetime = client.get("/api/report?window=all").json()
        assert lifetime["overall"]["watched"] == 2
        assert lifetime["overall"]["delivered"] == 2
        assert lifetime["window_days"] is None
        assert lifetime["overall"]["watched_delta"] is None  # "all" has no previous period

    def test_report_reports_the_oldest_pick_so_the_ui_can_explain_a_flat_selector(self, client: TestClient):
        """On a young install every window covers all the data, so 7/30/90/all return identical
        numbers and the selector looks broken. `first_pick` is what lets the UI say why."""
        empty = client.get("/api/report?window=30").json()
        assert empty["first_pick"] is None, "no picks yet — nothing to date the history from"

        seed_picks(client, [(1, 2, 1), (2, 200, 199)])

        report = client.get("/api/report?window=30").json()
        # The OLDEST pick, not the oldest one inside the window — the point is to compare the two.
        assert report["first_pick"] is not None
        assert report["first_pick"] < report["since"], "200 days old, so older than a 30-day window"

    def test_report_landing_rate_only_counts_picks_that_had_their_full_chance(self, client: TestClient):
        """The matured cohort. A pick delivered yesterday cannot have been 'watched within 30 days'
        yet, so counting it in the denominator drags the rate toward zero for no reason at all."""
        seed_picks(
            client,
            [
                (1, 40, 39),  # matured, watched  -> numerator + denominator
                (2, 40, None),  # matured, unwatched -> denominator only
                (3, 1, None),  # too young to judge -> neither
                (4, 1, None),
                (5, 1, None),
            ],
        )

        landing = client.get("/api/report?window=90").json()["overall"]["landing"]
        assert landing["delivered"] == 2, "the three young picks must not be in the denominator"
        assert landing["watched"] == 1
        assert landing["rate"] == 0.5
        assert landing["matured_days"] == 30

    def test_report_compares_against_the_previous_equal_period(self, client: TestClient):
        seed_picks(
            client,
            [
                (1, 3, 3),  # this window
                (2, 4, 4),  # this window
                (3, 40, 40),  # the previous 30 days
                # Delivered before the previous window even opens (which is 60 days back for a
                # 30-day report), so that window is one Shortlist was fully installed for. Without
                # it the earliest pick lands 40 days ago, the previous period is only two thirds
                # covered, and the report correctly refuses to call the shortfall a comparison —
                # see `TestADeltaNeedsAPreviousPeriodToCompareAgainst`. That refusal is the feature;
                # this test is about the arithmetic once there IS something to compare.
                (4, 70, None),
            ],
        )

        overall = client.get("/api/report?window=30").json()["overall"]
        assert overall["watched"] == 2
        assert overall["watched_prev"] == 1
        assert overall["watched_delta"] == 1

    def test_report_breakdowns_rank_by_what_was_watched_not_by_rate(self, client: TestClient):
        """`1/31` used to outrank `3/103` — one data point beating three times the evidence, because
        3.2% > 2.9%. Counts, sorted by watched, is what the list is actually for."""

        with client.app.state.sessions() as session:
            users = session.query(User).order_by(User.id).limit(2).all()
            assert len(users) == 2, "this test needs two users on the roster"
            small, big = users[0].id, users[1].id
            run = add_run(session)
            now = datetime.now(UTC)

            def pick(uid, tmdb_id, watched):
                return pick_row(
                    run,
                    uid,
                    tmdb_id,
                    collection_slug="picked",
                    created_at=now - timedelta(days=1),
                    watched_at=now if watched else None,
                )

            # small: 1 of 4 watched (25%). big: 3 of 30 watched (10%) — but three real watches.
            session.add_all([pick(small, 1, True)] + [pick(small, i, False) for i in range(2, 5)])
            session.add_all([pick(big, 100 + i, i < 3) for i in range(30)])
            session.commit()

        per_user = client.get("/api/report?window=30").json()["per_user"]
        assert per_user[0]["watched"] == 3, "the person who watched most comes first"
        assert "hit_rate" not in per_user[0], "no per-person rate: at these sample sizes it is noise"

    def test_report_does_not_credit_a_request_watched_before_it_was_sent(self, client: TestClient):
        """`watched_after_sent` was a plain set intersection with no ordering check, so a title
        watched, then deleted from the library, then re-requested, counted as a request that paid off."""
        from shortlist.server.db.models import RequestCandidate

        with client.app.state.sessions() as session:
            uid = session.query(User).order_by(User.id).first().id
            run = add_run(session)
            now = datetime.now(UTC)
            session.add_all(
                [
                    # Watched ten days ago...
                    pick_row(
                        run,
                        uid,
                        77,
                        collection_slug="picked",
                        title="Watched First",
                        created_at=now - timedelta(days=12),
                        watched_at=now - timedelta(days=10),
                    ),
                    pick_row(
                        run,
                        uid,
                        88,
                        rank=2,
                        collection_slug="picked",
                        title="Watched After",
                        created_at=now - timedelta(days=12),
                        watched_at=now - timedelta(days=1),
                    ),
                ]
            )
            # ...but only requested five days ago, i.e. AFTER the watch. Not a request that paid off.
            session.add(
                RequestCandidate(
                    tmdb_id=77,
                    media_type="movie",
                    title="Watched First",
                    status="sent",
                    updated_at=now - timedelta(days=5),
                )
            )
            # Requested first, watched after — this one genuinely paid off.
            session.add(
                RequestCandidate(
                    tmdb_id=88,
                    media_type="movie",
                    title="Watched After",
                    status="sent",
                    updated_at=now - timedelta(days=5),
                )
            )
            session.commit()

        requests = client.get("/api/report?window=30").json()["requests"]
        assert requests["sent"] == 2
        assert requests["watched_after_sent"] == 1

    def test_a_request_watched_from_a_shared_row_still_counts_as_paid_off(self, client: TestClient):
        """A shared row writes NO pick rows, so a title requested for the server and then watched off
        the shared row credited nothing here — the one figure that answers "was asking for this worth
        it" could not see the row most of the server actually watches from."""
        from shortlist.server.db.models import RequestCandidate

        with client.app.state.sessions() as session:
            uid = session.query(User).order_by(User.id).first().id
            now = datetime.now(UTC)
            session.add(
                RequestCandidate(
                    tmdb_id=4242,
                    media_type="movie",
                    title="Only On The Shared Row",
                    status="sent",
                    sent_at=now - timedelta(days=5),
                )
            )
            # Watched AFTER it was sent, and only ever from the shared row — no PickRow exists.
            session.add(
                SharedRowWatch(
                    user_id=uid,
                    collection_slug="staff",
                    tmdb_id=4242,
                    media_type="movie",
                    title="Only On The Shared Row",
                    watched_at=now - timedelta(days=1),
                )
            )
            session.commit()

        requests = client.get("/api/report?window=30").json()["requests"]
        assert requests["sent"] == 1
        assert requests["watched_after_sent"] == 1, "a shared-row watch is still a watch"

    def test_a_title_watched_before_AND_after_the_request_still_counts(self, client: TestClient):
        """Merging the personal and shared watch times takes the LATEST of the two, not the earliest.

        The question is "did asking for this lead to a watch", so any watch after the send answers
        yes. Someone who saw it once before it was requested and again after — the ordinary case for
        a title deleted and re-requested — is a request that paid off. Taking the earliest instead
        reports the pre-request viewing and scores it zero. Only a title watched twice tells the two
        apart.
        """
        from shortlist.server.db.models import RequestCandidate

        with client.app.state.sessions() as session:
            uid = session.query(User).order_by(User.id).first().id
            run = add_run(session)
            now = datetime.now(UTC)
            # Watched on a personal row BEFORE the request...
            session.add(
                pick_row(
                    run,
                    uid,
                    6161,
                    collection_slug="picked",
                    title="Seen It Twice",
                    created_at=now - timedelta(days=20),
                    watched_at=now - timedelta(days=15),
                )
            )
            # ...requested ten days ago...
            session.add(
                RequestCandidate(
                    tmdb_id=6161,
                    media_type="movie",
                    title="Seen It Twice",
                    status="sent",
                    sent_at=now - timedelta(days=10),
                )
            )
            # ...and watched again off the shared row AFTER it arrived.
            session.add(
                SharedRowWatch(
                    user_id=uid,
                    collection_slug="staff",
                    tmdb_id=6161,
                    media_type="movie",
                    title="Seen It Twice",
                    watched_at=now - timedelta(days=1),
                )
            )
            session.commit()

        requests = client.get("/api/report?window=30").json()["requests"]
        assert requests["watched_after_sent"] == 1, "the later watch is the one that answers the question"

    def test_report_uses_the_real_send_time_not_a_timestamp_that_drifts(self, client: TestClient):
        """`updated_at` has `onupdate`, so clearing an old title from the Sent log bumped it and pulled
        a months-old request into a recent window. `sent_at` is stamped once and cannot drift."""
        from shortlist.server.db.models import RequestCandidate

        with client.app.state.sessions() as session:
            uid = session.query(User).order_by(User.id).first().id
            run = add_run(session)
            now = datetime.now(UTC)
            session.add(
                pick_row(
                    run,
                    uid,
                    55,
                    collection_slug="picked",
                    title="Watched Before The Send",
                    created_at=now - timedelta(days=200),
                    watched_at=now - timedelta(days=190),
                )
            )
            # Sent long ago, then TOUCHED recently (hidden from the Sent log) — `updated_at` is now
            # inside the window while the real send is not.
            session.add(
                RequestCandidate(
                    tmdb_id=55,
                    media_type="movie",
                    title="Watched Before The Send",
                    status="sent",
                    sent_at=now - timedelta(days=180),
                    updated_at=now - timedelta(days=1),
                )
            )
            session.commit()

        requests = client.get("/api/report?window=30").json()["requests"]
        assert requests["sent"] == 0, "a request sent 180 days ago is not a send in the last 30"
        assert requests["watched_after_sent"] == 0

    @pytest.mark.parametrize(("window", "old_unwatched"), [("30", 1), ("all", 2)])
    def test_only_a_request_old_enough_to_judge_counts_as_unwatched(
        self, client: TestClient, window: str, old_unwatched: int
    ):
        """A title sent this morning has had no chance to arrive, let alone be watched. The judged group is
        the window shifted back by HIT_WINDOW_DAYS, as the landing rate's is."""
        from shortlist.server.db.models import RequestCandidate

        now = datetime.now(UTC)
        with client.app.state.sessions() as session:
            for tmdb_id, days_ago in ((1, 0), (2, HIT_WINDOW_DAYS + 10), (3, 2 * HIT_WINDOW_DAYS + 40)):
                session.add(
                    RequestCandidate(
                        tmdb_id=tmdb_id,
                        media_type="movie",
                        title=f"Title {tmdb_id}",
                        status="sent",
                        sent_at=now - timedelta(days=days_ago),
                    )
                )
            session.commit()

        requests = client.get(f"/api/report?window={window}").json()["requests"]

        assert requests["old_unwatched"] == old_unwatched

    def test_report_still_reads_a_request_sent_before_sent_at_existed(self, client: TestClient):
        """Back-compat: rows written before the column fall back to `updated_at`, which is exactly the
        behaviour they already had — no backfill, nothing silently dropped."""
        from shortlist.server.db.models import RequestCandidate

        with client.app.state.sessions() as session:
            uid = session.query(User).order_by(User.id).first().id
            run = add_run(session)
            now = datetime.now(UTC)
            session.add(
                pick_row(
                    run,
                    uid,
                    66,
                    collection_slug="picked",
                    title="Legacy Sent",
                    created_at=now - timedelta(days=20),
                    watched_at=now - timedelta(days=2),
                )
            )
            session.add(
                RequestCandidate(
                    tmdb_id=66,
                    media_type="movie",
                    title="Legacy Sent",
                    status="sent",
                    sent_at=None,  # predates the column
                    updated_at=now - timedelta(days=10),
                )
            )
            session.commit()

        requests = client.get("/api/report?window=30").json()["requests"]
        assert requests["sent"] == 1
        assert requests["watched_after_sent"] == 1

    def test_report_falls_back_to_the_default_window_on_a_bogus_value(self, client: TestClient):
        """`window` comes straight off the query string and the response model is a closed set of values, so
        `report_service.effectiveness` must normalise anything it does not know."""
        body = client.get("/api/report?window=nonsense").json()
        assert body["window"] == "30"

    def test_report_splits_a_multi_library_row_per_library(self, client: TestClient):
        """A row targeting >1 library is one Plex collection PER library, so the report tracks each
        library as its own line — with its own hit rate and the library's own {library_name} name."""

        with client.app.state.sessions() as session:
            uid = session.query(User).filter_by(slug="sarah").first().id
            run = add_run(session)
            now = datetime.now(UTC)
            session.add_all(
                [
                    # The "picked" row delivered a movie into Movies (watched) and a show into TV (not).
                    pick_row(
                        run,
                        uid,
                        1,
                        collection_slug="picked",
                        section_key="10",
                        library="Movies",
                        title="Dune",
                        watched_at=now,
                    ),
                    pick_row(
                        run,
                        uid,
                        2,
                        media_type="show",
                        collection_slug="picked",
                        section_key="20",
                        library="TV",
                        title="Shogun",
                    ),
                ]
            )
            session.commit()

        body = client.get("/api/report").json()
        by_library = {r["library"]: r for r in body["per_row"]}
        assert by_library["Movies"]["delivered"] == 1 and by_library["Movies"]["watched"] == 1
        assert by_library["TV"]["delivered"] == 1 and by_library["TV"]["watched"] == 0
        # The {library_name} template renders each library's own name.
        assert by_library["Movies"]["name"] == "✨ Movies Picked for You"
        assert by_library["TV"]["name"] == "✨ TV Picked for You"
        # Overall still dedupes to distinct (user, title): two titles, one watched — not skewed by the split.
        assert body["overall"]["delivered"] == 2 and body["overall"]["watched"] == 1

    def test_report_names_a_deleted_rows_history_by_slug_not_the_default_rows_name(self, client: TestClient):
        """Deleting a row keeps its picks, and those picks must not borrow the DEFAULT row's name.

        Regression: `row_label` fell back to the default template for ANY unknown slug, so every
        deleted row rendered "✨ Movies Picked for You" — the dashboard listed the default row over
        and over with wildly different counts and no way to tell which line was which.
        """

        with client.app.state.sessions() as session:
            uid = session.query(User).filter_by(slug="sarah").first().id
            run = add_run(session)
            session.add_all(
                [
                    # The live default row.
                    pick_row(run, uid, 1, collection_slug="picked", section_key="10", library="Movies", title="Dune"),
                    # A row the owner deleted; its history stays, but the row is gone.
                    pick_row(
                        run, uid, 2, collection_slug="date-night", section_key="10", library="Movies", title="Arrival"
                    ),
                ]
            )
            session.commit()

        per_row = client.get("/api/report").json()["per_row"]
        by_slug = {r["slug"]: r for r in per_row}
        assert by_slug["picked"]["name"] == "✨ Movies Picked for You"
        assert by_slug["picked"]["deleted"] is False
        # The deleted row keeps its own identity instead of impersonating the default row.
        assert by_slug["date-night"]["name"] == "date-night"
        assert by_slug["date-night"]["deleted"] is True
        # Which is the whole point: no two lines in the same library share a name.
        names = [(r["name"], r["library"]) for r in per_row]
        assert len(names) == len(set(names))

    def test_report_tracks_a_title_moving_rows_and_a_second_watcher(self, client: TestClient):
        """The full lifecycle: a title watched in one row, later moved to another row (no re-credit,
        the watch predates it), then watched by a DIFFERENT person in that other row. Overall must not
        double-count; each row is credited only for the watches that happened while the title was in it."""

        with client.app.state.sessions() as session:
            x = session.query(User).filter_by(slug="sarah").first().id
            y = session.query(User).filter_by(slug="mike").first().id
            run = add_run(session)
            now = datetime.now(UTC)
            session.add_all(
                [
                    # X got Dune in row A and watched it there.
                    pick_row(
                        run,
                        x,
                        1,
                        collection_slug="rowA",
                        section_key="10",
                        library="Movies",
                        title="Dune",
                        watched_at=now,
                    ),
                    # Dune later moved to row B for X — but X already watched it, so row B gets no credit.
                    pick_row(run, x, 1, collection_slug="rowB", section_key="10", library="Movies", title="Dune"),
                    # Y got Dune in row B and watched it there.
                    pick_row(
                        run,
                        y,
                        1,
                        collection_slug="rowB",
                        section_key="10",
                        library="Movies",
                        title="Dune",
                        watched_at=now,
                    ),
                ]
            )
            session.commit()

        body = client.get("/api/report").json()
        # Distinct (user, title): (X, Dune) + (Y, Dune) = 2 delivered; both watched = 2. The move is not
        # a third recommendation.
        assert body["overall"]["delivered"] == 2 and body["overall"]["watched"] == 2
        by_slug = {r["slug"]: r for r in body["per_row"]}
        assert by_slug["rowA"]["delivered"] == 1 and by_slug["rowA"]["watched"] == 1  # X only
        # Row B holds both people's copies; only Y's was watched while the title lived there.
        assert by_slug["rowB"]["delivered"] == 2 and by_slug["rowB"]["watched"] == 1

    def test_recent_feed_shows_one_line_per_watch_not_per_delivery(self, client: TestClient):
        """A title re-recommended nightly has one pick row PER RUN, and the watch-sync stamps the same
        watched_at on every one of them. The feed must still show that watch ONCE — the dashboard was
        listing "Jarrah watched Beckham · 40m ago" five times, once per delivery."""

        with client.app.state.sessions() as session:
            uid = session.query(User).filter_by(slug="sarah").first().id
            run = add_run(session)
            now = datetime.now(UTC)
            session.add_all(
                [
                    # Three nightly deliveries of Beckham, all crediting the one watch...
                    *(
                        pick_row(
                            run,
                            uid,
                            1,
                            media_type="show",
                            collection_slug="picked",
                            section_key="20",
                            library="TV",
                            title="Beckham",
                            created_at=now - timedelta(days=n),
                            watched_at=now - timedelta(minutes=40),
                        )
                        for n in (3, 2, 1)
                    ),
                    # ...and a second, genuinely different title, which must still get its own line.
                    pick_row(
                        run,
                        uid,
                        2,
                        collection_slug="picked",
                        section_key="10",
                        library="Movies",
                        title="Day & Night",
                        watched_at=now - timedelta(days=1),
                    ),
                ]
            )
            session.commit()

        recent = client.get("/api/report").json()["recent"]
        assert [(w["title"], w["row"]) for w in recent] == [
            ("Beckham", "✨ TV Picked for You"),
            ("Day & Night", "✨ Movies Picked for You"),
        ]
        # The line carries the time of the watch, not of any one delivery.
        assert recent[0]["watched_at"].startswith((now - timedelta(minutes=40)).strftime("%Y-%m-%dT%H:%M"))

    def test_a_recent_watch_carries_the_name_its_row_had_for_that_person(self, client: TestClient):
        """Two people's copies of one "Movies Like…" row are named after different watches, and each keeps their own.
        A run with no record of the row falls back to the label that stands for everyone."""

        def entry(library_key: str, title: str) -> dict:
            return {"row_slug": "because", "library_key": library_key, "row_title": title, "picks": []}

        now = datetime.now(UTC)
        with client.app.state.sessions() as session:
            sarah, mike = (session.query(User).filter_by(slug=slug).one().id for slug in ("sarah", "mike"))
            session.add(
                Collection(slug="because", name="Because", name_template="Because of {top_seed}", build="per_person")
            )
            run, unrecorded = add_run(session), add_run(session)
            session.add_all(
                [
                    RunUser(
                        run_id=run.id, user_id=sarah, breakdown=[entry("20", "TV Like Dark"), entry("10", "Like Dune")]
                    ),
                    RunUser(run_id=run.id, user_id=mike, breakdown=[entry("10", "Like Heat")]),
                    *(
                        pick_row(
                            of_run,
                            uid,
                            tmdb_id,
                            collection_slug="because",
                            section_key="10",
                            library="Movies",
                            watched_at=now - timedelta(minutes=tmdb_id),
                        )
                        for of_run, uid, tmdb_id in ((run, sarah, 1), (run, mike, 2), (unrecorded, mike, 3))
                    ),
                ]
            )
            session.commit()

        recent = client.get("/api/report").json()["recent"]
        assert [(w["user_id"], w["title"], w["row"]) for w in recent] == [
            (sarah, "T1", "Like Dune"),
            (mike, "T2", "Like Heat"),
            (mike, "T3", "Because of…"),
        ]

    def test_a_recent_watch_from_a_seasonal_row_names_the_season_it_was_watched_in(self, client: TestClient):
        """The row has since moved on to New Year, and a dry run for it wrote nothing anyone could watch."""

        def built(run: Run, title: str, tmdb_id: int, days_ago: float) -> RunSharedRow:
            pick = {"tmdb_id": tmdb_id, "media_type": "movie", "title": f"T{tmdb_id}"}
            entries = [
                {"row_slug": "seasonal", "library_key": "20", "row_title": "Wrong library", "picks": []},
                {"row_slug": "seasonal", "library_key": "10", "row_title": title, "picks": [pick]},
            ]
            return RunSharedRow(
                run_id=run.id,
                collection_slug="seasonal",
                status="ok",
                breakdown=entries,
                delivered_at=now - timedelta(days=days_ago),
            )

        now = datetime.now(UTC)
        with client.app.state.sessions() as session:
            uid = session.query(User).filter_by(slug="sarah").one().id
            session.add(Collection(slug="seasonal", name="Seasonal", name_template="{season} Movies", build="shared"))
            christmas = add_run(session, started_at=now - timedelta(days=5))
            dry = add_run(session, started_at=now - timedelta(days=4), dry_run=True)
            idle = add_run(session, started_at=now - timedelta(days=3))
            # Under way when T1 was watched, but it had not rebuilt the row yet.
            new_year = add_run(session, started_at=now - timedelta(days=2, hours=1))
            session.add_all(
                [
                    built(christmas, "Christmas Movies", 1, 5),
                    built(dry, "Halloween Movies", 1, 4),
                    RunSharedRow(run_id=idle.id, collection_slug="seasonal", status="skipped", breakdown=[]),
                    built(new_year, "New Year Movies", 1, 1),
                    *(
                        SharedRowWatch(
                            user_id=uid,
                            collection_slug="seasonal",
                            tmdb_id=tmdb_id,
                            media_type="movie",
                            title=f"T{tmdb_id}",
                            watched_at=now - timedelta(days=2, minutes=tmdb_id),
                        )
                        for tmdb_id in (1, 2)
                    ),
                ]
            )
            session.commit()

        recent = client.get("/api/report").json()["recent"]
        # T2 is on no recorded night of the row, so it keeps the label.
        assert [(w["title"], w["row"]) for w in recent] == [("T1", "Christmas Movies"), ("T2", "Seasonal Movies")]

    def test_report_sync_queues_a_real_job_so_the_ui_can_see_it(self, client: TestClient, monkeypatch):
        """The dashboard's "sync now" button. It returns immediately (202) — the sync fetches history
        for every user, so it cannot be awaited on the request.

        It must leave a `jobs` ROW behind. It used to call `sync_watched_background()` directly, which
        did the work but recorded nothing: no toast, nothing in the header's activity popover, nothing
        in Jobs -> Activity. The Jobs page only seemed to show it because its progress bar listens to
        the SSE stream instead. Asserting on the row is what stops that divergence coming back.
        """
        from shortlist.server.db.models import Job

        monkeypatch.setattr(client.app.state.run_service, "sync_watched", _noop_async, raising=False)

        r = client.post("/api/report/sync")

        assert r.status_code == 202
        assert r.json()["started"] is True
        with client.app.state.sessions() as session:
            queued = session.query(Job).filter(Job.kind == "sync.history").all()
        assert len(queued) == 1, "the dashboard button must go through the job queue like every other"
        assert r.json()["job_id"] == queued[0].id

    def test_deleted_rows_lists_orphaned_history_and_says_what_clearing_it_removed(self, client: TestClient):
        """Both endpoints of the one destructive action on the dashboard, and both branches of the
        DELETE: nothing eligible (naming a row that still exists) and something eligible."""
        from shortlist.server.db.models import PickRow

        with client.app.state.sessions() as session:
            uid = session.query(User).order_by(User.id).first().id
            run = add_run(session)
            for tmdb_id, slug in ((1, "picked"), (2, "date-night"), (3, "date-night")):
                session.add(pick_row(run, uid, tmdb_id, collection_slug=slug))
            session.commit()

        listed = client.get("/api/report/deleted-rows").json()
        assert [r["slug"] for r in listed] == ["date-night"]  # "picked" still exists
        assert set(listed[0]) == {"slug", "picks", "first_seen", "last_seen"}
        assert listed[0]["picks"] == 2

        # A live row's slug is not eligible, and refusing still answers in full rather than 404ing.
        assert client.delete("/api/report/deleted-rows?slug=picked").json() == {
            "cleared": 0,
            "picks": 0,
            "slugs": [],
        }

        cleared = client.delete("/api/report/deleted-rows").json()
        assert set(cleared) == {"cleared", "picks", "slugs"}
        assert cleared == {"cleared": 1, "picks": 2, "slugs": ["date-night"]}
        assert client.get("/api/report/deleted-rows").json() == []
        with client.app.state.sessions() as session:
            assert session.query(PickRow).count() == 1, "the live row's history must survive"

    @pytest.mark.parametrize("window", ["7", "30", "90", "all"])
    def test_every_selectable_report_window_is_echoed_back(self, client: TestClient, window: str):
        body = client.get(f"/api/report?window={window}").json()

        assert body["window"] == window
