"""The engine against the fake PMS, plex.tv and TMDB: Plex ratings deciding what seeds a row.

Rosters leave out accounts with a restriction profile, as ``context_builder.enabled_profiles`` does (see #76).
"""

from __future__ import annotations

from shortlist.engine.models import (
    RowSpec,
    UserType,
)
from shortlist.engine.pipeline import run as engine_run
from tests.fakes.fake_plex import (
    movie_title,
    show_title,
)
from tests.integration.engine_vs_fake_support import EngineConfig, _watch, clients, engine_ctx, roster
from tests.integration.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine_vs_fake_support import fakes as fakes


def _rating_ctx(state, pms_url, *, dislike_threshold):
    plex, plextv = clients(state, pms_url)
    return engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(
            row_size=12,
            min_history=5,
            candidates_pre_rank=40,
            # Wide enough that every one of sarah's watches becomes a seed — so a title MISSING from
            # her seeds is the rating acting, not the cap truncating.
            max_seeds=30,
            dislike_threshold=dislike_threshold,
            rows=[RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=12)],
            rows_defined=True,
        ),
    ), plextv


def _seed_titles(report, slug: str) -> set[str]:
    return {s["title"] for s in next(u for u in report.users if u.slug == slug).trace.get("seeds", [])}


class TestPlexRatingsEndToEnd:
    """Issue #69 over the real wire: fake PMS -> real HTTP -> real plexapi -> parse -> seeds.

    Every other test of this feature works on in-memory `WatchedItem`s. This is the only one where
    the rating actually travels as an XML attribute on the same `unwatched=0` read the engine already
    makes, read with a per-user share token — which is the entire feasibility claim.
    """

    #: One of sarah's watched movies (`seed_state` gives her 101..108).
    DISLIKED = 103
    DISLIKED_TITLE = movie_title(3)

    def test_a_title_sarah_rated_low_stops_seeding_her_row(self, fakes):
        state, pms_url, _ = fakes
        state.rate(201, self.DISLIKED, 2.0)  # sarah, one star
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=2.0)

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        assert report.ok, [(u.username, u.error) for u in report.users]
        seeds = _seed_titles(report, "sarah")
        assert seeds, "sarah produced no seeds at all, so the absence below proves nothing"
        assert self.DISLIKED_TITLE not in seeds
        assert movie_title(4) in seeds, "her other watches must still seed — this is not a blanket drop"

    def test_the_same_title_still_seeds_when_the_feature_is_off(self, fakes):
        """The control. Without it, a title missing from the seeds could be the fixture, the cap, or
        anything else — this pins the difference to the rating and nothing else."""
        state, pms_url, _ = fakes
        state.rate(201, self.DISLIKED, 2.0)
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=None)

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        assert self.DISLIKED_TITLE in _seed_titles(report, "sarah")

    def test_a_rating_above_the_threshold_changes_nothing(self, fakes):
        state, pms_url, _ = fakes
        state.rate(201, self.DISLIKED, 10.0)  # five stars
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=2.0)

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        assert self.DISLIKED_TITLE in _seed_titles(report, "sarah")

    def test_one_persons_rating_never_reaches_another_persons_row(self, fakes):
        """The leak this feature could have caused. `userRating` is per-account on a real server, so
        mike rating a show badly must not remove it from sarah's seeds — and the only thing making
        that true is that each read uses that person's OWN share token."""
        state, pms_url, _ = fakes
        both_watched = 301  # in sarah's watched set, and mike's once `_watch` adds it
        _watch(state, 202, both_watched)
        state.rate(202, both_watched, 2.0)  # mike hates it; sarah has not rated it
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=2.0)

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        mike_seeds = _seed_titles(report, "mike")
        assert mike_seeds and show_title(1) not in mike_seeds, "mike's own rating must act on mike"
        # sarah never rated it, so a rating that crossed over would drop it from her seeds.
        sarah_watched = {show_title(n) for n in (1, 2, 3, 4)}
        assert sarah_watched <= _seed_titles(report, "sarah")

    def test_a_tool_written_rating_is_ignored_over_the_real_wire(self, fakes):
        """The Kometa case, end to end: a fractional value arrives on the XML exactly as it does on a
        real server, and must not act. Proves the guard survives the parse, not just in isolation."""
        state, pms_url, _ = fakes
        state.rate(201, self.DISLIKED, 1.6)
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=2.0)

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        assert self.DISLIKED_TITLE in _seed_titles(report, "sarah")

    def test_the_run_trace_says_why_the_title_dropped_out(self, fakes):
        """The owner-facing half. A seed silently absent is the hardest thing to explain about a run,
        so the trace has to name the reason."""
        state, pms_url, _ = fakes
        state.rate(201, self.DISLIKED, 2.0)
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=2.0)

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        sarah = next(u for u in report.users if u.slug == "sarah")
        recent = sarah.trace["history"]["recent"]
        dropped = next(w for w in recent if w["title"] == self.DISLIKED_TITLE)
        assert dropped["rating"] == 2.0
        assert dropped["rating_blocked"] is True
        kept = next(w for w in recent if w["title"] == movie_title(4))
        assert kept["rating"] is None and kept["rating_blocked"] is False

    def test_the_trace_records_the_policy_the_run_actually_used(self, fakes):
        """Not just which titles dropped — the settings behind the drop, so a run read weeks later
        explains itself without anyone inferring it from Settings as they read today."""
        state, pms_url, _ = fakes
        state.rate(201, self.DISLIKED, 2.0)
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=2.0)

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        sarah = next(u for u in report.users if u.slug == "sarah")
        assert sarah.trace["history"]["ratings"] == {
            "enabled": True,
            "threshold": 2.0,
            "trusted": True,
            "blocked": 1,
            "rated": 1,
            "rated_human": 1,
        }

    def test_the_trace_reports_a_tool_managed_account_rather_than_a_clean_run(self, fakes):
        """The silent no-op this summary exists for. Kometa-style fractional ratings mean NOTHING is
        dropped all run — outwardly identical to a healthy run, including the 1-star that would
        otherwise have acted. Without `trusted` on the trace, nobody could tell the two apart."""
        state, pms_url, _ = fakes
        for movie_id in range(101, 107):  # sarah's watched movies, scored by a tool
            state.rate(201, movie_id, 7.3)
        state.rate(201, 107, 2.0)  # ...and one real 1-star among them
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=2.0)

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        ratings = next(u for u in report.users if u.slug == "sarah").trace["history"]["ratings"]
        assert ratings["enabled"] is True, "the setting WAS on — the trace must not read as switched off"
        assert ratings["trusted"] is False
        assert ratings["blocked"] == 0, "a distrusted account drops nothing, including its whole-number ratings"
        assert ratings["rated"] == 7
        assert ratings["rated_human"] == 1, "only the real 1-star could have been typed by a person"

    def test_the_trace_says_the_feature_was_off_rather_than_staying_silent(self, fakes):
        """Third indistinguishable silence: off. Same low rating, same empty drop list, different cause."""
        state, pms_url, _ = fakes
        state.rate(201, self.DISLIKED, 2.0)
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=None)

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        ratings = next(u for u in report.users if u.slug == "sarah").trace["history"]["ratings"]
        assert ratings["enabled"] is False
        assert ratings["threshold"] is None
        assert ratings["blocked"] == 0
        assert ratings["rated"] == 1, "the rating is still READ and shown — it just isn't acted on"


