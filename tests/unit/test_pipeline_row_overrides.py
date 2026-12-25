"""Per-row overrides (mute, size, seeds, sources, libraries), shared rows, cancellation, and settings changes."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import MagicMock

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.delivery import (
    render_row_name,
    row_marker,
)
from shortlist.engine.models import (
    MediaType,
    Pick,
    PosterSpec,
    RowOverride,
    RowSpec,
)
from tests.conftest import NOW, fake_media_item, make_profile, make_watched, plextv_user
from tests.unit.candidates_support import FakeCurator
from tests.unit.pipeline_support import (
    _ranked,
    ctx,  # noqa: F401,
    label_collections,
    spy_build_picks,
)


class TestPerRowOverrides:
    """A per-user override can mute or resize one row without touching it for others."""

    def test_picks_are_tagged_with_their_row_slug(self, ctx: EngineContext, mock_plextv):
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [sarah])

        picks = report.users[0].picks
        assert picks and all(p.collection_slug == "picked" for p in picks)  # the default row's slug
        # Each pick also carries the library it was delivered into, so the report can split a
        # multi-library row per library. section_key is the Plex key; library its display name.
        assert all(p.section_key and p.library for p in picks)

    def test_muting_the_only_row_delivers_nothing(self, ctx: EngineContext, mock_plextv):
        sarah = make_profile("sarah", account_id=100, row_overrides={"picked": RowOverride(muted=True)})
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [sarah])

        assert report.users[0].picks == []
        ctx.plex.create_collection.assert_not_called()
        ctx.plex.promote.assert_not_called()

    def test_per_row_size_override_wins(self, ctx: EngineContext, mock_plextv):
        # The fixture pool has 2 candidates; an override of size 1 must cap this user's row at 1.
        sarah = make_profile("sarah", account_id=100, row_overrides={"picked": RowOverride(size=1)})
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [sarah])

        assert len(report.users[0].picks) == 1

    def test_per_user_recent_count_override_reaches_the_gather(self, ctx: EngineContext, mock_plextv, monkeypatch):
        # recent_count caps how many recent watches the llm_web source searches. A per-user override
        # must reach the gather as its resolved recent_count — beating the row's own value AND the
        # global default. (That the gather then slices seeds[:recent_count] is test_candidates' job.)
        from shortlist.engine import candidates as candidates_mod

        seen: list[int] = []
        real_gather = candidates_mod.gather_candidates

        def spy_gather(*args, **kwargs):
            seen.append(kwargs["recent_count"])
            return real_gather(*args, **kwargs)

        monkeypatch.setattr(pipeline_mod.rows.candidates_mod, "gather_candidates", spy_gather)
        ctx.config.recent_count = 10  # global default
        # The row sets its own recent_count too, so seen==[3] proves the user override beats BOTH the
        # row's value (8) and the global default (10) — not just the global.
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="", size=5, candidate_sources=["llm_web"], recent_count=8)
        ]
        sarah = make_profile("sarah", account_id=100, row_overrides={"picked": RowOverride(recent_count=3)})
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [sarah])

        assert seen == [3]  # the person's override, beating the row's 8 and the global 10

    def test_per_row_max_seeds_caps_the_seeds_the_row_is_built_from(self, ctx: EngineContext, mock_plextv, monkeypatch):
        # max_seeds decides how many watched titles a row is derived from — what EVERY source searches
        # from, not just the web one. A row's own value must beat the global (issue #57: a
        # `{top_seed}` row named after one watch was still built from thirty).
        seen: list[int] = []
        real_derive = pipeline_mod.rows.derive_seeds

        def spy_derive(*args, **kwargs):
            seen.append(kwargs["max_seeds"])
            return real_derive(*args, **kwargs)

        monkeypatch.setattr(pipeline_mod.rows, "derive_seeds", spy_derive)
        ctx.config.max_seeds = 10  # the global budget this row must override
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=5, max_seeds=2)]
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert seen == [2]

    def test_seeds_are_derived_against_the_runs_own_clock(self, ctx: EngineContext, mock_plextv, monkeypatch):
        # `now` is what lets derive_seeds ignore a future-dated watch (#213); the engine reads no clock of
        # its own, so a caller that stops passing it silently reopens the bug.
        seen: list[object] = []
        real_derive = pipeline_mod.rows.derive_seeds

        def spy_derive(*args, **kwargs):
            seen.append(kwargs.get("now"))
            return real_derive(*args, **kwargs)

        monkeypatch.setattr(pipeline_mod.rows, "derive_seeds", spy_derive)
        ctx.run_at = NOW
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=5)]
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert seen
        assert set(seen) == {NOW}

    def test_two_rows_differing_only_in_max_seeds_do_not_share_seeds(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        # Both rows target the same media and libraries, so they hit the same memo key on every
        # other axis. If max_seeds were left out of that key the second row would silently reuse the
        # first row's seed set — and its own setting would do nothing at all.
        seen: list[int] = []
        real_derive = pipeline_mod.rows.derive_seeds

        def spy_derive(*args, **kwargs):
            seen.append(kwargs["max_seeds"])
            return real_derive(*args, **kwargs)

        monkeypatch.setattr(pipeline_mod.rows, "derive_seeds", spy_derive)
        ctx.config.max_seeds = 10
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="", size=5, max_seeds=1),
            RowSpec(slug="deep", name_template="Deep", size=5, max_seeds=4),
            RowSpec(slug="default", name_template="Default", size=5),  # inherits the global 10
        ]
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert sorted(seen) == [1, 4, 10]

    def test_rows_with_different_max_seeds_gather_separately(self, ctx: EngineContext, mock_plextv):
        # The OUTCOME test, not a spy: the two above pass even with `max_seeds` removed from
        # `pool_key`, because the up-front `counts.seeds` loop calls seeds_for for every spec whatever
        # the pools then do. Without that key entry the rows SHARE one pool — whichever reaches
        # pools_for first builds it — and the second row's budget is silently inert. Which is issue
        # #57 shipping "fixed" and not fixed.
        ctx.history_source.fetch.return_value = [
            make_watched(f"Film{i}", days_ago=i + 1, tmdb_id=900 + i) for i in range(5)
        ]
        ctx.config.max_seeds = 10
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="", size=5, max_seeds=4),
            RowSpec(slug="because", name_template="Because {top_seed}", size=5, max_seeds=1),
        ]
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        # One suggestions() call per seed: 4 + 1 across two pools. A shared pool would be 4.
        assert ctx.tmdb.suggestions.call_count == 5

    def test_a_rewatch_row_keeps_finished_titles_that_a_normal_row_drops(self, ctx: EngineContext, mock_plextv):
        """The OUTCOME test for `excludes_finished` in `pool_key`.

        A normal row at watched_pct 0 has finished titles removed from its POOL; a rewatch row must
        keep them. If the two rows shared one pool — whichever built it first would win — the rewatch
        row could never deliver a rewatch, and the flag would look implemented while doing nothing.
        """
        # Seeds come from the default Fargo watches (tmdb 900, via the library index). Candidate 10 is
        # ALSO something they have watched, but is not a seed — seeds are excluded from every pool, so a
        # title cannot be both the seed and the rewatch under test.
        ctx.history_source.fetch.return_value = [
            *[make_watched("Fargo", days_ago=i, rating_key=999) for i in range(1, 5)],
            make_watched("Candidate Ten", days_ago=6, tmdb_id=10),
        ]
        # max_seeds 1: seeds are excluded from every pool, so the watched title under test must NOT be
        # one. Only the most recent watch (the Fargo/Seed row) seeds; the older one stays a candidate.
        ctx.config.max_seeds = 1
        ctx.config.rows = [
            RowSpec(slug="fresh", name_template="Fresh", size=2),
            RowSpec(slug="again", name_template="Again", size=2, rewatch=True),
        ]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        by_row: dict[str, set[int]] = {}
        for pick in report.users[0].picks:
            by_row.setdefault(pick.collection_slug, set()).add(pick.tmdb_id)
        assert by_row, "the run produced no picks at all — the test fixture, not the feature"
        assert 10 not in by_row.get("fresh", set()), "a normal row must not deliver a finished title"
        assert 10 in by_row.get("again", set()), "the rewatch row must be able to deliver one"

    def test_a_rewatch_row_leads_with_the_rewatch(self, ctx: EngineContext, mock_plextv):
        """Not just present — FIRST. `watched_pct` alone could admit it at the bottom of the row."""
        ctx.history_source.fetch.return_value = [
            *[make_watched("Fargo", days_ago=i, rating_key=999) for i in range(1, 5)],
            # 20 is the lower-rated candidate, so ranking puts it AFTER 10 only if rewatch reorders.
            make_watched("Candidate Twenty", days_ago=6, tmdb_id=20),
        ]
        # max_seeds 1: seeds are excluded from every pool, so the watched title under test must NOT be
        # one. Only the most recent watch (the Fargo/Seed row) seeds; the older one stays a candidate.
        ctx.config.max_seeds = 1
        ctx.config.rows = [RowSpec(slug="again", name_template="Again", size=2, rewatch=True)]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        delivered = [p.tmdb_id for p in sorted(report.users[0].picks, key=lambda p: p.rank)]
        assert delivered[0] == 20, f"the already-watched title must lead the row, got {delivered}"

    def test_an_unstarted_only_row_drops_a_barely_started_show(self, ctx: EngineContext, mock_plextv):
        """Stricter than the CAP, and its own pool.

        Since 1.2 a 0% row already drops started shows, so the contrast is no longer against a
        default row — it is against a row that PERMITS watched titles (`watched_pct > 0`). There, a
        show 1 episode into 40 is fair game; an "unstarted only" row must still refuse it, which is
        the whole claim of "a series to start".
        """
        show_section = MagicMock()
        show_section.type = "show"
        show_section.title = "TV Shows"
        show_section.collections.return_value = []
        ctx.plex.sections.return_value = [show_section]
        ctx.plex.sections_by_type.return_value = {MediaType.SHOW: show_section}
        ctx.plex.build_library_index.return_value = {900: 999, 30: 1030, 40: 1040}
        ctx.tmdb.suggestions.return_value = _ranked(
            [
                {"id": 30, "name": "Started Show", "genre_ids": [], "vote_average": 8.0},
                {"id": 40, "name": "Never Opened", "genre_ids": [], "vote_average": 7.0},
            ]
        )
        # The seed show (900) plus show 30 at ONE episode of forty: started, nowhere near finished.
        ctx.history_source.fetch.return_value = [
            *[
                make_watched("Seed Show", days_ago=i, rating_key=999, media_type=MediaType.SHOW, leaf_count=10)
                for i in range(1, 5)
            ],
            make_watched(
                "Started Show",
                days_ago=6,
                media_type=MediaType.SHOW,
                tmdb_id=30,
                viewed_leaf_count=1,
                leaf_count=40,
            ),
        ]
        # max_seeds 1: seeds are excluded from every pool, so the watched title under test must NOT be
        # one. Only the most recent watch (the Fargo/Seed row) seeds; the older one stays a candidate.
        ctx.config.max_seeds = 1
        ctx.config.rows = [
            # watched_pct 1.0: this row permits watched titles, so it is the one that still offers a
            # part-watched show. At the 0% default it would now drop it too — see
            # `test_a_zero_pct_row_drops_a_barely_started_show`.
            RowSpec(slug="anything", name_template="Anything", size=2, media=MediaType.SHOW, watched_pct=1.0),
            RowSpec(slug="tostart", name_template="To start", size=2, media=MediaType.SHOW, unstarted_only=True),
        ]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        by_row: dict[str, set[int]] = {}
        for pick in report.users[0].picks:
            by_row.setdefault(pick.collection_slug, set()).add(pick.tmdb_id)
        assert by_row, "the run produced no picks at all — the test fixture, not the feature"
        assert 30 in by_row.get("anything", set()), "a part-watched show is fair game for a row that allows watched"
        assert 30 not in by_row.get("tostart", set()), "a started series must never reach an unstarted row"
        assert 40 in by_row.get("tostart", set()), "the never-opened one is exactly what it wants"

    def test_a_zero_pct_row_drops_a_barely_started_show(self, ctx: EngineContext, mock_plextv):
        """The Teacup fix, end to end through a real run.

        Reported 2026-08-04: a show the person had started kept appearing in a row set to 0%
        already-watched. It was doing what it was told — until 1.2, "already-watched" for a SHOW meant
        finished (a length-scaled floor of ~3 episodes), so one episode in was, to the row,
        a fresh discovery. Plex disagrees: its own watched filter returns a show from episode one.
        """
        show_section = MagicMock()
        show_section.type = "show"
        show_section.title = "TV Shows"
        show_section.collections.return_value = []
        ctx.plex.sections.return_value = [show_section]
        ctx.plex.sections_by_type.return_value = {MediaType.SHOW: show_section}
        ctx.plex.build_library_index.return_value = {900: 999, 30: 1030, 40: 1040}
        ctx.tmdb.suggestions.return_value = _ranked(
            [
                {"id": 30, "name": "Teacup", "genre_ids": [], "vote_average": 8.0},
                {"id": 40, "name": "Never Opened", "genre_ids": [], "vote_average": 7.0},
            ]
        )
        ctx.history_source.fetch.return_value = [
            *[
                make_watched("Seed Show", days_ago=i, rating_key=999, media_type=MediaType.SHOW, leaf_count=10)
                for i in range(1, 5)
            ],
            # 2 of 8 — under the old 3-episode floor, and the exact shape of the report.
            make_watched(
                "Teacup", days_ago=6, media_type=MediaType.SHOW, tmdb_id=30, viewed_leaf_count=2, leaf_count=8
            ),
        ]
        ctx.config.max_seeds = 1
        ctx.config.watched_pct = 0.0
        ctx.config.rows = [RowSpec(slug="picked", name_template="Picked", size=2, media=MediaType.SHOW)]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        delivered = {pick.tmdb_id for pick in report.users[0].picks}
        assert 30 not in delivered, "a show they have started must not reach a 0% row"
        assert 40 in delivered, "the unwatched one still should — the rule must not empty the row"

    def test_a_rewatch_row_shares_the_pool_of_a_zero_pct_row(self, ctx: EngineContext, mock_plextv):
        """The OTHER direction of `excludes_watched`, which no membership assertion can catch.

        A rewatch row takes its finished titles from history (#114), so all it wants from the pool is
        the unseen top-up — exactly a 0% row's pool, so the two must share ONE gather. It used to share
        with the >0 rows instead, back when it drew finished titles from the pool itself. Without this,
        `excludes_watched` could regress to keying on the raw percentage — splitting the pool and paying
        a second time for every rate-limited/LLM source — and every other test still passes.
        """
        ctx.config.max_seeds = 1
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=i, rating_key=999) for i in range(1, 5)]
        ctx.config.rows = [
            RowSpec(slug="again", name_template="Again", size=2, rewatch=True, watched_pct=1.0),
            RowSpec(slug="fresh", name_template="Fresh", size=2, watched_pct=0.0),
        ]
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        # One suggestions() call per seed per pool. One seed, one shared pool = exactly one call.
        assert ctx.tmdb.suggestions.call_count == 1, "a rewatch row and a 0% row must share one pool"

    def test_a_zero_pct_row_and_an_unstarted_only_row_share_one_pool(self, ctx: EngineContext, mock_plextv):
        """Invisible to any membership assertion.

        Since 1.2 a 0% row's exclusion set already unions in the started shows, so a 0% row and a
        0% + `unstarted_only` row exclude byte-identical sets. `pool_key` still split them, which
        bought a second full TMDB/LLM gather per person per night for no difference in candidates —
        on the commonest pairing, now that the toggle is reachable on "films and shows" rows.

        The reverse must still split, which `test_an_unstarted_only_row_drops_a_barely_started_show`
        covers: a row that PERMITS watched titles genuinely differs from an unstarted-only one.
        """
        show_section = MagicMock()
        show_section.type = "show"
        show_section.title = "TV Shows"
        show_section.collections.return_value = []
        ctx.plex.sections.return_value = [show_section]
        ctx.plex.sections_by_type.return_value = {MediaType.SHOW: show_section}
        ctx.plex.build_library_index.return_value = {900: 999, 30: 1030}
        ctx.config.max_seeds = 1
        ctx.config.watched_pct = 0.0
        ctx.history_source.fetch.return_value = [
            make_watched("Seed Show", days_ago=i, rating_key=999, media_type=MediaType.SHOW, leaf_count=10)
            for i in range(1, 5)
        ]
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="Picked", size=2, media=MediaType.SHOW),
            RowSpec(slug="tostart", name_template="To start", size=2, media=MediaType.SHOW, unstarted_only=True),
        ]
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        # One suggestions() call per seed per pool. One seed, one shared pool = exactly one call.
        assert ctx.tmdb.suggestions.call_count == 1, "a 0% row and a 0% unstarted-only row must share one pool"

    def test_rewatch_works_for_shows_where_finished_is_a_different_predicate(self, ctx: EngineContext, mock_plextv):
        """For movies "finished" is any watch; for shows it is the length-scaled
        floor in `watched_titles` — a different predicate, so a different cell."""
        show_section = MagicMock()
        show_section.type = "show"
        show_section.title = "TV Shows"
        show_section.collections.return_value = []
        ctx.plex.sections.return_value = [show_section]
        ctx.plex.sections_by_type.return_value = {MediaType.SHOW: show_section}
        ctx.plex.build_library_index.return_value = {900: 999, 30: 1030, 40: 1040}
        ctx.tmdb.suggestions.return_value = _ranked(
            [
                {"id": 30, "name": "Finished Show", "genre_ids": [], "vote_average": 6.0},
                {"id": 40, "name": "Never Opened", "genre_ids": [], "vote_average": 9.0},
            ]
        )
        ctx.config.max_seeds = 1
        ctx.history_source.fetch.return_value = [
            *[
                make_watched("Seed Show", days_ago=i, rating_key=999, media_type=MediaType.SHOW, leaf_count=10)
                for i in range(1, 5)
            ],
            # 10 of 10 episodes: finished by any measure, so it belongs in a rewatch row.
            make_watched(
                "Finished Show",
                days_ago=6,
                media_type=MediaType.SHOW,
                tmdb_id=30,
                viewed_leaf_count=10,
                leaf_count=10,
            ),
        ]
        ctx.config.rows = [
            RowSpec(slug="again", name_template="Again", size=2, media=MediaType.SHOW, rewatch=True),
        ]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        delivered = [p.tmdb_id for p in sorted(report.users[0].picks, key=lambda p: p.rank)]
        # 40 is rated higher, so only the rewatch preference can put the finished show first.
        assert delivered and delivered[0] == 30, f"the finished SHOW must lead the row, got {delivered}"

    def test_unstarted_only_applies_on_a_both_media_row_not_just_a_shows_row(self, ctx: EngineContext, mock_plextv):
        """`media="both"` is its own cell: the filter must not be gated on the row being shows-only.

        Movie immunity is asserted at the unit level instead (`TestStartedShows` — `started_shows`
        yields only SHOW keys, so nothing it returns can match a movie candidate). Doing it here would
        need a second seed of the other type, because candidates inherit their SEED's media type — so
        a movie-seeded gather types even a TV title as a movie and the test would pass for the wrong
        reason.
        """
        show_section, movie_section = MagicMock(), MagicMock()
        show_section.type, show_section.title = "show", "TV Shows"
        movie_section.type, movie_section.title = "movie", "Movies"
        for sec in (show_section, movie_section):
            sec.collections.return_value = []
        ctx.plex.sections.return_value = [movie_section, show_section]
        ctx.plex.sections_by_type.return_value = {
            MediaType.MOVIE: movie_section,
            MediaType.SHOW: show_section,
        }
        ctx.plex.build_library_index.return_value = {900: 999, 30: 1030, 40: 1040}
        ctx.tmdb.suggestions.return_value = _ranked(
            [
                {"id": 30, "name": "Started Show", "genre_ids": [], "vote_average": 9.0},
                {"id": 40, "name": "Never Opened", "genre_ids": [], "vote_average": 7.0},
            ]
        )
        ctx.config.max_seeds = 1
        ctx.history_source.fetch.return_value = [
            *[
                make_watched("Seed Show", days_ago=i, rating_key=999, media_type=MediaType.SHOW, leaf_count=10)
                for i in range(1, 5)
            ],
            make_watched(
                "Started Show", days_ago=6, media_type=MediaType.SHOW, tmdb_id=30, viewed_leaf_count=1, leaf_count=40
            ),
        ]
        # media defaults to "both" — deliberately NOT narrowed to shows.
        ctx.config.rows = [RowSpec(slug="mixed", name_template="Mixed", size=3, unstarted_only=True)]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        delivered = {p.tmdb_id for p in report.users[0].picks}
        assert delivered, "no picks at all — the fixture, not the feature"
        assert 30 not in delivered, "the started series must be excluded on a both-media row too"
        assert 40 in delivered

    def test_pools_that_differ_only_in_seed_count_are_labelled_apart(self, ctx: EngineContext, mock_plextv):
        # The trace labels a gather by media + sources. Two rows differing only in max_seeds share
        # both, so without the seed count they record under two IDENTICAL names and the trace cannot
        # say which gather belonged to which row. (The "How we picked" page doesn't render the label
        # today — it merges a library's gathers into one source list — so this is about the stored
        # record, not the screen.) The media prefix must stay first: `poolCoversMedia` splits on
        # " · " to place a gather in a library.
        ctx.history_source.fetch.return_value = [
            make_watched(f"Film{i}", days_ago=i + 1, tmdb_id=900 + i) for i in range(5)
        ]
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="", size=5, max_seeds=4),
            RowSpec(slug="because", name_template="Because {top_seed}", size=5, max_seeds=1),
        ]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        labels = [g["pool"] for g in report.users[0].trace["gathers"]]
        assert len(set(labels)) == 2, labels
        assert all(lbl.startswith("movie · ") or lbl.startswith("both · ") for lbl in labels), labels
        assert any("1 seed" in lbl for lbl in labels) and any("4 seeds" in lbl for lbl in labels), labels

    def test_a_single_pool_is_not_labelled_with_a_seed_count(self, ctx: EngineContext, mock_plextv):
        # The count is noise when nothing differs — every row inheriting the default is the common
        # case, and its trace should read exactly as it did before per-row budgets existed.
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=5)]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert all("seed" not in g["pool"] for g in report.users[0].trace["gathers"])

    def test_per_row_candidate_sources_gate_which_apis_run(self, ctx: EngineContext, mock_plextv):
        # A row pinned to tmdb_discover only must query discover and NOT the tmdb_similar endpoint —
        # per-row sources override the global set for that row.
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=5, candidate_sources=["tmdb_discover"])]
        ctx.tmdb.genre_ids_for.side_effect = lambda tid, mt: [18]
        ctx.tmdb.discover.side_effect = lambda mt, gids, **kw: [
            {"id": 20, "title": "Discovered", "genre_ids": [18], "vote_average": 8.5}
        ]
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [sarah])

        assert ctx.tmdb.discover.called  # the row's own source ran
        assert not ctx.tmdb.suggestions.called  # tmdb_similar was NOT in this row's sources

    def test_same_sources_in_different_order_share_one_pool(self, ctx: EngineContext, mock_plextv):
        # Two rows list the same sources in a different order. gather is set-based, so they must
        # reuse ONE pool (keyed on the sorted set) — not rebuild it, re-hitting the source APIs.
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="", size=5, candidate_sources=["tmdb_similar", "tmdb_discover"]),
            RowSpec(slug="gems", name_template="Gems", size=5, candidate_sources=["tmdb_discover", "tmdb_similar"]),
        ]
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]
        ctx.tmdb.genre_ids_for.side_effect = lambda tid, mt: [18]
        ctx.tmdb.discover.side_effect = lambda mt, gids, **kw: []

        pipeline_mod.run(ctx, [sarah])

        # One seed, one shared pool -> tmdb_similar queried once, not once per row.
        assert ctx.tmdb.suggestions.call_count == 1

    def test_row_pinned_to_a_non_lowest_key_library_is_delivered_and_promoted_there(
        self, ctx: EngineContext, mock_plextv
    ):
        # Regression: promotion is the only thing that GUARANTEES a collection is hidden from LIBRARY BROWSE
        # (share filters only cover Home/Recommended/Related), so a row delivered to a library that
        # isn't the lowest-key one of its type must still be promoted there — or it leaks into browse.
        lib1 = MagicMock()
        lib1.type = "movie"
        lib1.key = "1"
        lib1.title = "Movies"
        lib2 = MagicMock()
        lib2.type = "movie"
        lib2.key = "2"  # the SECOND movie library — never returned by sections_by_type()
        lib2.title = "4K Movies"
        ctx.plex.sections.return_value = [lib1, lib2]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: lib1}  # lowest-key only
        ctx.plex.build_library_index.side_effect = lambda s: (
            {900: 999, 10: 1010, 20: 1020} if s is lib1 else {900: 999, 10: 2010, 20: 2020}
        )
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=5, library_keys=["2"])]
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]

        made: list[MagicMock] = []

        def create_collection(section, title, items):
            c = MagicMock()
            c._section = section
            made.append(c)
            return c

        ctx.plex.create_collection.side_effect = create_collection
        ctx.plex.find_owned_collections.side_effect = lambda section, label: [c for c in made if c._section is section]

        pipeline_mod.run(ctx, [sarah])

        # Delivered into lib2 with lib2's ratingKeys (not lib1's 10xx), and PROMOTED there.
        assert ctx.plex.create_collection.call_args.args[0] is lib2
        assert ctx.plex.fetch_items.call_args.args[0] == [2010, 2020]
        promoted_sections = {getattr(call.args[0], "_section", None) for call in ctx.plex.promote.call_args_list}
        assert lib2 in promoted_sections, "the row in the non-lowest-key library was never promoted (leak)"

    def test_a_pinned_row_only_recommends_titles_its_own_library_holds(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        """A row pinned to a library was selected against the UNION of every library of its type, and
        delivery then dropped every pick the pinned library didn't hold — a short row, or an empty
        one, reported as ok. The pool must be narrowed to the row's own libraries first."""
        lib1 = MagicMock()
        lib1.type = "movie"
        lib1.key = "1"
        lib1.title = "Movies"
        lib2 = MagicMock()
        lib2.type = "movie"
        lib2.key = "2"
        lib2.title = "4K Movies"
        ctx.plex.sections.return_value = [lib1, lib2]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: lib1}
        # Candidate 10 is in BOTH libraries; candidate 20 lives only in lib1.
        ctx.plex.build_library_index.side_effect = lambda s: (
            {900: 999, 10: 1010, 20: 1020} if s is lib1 else {900: 999, 10: 2010}
        )
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=5, library_keys=["2"])]
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]
        offered = spy_build_picks(monkeypatch)

        pipeline_mod.run(ctx, [sarah])

        # 20 isn't in lib2, so the pick builder must never have been offered it.
        offered_ids = {c.tmdb_id for call in offered for c in call}
        assert 10 in offered_ids
        assert 20 not in offered_ids, "the row was offered a title its own library doesn't hold"

    def test_a_shows_only_row_survives_a_movie_heavy_pool(self, ctx: EngineContext, mock_plextv, monkeypatch):
        """The media filter used to run AFTER the pre-rank truncation, so a movie-heavy watcher's
        shows-only row could lose every show to the 40-candidate cut and deliver nothing."""
        movie_section = MagicMock()
        movie_section.type = "movie"
        movie_section.key = "1"
        movie_section.title = "Movies"
        show_section = MagicMock()
        show_section.type = "show"
        show_section.key = "2"
        show_section.title = "TV Shows"
        ctx.plex.sections.return_value = [movie_section, show_section]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movie_section, MediaType.SHOW: show_section}
        ctx.config.candidates_pre_rank = 5  # a tiny cut, so crowding-out is easy to trigger
        movies = {900: 999, **{i: 1000 + i for i in range(1, 60)}}
        shows = {5000: 5999, 5001: 5001}
        ctx.plex.build_library_index.side_effect = lambda s: movies if s is movie_section else shows
        ctx.config.rows = [RowSpec(slug="tv", name_template="TV Picks", size=2, media="show")]
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]

        # 59 high-rated movies flood the pool and ONE lower-rated show — from the SAME source, so a
        # source quota can't rescue it. Only filtering by media BEFORE the cut can.
        def suggestions(tid, mt):  # returns (item, affinity) pairs
            if mt is MediaType.MOVIE:
                return _ranked(
                    [{"id": i, "title": f"Movie {i}", "genre_ids": [], "vote_average": 9.0} for i in range(1, 60)]
                )
            return _ranked([{"id": 5001, "title": "A Show", "genre_ids": [], "vote_average": 6.0}])

        ctx.tmdb.suggestions.side_effect = suggestions
        ctx.config.candidate_sources = ["tmdb_similar"]
        ctx.tmdb.genre_ids_for.side_effect = lambda tid, mt: [18]
        # A show seed so the SHOW media type is in play at all (typed as a SHOW, or no show seed is
        # derived and tmdb_discover is never asked for shows).
        ctx.history_source.fetch.return_value = [
            *[make_watched("Fargo", days_ago=i, rating_key=999) for i in range(1, 5)],
            make_watched("Breaking Bad", days_ago=2, rating_key=5999, media_type=MediaType.SHOW),
        ]
        offered = spy_build_picks(monkeypatch)

        pipeline_mod.run(ctx, [sarah])

        offered_ids = [c.tmdb_id for call in offered for c in call]
        assert offered_ids, "the shows-only row was offered no candidates at all"
        assert all(i >= 5000 for i in offered_ids), f"a shows-only row was offered movies: {offered_ids}"

    def test_one_rows_dead_source_does_not_kill_the_users_other_rows(self, ctx: EngineContext, mock_plextv):
        """A row pinned to a single source (Trakt-only) whose source is down must fail alone. It used
        to raise out of the whole user, so their healthy rows delivered nothing either."""
        trakt = MagicMock()
        trakt.related.side_effect = RuntimeError("trakt 502")
        ctx.trakt = trakt
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="", size=5),  # inherits the (working) global sources
            RowSpec(slug="next", name_template="What to watch next", size=5, candidate_sources=["trakt"]),
        ]
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [sarah])

        assert report.users[0].status == "ok", "a healthy row's user must not be failed by a dead sibling"
        assert {p.collection_slug for p in report.users[0].picks} == {"picked"}

    def test_a_user_whose_every_source_is_down_is_an_error_not_a_cheerful_ok(self, ctx: EngineContext, mock_plextv):
        """The other half: if nothing worked, we know nothing about this person — reporting ok would
        leave yesterday's row in place and call it a success."""
        ctx.tmdb.suggestions.side_effect = RuntimeError("tmdb 429")
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=5, candidate_sources=["tmdb_similar"])]
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [sarah])

        assert report.users[0].status == "error"
        assert "429" in report.users[0].error

    def test_disabling_every_row_delivers_nothing(self, ctx: EngineContext, mock_plextv):
        """When the server manages rows (rows_defined=True), an empty row list means every row is
        DISABLED — deliver nothing. It used to resurrect the synthesized default for everyone."""
        ctx.config.rows = []
        ctx.config.rows_defined = True
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [sarah])

        ctx.plex.create_collection.assert_not_called()
        ctx.plex.promote.assert_not_called()

    def test_an_unconfigured_run_still_gets_a_default_row(self, ctx: EngineContext, mock_plextv):
        """A caller that doesn't manage rows (rows_defined=False) passing an empty list means
        'unconfigured' — synthesize the legacy default so a bare engine run still builds a row."""
        ctx.config.rows = []
        ctx.config.rows_defined = False
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [sarah])

        ctx.plex.create_collection.assert_called_once()
        section, title, items = ctx.plex.create_collection.call_args.args
        assert section.type == "movie"  # the only library this ctx fixture configures
        assert title == "✨ Movies Picked for You" + row_marker(100)  # the synthesized default row's title
        assert len(items) == 2  # both mocked TMDB candidates (Candidate Ten, Candidate Twenty) — not empty, not more

    def test_a_both_row_fills_each_library_to_its_own_size(self, ctx: EngineContext, mock_plextv):
        """A 'both' row delivers a movie collection AND a show collection, and each library fills to
        its own size. One shared budget split by what the curator picked left a mostly-TV watcher with
        a full show row and a one-item movie row."""
        movie_section = MagicMock()
        movie_section.type = "movie"
        movie_section.key = "1"
        movie_section.title = "Movies"
        show_section = MagicMock()
        show_section.type = "show"
        show_section.key = "2"
        show_section.title = "TV Shows"
        ctx.plex.sections.return_value = [movie_section, show_section]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movie_section, MediaType.SHOW: show_section}
        movies = {900: 999, **{i: 1000 + i for i in range(1, 40)}}
        shows = {5000: 5999, **{5000 + i: 6000 + i for i in range(1, 40)}}
        ctx.plex.build_library_index.side_effect = lambda sec: movies if sec is movie_section else shows

        def suggestions(tid, mt):  # returns (item, affinity) pairs
            # Plenty of BOTH movie and show candidates in the pool.
            base = 1 if mt is MediaType.MOVIE else 5000
            return _ranked(
                [{"id": base + i, "title": f"T{base + i}", "genre_ids": [], "vote_average": 8.0} for i in range(1, 40)]
            )

        ctx.tmdb.suggestions.side_effect = suggestions
        # A watcher of one movie + one show, so both media types seed.
        ctx.history_source.fetch.return_value = [
            make_watched("Fargo", days_ago=1, rating_key=999),
            make_watched("Breaking Bad", days_ago=2, rating_key=5999, media_type=MediaType.SHOW),
        ]
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=10, media="both")]
        ctx.config.min_history = 1  # 2 watches is enough here — exercise the real curate path, not cold start
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [sarah])

        picks = report.users[0].picks
        movie_picks = [p for p in picks if p.media_type is MediaType.MOVIE]
        show_picks = [p for p in picks if p.media_type is MediaType.SHOW]
        assert len(movie_picks) == 10, f"movie row should fill to 10, got {len(movie_picks)}"
        assert len(show_picks) == 10, f"show row should fill to 10, got {len(show_picks)}"

    def test_a_row_builds_each_library_from_that_librarys_own_contents(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        """Two libraries of the SAME media type each get their OWN full row, built only from the
        titles that library holds — not one recommendation split between them. This is what makes a
        row 'per library': a server with a Movies and a 4K library fills both, from their own shelves.
        """
        movies = MagicMock(type="movie", key="1", title="Movies")
        movies_4k = MagicMock(type="movie", key="2", title="4K Movies")
        ctx.plex.sections.return_value = [movies, movies_4k]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
        # Disjoint catalogues: Movies holds tmdb 10-15, 4K holds tmdb 50-55 (seed 900 in both).
        idx_std = {900: 999, **{i: 1000 + i for i in range(10, 16)}}
        idx_4k = {900: 999, **{i: 2000 + i for i in range(50, 56)}}
        ctx.plex.build_library_index.side_effect = lambda sec: idx_std if sec is movies else idx_4k
        # The candidate pool spans BOTH libraries' titles; each library must pick only its own.
        pool = [
            {"id": i, "title": f"T{i}", "genre_ids": [], "vote_average": 8.0} for i in [*range(10, 16), *range(50, 56)]
        ]
        ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked(pool)
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=1, rating_key=999)]
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=5, media="movie")]
        ctx.config.min_history = 1
        ctx.config.candidates_pre_rank = 50  # keep the whole 12-title pool; don't truncate either library
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]
        offered = spy_build_picks(monkeypatch)

        pipeline_mod.run(ctx, [sarah])

        # One build_picks call per library, each seeing ONLY that library's tmdb ids.
        seen = [{c.tmdb_id for c in call} for call in offered]
        assert {10, 11, 12, 13, 14, 15} in seen, f"Movies library should build from its own ids, saw {seen}"
        assert {50, 51, 52, 53, 54, 55} in seen, f"4K library should build from its own ids, saw {seen}"

    def test_run_records_a_breakdown_entry_per_library(self, ctx: EngineContext, mock_plextv):
        """The per-user report carries a per-(row, library) breakdown so the UI can show 'added X to
        Movies, Y to TV' with each library's own picks — not one merged list."""
        movies = MagicMock(type="movie", key="1", title="Movies")
        movies_4k = MagicMock(type="movie", key="2", title="4K Movies")
        ctx.plex.sections.return_value = [movies, movies_4k]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
        idx_std = {900: 999, **{i: 1000 + i for i in range(10, 16)}}
        idx_4k = {900: 999, **{i: 2000 + i for i in range(50, 56)}}
        ctx.plex.build_library_index.side_effect = lambda sec: idx_std if sec is movies else idx_4k
        pool = [
            {"id": i, "title": f"T{i}", "genre_ids": [], "vote_average": 8.0} for i in [*range(10, 16), *range(50, 56)]
        ]
        ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked(pool)
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=1, rating_key=999)]
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=5, media="movie")]
        ctx.config.min_history = 1
        ctx.config.candidates_pre_rank = 50
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [sarah])

        breakdown = report.users[0].breakdown
        by_library = {e["library_title"]: e for e in breakdown}
        assert set(by_library) == {"Movies", "4K Movies"}, f"one entry per library, got {list(by_library)}"
        for entry in breakdown:
            assert entry["row_slug"] == "picked"
            assert len(entry["picks"]) == 5, "each library's row has its own full set of picks"
            assert [p["rank"] for p in entry["picks"]] == [1, 2, 3, 4, 5], "picks ranked 1..k within the library"

    def test_the_run_log_says_what_each_library_is_about_to_get(self, ctx: EngineContext, mock_plextv):
        """Delivery narrates each library's pending change under the person, before the write — an
        in-place update on a big library runs for minutes, and "writing the row to Plex" alone could
        not say whether it was creating a row or swapping titles in one."""
        movies = MagicMock(type="movie", key="1", title="Movies")
        ctx.plex.sections.return_value = [movies]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
        ctx.plex.build_library_index.return_value = {900: 999, **{i: 1000 + i for i in range(10, 16)}}
        pool = [{"id": i, "title": f"T{i}", "genre_ids": [], "vote_average": 8.0} for i in range(10, 16)]
        ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked(pool)
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=1, rating_key=999)]
        ctx.config.rows = [RowSpec(slug="picked", name_template="Picked", size=5, media="movie")]
        ctx.config.min_history = 1
        mock_plextv.users = [plextv_user(100, "sarah")]
        emitted: list[tuple[str, str, dict]] = []
        ctx.progress = lambda slug, stage, counts, reason=None: emitted.append((slug, stage, counts))

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        writes = [(slug, counts) for slug, stage, counts in emitted if stage == "delivering" and "library" in counts]
        assert writes == [("sarah", {"row": "Picked", "library": "Movies", "creating": 5})]


