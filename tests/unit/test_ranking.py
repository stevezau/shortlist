import math
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from types import SimpleNamespace
from typing import ClassVar

import pytest
from loguru import logger

from shortlist.engine.models import Candidate, MediaType, Pick, RowSpec, Seed, UserProfile, UserType
from shortlist.engine.ranking import (
    OLDER_BOOST_MAX,
    OLDER_BOOST_YEARS,
    RECENCY_HALF_LIFE_YEARS,
    cut_per_media_type,
    diversify_by_seed,
    pre_rank,
    recency_factor,
    score,
)
from tests.conftest import make_candidate


def seed(tmdb_id: int, weight: float) -> Seed:
    return Seed(tmdb_id=tmdb_id, title=f"seed{tmdb_id}", media_type=MediaType.MOVIE, weight=weight)


class TestScore:
    def test_seed_frequency_raises_the_score(self):
        one = make_candidate(1, "One", seeds=[seed(1, 1.0)])
        two = make_candidate(2, "Two", seeds=[seed(1, 1.0), seed(2, 1.0)])
        assert score(two) > score(one)

    def test_unrated_gets_neutral_prior_not_zero(self):
        unrated = make_candidate(1, "Unrated", rating=0.0)
        assert score(unrated) > 0

    def test_a_seedless_candidate_is_not_worthless(self):
        """Provenance ADDS, it doesn't multiply. When score was `seed_frequency x rating x weight`,
        every title from a seedless source (tmdb_discover / llm_library / llm_web) scored exactly 0
        and sorted below the worst seeded one — so those three sources never reached the curator."""
        seedless = make_candidate(1, "Great", rating=9.5, seeds=[])
        assert score(seedless) > 0

    def test_a_great_seedless_title_beats_a_poor_seeded_one(self):
        seedless = make_candidate(1, "Great", rating=9.5, seeds=[])
        seeded_but_poor = make_candidate(2, "Meh", rating=2.0, seeds=[seed(1, 0.5)])
        assert score(seedless) > score(seeded_but_poor)

    def test_seeds_still_win_all_else_equal(self):
        seeded = make_candidate(1, "Seeded", rating=7.0, seeds=[seed(1, 1.0)])
        seedless = make_candidate(2, "Seedless", rating=7.0, seeds=[])
        assert score(seeded) > score(seedless)


class TestPreRank:
    def test_keeps_top_n_by_score(self):
        cands = [make_candidate(i, f"m{i}", rating=float(i)) for i in range(1, 6)]
        top = pre_rank(cands, keep=2)
        assert [c.tmdb_id for c in top] == [5, 4]

    def test_stable_tiebreak_by_title(self):
        a = make_candidate(1, "Alpha", rating=7.0)
        b = make_candidate(2, "Beta", rating=7.0)
        assert [c.title for c in pre_rank([b, a], keep=2)] == ["Alpha", "Beta"]

    def test_a_flooding_source_cannot_shut_the_others_out(self):
        """The bug this exists to prevent: 30 seeds x TMDB suggestions is hundreds of seeded
        candidates, so a global sort handed the curator 40 tmdb_similar titles and nothing else —
        the LLM sources we paid for never reached it. Every source now gets a turn."""
        pool = [
            make_candidate(100 + i, f"sim{i}", rating=6.0, seeds=[seed(1, 1.0)], sources={"tmdb_similar"})
            for i in range(600)
        ]
        pool += [
            make_candidate(200 + i, f"disc{i}", rating=8.0, seeds=[], sources={"tmdb_discover"}) for i in range(20)
        ]
        pool += [make_candidate(300 + i, f"lib{i}", rating=9.0, seeds=[], sources={"llm_library"}) for i in range(20)]

        kept = pre_rank(pool, keep=30)

        by_source = {
            s: sum(1 for c in kept if s in c.sources) for s in ("tmdb_similar", "tmdb_discover", "llm_library")
        }
        assert all(count == 10 for count in by_source.values()), by_source

    def test_a_narrow_source_running_out_gives_its_slack_to_the_others(self):
        pool = [make_candidate(100 + i, f"sim{i}", rating=6.0, sources={"tmdb_similar"}) for i in range(50)]
        pool += [make_candidate(300 + i, f"lib{i}", rating=9.0, seeds=[], sources={"llm_library"}) for i in range(3)]

        kept = pre_rank(pool, keep=20)

        assert len(kept) == 20  # no slots wasted on a source with nothing left to offer
        assert sum(1 for c in kept if "llm_library" in c.sources) == 3  # all it had
        assert sum(1 for c in kept if "tmdb_similar" in c.sources) == 17

    def test_a_title_two_sources_both_found_is_only_kept_once(self):
        both = make_candidate(1, "Both", rating=8.0, sources={"tmdb_similar", "llm_library"})
        others = [make_candidate(10 + i, f"o{i}", rating=5.0, sources={"tmdb_similar"}) for i in range(5)]

        kept = pre_rank([both, *others], keep=3)

        assert [c.tmdb_id for c in kept].count(1) == 1

    def test_untagged_candidates_still_rank(self):
        """Candidates built by hand (cold start, tests) carry no source tag and must not vanish."""
        pool = [make_candidate(i, f"m{i}", rating=float(i)) for i in range(1, 6)]
        assert len(pre_rank(pool, keep=3)) == 3

    def test_the_order_it_returns_after_a_cut_still_weighs_genre_avoidance(self):
        """The cut honoured the dial and the final sort dropped it, so a pool larger than the cut came back
        in base-score order — and `diversify_by_seed`, which builds the row best-first, put an avoided
        genre back on top. Without a cut the same three titles came back in the dialled order."""
        avoided = make_candidate(1, "Avoided", rating=9.0, genre_penalty=-0.5)
        liked = make_candidate(2, "Liked", rating=8.0)
        third = make_candidate(3, "Third", rating=5.0)
        fourth = make_candidate(4, "Fourth", rating=1.0)

        uncut = pre_rank([avoided, liked, third], keep=3, genre_avoidance=1.0)
        cut = pre_rank([avoided, liked, third, fourth], keep=3, genre_avoidance=1.0)

        assert [c.title for c in uncut] == ["Liked", "Avoided", "Third"]
        assert [c.title for c in cut] == ["Liked", "Avoided", "Third"]

    def test_the_order_it_returns_after_a_cut_still_weighs_franchise(self):
        other = make_candidate(1, "Other", rating=9.0)
        sequel = make_candidate(2, "Sequel", rating=8.0, in_seed_franchise=True)
        filler = [make_candidate(i, f"f{i}", rating=1.0) for i in (3, 4)]

        cut = pre_rank([other, sequel, *filler], keep=3, franchise=1.0)
        uncut = pre_rank([other, sequel, filler[0]], keep=3, franchise=1.0)

        assert [c.title for c in cut][:2] == [c.title for c in uncut][:2]


NOW = 2026  # every recency test states the year explicitly — the engine never reads a wall clock