class TestPlexRatingsCannotReachSharedRows:
    """One person's rating must never reshape a row everyone sees.

    A shared row is built from a tally of distinct watchers, which takes no ratings; this has the widest
    blast radius of anything a rating could reach.
    """

    SHARED_SHOW = 301  # sarah already watched it; `_watch` below gives it a second watcher

    def test_a_low_rating_acts_on_her_own_row_and_not_on_the_shared_one(self, fakes):
        state, pms_url, _ = fakes
        _watch(state, 202, self.SHARED_SHOW)  # mike too, clearing the 2-watcher floor
        state.rate(201, self.SHARED_SHOW, 2.0)  # ...and sarah rates it one star
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=2.0)
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="", size=12),
            RowSpec(slug="popular", name_template="Popular on this server", size=6, shared=True),
        ]

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        assert report.ok, [(u.username, u.error) for u in report.users]
        assert show_title(1) not in _seed_titles(report, "sarah"), "her own row must respect her rating"
        shared = next(u for u in report.users if u.slug == "shared_popular")
        # Show 1 is the ONLY title two people share in this fixture (see
        # `test_a_solo_watched_title_never_reaches_a_shared_row`: sarah/mike overlap is otherwise zero). If
        # sarah's 1-star reached the tally, show 1 would fall below two watchers and the row would be skipped.
        assert shared.status == "ok", f"the shared row did not build: {shared.status} / {shared.reason}"
        assert shared.picks, "sarah's 1-star emptied a row EVERYONE sees"