class TestSharedRowsAndRunControl:
    """Shared rows, cancellation, the watched cap, and muting or disabling an already-delivered row."""

    def test_a_shared_row_also_records_a_breakdown(self, ctx: EngineContext, mock_plextv):
        """A shared 'popular on this server' row records a per-library breakdown too, keyed by its own
        slug — so the run detail groups a public row the same way it groups a private one."""
        ctx.config.rows = [RowSpec(slug="popular", name_template="Popular", size=5, shared=True, min_watchers=2)]
        sarah = make_profile("sarah", account_id=100)
        mike = make_profile("mike", account_id=200)
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        # Both watch the same title, so it clears the 2-distinct-watchers floor for a public row.
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=1, rating_key=999)]

        report = pipeline_mod.run(ctx, [sarah, mike])

        shared_report = next(u for u in report.users if u.slug == "shared_popular")
        assert shared_report.breakdown, "the shared row records a breakdown"
        assert all(e["row_slug"] == "popular" for e in shared_report.breakdown)

    def test_a_shared_row_asks_the_ai_nothing_whatever_the_history_counts_say(self, ctx: EngineContext, mock_plextv):
        """A shared row is a tally of what several people watched: no one person's history reaches the AI."""
        ctx.config.web_search_provider = "native"
        ctx.config.favourite_count = ctx.config.older_count = 4
        ctx.config.rows = [
            RowSpec(
                slug="popular",
                name_template="Popular",
                size=5,
                shared=True,
                min_watchers=2,
                candidate_sources=["llm_web"],
                favourite_count=4,
                older_count=4,
            )
        ]
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        histories = {
            "sarah": [make_watched("Fargo", days_ago=1, rating_key=999), make_watched("Ten", rating_key=1010)],
            "mike": [make_watched("Fargo", days_ago=2, rating_key=999)],
        }
        ctx.history_source.fetch.side_effect = lambda user, **kw: histories[user.username]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=200)])

        shared_report = next(u for u in report.users if u.slug == "shared_popular")
        assert [p.tmdb_id for p in shared_report.picks] == [900]
        assert ctx.curator.method_calls == []

    def test_a_shared_text_poster_renders_and_uploads_to_its_collection(self, ctx: EngineContext, mock_plextv):
        """Shared delivery needs the same poster artist as a private row.

        The synthetic shared profile is the renderer's identity: its poster must use that identity
        and the target library, then reach the collection that this shared delivery creates.
        """
        ctx.config.rows = [
            RowSpec(
                slug="popular",
                name_template="Popular",
                size=5,
                shared=True,
                min_watchers=2,
                poster=PosterSpec(mode="text", title="{user}'s {library_name} picks"),
            )
        ]
        sarah = make_profile("sarah", account_id=100)
        mike = make_profile("mike", account_id=200)
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=1, rating_key=999)]
        ctx.poster_artist = MagicMock()
        ctx.poster_artist.render.return_value = b"SHARED-TEXT"

        report = pipeline_mod.run(ctx, [sarah, mike])

        shared_report = next(user for user in report.users if user.slug == "shared_popular")
        assert shared_report.status == "ok"
        ctx.poster_artist.render.assert_called_once_with(
            title="Everyone's Movies picks", subtitle="", style="", engine="text"
        )
        ctx.plex.upload_poster.assert_called_once_with(ctx.plex.create_collection.return_value, b"SHARED-TEXT")

    def test_a_shared_row_narrates_its_writes_under_its_own_slug(self, ctx: EngineContext, mock_plextv):
        """A shared row is delivered by a separate path from a person's row, so it needs its own proof
        that the run log says what it is about to write."""
        ctx.config.rows = [RowSpec(slug="popular", name_template="Popular", size=5, shared=True, min_watchers=2)]
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=1, rating_key=999)]
        emitted: list[tuple[str, str, dict]] = []
        ctx.progress = lambda slug, stage, counts, reason=None: emitted.append((slug, stage, counts))

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=200)])

        writes = [(slug, counts) for slug, stage, counts in emitted if stage == "delivering" and "library" in counts]
        assert writes, "the shared row announced no write"
        assert all(slug == "shared_popular" and counts["row"] == "Popular" for slug, counts in writes)
        assert all(counts.get("creating", 0) > 0 for _, counts in writes)

    def test_a_shared_row_honours_the_server_wide_block_list(self, ctx: EngineContext, mock_plextv):
        """A blocked title must not appear in a public row.

        Asserted on the PICKS now, not on the argument to `derive_seeds`. The old test had to spy on
        the call because the picks depended on what TMDB returned for the surviving seeds, so "no
        picks" passed for a dozen unrelated reasons. A shared row is the server's most-watched titles
        now — no search, no seeds — so the outcome is directly assertable, and the block does what
        the setting always claimed: it keeps the title out.
        """
        ctx.plex.build_library_index.return_value = {4242: 999, 77: 777}
        ctx.config.rows = [RowSpec(slug="popular", name_template="Popular", size=5, shared=True, min_watchers=2)]
        ctx.config.blocked_shared_seeds = {4242}
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        watched = [
            make_watched("Fargo", days_ago=1, rating_key=999, tmdb_id=4242),
            make_watched("Heat", days_ago=2, rating_key=777, tmdb_id=77),
        ]
        ctx.history_source.fetch.return_value = watched

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=200)])

        titles = {p.title for u in report.users for p in u.picks if p.collection_slug == "popular"}
        assert titles, "the shared row delivered nothing — fixture problem, not the feature"
        assert "Fargo" not in titles, "a blocked title reached a row everyone can see"
        assert "Heat" in titles, "blocking one title must not empty the row"

    def test_a_typed_shared_block_leaves_the_other_media_type_with_that_number(self, ctx: EngineContext, mock_plextv):
        ctx.plex.build_library_index.return_value = {4242: 999, 77: 777}
        ctx.config.rows = [RowSpec(slug="popular", name_template="Popular", size=5, shared=True, min_watchers=2)]
        ctx.config.blocked_shared_seeds = {(4242, MediaType.SHOW)}
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        ctx.history_source.fetch.return_value = [
            make_watched("Fargo", days_ago=1, rating_key=999, tmdb_id=4242),
            make_watched("Heat", days_ago=2, rating_key=777, tmdb_id=77),
        ]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=200)])

        titles = {p.title for u in report.users for p in u.picks if p.collection_slug == "popular"}
        assert "Fargo" in titles, "a blocked show took the movie with its number out too"

    def test_one_persons_block_does_not_reshape_the_shared_row(self, ctx: EngineContext, mock_plextv):
        ctx.plex.build_library_index.return_value = {4242: 999}
        ctx.config.rows = [RowSpec(slug="popular", name_template="Popular", size=5, shared=True, min_watchers=2)]
        sarah = make_profile("sarah", account_id=100)
        sarah.blocked_seeds = {4242}  # sarah's own preference
        mike = make_profile("mike", account_id=200)
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=1, rating_key=999, tmdb_id=4242)]

        report = pipeline_mod.run(ctx, [sarah, mike])

        titles = [p.title for u in report.users for p in u.picks if p.collection_slug == "popular"]
        assert titles == ["Fargo"], "sarah's private block reshaped a public row"

    def test_per_person_tokens_come_from_the_web_search_source_and_land_under_its_step(
        self, ctx: EngineContext, mock_plextv
    ):
        """The ONLY AI cost now is finding titles: the ``llm_web`` source. A run using it records that
        source's tokens into the user total AND under its own step bucket. Ranking/pick selection is
        code (picker.build_picks) with no LLM, so there is no 'curate' step and no per-row token spend."""

        class _WebCurator(FakeCurator):
            supports_native_web_search = True
            last_tokens = 0

            def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
                # Set BY the call, as every real provider does. A value left over from before the call
                # is exactly what a failed call reads back, and it is no longer billed.
                self.last_tokens = 50
                self.last_output_tokens = 5
                return [{"title": "Web Pick", "year": 2020, "media": "movie"}]

        ctx.curator = _WebCurator()
        ctx.config.candidate_sources = ["tmdb_similar", "llm_web"]
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]
        ctx.tmdb.suggestions.return_value = _ranked(
            [
                {"id": 10, "title": "Fresh Ten", "genre_ids": [], "vote_average": 8.0},
                {"id": 20, "title": "Fresh Twenty", "genre_ids": [], "vote_average": 7.0},
            ]
        )
        # The web source's proposed title resolves to a real TMDB id, so llm_web actually contributes.
        ctx.tmdb.search.side_effect = lambda title, mt, year=None: (
            {"id": 30, "title": "Web Pick", "genre_ids": [], "vote_average": 8.5} if title == "Web Pick" else None
        )
        ctx.plex.build_library_index.return_value = {900: 999, 10: 1010, 20: 1020, 30: 1030}

        report = pipeline_mod.run(ctx, [sarah])

        u = report.users[0]
        assert u.llm_tokens == 50
        # Tokens are attributed to the SOURCE that spent them (llm_web), not a curate step.
        assert u.llm_tokens_by_step == {"llm_web": 50}
        assert u.llm_output_tokens == 5
        assert u.exa_searches == 0  # native web search, no external Exa backend
        # No per-row LLM spend anymore: breakdown entries carry no token key.
        assert u.breakdown and all("llm_tokens" not in e for e in u.breakdown)

    def test_a_cancelled_run_skips_every_remaining_user(self, ctx: EngineContext, mock_plextv, monkeypatch):
        """A cancel signalled before delivery skips every user's gather/build/deliver — no pick work,
        no picks — and each is marked 'skipped'. An in-flight user isn't interrupted mid-work (the
        check is per-user), so this never leaves a half-applied user."""
        ctx.cancelled = lambda: True
        sarah = make_profile("sarah", account_id=100)
        mike = make_profile("mike", account_id=200)
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        built = spy_build_picks(monkeypatch)

        report = pipeline_mod.run(ctx, [sarah, mike])

        assert [u.status for u in report.users] == ["skipped", "skipped"]
        assert not any(u.picks for u in report.users)
        assert built == []  # cancelled before any gather/build ran

    def test_a_partial_cancel_still_merges_filters_and_promotes_the_delivered_user(
        self, ctx: EngineContext, mock_plextv
    ):
        """Leak-safety under cancel: cancel firing AFTER the first user must still deliver that user,
        hide their row on every OTHER account, and promote it — while the rest are skipped. The
        merge covering a NON-delivered account is the exact guarantee that a cancel can't leave a
        delivered row visible to the wrong person."""
        sarah, mike = make_profile("sarah", account_id=100), make_profile("mike", account_id=200)
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        # Cancel becomes true the moment sarah's row is actually WRITTEN, so she delivers and mike
        # (and the shared row) skip. Anchored to the write rather than to a count of `cancelled()`
        # calls: the engine gained a cancel check at every boundary a row passes through, and a magic
        # number here would have to be re-tuned for each one while testing nothing about them.
        cancelled = {"yes": False}
        ctx.cancelled = lambda: cancelled["yes"]

        label_collections(ctx)

        def create_collection(section, title, items):
            cancelled["yes"] = True
            return MagicMock()

        ctx.plex.create_collection.side_effect = create_collection

        report = pipeline_mod.run(ctx, [sarah, mike])

        statuses = {u.slug: u.status for u in report.users}
        assert statuses["sarah"] == "ok" and statuses["mike"] == "skipped"
        assert ctx.plex.create_collection.call_count == 1  # only the delivered user built a row
        # Leak-safe: mike (NOT delivered this run) still had sarah's delivered row excluded from his
        # share — the privacy merge covered every account, not just the ones built.
        mike_filters = next(u for u in mock_plextv.users if u.id == 200).filters
        assert mike_filters["filterMovies"] == "label!=Shortlist_sarah"
        assert ctx.plex.promote.call_count == 1  # only the delivered user was promoted

    def test_default_watched_cap_excludes_finished_titles(self, ctx: EngineContext, mock_plextv):
        """watched_pct defaults to 0 (all fresh): a title the user has finished, even if it resurfaces
        as a candidate, is never recommended back. Guards the pool_key/pools_for `== 0` branch — an
        inversion there would recommend everyone their already-watched titles and pass every leaf test.
        """
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]
        # She finished movie 900 (the seed, ratingKey 999). It resurfaces as a candidate — must drop.
        ctx.tmdb.suggestions.return_value = _ranked(
            [
                {"id": 900, "title": "Already Finished", "genre_ids": [], "vote_average": 9.0},
                {"id": 10, "title": "Fresh Ten", "genre_ids": [], "vote_average": 8.0},
                {"id": 20, "title": "Fresh Twenty", "genre_ids": [], "vote_average": 7.0},
            ]
        )
        ctx.plex.build_library_index.return_value = {900: 999, 10: 1010, 20: 1020}

        report = pipeline_mod.run(ctx, [sarah])

        ids = {p.tmdb_id for p in report.users[0].picks}
        assert 900 not in ids, "a finished title must never be recommended at the 0% default"
        assert ids & {10, 20}, "fresh candidates still fill the row"

    def test_watched_pct_of_one_lets_finished_non_seed_titles_through(self, ctx: EngineContext, mock_plextv):
        """At 100% there is no filtering: a finished title (that isn't itself a seed) stays in the pool
        AND may be delivered. Guards the opposite inversion of the `== 0` branch. The seed is always
        excluded regardless — you don't re-recommend the exact thing just watched."""
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]
        ctx.config.max_seeds = 1  # only movie 900 becomes a seed; movie 50 stays a finished non-seed
        ctx.config.min_history = 1
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=10, media="both", watched_pct=1.0)]
        ctx.history_source.fetch.return_value = [
            make_watched("Seed Movie", days_ago=1, rating_key=999),  # tmdb 900 — the sole seed
            make_watched("Finished Extra", days_ago=9, rating_key=550),  # tmdb 50 — finished, not a seed
        ]
        ctx.tmdb.suggestions.return_value = _ranked(
            [
                {"id": 50, "title": "Finished Extra", "genre_ids": [], "vote_average": 9.0},  # finished, resurfaced
                {"id": 10, "title": "Fresh Ten", "genre_ids": [], "vote_average": 8.0},
            ]
        )
        ctx.plex.build_library_index.return_value = {900: 999, 50: 550, 10: 1010}

        report = pipeline_mod.run(ctx, [sarah])

        ids = {p.tmdb_id for p in report.users[0].picks}
        assert 50 in ids, "at 100% a finished (non-seed) title may still be recommended"
        assert 900 not in ids, "the seed itself is always excluded"

    def test_muting_removes_an_already_delivered_row(self, ctx: EngineContext, mock_plextv):
        sarah = make_profile("sarah", account_id=100, row_overrides={"picked": RowOverride(muted=True)})
        mock_plextv.users = [plextv_user(100, "sarah")]
        # A collection already on the server for this row (title = display + the account's marker). The
        # default template renders {library_name} from the delivering library ("Movies" in this ctx).
        display = render_row_name(ctx.config.row_name_template, sarah, [], library_name="Movies")
        existing = MagicMock()
        existing.title = display + row_marker(100)
        ctx.plex.find_owned_collections.return_value = [existing]

        report = pipeline_mod.run(ctx, [sarah])

        ctx.plex.delete_owned_collection.assert_called_once()
        assert display in report.users[0].diff.deleted
        ctx.plex.create_collection.assert_not_called()  # muted -> nothing rebuilt

    def test_a_disabled_rows_collection_is_removed_from_its_owners_home(self, ctx: EngineContext, mock_plextv):
        """A row switched OFF in the UI still sat on its owner's Home (excluded from everyone else, so
        private — just not gone). The server hands disabled rows to the engine as retired_rows, which
        removes them like a mute — so 'off' means gone, not merely 'not refreshed'."""
        # No enabled rows at all — the user's every row was disabled. Removal must still happen (it
        # sits before the "no rows -> return" check).
        ctx.config.rows = []
        ctx.config.rows_defined = True
        ctx.config.retired_rows = [RowSpec(slug="gems", name_template="Hidden Gems", size=5)]
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]
        target = MagicMock()
        target.title = "Hidden Gems" + row_marker(100)
        # A DIFFERENT-titled collection under the same label must NOT be touched — removal matches by
        # title, so the guard has to be load-bearing.
        bystander = MagicMock()
        bystander.title = ctx.config.row_name_template + row_marker(100)
        ctx.plex.find_owned_collections.return_value = [target, bystander]

        report = pipeline_mod.run(ctx, [sarah])

        ctx.plex.delete_owned_collection.assert_called_once()
        assert ctx.plex.delete_owned_collection.call_args.args[0] is target  # exactly the retired row
        assert "Hidden Gems" in report.users[0].diff.deleted
        ctx.plex.create_collection.assert_not_called()

    def test_a_retired_top_seed_copy_is_removed_by_its_ledger_key_and_nothing_else(
        self, ctx: EngineContext, mock_plextv
    ):
        """A row switched to shared is retired as a per-person row even when it is named `{top_seed}` — each
        person's old copy wears a title nothing can recompute, so the ledger key is the only safe handle. A
        copy the ledger does not name (mike's) is left alone, however much its title looks like the row's."""
        ctx.config.rows = []
        ctx.config.rows_defined = True
        ctx.config.retired_rows = [RowSpec(slug="because", name_template="Because you watched {top_seed}", size=5)]
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        section_key = str(ctx.plex.sections.return_value[0].key)
        sarahs_copy = fake_media_item(4242, "Because you watched The Bear" + row_marker(100))
        mikes_copy = fake_media_item(4343, "Because you watched Fargo" + row_marker(200))
        ctx.plex.find_owned_collections.side_effect = lambda section, label: {
            "shortlist_sarah": [sarahs_copy],
            "shortlist_mike": [mikes_copy],
        }.get(label, [])
        ctx.delivered_keys = {("sarah", "because", section_key): 4242}

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=200)])

        ctx.plex.delete_owned_collection.assert_called_once()
        assert ctx.plex.delete_owned_collection.call_args.args[0] is sarahs_copy
        sarah = next(u for u in report.users if u.slug == "sarah")
        assert sarah.removed_deliveries == [{"row_slug": "because", "library_key": section_key}]