class TestRecencyFactor:
    """The release-date weight: `0.5 ** (age / HALF_LIFE * recency)`. Multiplied into `score`, so it
    scales a candidate's standing rather than filtering it — an old title is never banned, it just
    has to be a better match to win the slot."""

    def test_off_by_default_so_ranking_is_unchanged(self):
        """recency 0.0 must be EXACTLY 1.0, not merely close: it is what every existing install runs
        at, and a 0.999 here would silently re-order every row on the server."""
        assert recency_factor(1994, NOW, 0.0) == 1.0

    def test_a_title_from_this_year_is_never_penalised(self):
        assert recency_factor(NOW, NOW, 1.0) == 1.0

    def test_one_half_life_of_age_halves_the_weight(self):
        assert recency_factor(NOW - int(RECENCY_HALF_LIFE_YEARS), NOW, 1.0) == pytest.approx(0.5)

    def test_two_half_lives_quarter_it(self):
        assert recency_factor(NOW - int(RECENCY_HALF_LIFE_YEARS) * 2, NOW, 1.0) == pytest.approx(0.25)

    def test_half_strength_doubles_the_effective_half_life(self):
        """The slider stretches the curve rather than clipping it — 50% means 16 years to half, so
        the control has usable range instead of being a soft on/off."""
        assert recency_factor(NOW - int(RECENCY_HALF_LIFE_YEARS) * 2, NOW, 0.5) == pytest.approx(0.5)

    def test_recency_curve_matches_the_engine(self):
        """The slider's strip draws this curve from `web/src/lib/constants.ts`; `recency.test.ts` pins the web
        side to these exact numbers. Named by the comment on `RECENCY_HALF_LIFE_YEARS`, and missing until now,
        so a change on this side alone went unnoticed by both suites."""
        import re
        from pathlib import Path

        web = (Path(__file__).parents[2] / "web" / "src" / "lib" / "constants.ts").read_text()
        (web_half_life,) = re.findall(r"export const RECENCY_HALF_LIFE_YEARS = ([\d.]+);", web)
        assert float(web_half_life) == RECENCY_HALF_LIFE_YEARS
        assert recency_factor(NOW - 10, NOW, 1.0) == pytest.approx(0.42044820762685725, abs=1e-12)
        assert recency_factor(NOW - 20, NOW, 1.0) == pytest.approx(0.1767766952966369, abs=1e-12)
        assert recency_factor(NOW - 20, NOW, 0.5) == pytest.approx(0.42044820762685725, abs=1e-12)

    def test_a_title_with_no_release_year_is_neutral(self):
        """Same convention as the unrated-gets-5.0 prior: a missing signal must not be read as a bad
        one. TMDB returns candidates with no release_date, and penalising them would quietly drop
        every one of them out of every row."""
        assert recency_factor(None, NOW, 1.0) == 1.0

    def test_an_unreleased_title_gets_no_bonus_over_a_current_one(self):
        """A 2027 title in 2026 has NEGATIVE age. Unclamped, `0.5 ** negative` is > 1 — so an
        announced-but-unreleased title would outrank everything actually watchable tonight."""
        assert recency_factor(NOW + 3, NOW, 1.0) == 1.0

    def test_an_unknown_run_year_disables_the_weight(self):
        """`run_day` is 0 for a direct engine call, so year_now can arrive as 0. Ranking every title
        as ~2000 years old would be worse than doing nothing."""
        assert recency_factor(1994, 0, 1.0) == 1.0

    def test_stronger_settings_penalise_the_same_old_title_harder(self):
        weights = [recency_factor(1994, NOW, r) for r in (0.0, 0.25, 0.5, 0.75, 1.0)]
        assert weights == sorted(weights, reverse=True)
        assert weights[0] > weights[-1]

    def test_the_weight_is_clamped_to_full_strength(self):
        """A hand-edited config or an API caller can send 2.0; the curve must not go off a cliff."""
        assert recency_factor(1994, NOW, 2.0) == recency_factor(1994, NOW, 1.0)


class TestOlderLean:
    """#174: a negative `recency` leans OLDER — a bounded boost, `1 + MAX * s * (1 - exp(-age / T))`, where
    s = -recency. Bounded like the franchise and cast boosts, so it shades the order and never decides it."""

    def test_a_negative_value_boosts_an_old_title(self):
        expected = 1 + OLDER_BOOST_MAX * (1 - math.exp(-25 / OLDER_BOOST_YEARS))
        assert recency_factor(NOW - 25, NOW, -1.0) == pytest.approx(expected)
        assert recency_factor(NOW - 25, NOW, -1.0) > 1.0

    def test_half_strength_gives_half_the_boost(self):
        full = recency_factor(NOW - 25, NOW, -1.0) - 1
        assert full > 0
        assert recency_factor(NOW - 25, NOW, -0.5) - 1 == pytest.approx(full / 2)

    def test_the_boost_rises_with_age_and_never_passes_its_ceiling(self):
        weights = [recency_factor(NOW - age, NOW, -1.0) for age in (0, 5, 10, 25, 40, 60, 100, 1000)]
        assert all(a < b for a, b in pairwise(weights))
        assert weights[0] == 1.0
        assert all(w <= 1 + OLDER_BOOST_MAX for w in weights)

    def test_the_older_lean_is_clamped_to_full_strength(self):
        assert recency_factor(1960, NOW, -2.0) == recency_factor(1960, NOW, -1.0) > 1.0

    @pytest.mark.parametrize(("year", "year_now"), [(None, NOW), (NOW + 3, NOW), (1994, 0)])
    def test_no_opinion_inputs_stay_neutral_when_leaning_older(self, year, year_now):
        """The same three "no opinion" cases as the newer side: unknown year, unreleased title, no run year."""
        assert recency_factor(year, year_now, -1.0) == 1.0


class TestScoreWithRecency:
    def test_score_is_untouched_when_recency_is_off(self):
        old = make_candidate(1, "Old", year=1994)
        assert score(old, recency=0.0, year_now=NOW) == score(old)

    def test_a_newer_title_outranks_an_identical_older_one(self):
        """The whole point. These two differ ONLY in release year, so today (no age term at all in
        `score`) they tie and the alphabetical tiebreak decides — which is how 1990s titles lead."""
        old = make_candidate(1, "Old", rating=8.0, year=1996)
        new = make_candidate(2, "New", rating=8.0, year=2024)
        assert score(old) == score(new)  # today's behaviour: age is invisible
        assert score(new, recency=0.5, year_now=NOW) > score(old, recency=0.5, year_now=NOW)

    def test_a_much_better_old_title_still_beats_a_weak_new_one(self):
        """`recency` must stay a WEIGHT, not a filter. The UI promises "older titles still reach
        rows; they just have to earn it" — this is the test that keeps that promise true."""
        classic = make_candidate(1, "Classic", rating=9.0, year=1994, seeds=[seed(1, 1.0), seed(2, 1.0)])
        forgettable = make_candidate(2, "Forgettable", rating=4.0, year=2025, seeds=[])
        assert score(classic, recency=0.5, year_now=NOW) > score(forgettable, recency=0.5, year_now=NOW)