class TestTrustIsJudgedPerPersonNotPerRow:
    """Whether someone's ratings are believed is an ACCOUNT-level verdict, decided once.

    Added after review, which reproduced the bug: `derive_seeds` is handed a row's SLICE of history
    (narrowed by the row's media and libraries), and `ratings_are_trustworthy` abstains below five
    ratings. Deriving the verdict inside `derive_seeds` therefore let a TV-only row see one whole
    rating, abstain, and act on it — while the account as a whole (five fractional tool-written
    values on the movie side) was correctly disbelieved. Kometa managing one library while the person
    rates in another is the ordinary shape of this, not a corner case.
    """

    def test_a_tv_only_row_inherits_the_accounts_verdict(self, fakes):
        state, pms_url, _ = fakes
        # Tool-written values on her MOVIES (fractional — no person can enter these) …
        for offset, value in enumerate([7.9, 8.8, 6.2, 5.4, 9.1]):
            state.rate(201, 101 + offset, value)
        # … and one whole low rating on a SHOW. Taken alone the show slice looks like a real rater.
        state.rate(201, 301, 2.0)
        plex, plextv = clients(state, pms_url)
        ctx = engine_ctx(
            state,
            plex,
            plextv,
            EngineConfig(
                row_size=12,
                min_history=5,
                candidates_pre_rank=40,
                max_seeds=30,
                dislike_threshold=2.0,
                # A TV-ONLY row: its history slice holds a single rating, too few to judge.
                rows=[RowSpec(slug="tv", name_template="TV", size=12, media="show")],
                rows_defined=True,
            ),
        )
        users = roster(plextv)

        report = engine_run(ctx, users)

        assert show_title(1) in _seed_titles(report, "sarah"), (
            "the TV row judged its own slice, abstained, and acted on a rating the account-level "
            "verdict rejects — the row and the person disagree about whose ratings are real"
        )

    def test_the_trace_agrees_with_what_the_row_actually_did(self, fakes):
        """The trace reads the full history and the rows read slices, so a recomputed verdict could
        make the explanation contradict the run in either direction."""
        state, pms_url, _ = fakes
        for offset, value in enumerate([7.9, 8.8, 6.2, 5.4, 9.1]):
            state.rate(201, 101 + offset, value)
        state.rate(201, 301, 2.0)
        ctx, plextv = _rating_ctx(state, pms_url, dislike_threshold=2.0)

        report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

        sarah = next(u for u in report.users if u.slug == "sarah")
        seeds = {s["title"] for s in sarah.trace.get("seeds", [])}
        for watch in sarah.trace["history"]["recent"]:
            if watch["rating_blocked"]:
                assert watch["title"] not in seeds, f"trace calls {watch['title']} blocked, but it seeded"
            elif watch["title"] in (show_title(1),):
                assert watch["title"] in seeds, "trace stayed silent about a title the run kept — consistent"