class TestRequestsWiring:
    """The request pass only runs when enabled, and it sees the titles the library lacks."""

    def _suggest_a_missing_title(self, ctx: EngineContext) -> None:
        # Candidate 30 is NOT in the library index (which holds only 10 and 20), so it's requestable.
        ctx.tmdb.suggestions.return_value = _ranked(
            [
                {"id": 10, "title": "In Library", "genre_ids": [], "vote_average": 8.0, "vote_count": 900},
                {"id": 30, "title": "Missing Title", "genre_ids": [], "vote_average": 8.4, "vote_count": 800},
            ]
        )

    def test_disabled_by_default_never_calls_the_request_pass(self, ctx: EngineContext, mock_plextv, monkeypatch):
        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]
        self._suggest_a_missing_title(ctx)
        called = []
        monkeypatch.setattr(pipeline_mod.requests_mod, "request_missing", lambda *a, **k: called.append(a))

        report = pipeline_mod.run(ctx, [sarah])

        assert called == []  # requests is None on the config -> no bookkeeping, no pass
        assert report.requests is None

    def test_a_pass_that_raises_reports_why_and_no_title(self, ctx: EngineContext, mock_plextv, monkeypatch):
        from shortlist.engine.models import ArrTarget, RequestConfig

        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]
        self._suggest_a_missing_title(ctx)
        ctx.config.requests = RequestConfig(
            enabled=True,
            radarr=ArrTarget(url="http://radarr.test", api_key="k", quality_profile_id=1, root_folder="/m"),
        )

        def boom(*args, **kwargs):
            raise RuntimeError("no client")

        monkeypatch.setattr(pipeline_mod.requests_mod, "request_missing", boom)
        ctx.mdblist_quota_spent = True

        report = pipeline_mod.run(ctx, [sarah])

        assert "no client" in report.requests.error
        assert report.requests.outcomes == []
        assert report.mdblist_rate_limited, "rows that spent the quota are reported whatever the requests pass did"
        assert report.ok

    def test_enabled_run_feeds_missing_titles_to_the_request_pass(self, ctx: EngineContext, mock_plextv, monkeypatch):
        from shortlist.engine.models import ArrTarget, RequestConfig, RequestReport

        sarah = make_profile("sarah", account_id=100)
        mock_plextv.users = [plextv_user(100, "sarah")]
        self._suggest_a_missing_title(ctx)
        ctx.config.requests = RequestConfig(
            enabled=True,
            radarr=ArrTarget(url="http://radarr.test", api_key="k", quality_profile_id=1, root_folder="/m"),
        )

        captured = {}
        sentinel = RequestReport(considered=1)

        def spy(cfg, tmdb, demand, *, dry_run, already_handled=None, **kw):
            captured["demand"] = demand
            captured["dry_run"] = dry_run
            captured["already_handled"] = already_handled
            return sentinel

        monkeypatch.setattr(pipeline_mod.requests_mod, "request_missing", spy)

        report = pipeline_mod.run(ctx, [sarah])

        # One RowRequest per row that wanted something, carrying that row's OWN demand map.
        rows = {row.slug: row.demand for row in captured["demand"]}
        assert list(rows) == ["picked"]
        # The missing title reached the request pass; the in-library one did not.
        assert (30, MediaType.MOVIE) in rows["picked"]
        assert (10, MediaType.MOVIE) not in rows["picked"]
        assert rows["picked"][(30, MediaType.MOVIE)].demand == 1
        # Its provenance names the row per library: a missing MOVIE renders {library_name} as the
        # movie library ("Movies"), so the inbox shows the same name the row is actually called...
        why = rows["picked"][(30, MediaType.MOVIE)].why
        assert why and why[0].row == "✨ Movies Picked for You"
        # ...and the SLUG beside it, which is the stable identity an approval months later needs to
        # resolve this row's Sonarr/Radarr target. The rendered name cannot serve: it carries the
        # person's display name and their own seed title.
        assert why[0].row_slug == "picked"
        assert report.requests is sentinel

    def test_per_row_pool_attributes_tags_to_the_row_that_surfaced_the_title(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        from shortlist.engine.models import ArrTarget, RequestConfig, RequestReport

        # Two rows for one user: a default one on tmdb_similar (all in-library, nothing missing) and
        # a "Hidden Gems" row on tmdb_discover that surfaces a MISSING title (id 30). The missing
        # title must carry only the discover row's tag (plus the user's), not the default row's.
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="", size=5),  # inherits global -> tmdb_similar
            RowSpec(
                slug="gems",
                name_template="Hidden Gems",
                size=5,
                candidate_sources=["tmdb_discover"],
                request_tag="gems",
            ),
        ]
        sarah = make_profile("sarah", account_id=100, request_tag="sarah")
        mock_plextv.users = [plextv_user(100, "sarah")]
        ctx.tmdb.genre_ids_for.side_effect = lambda tid, mt: [18]
        ctx.tmdb.discover.side_effect = lambda mt, gids, **kw: [
            {"id": 30, "title": "Missing Gem", "genre_ids": [], "vote_average": 8.4}
        ]
        ctx.config.requests = RequestConfig(
            enabled=True,
            radarr=ArrTarget(url="http://radarr.test", api_key="k", quality_profile_id=1, root_folder="/m"),
        )
        captured = {}
        monkeypatch.setattr(
            pipeline_mod.requests_mod,
            "request_missing",
            lambda cfg, tmdb, demand, **kw: captured.setdefault("demand", demand) and RequestReport(),
        )

        report = pipeline_mod.run(ctx, [sarah])

        rows = {row.slug: row.demand for row in captured["demand"]}
        # Only the row whose pool actually surfaced a missing title is in the request pass at all.
        assert list(rows) == ["gems"]
        missing = rows["gems"][(30, MediaType.MOVIE)]
        assert missing.tags == {"sarah", "gems"}  # user tag + the row whose pool surfaced it, not "picked"
        assert missing.demand == 1  # counted once for this user despite multiple rows/pools
        # Distinct-union candidate count spans both pools: {10,20} (similar) and {30} (discover).
        assert report.users[0].counts.candidates == 3

    def _demand_of_a_both_row(self, ctx: EngineContext, mock_plextv, monkeypatch, overrides) -> set:
        """Run one movies-and-TV row whose pool surfaces a missing film (30) and a missing show (40)."""
        from shortlist.engine.models import ArrTarget, RequestConfig, RequestReport

        movies = MagicMock(type="movie", key="1", title="Movies")
        shows = MagicMock(type="show", key="2", title="TV Shows")
        for section in (movies, shows):
            section.collections.return_value = []
        ctx.plex.sections.return_value = [movies, shows]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: shows}
        ctx.delivery_sections = [movies, shows]
        ctx.plex.build_library_index.return_value = {900: 999, 901: 998}
        ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 30, "title": "Missing Film", "genre_ids": [], "vote_average": 8.4, "vote_count": 800}]
            if mt is MediaType.MOVIE
            else [{"id": 40, "name": "Missing Show", "genre_ids": [], "vote_average": 8.4, "vote_count": 800}]
        )
        ctx.history_source.fetch.return_value = [
            *[make_watched("Seed Film", days_ago=i, rating_key=999) for i in range(1, 4)],
            *[make_watched("Seed Show", days_ago=i, rating_key=998, media_type=MediaType.SHOW) for i in range(1, 4)],
        ]
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="Picked", size=5, media="both", request_overrides=overrides)
        ]
        ctx.config.requests = RequestConfig(
            enabled=True,
            radarr=ArrTarget(url="http://radarr.test", api_key="k", quality_profile_id=1, root_folder="/m"),
        )
        captured = {}

        def spy(cfg, tmdb, demand, **kw):
            captured["demand"] = demand
            return RequestReport()

        monkeypatch.setattr(pipeline_mod.requests_mod, "request_missing", spy)
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        return {row.slug: set(row.demand) for row in captured.get("demand", [])}.get("picked", set())

    def test_a_row_with_every_library_on_requests_the_film_and_the_show(self, ctx, mock_plextv, monkeypatch):
        got = self._demand_of_a_both_row(ctx, mock_plextv, monkeypatch, None)
        assert got == {(30, MediaType.MOVIE), (40, MediaType.SHOW)}

    def test_turning_the_tv_library_off_drops_the_show_and_keeps_the_film(self, ctx, mock_plextv, monkeypatch):
        from shortlist.engine.models import RequestOverrides

        got = self._demand_of_a_both_row(ctx, mock_plextv, monkeypatch, RequestOverrides(skip_library_keys=("2",)))
        assert got == {(30, MediaType.MOVIE)}

    def test_turning_every_library_off_requests_nothing_for_the_row(self, ctx, mock_plextv, monkeypatch):
        from shortlist.engine.models import RequestOverrides

        got = self._demand_of_a_both_row(ctx, mock_plextv, monkeypatch, RequestOverrides(skip_library_keys=("1", "2")))
        assert got == set()

    def test_a_library_split_off_a_row_does_not_leak_its_seeds_into_the_main_groups_requests(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        """TV Shows and Anime share a type, so #162 splits them off; the row's own group keeps the unchanged
        spec (every library's seeds) over Movies alone. With TV Shows off, a show only a TV watch led to must
        not be requested through that group just because Anime is still on."""
        from shortlist.engine.models import ArrTarget, RequestConfig, RequestOverrides, RequestReport

        movies = MagicMock(type="movie", key="1", title="Movies")
        tv = MagicMock(type="show", key="2", title="TV Shows")
        anime = MagicMock(type="show", key="3", title="Anime")
        for section in (movies, tv, anime):
            section.collections.return_value = []
        ctx.plex.sections.return_value = [movies, tv, anime]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: tv}
        ctx.delivery_sections = [movies, tv, anime]
        indexes = {id(movies): {600: 9600}, id(tv): {800: 9800}, id(anime): {700: 9700}}
        ctx.plex.build_library_index.side_effect = lambda sec: indexes[id(sec)]
        leads_to = {600: (30, "title"), 800: (40, "name"), 700: (50, "name")}

        def suggest(tid, mt):
            found, key = leads_to[tid]
            return _ranked([{"id": found, key: f"t{found}", "genre_ids": [], "vote_average": 8.4, "vote_count": 800}])

        ctx.tmdb.suggestions.side_effect = suggest
        ctx.history_source.fetch.return_value = [
            make_watched("Seed Film", days_ago=1, rating_key=9600),
            make_watched("TV Watch", days_ago=2, rating_key=9800, media_type=MediaType.SHOW),
            make_watched("Anime Watch", days_ago=3, rating_key=9700, media_type=MediaType.SHOW),
        ]
        ctx.config.min_history = 1
        ctx.config.requests = RequestConfig(
            enabled=True,
            radarr=ArrTarget(url="http://radarr.test", api_key="k", quality_profile_id=1, root_folder="/m"),
        )
        mock_plextv.users = [plextv_user(100, "sarah")]
        captured = {}

        def spy(cfg, tmdb, demand, **kw):
            captured["demand"] = demand
            return RequestReport()

        monkeypatch.setattr(pipeline_mod.requests_mod, "request_missing", spy)

        def demand_with(overrides):
            ctx.config.rows = [
                RowSpec(slug="picked", name_template="Picked", size=5, media="both", request_overrides=overrides)
            ]
            pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])
            return {row.slug: {k.tmdb_id for k in row.demand} for row in captured["demand"]}.get("picked", set())

        assert demand_with(None) == {30, 40, 50}
        assert demand_with(RequestOverrides(skip_library_keys=("2",))) == {30, 50}