class TestCutPerMediaType:
    """The per-media truncation, taken at a row's own release-date weight.

    `pre_rank` does two jobs — a source-fair round-robin that decides MEMBERSHIP, then a score sort.
    Recency participates in both, so a newer title below the cap is promoted INTO the cut rather
    than merely reordered once it is too late."""

    MOVIES: ClassVar[list] = [MediaType.MOVIE]

    def test_the_cut_falls_back_to_the_base_score_when_off(self):
        pool = [make_candidate(i, f"m{i}", year=1990 + i) for i in range(1, 6)]
        assert cut_per_media_type(pool, self.MOVIES, 10, recency=0.0, year_now=NOW) == pre_rank(pool, 10)

    def test_newer_titles_rise_to_the_front(self):
        pool = [
            make_candidate(1, "Nineties", rating=8.0, year=1996),
            make_candidate(2, "Noughties", rating=8.0, year=2006),
            make_candidate(3, "Modern", rating=8.0, year=2024),
        ]
        assert [c.tmdb_id for c in cut_per_media_type(pool, self.MOVIES, 10, recency=1.0, year_now=NOW)] == [3, 2, 1]

    def test_a_newer_title_below_the_cap_is_promoted_into_the_cut(self):
        """The whole reason this replaced a post-cut re-rank. With `keep=2` and the base score
        favouring the old titles, only a recency-aware CUT can let the 2024 one through at all."""
        pool = [
            make_candidate(1, "Old A", rating=9.0, year=1994),
            make_candidate(2, "Old B", rating=8.9, year=1996),
            make_candidate(3, "Modern", rating=8.0, year=2024),
        ]
        assert 3 not in {c.tmdb_id for c in cut_per_media_type(pool, self.MOVIES, 2, recency=0.0, year_now=NOW)}
        assert 3 in {c.tmdb_id for c in cut_per_media_type(pool, self.MOVIES, 2, recency=1.0, year_now=NOW)}

    def test_each_media_type_gets_its_own_cap(self):
        """A `both` row must not truncate one type away because the other flooded the pool — the
        per-media cut is why a mostly-TV watcher still gets a full movie row."""
        pool = [
            *[make_candidate(i, f"movie{i}", year=2000 + i) for i in range(1, 6)],
            *[make_candidate(100 + i, f"show{i}", media_type=MediaType.SHOW, year=2000 + i) for i in range(1, 6)],
        ]
        cut = cut_per_media_type(pool, [MediaType.MOVIE, MediaType.SHOW], 2, recency=1.0, year_now=NOW)
        assert len([c for c in cut if c.media_type is MediaType.MOVIE]) == 2
        assert len([c for c in cut if c.media_type is MediaType.SHOW]) == 2

    def test_undated_titles_keep_their_earned_place_among_the_new(self):
        """A neutral factor means an undated title ranks on its merits alone — it must not be swept
        to the back with the old ones, which is what a `year or 0` fallback would do."""
        pool = [
            make_candidate(1, "Undated", rating=9.0, year=None),
            make_candidate(2, "Old", rating=9.0, year=1994),
        ]
        assert [c.tmdb_id for c in cut_per_media_type(pool, self.MOVIES, 10, recency=1.0, year_now=NOW)] == [1, 2]


class TestDiversifyBySeed:
    """The final row-selection step that replaced the LLM curate call: each *seed* gets a fair share
    of the row so one heavily-watched title can't swallow it. Input is `pre_rank` output (best-first)."""

    @staticmethod
    def _seeded(tmdb_id: int, seed_id: int, weight: float = 1.0) -> Candidate:
        """A candidate whose sole (and therefore top) seed is `seed_id` — so it queues under it."""
        return make_candidate(tmdb_id, f"t{tmdb_id}", seeds=[seed(seed_id, weight)])

    def test_a_short_pool_is_returned_unchanged(self):
        pool = [self._seeded(10, 1), self._seeded(11, 1), self._seeded(12, 2)]
        # keep >= len: nothing to spread, hand the pool back exactly (same objects, same order).
        assert diversify_by_seed(pool, keep=5) is pool

    def test_the_single_best_pick_still_leads(self):
        # Best-first input: the top-scored title heads a seed's queue, so seed A's best is picked first
        # and diversifying never displaces the strongest pick.
        pool = [self._seeded(10, 1), self._seeded(20, 2), self._seeded(11, 1), self._seeded(21, 2)]
        out = diversify_by_seed(pool, keep=2)
        assert out[0].tmdb_id == 10

    def test_each_seed_gets_a_slot_before_any_seed_gets_a_second(self):
        pool = [
            self._seeded(10, 1),  # seed 1, best
            self._seeded(11, 1),  # seed 1, second
            self._seeded(20, 2),  # seed 2, best
            self._seeded(30, 3),  # seed 3, best
        ]
        out = diversify_by_seed(pool, keep=3)
        # One per seed in the order each seed's best appeared — NOT 10,11,20 (which a score-sort gives).
        assert [c.tmdb_id for c in out] == [10, 20, 30]

    def test_one_flooding_seed_cannot_occupy_every_slot(self):
        """The bug this exists to prevent: 30 Breaking Bad look-alikes and a handful of everything else
        gave a row of nothing but Breaking Bad. Every other taste must still reach the row."""
        pool = [self._seeded(100 + i, 1) for i in range(30)]  # one seed floods the pool
        pool += [self._seeded(200, 2), self._seeded(300, 3), self._seeded(400, 4)]
        out = diversify_by_seed(pool, keep=8)
        seeds_present = {c.top_seed.tmdb_id for c in out}
        assert seeds_present == {1, 2, 3, 4}, "all four tastes must survive to the row"
        assert sum(1 for c in out if c.top_seed.tmdb_id == 1) < 8, "the flooding seed can't take every slot"

    def test_seedless_candidates_share_one_queue_and_interleave(self):
        """discover / web / cold-start picks carry no seed — they queue together under None and get
        their fair share alongside the seeded tastes, not dropped."""
        pool = [
            self._seeded(10, 1),
            make_candidate(90, "web1", seeds=[]),  # seedless
            self._seeded(11, 1),
            make_candidate(91, "web2", seeds=[]),  # seedless
        ]
        out = diversify_by_seed(pool, keep=2)
        # Seed 1's best, then the seedless queue's best — one taste each, not both seed-1 titles.
        assert [c.tmdb_id for c in out] == [10, 90]

    def test_falls_back_to_the_remaining_queue_when_others_run_dry(self):
        # keep exceeds the seed count, so after every seed is served the still-full queue backfills.
        pool = [self._seeded(10, 1), self._seeded(11, 1), self._seeded(12, 1), self._seeded(20, 2)]
        out = diversify_by_seed(pool, keep=3)
        assert [c.tmdb_id for c in out] == [10, 20, 11]  # seed1, seed2, back to seed1's next


class TestWatchedTitles:
    """The finished-title set: a movie you watched, or a show seen >= show_pct — but not a partway
    show or one with a new season."""

    def _finished(self, movies, plays, episodes, pct=0.9):
        from shortlist.engine.rows import watched_titles

        # Plex gives per-show (viewed, total) counts; the old split plays/episodes dicts merge into that.
        watched_shows = {tid: (viewed, episodes.get(tid)) for tid, viewed in plays.items()}
        return watched_titles(set(movies), watched_shows, pct)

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

    def test_a_returning_show_watched_a_lot_but_under_the_fraction_still_counts(self):
        # a large production server Gold Rush: 160 of 226 episodes = 71%, under show_pct — but 160 plays clearly
        # means they're watching it, so the season-worth floor counts it as watched (was recommended).
        finished = self._finished(movies=set(), plays={40: 160}, episodes={40: 226})
        assert (40, MediaType.SHOW) in finished

    def test_a_lightly_sampled_show_is_still_a_fresh_pick(self):
        # A handful of episodes of a big show: below both the fraction AND the floor -> recommendable.
        # With _ENGAGED_EPISODES=3, need <3 plays to stay fresh: 2 of 226 is well below both bars.
        finished = self._finished(movies=set(), plays={40: 2}, episodes={40: 226})
        assert (40, MediaType.SHOW) not in finished

    def test_a_near_complete_short_show_counts_at_the_lowered_bar(self):
        # 8 of 9 episodes = 89%: caught up on a returning show (the newest ep just aired). At the 0.8
        # default it counts as watched. With _ENGAGED_EPISODES lowered from 10 to 3 (issue #12), the
        # floor (3) catches short shows early — 8 >= min(9*0.9, 3) = 3, so even at pct=0.9 it's finished.
        assert (10, MediaType.SHOW) in self._finished(movies=set(), plays={10: 8}, episodes={10: 9}, pct=0.8)
        assert (10, MediaType.SHOW) in self._finished(movies=set(), plays={10: 8}, episodes={10: 9}, pct=0.9)


