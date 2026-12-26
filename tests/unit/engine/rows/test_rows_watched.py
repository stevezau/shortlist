"""Which titles count as watched or started, and how a row caps, prefers and pads with them."""

from shortlist.engine.models import MediaType
from shortlist.engine.picking.picker import build_picks
from shortlist.engine.rows.picking import _apply_watched_cap, _prefer_watched
from shortlist.engine.rows.watched import started_shows, watched_titles
from tests.conftest import make_candidate, make_seed
from tests.unit.engine.rows.rows_support import make_pick


class TestWatchedTitles:
    """The finished-title set: a movie you watched, or a show past the engaged floor — but not a partway
    show or one with a new season."""

    def _finished(self, movies, plays, episodes):
        # Plex gives per-show (viewed, total) counts; the old split plays/episodes dicts merge into that.
        watched_shows = {tid: (viewed, episodes.get(tid)) for tid, viewed in plays.items()}
        return watched_titles(set(movies), watched_shows)

    def test_counts_finished_movies_and_shows_but_not_partial(self):
        # movie 1 watched; show 10 finished (9 of 10 eps); show 20 partway (2 of 10); show 30 well
        # past the scaled floor of a 40-ep show (8 >= 15% of 40 = 6), so counts as finished.
        # Show 40: only 2 eps of a 40-ep show = below the scaled floor (6), still fresh.
        finished = self._finished(
            movies={1},
            plays={10: 9, 20: 2, 30: 8, 40: 2},
            episodes={10: 10, 20: 10, 30: 40, 40: 40},
        )
        assert (1, MediaType.MOVIE) in finished  # finished movie
        assert (10, MediaType.SHOW) in finished  # finished show (9 >= min(10*0.9, floor 3) = 3)
        assert (20, MediaType.SHOW) not in finished  # partway (2 < floor 3) -> still recommend
        assert (30, MediaType.SHOW) in finished  # 8 >= floor max(3, 40*0.15=6) = 6 -> counts as watched
        assert (40, MediaType.SHOW) not in finished  # 2 < floor 6 -> eligible again

    def test_unknown_episode_count_is_treated_as_finished(self):
        finished = self._finished(movies=set(), plays={10: 3}, episodes={})
        assert (10, MediaType.SHOW) in finished  # can't tell -> count as finished, don't re-recommend

    def test_a_returning_show_watched_a_lot_but_far_from_the_end_still_counts(self):
        # Gold Rush on a large production server: 160 of 226 episodes = far short of the end — but 160 plays clearly
        # means they're watching it, so the season-worth floor counts it as watched (was recommended).
        finished = self._finished(movies=set(), plays={40: 160}, episodes={40: 226})
        assert (40, MediaType.SHOW) in finished

    def test_a_lightly_sampled_show_is_still_a_fresh_pick(self):
        # A handful of episodes of a big show: below the floor, so recommendable.
        # With _ENGAGED_EPISODES=3, need <3 plays to stay fresh: 2 of 226 is well below it.
        finished = self._finished(movies=set(), plays={40: 2}, episodes={40: 226})
        assert (40, MediaType.SHOW) not in finished

    def test_a_near_complete_short_show_is_finished(self):
        # 8 of 9 episodes: caught up on a returning show whose newest episode just aired (issue #12).
        assert (10, MediaType.SHOW) in self._finished(movies=set(), plays={10: 8}, episodes={10: 9})


class TestWatchedCap:
    """The percentage cap: at most `floor(k*pct)` of a row may be already-finished; the rest is
    backfilled from fresh candidates."""

    def test_a_cap_of_one_keeps_one_watched_pick_and_backfills_the_rest(self):
        # 5 picks, first 3 already finished. Cap at 20% of 5 = 1 watched; the other two are dropped
        # and backfilled from fresh candidates 90, 91.
        watched = {(1, MediaType.MOVIE), (2, MediaType.MOVIE), (3, MediaType.MOVIE)}
        picks = [make_pick(i) for i in (1, 2, 3, 4, 5)]
        candidates = [make_candidate(i, f"c{i}") for i in (1, 2, 3, 4, 5, 90, 91)]
        out = _apply_watched_cap(picks, candidates, watched, k=5, pct=0.2)
        assert len(out) == 5
        kept_watched = [p for p in out if (p.tmdb_id, p.media_type) in watched]
        assert len(kept_watched) == 1, "only floor(5*0.2)=1 finished title may remain"
        assert {90, 91} <= {p.tmdb_id for p in out}, "freed slots backfilled from fresh candidates"

    def test_full_pct_keeps_every_watched_pick(self):
        watched = {(1, MediaType.MOVIE), (2, MediaType.MOVIE)}
        picks = [make_pick(i) for i in (1, 2, 3)]
        out = _apply_watched_cap(picks, [make_candidate(i, f"c{i}") for i in (1, 2, 3)], watched, k=3, pct=1.0)
        assert {p.tmdb_id for p in out} == {1, 2, 3}  # no filtering at 100%

    def test_full_pct_still_shows_unwatched_first_which_is_why_rewatch_exists(self):
        """The distinction the "Happy to see again" template turned on: even at 100% the cap is a
        CEILING, so a library with unwatched candidates yields an unwatched-led row."""
        watched = {(1, MediaType.MOVIE)}
        picks = [make_pick(i) for i in (1, 2, 3)]  # ranking put the finished title first
        out = _apply_watched_cap(picks, [make_candidate(i, f"c{i}") for i in (1, 2, 3)], watched, k=3, pct=1.0)
        assert [(p.tmdb_id, p.rank) for p in out] == [(2, 1), (3, 2), (1, 3)]