class TestAutoUserTag:
    """The global "tag requests by person" switch and its per-row override.

    Tagging each request with the wanting person's slug is how the owner sees, from inside
    Sonarr/Radarr, WHO a title was added for — the inbox's why-line never reaches the Arr. Off by
    default, so an upgrade tags nothing until it is switched on. A row's own `auto_user_tag`
    overrides the global in either direction (None -> inherit), and an explicit per-user tag always
    beats the automatic slug: someone with a hand-set tag keeps it.
    """

    def _missing_tags(
        self,
        ctx: EngineContext,
        mock_plextv,
        monkeypatch,
        *,
        global_on: bool,
        row_override: bool | None,
        user_tag: str = "",
    ) -> set[str]:
        """Tags on the one missing title, for a single "gems" row that surfaced it."""
        from shortlist.engine.models import ArrTarget, RequestConfig, RequestReport

        ctx.config.rows = [
            RowSpec(
                slug="gems",
                name_template="Hidden Gems",
                size=5,
                candidate_sources=["tmdb_discover"],
                request_tag="gems",
                auto_user_tag=row_override,
            )
        ]
        sarah = make_profile("sarah", account_id=100, request_tag=user_tag)
        mock_plextv.users = [plextv_user(100, "sarah")]
        ctx.tmdb.genre_ids_for.side_effect = lambda tid, mt: [18]
        ctx.tmdb.discover.side_effect = lambda mt, gids, **kw: [
            {"id": 30, "title": "Missing Gem", "genre_ids": [], "vote_average": 8.4}
        ]
        ctx.config.requests = RequestConfig(
            enabled=True,
            radarr=ArrTarget(url="http://radarr.test", api_key="k", quality_profile_id=1, root_folder="/m"),
            auto_user_tag=global_on,
        )
        captured = {}
        monkeypatch.setattr(
            pipeline_mod.requests_mod,
            "request_missing",
            lambda cfg, tmdb, demand, **kw: captured.setdefault("demand", demand) and RequestReport(),
        )

        pipeline_mod.run(ctx, [sarah])

        rows = {row.slug: row.demand for row in captured["demand"]}
        return rows["gems"][(30, MediaType.MOVIE)].tags

    def test_off_by_default_tags_no_username(self, ctx: EngineContext, mock_plextv, monkeypatch):
        # The upgrade case: nobody has touched the setting, so the Arr sees only the row's own tag.
        tags = self._missing_tags(ctx, mock_plextv, monkeypatch, global_on=False, row_override=None)
        assert tags == {"gems"}

    def test_global_switch_tags_the_users_slug(self, ctx: EngineContext, mock_plextv, monkeypatch):
        tags = self._missing_tags(ctx, mock_plextv, monkeypatch, global_on=True, row_override=None)
        assert tags == {"gems", "sarah"}

    def test_row_override_off_beats_the_global_switch(self, ctx: EngineContext, mock_plextv, monkeypatch):
        # A row opting out still keeps its OWN tag — only the person's slug is suppressed.
        tags = self._missing_tags(ctx, mock_plextv, monkeypatch, global_on=True, row_override=False)
        assert tags == {"gems"}

    def test_row_override_on_beats_the_global_switch(self, ctx: EngineContext, mock_plextv, monkeypatch):
        tags = self._missing_tags(ctx, mock_plextv, monkeypatch, global_on=False, row_override=True)
        assert tags == {"gems", "sarah"}

    def test_an_explicit_user_tag_replaces_the_automatic_slug(self, ctx: EngineContext, mock_plextv, monkeypatch):
        # Not layered: someone who set "vip" by hand chose their tag, and getting "vip" AND "sarah"
        # is the clutter the automatic tag was dropped for in the first place.
        tags = self._missing_tags(ctx, mock_plextv, monkeypatch, global_on=True, row_override=None, user_tag="vip")
        assert tags == {"gems", "vip"}

    def test_the_slug_reaches_the_arr_client_as_a_real_tag(self, ctx: EngineContext, mock_plextv, monkeypatch):
        """The join nothing else covers: the switch is read at one end of the run and the tag is sent
        at the other, and every test either side of this stops at `MissingTitle.tags`. Runs the REAL
        request pass so a break anywhere in between shows up here."""
        from shortlist.engine import requests as requests_mod
        from shortlist.engine.models import ArrTarget, RequestConfig
        from tests.unit.requests_support import FakeArr

        radarr = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: radarr)

        ctx.config.rows = [
            RowSpec(slug="gems", name_template="Hidden Gems", size=5, candidate_sources=["tmdb_discover"])
        ]
        # A slug with an underscore, because that is what a two-word Plex name produces. It reaches
        # the client verbatim; turning it into `guest-user` for the Arr's charset is the CLIENT's job
        # and is pinned separately (`test_arr.py::TestRadarrAddMovie::test_tags_are_sanitized_to_the_arr_charset`).
        guest = make_profile("Guest", account_id=100, slug="guest_user")
        mock_plextv.users = [plextv_user(100, "Guest")]
        ctx.tmdb.genre_ids_for.side_effect = lambda tid, mt: [18]
        ctx.tmdb.discover.side_effect = lambda mt, gids, **kw: [
            {"id": 30, "title": "Missing Gem", "genre_ids": [], "vote_average": 9.0, "vote_count": 900}
        ]
        ctx.config.requests = RequestConfig(
            enabled=True,
            radarr=ArrTarget(url="http://radarr.test", api_key="k", quality_profile_id=1, root_folder="/m"),
            auto_user_tag=True,
            auto_min_demand=1,  # one person is enough, or nothing is SENT and there is no call to assert
        )

        pipeline_mod.run(ctx, [guest])

        assert radarr.tag_calls == [{"guest_user"}], "the wanting person's slug never reached Radarr"

    def test_an_explicit_user_tag_survives_a_row_opting_out(self, ctx: EngineContext, mock_plextv, monkeypatch):
        # `auto_user_tag` governs the AUTOMATIC slug only. A tag the owner typed on a person is not
        # Shortlist's to drop, or turning the switch off on one row would silently unpick it.
        tags = self._missing_tags(ctx, mock_plextv, monkeypatch, global_on=True, row_override=False, user_tag="vip")
        assert tags == {"gems", "vip"}