class TestWatchedCap:
    """The percentage cap: at most `floor(k*pct)` of a row may be already-finished; the rest is
    backfilled from fresh candidates."""

    def _pick(self, tmdb_id: int):
        from shortlist.engine.models import Pick

        return Pick(
            tmdb_id=tmdb_id, rating_key=tmdb_id * 10, title=f"t{tmdb_id}", rank=1, reason="", media_type=MediaType.MOVIE
        )

    def test_zero_pct_would_not_be_called_but_cap_of_one_keeps_only_one_watched(self):
        from shortlist.engine.rows import _apply_watched_cap

        # 5 picks, first 3 already finished. Cap at 20% of 5 = 1 watched; the other two are dropped
        # and backfilled from fresh candidates 90, 91.
        watched = {(1, MediaType.MOVIE), (2, MediaType.MOVIE), (3, MediaType.MOVIE)}
        picks = [self._pick(i) for i in (1, 2, 3, 4, 5)]
        candidates = [make_candidate(i, f"c{i}") for i in (1, 2, 3, 4, 5, 90, 91)]
        out = _apply_watched_cap(picks, candidates, watched, k=5, pct=0.2)
        assert len(out) == 5
        kept_watched = [p for p in out if (p.tmdb_id, p.media_type) in watched]
        assert len(kept_watched) == 1, "only floor(5*0.2)=1 finished title may remain"
        assert {90, 91} <= {p.tmdb_id for p in out}, "freed slots backfilled from fresh candidates"

    def test_full_pct_keeps_every_watched_pick(self):
        from shortlist.engine.rows import _apply_watched_cap

        watched = {(1, MediaType.MOVIE), (2, MediaType.MOVIE)}
        picks = [self._pick(i) for i in (1, 2, 3)]
        out = _apply_watched_cap(picks, [make_candidate(i, f"c{i}") for i in (1, 2, 3)], watched, k=3, pct=1.0)
        assert {p.tmdb_id for p in out} == {1, 2, 3}  # no filtering at 100%

    def test_full_pct_still_shows_unwatched_first_which_is_why_rewatch_exists(self):
        """The distinction the "Happy to see again" template turned on: even at 100% the cap is a
        CEILING, so a library with unwatched candidates yields an unwatched-led row."""
        from shortlist.engine.rows import _apply_watched_cap

        watched = {(1, MediaType.MOVIE)}
        picks = [self._pick(i) for i in (2, 3, 1)]  # ranking happened to put the rewatch last
        out = _apply_watched_cap(picks, [make_candidate(i, f"c{i}") for i in (1, 2, 3)], watched, k=3, pct=1.0)
        assert [p.tmdb_id for p in out] == [2, 3, 1], "the cap never PROMOTES a finished title"


class TestPreferWatched:
    """The rewatch ordering: finished titles first, unwatched only to fill. The inverse of the cap."""

    def _pick(self, tmdb_id: int):
        from shortlist.engine.models import Pick

        return Pick(
            tmdb_id=tmdb_id, rating_key=tmdb_id * 10, title=f"t{tmdb_id}", rank=1, reason="", media_type=MediaType.MOVIE
        )

    def test_finished_titles_come_first(self):
        from shortlist.engine.rows import _prefer_watched

        watched = {(3, MediaType.MOVIE), (4, MediaType.MOVIE)}
        picks = [self._pick(i) for i in (1, 2, 3, 4)]
        out = _prefer_watched(picks, [make_candidate(i, f"c{i}") for i in (1, 2, 3, 4)], watched, k=4)

        assert [p.tmdb_id for p in out[:2]] == [3, 4], "the rewatches lead the row"
        assert [p.rank for p in out] == [1, 2, 3, 4], "ranks are restamped in the delivered order"

    def test_a_thin_rewatch_pool_is_topped_up_rather_than_left_short(self):
        """A half-empty shelf reads as broken. Filling it with fresh titles is the honest degradation —
        the row still leads with every rewatch it could find."""
        from shortlist.engine.rows import _prefer_watched

        watched = {(3, MediaType.MOVIE)}
        picks = [self._pick(3)]
        candidates = [make_candidate(i, f"c{i}") for i in (3, 7, 8)]
        out = _prefer_watched(picks, candidates, watched, k=3)

        assert len(out) == 3
        assert out[0].tmdb_id == 3
        assert {7, 8} == {p.tmdb_id for p in out[1:]}

    def test_it_never_repeats_a_title_it_already_kept(self):
        from shortlist.engine.rows import _prefer_watched

        watched = {(3, MediaType.MOVIE)}
        # `3` is both a pick and a candidate: padding must not re-admit what is already in the row.
        out = _prefer_watched([self._pick(3)], [make_candidate(i, f"c{i}") for i in (3, 7)], watched, k=2)
        assert [p.tmdb_id for p in out] == [3, 7]


class TestStartedShows:
    """ "A series to start" — stricter than the finished filter, which lets a part-watched show through."""

    def test_one_viewed_episode_disqualifies_a_show(self):
        from shortlist.engine.rows import started_shows, watched_titles

        watched_shows = {10: (1, 40), 11: (0, 12), 12: (40, 40)}

        started = started_shows(watched_shows)

        assert (10, MediaType.SHOW) in started, "1 of 40 episodes is still STARTED"
        assert (11, MediaType.SHOW) not in started, "never opened — the only kind this row wants"
        assert (12, MediaType.SHOW) in started
        # The point of the flag: the normal filter lets the barely-started show straight through.
        assert (10, MediaType.SHOW) not in watched_titles(set(), watched_shows, 0.8)

    def test_a_show_with_an_unknown_episode_count_still_counts_as_started(self):
        from shortlist.engine.rows import started_shows

        assert (10, MediaType.SHOW) in started_shows({10: (3, None)})