class TestPreferWatched:
    """The rewatch ordering: finished titles first, unwatched only to fill. The inverse of the cap."""

    def test_finished_titles_come_first(self):
        watched = {(3, MediaType.MOVIE), (4, MediaType.MOVIE)}
        picks = [make_pick(i) for i in (1, 2, 3, 4)]
        out = _prefer_watched(picks, [make_candidate(i, f"c{i}") for i in (1, 2, 3, 4)], watched, k=4)

        assert [p.tmdb_id for p in out[:2]] == [3, 4], "the rewatches lead the row"
        assert [p.rank for p in out] == [1, 2, 3, 4], "ranks are restamped in the delivered order"

    def test_a_thin_rewatch_pool_is_topped_up_rather_than_left_short(self):
        """A half-empty shelf reads as broken. Filling it with fresh titles is the honest degradation —
        the row still leads with every rewatch it could find."""
        watched = {(3, MediaType.MOVIE)}
        picks = [make_pick(3)]
        candidates = [make_candidate(i, f"c{i}") for i in (3, 7, 8)]
        out = _prefer_watched(picks, candidates, watched, k=3)

        assert len(out) == 3
        assert out[0].tmdb_id == 3
        assert {7, 8} == {p.tmdb_id for p in out[1:]}

    def test_it_never_repeats_a_title_it_already_kept(self):
        watched = {(3, MediaType.MOVIE)}
        # `3` is both a pick and a candidate: padding must not re-admit what is already in the row.
        out = _prefer_watched([make_pick(3)], [make_candidate(i, f"c{i}") for i in (3, 7)], watched, k=2)
        assert [p.tmdb_id for p in out] == [3, 7]


class TestStartedShows:
    """ "A series to start" — stricter than the finished filter, which lets a part-watched show through."""

    def test_one_viewed_episode_disqualifies_a_show(self):
        watched_shows = {10: (1, 40), 11: (0, 12), 12: (40, 40)}

        started = started_shows(watched_shows)

        assert (10, MediaType.SHOW) in started, "1 of 40 episodes is still STARTED"
        assert (11, MediaType.SHOW) not in started, "never opened — the only kind this row wants"
        assert (12, MediaType.SHOW) in started
        # The point of the flag: the normal filter lets the barely-started show straight through.
        assert (10, MediaType.SHOW) not in watched_titles(set(), watched_shows)

    def test_a_show_with_an_unknown_episode_count_still_counts_as_started(self):
        assert (10, MediaType.SHOW) in started_shows({10: (3, None)})


class TestPreferWatchedPadding:
    """Padding must genuinely prefer rewatches — which one combined candidate list cannot express."""

    def test_watched_spares_win_the_slots_even_when_fresh_ones_spread_across_more_seeds(self):
        """`_pad_picks` -> `build_picks` -> `diversify_by_seed` round-robins one candidate per SEED.

        Rewatches tend to share a seed (same taste); fresh titles spread across many. So a single
        [watched, fresh] list gets interleaved and most slots go to fresh titles — the preference the
        comment claims is silently lost. Seedless candidates (as the other tests use) cannot catch it:
        one queue preserves order.
        """
        watched_ids = set(range(200, 210))
        watched = {(i, MediaType.MOVIE) for i in watched_ids}
        one_seed = [make_seed(1, 1.0)]
        spare_watched = [make_candidate(i, f"w{i}", seeds=one_seed) for i in watched_ids]
        # Fresh titles across five different seeds — five queues to the rewatches' one.
        spare_fresh = [make_candidate(300 + i, f"f{i}", seeds=[make_seed(10 + (i % 5), 1.0)]) for i in range(20)]

        out = _prefer_watched(
            [make_pick(200)], [*spare_watched, *spare_fresh], watched | {(200, MediaType.MOVIE)}, k=10
        )

        rewatches = [p for p in out if (p.tmdb_id, p.media_type) in watched or p.tmdb_id == 200]
        assert len(out) == 10
        assert len(rewatches) == 10, f"every slot had a rewatch available, got {[p.tmdb_id for p in out]}"

    def test_a_full_row_of_mostly_fresh_picks_still_gives_way_to_spare_rewatches(self):
        """`build_picks` hands back a FULL row interleaved across seeds, so there is nothing to pad — and
        cutting `[*seen, *fresh]` to k kept the fresh titles while finished spares sat unused (#114:
        three finished candidates for four slots delivered one)."""
        seeds = [make_seed(s, 1.0) for s in (1, 2, 3, 4)]
        candidates = [
            make_candidate(100 + n * 10 + j, f"c{n}{j}", seeds=[s]) for n, s in enumerate(seeds) for j in range(3)
        ]
        watched = {(c.tmdb_id, c.media_type) for c in candidates if c.seeds[0].tmdb_id == 1}

        out = _prefer_watched(build_picks(candidates, 4), candidates, watched, k=4)

        assert sum((p.tmdb_id, p.media_type) in watched for p in out) == 3, [p.tmdb_id for p in out]

    def test_a_carried_row_is_not_reshuffled_to_make_room(self):
        """On a carry-forward night the row is meant to stay byte-identical, so delivery skips the Plex
        write. Evicting a fresh title for a spare rewatch there would re-write it for nothing."""
        watched = {(1, MediaType.MOVIE), (2, MediaType.MOVIE)}
        carried = [make_pick(1), make_pick(9)]

        out = _prefer_watched(carried, [make_candidate(2, "spare")], watched, k=2, reselect=False)

        assert [p.tmdb_id for p in out] == [1, 9]