class TestEffectiveRowSources:
    """candidate_sources (or the global default) is the single source of truth for every row —
    llm_web included. A shared row takes the same path as a per-person one, so one cell covers both."""

    def _spec(self, *, sources=None) -> RowSpec:
        return RowSpec(slug="r", name_template="", size=10, candidate_sources=sources or [])

    def test_llm_web_is_kept_for_a_row(self):
        from shortlist.engine.rows import effective_row_sources

        srcs = effective_row_sources(self._spec(), ["tmdb_similar", "llm_web", "trakt"])
        assert set(srcs) == {"tmdb_similar", "llm_web", "trakt"}

    def test_a_rows_own_sources_win_over_the_default(self):
        from shortlist.engine.rows import effective_row_sources

        srcs = effective_row_sources(self._spec(sources=["tmdb_discover"]), ["tmdb_similar", "llm_web"])
        assert srcs == ("tmdb_discover",)


class TestASettingsChangeRebuildsTheRow:
    """Changing a setting that decides row contents must take effect on the next run.

    Freshness suppresses churn when nothing changed. It was also delaying changes made on purpose:
    raising "Recent releases" on a real server left 36 of 42 rows redelivering byte-identical picks
    for up to a fortnight, which reads as the setting being broken.
    """

    RUN_DAY = date(2026, 6, 15).toordinal()
    KEY = ("sarah", "picked", "1")

    def _ctx(self, ctx: EngineContext, *, recency: float) -> None:
        movies = MagicMock(type="movie", key="1", title="Movies")
        ctx.plex.sections.return_value = [movies]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
        ctx.plex.build_library_index.return_value = {900: 999, **{i: 2000 + i for i in range(10, 20)}}
        pool = [
            {
                "id": i,
                "title": f"T{i}",
                "genre_ids": [],
                "vote_average": 8.0,
                "release_date": f"{1970 + (i - 10) * 6}-01-01",
            }
            for i in range(10, 20)
        ]
        ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked(pool)
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=1, rating_key=999)]
        # A cadence of 0 = frozen. Nothing but a recipe change may rebuild this row.
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="", size=4, media="movie", refresh_days=0, recency=recency)
        ]
        ctx.config.min_history = 1
        ctx.config.candidates_pre_rank = 50
        ctx.run_day = self.RUN_DAY

    def _prior(self, recipe: str):
        return [
            Pick(
                tmdb_id=t,
                rating_key=2000 + t,
                title=f"T{t}",
                rank=i + 1,
                reason="kept",
                media_type=MediaType.MOVIE,
                collection_slug="picked",
                section_key="1",
                library="Movies",
                recipe=recipe,
            )
            for i, t in enumerate([10, 11, 12, 13])
        ]

    def _run(self, ctx, mock_plextv):
        mock_plextv.users = [plextv_user(100, "sarah")]
        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])
        picks = next(e for e in report.users[0].breakdown if e["library_title"] == "Movies")["picks"]
        return [p["tmdb_id"] for p in picks]

    def test_a_frozen_row_still_redelivers_unchanged_when_nothing_changed(self, ctx, mock_plextv):
        """The control. Same settings, frozen row — the cadence must still do its job."""
        self._ctx(ctx, recency=0.0)
        from shortlist.engine.rows import RowPolicy, _rating_key_resolver, row_recipe

        policy = RowPolicy(
            ctx=ctx,
            user=make_profile("sarah", account_id=100),
            cfg=ctx.config,
            specs=ctx.config.rows,
            library_index={},
            report=MagicMock(),
            resolve=_rating_key_resolver({}),
        )
        same = row_recipe(policy, ctx.config.rows[0])
        ctx.previous_picks = {self.KEY: self._prior(same)}
        ctx.previous_recipes = {self.KEY: same}

        assert self._run(ctx, mock_plextv) == [10, 11, 12, 13]

    def test_changing_a_setting_rebuilds_a_frozen_row_immediately(self, ctx, mock_plextv):
        """The fix. The stored row was built at recency 0; tonight the row is at 1.0, so it must
        rebuild now rather than wait — and a frozen row would otherwise wait for ever."""
        self._ctx(ctx, recency=1.0)
        ctx.previous_picks = {self.KEY: self._prior("media=movie|recency=0.0|stale")}
        ctx.previous_recipes = {self.KEY: "media=movie|recency=0.0|stale"}

        delivered = self._run(ctx, mock_plextv)

        assert delivered != [10, 11, 12, 13], "a changed setting did not rebuild the row"
        assert delivered == [19, 18, 17, 16], f"expected the newest four at full recency, got {delivered}"

    def test_a_row_with_no_recorded_recipe_is_left_alone(self, ctx, mock_plextv):
        """Picks predating this feature carry no recipe. Treating unknown as a mismatch would
        rebuild every row on every server the first night after an upgrade — the exact churn
        the cadence exists to prevent."""
        self._ctx(ctx, recency=1.0)
        ctx.previous_picks = {self.KEY: self._prior("")}
        ctx.previous_recipes = {}

        assert self._run(ctx, mock_plextv) == [10, 11, 12, 13]

    def test_the_delivered_picks_carry_tonights_recipe(self, ctx, mock_plextv):
        """Without this the row rebuilds on every run for ever, because the stored recipe never
        catches up with the settings."""
        self._ctx(ctx, recency=1.0)
        ctx.previous_picks = {self.KEY: self._prior("stale")}
        ctx.previous_recipes = {self.KEY: "stale"}
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        recipes = {p.recipe for p in report.users[0].picks}
        assert recipes and "stale" not in recipes, f"picks kept the old recipe: {recipes}"
        assert len(recipes) == 1, f"one row delivered two recipes: {recipes}"