class TestPreferWatchedPadding:
    """Padding must genuinely prefer rewatches — which one combined candidate list cannot express."""

    def _pick(self, tmdb_id: int):
        from shortlist.engine.models import Pick

        return Pick(
            tmdb_id=tmdb_id, rating_key=tmdb_id * 10, title=f"t{tmdb_id}", rank=1, reason="", media_type=MediaType.MOVIE
        )

    def test_watched_spares_win_the_slots_even_when_fresh_ones_spread_across_more_seeds(self):
        """`_pad_picks` -> `build_picks` -> `diversify_by_seed` round-robins one candidate per SEED.

        Rewatches tend to share a seed (same taste); fresh titles spread across many. So a single
        [watched, fresh] list gets interleaved and most slots go to fresh titles — the preference the
        comment claims is silently lost. Seedless candidates (as the other tests use) cannot catch it:
        one queue preserves order.
        """
        from shortlist.engine.rows import _prefer_watched

        watched_ids = set(range(200, 210))
        watched = {(i, MediaType.MOVIE) for i in watched_ids}
        one_seed = [seed(1, 1.0)]
        spare_watched = [make_candidate(i, f"w{i}", seeds=one_seed) for i in watched_ids]
        # Fresh titles across five different seeds — five queues to the rewatches' one.
        spare_fresh = [make_candidate(300 + i, f"f{i}", seeds=[seed(10 + (i % 5), 1.0)]) for i in range(20)]

        out = _prefer_watched(
            [self._pick(200)], [*spare_watched, *spare_fresh], watched | {(200, MediaType.MOVIE)}, k=10
        )

        rewatches = [p for p in out if (p.tmdb_id, p.media_type) in watched or p.tmdb_id == 200]
        assert len(out) == 10
        assert len(rewatches) == 10, f"every slot had a rewatch available, got {[p.tmdb_id for p in out]}"

    def test_a_full_row_of_mostly_fresh_picks_still_gives_way_to_spare_rewatches(self):
        """`build_picks` hands back a FULL row interleaved across seeds, so there is nothing to pad — and
        cutting `[*seen, *fresh]` to k kept the fresh titles while finished spares sat unused (#114:
        three finished candidates for four slots delivered one)."""
        from shortlist.engine.picker import build_picks
        from shortlist.engine.rows import _prefer_watched

        seeds = [seed(s, 1.0) for s in (1, 2, 3, 4)]
        candidates = [
            make_candidate(100 + n * 10 + j, f"c{n}{j}", seeds=[s]) for n, s in enumerate(seeds) for j in range(3)
        ]
        watched = {(c.tmdb_id, c.media_type) for c in candidates if c.seeds[0].tmdb_id == 1}

        out = _prefer_watched(build_picks(candidates, 4), candidates, watched, k=4)

        assert sum((p.tmdb_id, p.media_type) in watched for p in out) == 3, [p.tmdb_id for p in out]

    def test_a_carried_row_is_not_reshuffled_to_make_room(self):
        """On a carry-forward night the row is meant to stay byte-identical, so delivery skips the Plex
        write. Evicting a fresh title for a spare rewatch there would re-write it for nothing."""
        from shortlist.engine.rows import _prefer_watched

        watched = {(1, MediaType.MOVIE), (2, MediaType.MOVIE)}
        carried = [self._pick(1), self._pick(9)]

        out = _prefer_watched(carried, [make_candidate(2, "spare")], watched, k=2, reselect=False)

        assert [p.tmdb_id for p in out] == [1, 9]


class TestReusablePrior:
    """Which carried-forward picks may be redelivered on a reuse night — the privacy-adjacent filter
    that keeps a stale/departed/now-watched title from being reused."""

    def _pick(self, tmdb_id: int, rank: int, mt=MediaType.MOVIE):
        from shortlist.engine.models import Pick

        return Pick(tmdb_id=tmdb_id, rating_key=0, title=f"t{tmdb_id}", rank=rank, reason="", media_type=mt)

    def test_keeps_valid_priors_in_order(self):
        from shortlist.engine.rows import _reusable_prior

        prior = [self._pick(10, 1), self._pick(11, 2), self._pick(12, 3)]
        sec_idx = {10: 100, 11: 110, 12: 120}
        out = _reusable_prior(prior, MediaType.MOVIE, sec_idx, watched=set(), pct=0.0)
        assert [p.tmdb_id for p in out] == [10, 11, 12]

    def test_drops_wrong_media_type(self):
        from shortlist.engine.rows import _reusable_prior

        prior = [self._pick(10, 1, MediaType.SHOW), self._pick(11, 2, MediaType.MOVIE)]
        out = _reusable_prior(prior, MediaType.MOVIE, {10: 100, 11: 110}, watched=set(), pct=0.0)
        assert [p.tmdb_id for p in out] == [11]  # the show is filtered out for a movie library

    def test_drops_a_title_that_left_the_library(self):
        from shortlist.engine.rows import _reusable_prior

        prior = [self._pick(10, 1), self._pick(11, 2)]
        out = _reusable_prior(prior, MediaType.MOVIE, {10: 100}, watched=set(), pct=0.0)
        assert [p.tmdb_id for p in out] == [10]  # 11 is no longer in the section index

    def test_drops_a_since_watched_title_only_when_pct_is_zero(self):
        from shortlist.engine.rows import _reusable_prior

        prior = [self._pick(10, 1), self._pick(11, 2)]
        sec_idx = {10: 100, 11: 110}
        watched = {(11, MediaType.MOVIE)}
        # 0% row: a now-finished title is no longer eligible, so it's dropped.
        assert [p.tmdb_id for p in _reusable_prior(prior, MediaType.MOVIE, sec_idx, watched, 0.0)] == [10]
        # A >0 row keeps it — the delivery-time watched cap trims the surplus instead.
        assert [p.tmdb_id for p in _reusable_prior(prior, MediaType.MOVIE, sec_idx, watched, 0.3)] == [10, 11]

    def test_a_rewatch_row_keeps_its_finished_picks_at_the_default_zero_pct(self):
        """A rewatch row's picks are finished titles BY DESIGN, so the 0%-row filter discarded all of
        them — and since `watched_pct` defaults to 0.0, that was the normal case.

        The row then never took a carry-forward branch at all: its freshness setting was inoperative,
        the anti-immediate-repeat guard never ran, and it re-wrote to Plex on nights nothing changed.
        """
        from shortlist.engine.rows import _reusable_prior

        prior = [self._pick(10, 1), self._pick(11, 2)]
        sec_idx = {10: 100, 11: 110}
        watched = {(10, MediaType.MOVIE), (11, MediaType.MOVIE)}  # every pick already finished

        assert _reusable_prior(prior, MediaType.MOVIE, sec_idx, watched, 0.0) == [], "the old behaviour"
        kept = _reusable_prior(prior, MediaType.MOVIE, sec_idx, watched, 0.0, keep_watched=True)
        assert [p.tmdb_id for p in kept] == [10, 11]

    def test_a_rewatch_row_still_drops_a_title_that_left_the_library(self):
        """`keep_watched` exempts ONE rule. A title Plex no longer has cannot be redelivered whatever
        the row is for."""
        from shortlist.engine.rows import _reusable_prior

        prior = [self._pick(10, 1), self._pick(11, 2)]
        kept = _reusable_prior(
            prior, MediaType.MOVIE, {10: 100}, {(10, MediaType.MOVIE), (11, MediaType.MOVIE)}, 0.0, keep_watched=True
        )
        assert [p.tmdb_id for p in kept] == [10]


class TestRefreshCadence:
    """The cadence is the stored number now: 0 = never rebuild, 1 = nightly, N = every N days.

    It used to be a 0..1 "freshness" fraction a curve stretched onto 1..14 days, which is why these
    tests once had to assert the curve itself (0.5 -> 8) before they could assert the behaviour.
    """

    def test_zero_never_refreshes(self):
        from shortlist.engine.rows import _is_refresh_night

        # A frozen row: once built it is never a refresh night, on any day.
        assert not any(_is_refresh_night("row", "sarah", day, 0) for day in range(1, 60))

    def test_one_refreshes_every_night(self):
        from shortlist.engine.rows import _is_refresh_night

        assert all(_is_refresh_night("row", "sarah", day, 1) for day in range(1, 30))

    def test_run_day_zero_always_refreshes(self):
        # Direct engine calls / tests pass no day (0) — behave like the pre-cadence engine.
        from shortlist.engine.rows import _is_refresh_night

        assert _is_refresh_night("row", "sarah", 0, 8)

    def test_cadence_fires_once_per_period_and_is_stable(self):
        from shortlist.engine.rows import _is_refresh_night

        period = 8
        # Real run days start at 1 (day 0 is the tests/direct "always refresh" sentinel).
        hits = [d for d in range(1, period * 3 + 1) if _is_refresh_night("row", "sarah", d, period)]
        # Exactly one refresh night per period window, and the schedule is reproducible (stable crc).
        assert len(hits) == 3
        assert all(_is_refresh_night("row", "sarah", d, period) for d in hits)

    def test_a_cadence_slower_than_a_fortnight_is_now_expressible(self):
        """The old fraction bottomed out at ~14 days, so a monthly row could not be asked for."""
        from shortlist.engine.rows import _is_refresh_night

        hits = [d for d in range(1, 91) if _is_refresh_night("row", "sarah", d, 30)]
        assert len(hits) == 3, "a 30-day cadence should fire three times in 90 days"

    def test_phase_differs_across_rows_so_the_server_does_not_all_refresh_at_once(self):
        from shortlist.engine.rows import _is_refresh_night

        period = 8
        # Different (row, owner) keys land on different phase days within the period (crc-spread), so
        # the whole roster never re-curates on the same night. Search from day 1 (0 always refreshes).
        phases = {
            next(d for d in range(1, period + 1) if _is_refresh_night(f"row{n}", f"user{n}", d, period))
            for n in range(8)
        }
        assert len(phases) > 1


class TestAffinityBeatsRating:
    """The Pitt bug (beta.2 feedback): a medical drama's row filled with The Sandman, Servant,
    Torchwood and King & Conqueror — all genuinely in TMDB's lists for it, all near the bottom.

    TMDB's own ordering was the similarity signal and it was being discarded, leaving the average
    vote as the only tiebreak. The fix is only real if a WORSE-RATED, closer title now wins.
    """

    @staticmethod
    def _candidate(title: str, rating: float, affinity: float) -> Candidate:
        return Candidate(
            tmdb_id=abs(hash(title)) % 100000,
            title=title,
            media_type=MediaType.SHOW,
            rating=rating,
            affinity=affinity,
            sources={"tmdb_similar"},
            seeds=[Seed(tmdb_id=250307, title="The Pitt", media_type=MediaType.SHOW, weight=1.0)],
        )

    def test_a_close_match_outranks_a_better_rated_distant_one(self):
        # Real numbers: ER is TMDB's #1 recommendation for The Pitt; Torchwood is partway down
        # /similar, and rates higher than several of the medical dramas above it.
        er = self._candidate("ER", rating=7.8, affinity=1.0)
        torchwood = self._candidate("Torchwood", rating=7.3, affinity=0.43)
        sandman = self._candidate("The Sandman", rating=7.8, affinity=0.40)

        assert score(er) > score(torchwood)
        assert score(er) > score(sandman)
        assert [c.title for c in pre_rank([sandman, torchwood, er], keep=2)] == ["ER", "Torchwood"]

    def test_rating_alone_no_longer_decides(self):
        """The exact inversion that produced the bug: same seed, one better rated but far less
        similar. Before affinity, the higher rating simply won."""
        close = self._candidate("Chicago Med", rating=8.3, affinity=1.0)
        distant = self._candidate("Traitors", rating=9.0, affinity=0.32)

        assert score(close) > score(distant), "a 9.0 from the tail must not beat an 8.3 from the top"

    def test_a_source_with_no_ranking_is_not_penalised(self):
        """discover / Trakt / the LLM sources have no list position to offer. Defaulting them to 0
        would zero them out — the same mistake the multiplicative seed weight made originally."""
        llm_pick = Candidate(tmdb_id=1, title="AI pick", media_type=MediaType.SHOW, rating=7.0, sources={"llm_library"})

        assert llm_pick.affinity == 1.0
        assert score(llm_pick) > 0


class TestPaddingFloor:
    """A row is allowed to come up short. Filling it from the tail is how "Because you watched The
    Pitt" ended up over four titles that had nothing to do with it."""

    @staticmethod
    def _pool(affinities: list[float]) -> list[Candidate]:
        return [
            Candidate(
                tmdb_id=i,
                title=f"T{i}",
                media_type=MediaType.SHOW,
                rating=8.0,
                affinity=a,
                sources={"tmdb_similar"},
                rating_key=1000 + i,
                seeds=[Seed(tmdb_id=250307, title="The Pitt", media_type=MediaType.SHOW, weight=1.0)],
            )
            for i, a in enumerate(affinities)
        ]

    def test_a_short_row_beats_a_padded_one(self):
        from shortlist.engine.rows import _pad_picks

        padded = _pad_picks([], self._pool([0.9, 0.8, 0.2, 0.1]), k=4)

        assert [p.title for p in padded] == ["T0", "T1"], "the tail must not be delivered"

    def test_a_source_without_a_ranking_is_still_allowed_to_fill(self):
        """discover / Trakt / LLM picks sit at the neutral 1.0 — they are deliberate, not tail."""
        from shortlist.engine.rows import _pad_picks

        pool = self._pool([1.0, 1.0])
        for c in pool:
            c.sources = {"llm_library"}

        assert len(_pad_picks([], pool, k=2)) == 2


class TestRowProvenanceLogging:
    """The log has to answer "why is this here?" on its own — the reported case was diagnosed by
    querying TMDB by hand because nothing in the log said where a pick came from."""

    @staticmethod
    def _picks() -> list[Pick]:
        return [
            Pick(
                tmdb_id=1,
                rating_key=10,
                title="Chicago Med",
                rank=1,
                reason="Because you watched The Pitt",
                media_type=MediaType.SHOW,
                seed_title="The Pitt",
                sources=["tmdb_similar"],
                affinity=0.92,
            )
        ]

    @staticmethod
    def _captured(fn, level="DEBUG") -> str:
        """loguru does not route through stdlib logging, so `caplog` sees nothing — capture with a
        real sink, exactly as the file sink the Logs view reads would."""
        lines: list[str] = []
        sink_id = logger.add(lines.append, level=level, format="{message}")
        try:
            fn()
        finally:
            logger.remove(sink_id)
        return "".join(lines)

    def test_it_records_the_seed_source_and_strength_of_every_pick(self):
        from shortlist.engine.rows import _log_row_provenance

        logged = self._captured(
            lambda: _log_row_provenance(
                UserProfile(username="sarah", plex_account_id=1, user_type=UserType.SHARED),
                RowSpec(slug="picked", name_template="", size=1),
                SimpleNamespace(title="TV Shows"),
                self._picks(),
                [],
                1,
            )
        )
        assert "Chicago Med" in logged
        assert "The Pitt" in logged, "the seed must be in the log, not just the UI"
        assert "tmdb_similar" in logged, "which source suggested it"
        assert "0.92" in logged, "how strong the claim was"

    def test_a_short_row_says_why_it_is_short(self):
        """A deliberately-short row must not read as a failure."""
        from shortlist.engine.rows import _log_row_provenance

        pool = [
            Candidate(tmdb_id=9, title="Torchwood", media_type=MediaType.SHOW, affinity=0.28),
            Candidate(tmdb_id=8, title="The Sandman", media_type=MediaType.SHOW, affinity=0.26),
        ]

        logged = self._captured(
            lambda: _log_row_provenance(
                UserProfile(username="sarah", plex_account_id=1, user_type=UserType.SHARED),
                RowSpec(slug="picked", name_template="", size=5),
                SimpleNamespace(title="TV Shows"),
                self._picks(),
                pool,
                5,
            ),
            level="INFO",
        )

        assert "too loosely related" in logged
        assert "Torchwood" in logged, "naming the closest rejection makes the cut auditable"