class TestBuiltAtStamping:
    """`built_at` says when a row's CONTENTS were last chosen — the clock the idle hold measures.

    Deliberately not "when were these picks last written": a carried-forward row is re-persisted
    under every run, so a stamp that moved with delivery would report every row as newly built, the
    ceiling would never expire, and "watched since it was built" would be false for everyone.
    """

    KEY = ("sarah", "picked", "1")

    def _ctx(self, ctx: EngineContext, *, refresh_days: int) -> None:
        movies = MagicMock(type="movie", key="1", title="Movies")
        ctx.plex.sections.return_value = [movies]
        ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
        ctx.plex.build_library_index.return_value = {900: 999, **{i: 2000 + i for i in range(10, 20)}}
        pool = [{"id": i, "title": f"T{i}", "genre_ids": [], "vote_average": 8.0} for i in range(10, 20)]
        ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked(pool)
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=1, rating_key=999)]
        ctx.config.rows = [RowSpec(slug="picked", name_template="", size=3, media="movie", refresh_days=refresh_days)]
        ctx.config.min_history = 1
        ctx.run_day = date(2026, 6, 15).toordinal()
        ctx.run_at = NOW

    def _run(self, ctx, mock_plextv):
        mock_plextv.users = [plextv_user(100, "sarah")]
        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])
        picks = report.users[0].picks
        assert picks, "the run delivered no picks"
        return picks

    def test_a_rebuild_stamps_this_runs_time(self, ctx: EngineContext, mock_plextv):
        """Deliberately does NOT set `ctx.run_at` — `pipeline.run` deriving it from the report's own
        start is what has to make this pass. Every other test here assigns it, so without this one
        that assignment could be deleted and the whole feature would go inert (no clock = never held,
        every pick stamped None) with the suite still green."""
        self._ctx(ctx, refresh_days=1)
        ctx.run_at = None

        mock_plextv.users = [plextv_user(100, "sarah")]
        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert report.users[0].picks
        assert {p.built_at for p in report.users[0].picks} == {report.started_at}

    def test_a_carried_forward_row_keeps_the_original_stamp(self, ctx: EngineContext, mock_plextv):
        """The load-bearing half. Re-stamping here would make every row permanently "just built":
        the ceiling could never expire and nothing would ever look watched-since."""
        built = NOW - timedelta(days=9)
        self._ctx(ctx, refresh_days=0)  # frozen: always a reuse night
        ctx.previous_picks = {
            self.KEY: [
                Pick(
                    tmdb_id=t,
                    rating_key=2000 + t,
                    title=f"T{t}",
                    rank=i + 1,
                    reason="kept",
                    media_type=MediaType.MOVIE,
                    collection_slug="picked",
                    section_key="1",
                    library="Movies",
                    built_at=built,
                )
                for i, t in enumerate([17, 18, 19])
            ]
        }
        ctx.previous_recipes = {}

        assert {p.built_at for p in self._run(ctx, mock_plextv)} == {built}

    def test_a_carry_forward_of_unstamped_picks_stays_unstamped(self, ctx: EngineContext, mock_plextv):
        """Unknown must stay unknown until something is actually re-picked.

        Stamping `now` here says "the contents were decided tonight" about a night on which nothing
        was decided. That stamp is then newer than a watch that really did happen after the true
        build, so the next due night holds a row that has new watches to answer to — for every row on
        the server the night after 0086 lands, and for everyone who has just graduated from cold
        start (the cold branch stamps nothing either).
        """
        self._ctx(ctx, refresh_days=0)  # frozen: always a reuse night
        ctx.previous_picks = {
            self.KEY: [
                Pick(
                    tmdb_id=t,
                    rating_key=2000 + t,
                    title=f"T{t}",
                    rank=i + 1,
                    reason="kept",
                    media_type=MediaType.MOVIE,
                    collection_slug="picked",
                    section_key="1",
                    library="Movies",
                )  # no built_at — a pre-0086 or cold-start row
                for i, t in enumerate([17, 18, 19])
            ]
        }
        ctx.previous_recipes = {}

        assert {p.built_at for p in self._run(ctx, mock_plextv)} == {None}

    def test_a_refresh_night_re_stamps_every_pick_including_the_survivors(self, ctx: EngineContext, mock_plextv):
        """A refresh re-decides the whole row — the two-thirds that survived were re-ranked against
        tonight's pool and kept on purpose. Leaving their old stamps would make the row read as
        older than its contents and expire the ceiling early."""
        self._ctx(ctx, refresh_days=1)
        ctx.previous_picks = {
            self.KEY: [
                Pick(
                    tmdb_id=t,
                    rating_key=2000 + t,
                    title=f"T{t}",
                    rank=i + 1,
                    reason="kept",
                    media_type=MediaType.MOVIE,
                    collection_slug="picked",
                    section_key="1",
                    library="Movies",
                    built_at=NOW - timedelta(days=9),
                )
                for i, t in enumerate([10, 11, 12])
            ]
        }
        ctx.previous_recipes = {}

        assert {p.built_at for p in self._run(ctx, mock_plextv)} == {NOW}