class TestPoolKeyMatchesPoolExclusions:
    """The invariant `pool_key` exists to hold: same key ⇒ same exclusion set.

    Rows sharing a key share ONE candidate gather, so if two rows can share a key while excluding
    different things, one of them is handed candidates it must not use. For an `unstarted_only` row
    that means a series the person has started; for a 0% row, something they have watched. A wrong
    collapse here is a leak, not merely a wasted gather — which is why this is asserted as a property
    over the whole matrix rather than as one example.

    Checked directly rather than through a run, because a run only ever exercises the combinations its
    fixture happens to configure.
    """

    def test_same_key_implies_same_exclusions_across_the_whole_matrix(self):
        from types import SimpleNamespace

        from shortlist.engine.rows import RowPolicy, watched_titles

        # One finished movie, one finished show, one merely STARTED show, and one whose episode total
        # Plex could not report — the four shapes that make the three exclusion sets differ.
        watched_movies = {949}
        watched_shows = {10: (8, 8), 20: (1, 40), 30: (0, None)}

        # A REAL RowPolicy, bypassing __init__ so its methods are genuinely bound and call each other
        # exactly as they do in production. Stubbing each one would be testing a second copy of the
        # resolution order rather than the one that ships.
        stub = object.__new__(RowPolicy)
        stub.watched_titles = watched_titles(watched_movies, watched_shows, 0.8)
        stub.watched_shows = watched_shows
        stub.played_earlier = {50}  # a show whose watched episodes were deleted (#173)
        stub.cfg = SimpleNamespace(watched_pct=0.0, watched_show_pct=0.8)

        by_key: dict[tuple, set] = {}
        for pct in (0.0, 0.2, 1.0):
            for unstarted in (False, True):
                for rewatch in (False, True):
                    for media in ("movie", "show", "both"):
                        if rewatch and unstarted:
                            continue  # refused by the API (422): they ask for opposite things
                        if unstarted and media == "movie":
                            continue  # also refused (422)
                        spec = SimpleNamespace(watched_pct=pct, rewatch=rewatch, unstarted_only=unstarted, media=media)
                        # Only the two terms under test; the rest of the real key is irrelevant here.
                        key = (
                            media,
                            stub.excludes_watched(spec),
                            unstarted and media != "movie" and not stub.excludes_watched(spec),
                        )
                        excluded = stub.pool_exclusions(spec)
                        as_set = frozenset(excluded) if excluded is not None else None
                        if key in by_key:
                            assert by_key[key] == as_set, (
                                f"two rows share pool key {key} but exclude different sets: {by_key[key]} vs {as_set}"
                            )
                        by_key[key] = as_set

    def test_a_zero_pct_rows_exclusions_are_a_superset_of_an_unstarted_rows(self):
        """The reason the collapse in `pool_key` is sound, stated as its own assertion.

        `zero_pct_exclusions` is `watched_titles | started_shows`, so OR-ing the started shows in
        again adds nothing — which is exactly why a 0% row and a 0% + unstarted_only row may share a
        pool. If `zero_pct_exclusions` ever stops including the started shows, this fails and the
        `pool_key` collapse becomes a leak.
        """
        from types import SimpleNamespace

        from shortlist.engine.rows import RowPolicy, started_shows, watched_titles

        watched_shows = {10: (8, 8), 20: (1, 40), 30: (0, None)}
        stub = object.__new__(RowPolicy)
        stub.watched_titles = watched_titles({949}, watched_shows, 0.8)
        stub.watched_shows = watched_shows
        stub.played_earlier = {50}  # a show whose watched episodes were deleted (#173)
        stub.cfg = SimpleNamespace(watched_pct=0.0, watched_show_pct=0.8)

        zero_pct = stub.zero_pct_exclusions()

        assert started_shows(watched_shows) <= zero_pct
        assert stub.started() <= zero_pct


class TestRankAgainstPoolOrdersOnly:
    """`_rank_against_pool` orders; it must never decide membership. The refresh branch chooses the
    row's `k` before calling it — see `TestRefreshNightVariety` in test_pipeline_picking.py, which is the
    test that actually catches a regression here."""

    @staticmethod
    def _pick(tmdb_id: int, seed_id: int, rank: int) -> Pick:
        return Pick(
            tmdb_id=tmdb_id,
            rating_key=1000 + tmdb_id,
            title=f"t{tmdb_id}",
            rank=rank,
            reason="",
            media_type=MediaType.MOVIE,
            seed_tmdb_id=seed_id,
        )

    @staticmethod
    def _cand(tmdb_id: int, seed_id: int) -> Candidate:
        return make_candidate(
            tmdb_id,
            f"t{tmdb_id}",
            seeds=[Seed(tmdb_id=seed_id, title=f"s{seed_id}", media_type=MediaType.MOVIE, weight=1.0)],
        )

    def test_it_returns_every_pick_it_was_given(self):
        """The property the refresh branch depends on: ordering cannot drop anyone."""
        from shortlist.engine.rows import _rank_against_pool

        sub = [self._cand(100, 1), self._cand(200, 2)]
        picks = [self._pick(200, 2, 1), self._pick(100, 1, 2), self._pick(999, 9, 3)]

        assert len(_rank_against_pool(picks, sub)) == 3

    def test_tonights_ranking_decides_the_order_not_last_runs(self):
        from shortlist.engine.rows import _rank_against_pool

        sub = [self._cand(100, 1), self._cand(200, 2)]
        picks = [self._pick(200, 2, 1), self._pick(100, 1, 2)]

        assert [p.tmdb_id for p in _rank_against_pool(picks, sub)] == [100, 200]

    def test_a_pick_the_pool_no_longer_holds_sorts_last(self):
        from shortlist.engine.rows import _rank_against_pool

        sub = [self._cand(100, 1), self._cand(200, 2)]
        picks = [self._pick(999, 9, 1), self._pick(100, 1, 2), self._pick(200, 2, 3)]

        assert _rank_against_pool(picks, sub)[-1].tmdb_id == 999


class TestIdleHold:
    """The idle hold: a row whose owner has watched nothing since it was last built waits, rather
    than spending its refresh night re-picking (and re-writing to Plex) against an unchanged taste.

    A HOLD, not a freeze — `hold_days` is the ceiling, past which the row rebuilds whatever the
    person has been doing. A row nobody watches is the one that most needs to look different when
    they next open Plex, so "inactive" must never mean "frozen for ever" (issue #109).
    """

    BUILT: ClassVar[datetime] = datetime(2026, 9, 1, 3, 30, tzinfo=UTC)

    def _prior(self, built_at: datetime | None = BUILT) -> list[Pick]:
        return [
            Pick(
                tmdb_id=n, rating_key=0, title=f"t{n}", rank=n, reason="", media_type=MediaType.MOVIE, built_at=built_at
            )
            for n in (1, 2, 3)
        ]

    def test_holds_when_nothing_was_watched_since_the_row_was_built(self):
        from shortlist.engine.rows import _held_for_idle

        assert _held_for_idle(
            self._prior(),
            last_watch=self.BUILT - timedelta(days=3),
            run_at=self.BUILT + timedelta(days=8),
            hold_days=28,
        )

    def test_does_not_hold_when_they_watched_something_since(self):
        from shortlist.engine.rows import _held_for_idle

        assert not _held_for_idle(
            self._prior(),
            last_watch=self.BUILT + timedelta(hours=2),
            run_at=self.BUILT + timedelta(days=8),
            hold_days=28,
        )

    def test_holds_for_someone_with_no_watch_history_at_all(self):
        from shortlist.engine.rows import _held_for_idle

        assert _held_for_idle(self._prior(), last_watch=None, run_at=self.BUILT + timedelta(days=8), hold_days=28)

    def test_rebuilds_once_past_the_ceiling_however_idle_they_are(self):
        from shortlist.engine.rows import _held_for_idle

        assert not _held_for_idle(self._prior(), last_watch=None, run_at=self.BUILT + timedelta(days=28), hold_days=28)

    def test_the_ceiling_day_itself_rebuilds(self):
        """`>=` on CALENDAR days, so "hold for up to 28 days" means the row is never older than 28.

        Counted the way `_is_refresh_night` counts, so the day the ceiling lands on is a rebuild
        whatever time of day either run started.
        """
        from shortlist.engine.rows import _held_for_idle

        assert _held_for_idle(self._prior(), last_watch=None, run_at=self.BUILT + timedelta(days=27), hold_days=28)
        assert not _held_for_idle(self._prior(), last_watch=None, run_at=self.BUILT + timedelta(days=28), hold_days=28)

    def test_zero_is_off(self):
        """The default. An install that never touches the setting behaves exactly as it does today."""
        from shortlist.engine.rows import _held_for_idle

        assert not _held_for_idle(self._prior(), last_watch=None, run_at=self.BUILT + timedelta(days=8), hold_days=0)

    def test_a_row_with_no_prior_picks_is_never_held(self):
        """First build: there is nothing to hold, and holding would deliver an empty row."""
        from shortlist.engine.rows import _held_for_idle

        assert not _held_for_idle([], last_watch=None, run_at=self.BUILT + timedelta(days=8), hold_days=28)

    def test_an_unstamped_prior_is_never_held(self):
        """Picks written before `built_at` existed read as "unknown", which must fall back to the
        normal cadence — the same convention `recipe` uses. Holding on unknown would freeze every
        row on every server for the ceiling's length at upgrade."""
        from shortlist.engine.rows import _held_for_idle

        assert not _held_for_idle(
            self._prior(built_at=None), last_watch=None, run_at=self.BUILT + timedelta(days=8), hold_days=28
        )

    def test_a_run_with_no_timestamp_is_never_held(self):
        """Direct engine calls and tests pass no run time, exactly as they pass no `run_day` — and
        `_is_refresh_night` treats that as "always refresh". This has to agree with it."""
        from shortlist.engine.rows import _held_for_idle

        assert not _held_for_idle(self._prior(), last_watch=None, run_at=None, hold_days=28)

    def test_the_newest_stamp_in_the_row_decides(self):
        """A row whose picks disagree (a half-written run, or picks padded on a carry-forward night)
        is as old as its NEWEST stamp — taking the oldest would rebuild a row that was just built."""
        from shortlist.engine.rows import _held_for_idle

        mixed = self._prior(built_at=self.BUILT - timedelta(days=40)) + self._prior(built_at=self.BUILT)
        assert _held_for_idle(mixed, last_watch=None, run_at=self.BUILT + timedelta(days=8), hold_days=28)

    def test_the_ceiling_counts_CALENDAR_days_like_the_cadence_does(self):
        """`_is_refresh_night` counts `date.toordinal()`; measuring an exact 24-hour multiple here
        would make the two halves of one decision disagree about what a day is. A run that starts
        two minutes earlier in UTC than the one that stamped the row would not expire the ceiling
        that night — and a local-time cron springing forward does exactly that to every row on the
        server at once, once a year."""
        from shortlist.engine.rows import _held_for_idle

        assert not _held_for_idle(
            self._prior(),
            last_watch=None,
            run_at=self.BUILT + timedelta(days=28) - timedelta(minutes=2),
            hold_days=28,
        )

    def test_a_ceiling_at_or_below_the_cadence_can_never_fire(self):
        """The interaction that makes a hold silently do nothing, pinned so nobody has to rediscover
        it from a 400-night simulation.

        A row is rebuilt on its due night, so at its NEXT due night its age is exactly its cadence.
        The ceiling releases at `>=`, so a hold only ever bites when it is strictly greater than the
        cadence. `hold == cadence` is the trap — both controls offer 14/30 as presets, so a monthly
        row with a monthly hold is a plausible thing to configure and a complete no-op.
        """
        from shortlist.engine.rows import _held_for_idle

        for cadence in (8, 14, 30):
            aged = self._prior()  # built `cadence` days before tonight, i.e. due again tonight
            assert not _held_for_idle(
                aged, last_watch=None, run_at=self.BUILT + timedelta(days=cadence), hold_days=cadence
            ), f"a {cadence}-day hold on a {cadence}-day row cannot hold"
            assert _held_for_idle(
                aged, last_watch=None, run_at=self.BUILT + timedelta(days=cadence), hold_days=cadence + 1
            ), f"one day more than the cadence is the smallest hold that does anything at {cadence}"

    def test_a_naive_stamp_from_sqlite_is_read_as_utc(self):
        """SQLite hands a `DateTime(timezone=True)` column back NAIVE, so this is what a real server
        passes in — and naive-vs-aware arithmetic raises `TypeError`, which would fail the whole
        user's run, not just the hold. The DB stores UTC, so that is what a naive stamp means.
        """
        from shortlist.engine.rows import _held_for_idle

        naive = self.BUILT.replace(tzinfo=None)
        assert _held_for_idle(
            self._prior(built_at=naive),
            last_watch=self.BUILT - timedelta(days=3),
            run_at=self.BUILT + timedelta(days=8),
            hold_days=28,
        )

    def test_a_naive_last_watch_is_read_as_utc_too(self):
        from shortlist.engine.rows import _held_for_idle

        assert not _held_for_idle(
            self._prior(),
            last_watch=(self.BUILT + timedelta(hours=2)).replace(tzinfo=None),
            run_at=self.BUILT + timedelta(days=8),
            hold_days=28,
        )


class TestEffectiveIdleHoldDays:
    """Where a row's idle ceiling comes from: its own value, else the server's."""

    def _cfg(self, days: int):
        from shortlist.engine.models import EngineConfig

        return EngineConfig(idle_hold_days=days)

    def test_inherits_the_global_when_the_row_has_none(self):
        from shortlist.engine.rows import effective_idle_hold_days

        assert effective_idle_hold_days(RowSpec(slug="r", name_template="R", size=10), self._cfg(28)) == 28

    def test_the_rows_own_value_wins(self):
        from shortlist.engine.rows import effective_idle_hold_days

        spec = RowSpec(slug="r", name_template="R", size=10, idle_hold_days=7)
        assert effective_idle_hold_days(spec, self._cfg(28)) == 7

    def test_an_explicit_zero_opts_one_row_out_of_a_server_wide_hold(self):
        """`is not None`, not truthiness — a stored 0 is "always rebuild THIS row on cadence", which
        is the only way to keep one row lively on a server that holds everything else."""
        from shortlist.engine.rows import effective_idle_hold_days

        spec = RowSpec(slug="r", name_template="R", size=10, idle_hold_days=0)
        assert effective_idle_hold_days(spec, self._cfg(28)) == 0

    def test_a_cycling_row_is_never_held(self):
        """A `seed_window > 1` row advances one seed a night BY DESIGN — that rotation is the row,
        and it is driven by the cadence, not by new watches. Holding it freezes the feature, so the
        ceiling is forced off however the owner set it (the same shape as `effective_refresh_days`
        forcing such a row to nightly)."""
        from shortlist.engine.rows import effective_idle_hold_days

        spec = RowSpec(slug="r", name_template="R", size=10, seed_window=3, idle_hold_days=28)
        assert effective_idle_hold_days(spec, self._cfg(28)) == 0

    def test_a_top_seed_row_may_still_be_held(self):
        """Unlike a cycling row. `{top_seed}` is forced to a nightly CADENCE so it keeps answering to
        the watch it names — but the seed can only move when they watch something, so a person who
        watched nothing cannot have stranded the title. Holding it is the whole point on a default
        install, where this is the row the wizard creates."""
        from shortlist.engine.rows import effective_idle_hold_days

        spec = RowSpec(slug="r", name_template="Because you watched {top_seed}", size=10)
        assert effective_idle_hold_days(spec, self._cfg(28)) == 28
