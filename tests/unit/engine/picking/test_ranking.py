import math
from itertools import pairwise
from typing import ClassVar

import pytest

from shortlist.engine.models import Candidate, MediaType, Seed
from shortlist.engine.picking.ranking import (
    OLDER_BOOST_MAX,
    OLDER_BOOST_YEARS,
    RECENCY_HALF_LIFE_YEARS,
    cut_per_media_type,
    diversify_by_seed,
    lean_words,
    new_from,
    pre_rank,
    recency_factor,
    score,
)
from tests.conftest import make_candidate, make_seed


class TestScore:
    def test_seed_frequency_raises_the_score(self):
        one = make_candidate(1, "One", seeds=[make_seed(1, 1.0)])
        two = make_candidate(2, "Two", seeds=[make_seed(1, 1.0), make_seed(2, 1.0)])
        assert score(two) > score(one)

    def test_unrated_gets_neutral_prior_not_zero(self):
        unrated = make_candidate(1, "Unrated", rating=0.0)
        assert score(unrated) > 0

    def test_a_seedless_candidate_is_not_worthless(self):
        """Provenance ADDS, it doesn't multiply. When score was `seed_frequency x rating x weight`,
        every title from a seedless source (tmdb_discover / llm_web / llm_web) scored exactly 0
        and sorted below the worst seeded one — so those three sources never reached the curator."""
        seedless = make_candidate(1, "Great", rating=9.5, seeds=[])
        assert score(seedless) > 0

    def test_a_great_seedless_title_beats_a_poor_seeded_one(self):
        seedless = make_candidate(1, "Great", rating=9.5, seeds=[])
        seeded_but_poor = make_candidate(2, "Meh", rating=2.0, seeds=[make_seed(1, 0.5)])
        assert score(seedless) > score(seeded_but_poor)

    def test_seeds_still_win_all_else_equal(self):
        seeded = make_candidate(1, "Seeded", rating=7.0, seeds=[make_seed(1, 1.0)])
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
            make_candidate(100 + i, f"sim{i}", rating=6.0, seeds=[make_seed(1, 1.0)], sources={"tmdb_similar"})
            for i in range(600)
        ]
        pool += [
            make_candidate(200 + i, f"disc{i}", rating=8.0, seeds=[], sources={"tmdb_discover"}) for i in range(20)
        ]
        pool += [make_candidate(300 + i, f"lib{i}", rating=9.0, seeds=[], sources={"llm_web"}) for i in range(20)]

        kept = pre_rank(pool, keep=30)

        by_source = {s: sum(1 for c in kept if s in c.sources) for s in ("tmdb_similar", "tmdb_discover", "llm_web")}
        assert all(count == 10 for count in by_source.values()), by_source

    def test_a_narrow_source_running_out_gives_its_slack_to_the_others(self):
        pool = [make_candidate(100 + i, f"sim{i}", rating=6.0, sources={"tmdb_similar"}) for i in range(50)]
        pool += [make_candidate(300 + i, f"lib{i}", rating=9.0, seeds=[], sources={"llm_web"}) for i in range(3)]

        kept = pre_rank(pool, keep=20)

        assert len(kept) == 20  # no slots wasted on a source with nothing left to offer
        assert sum(1 for c in kept if "llm_web" in c.sources) == 3  # all it had
        assert sum(1 for c in kept if "tmdb_similar" in c.sources) == 17

    def test_a_title_two_sources_both_found_is_only_kept_once(self):
        both = make_candidate(1, "Both", rating=8.0, sources={"tmdb_similar", "llm_web"})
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


NOW = 2026  # every recency test states the year explicitly, so the results don't drift with the clock


class TestRecencyFactor:
    """The release-date weight: `0.5 ** (age / HALF_LIFE * recency)`. Multiplied into `score`, so it
    scales a candidate's standing rather than filtering it — an old title is never banned, it just
    has to be a better match to win the slot."""

    def test_off_by_default_so_ranking_is_unchanged(self):
        """recency 0.0 must be EXACTLY 1.0, not merely close: it is how the weighting is switched off, and a
        0.999 here would silently re-order every row that has it off."""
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

    def test_the_newer_side_curve_has_these_exact_values(self):
        """The slider's strip draws this curve in TypeScript; `recency.test.ts` pins the web side to these
        same numbers, so a change on either side alone fails a suite."""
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

    def test_the_older_side_curve_has_these_exact_values(self):
        """`recency.test.ts` pins the web side to these same numbers."""
        assert recency_factor(NOW - 10, NOW, -1.0) == pytest.approx(1.1105996084642975, abs=1e-12)
        assert recency_factor(NOW - 40, NOW, -1.0) == pytest.approx(1.3160602794142788, abs=1e-12)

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
        classic = make_candidate(1, "Classic", rating=9.0, year=1994, seeds=[make_seed(1, 1.0), make_seed(2, 1.0)])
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
        return make_candidate(tmdb_id, f"t{tmdb_id}", seeds=[make_seed(seed_id, weight)])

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


class TestAffinityBeatsRating:
    """The Pitt bug (beta.2 feedback): a medical drama's row filled with The Sandman, Servant,
    Torchwood and King & Conqueror — all genuinely in TMDB's lists for it, all near the bottom.

    TMDB's own ordering was the similarity signal and it was being discarded, leaving the average
    vote as the only tiebreak. The fix is only real if a WORSE-RATED, closer title now wins.
    """

    @staticmethod
    def _candidate(tmdb_id: int, title: str, rating: float, affinity: float) -> Candidate:
        return Candidate(
            tmdb_id=tmdb_id,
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
        er = self._candidate(1, "ER", rating=7.8, affinity=1.0)
        torchwood = self._candidate(2, "Torchwood", rating=7.3, affinity=0.43)
        sandman = self._candidate(3, "The Sandman", rating=7.8, affinity=0.40)

        assert score(er) > score(torchwood)
        assert score(er) > score(sandman)
        assert [c.title for c in pre_rank([sandman, torchwood, er], keep=2)] == ["ER", "Torchwood"]

    def test_rating_alone_no_longer_decides(self):
        """The exact inversion that produced the bug: same seed, one better rated but far less
        similar. Before affinity, the higher rating simply won."""
        close = self._candidate(4, "Chicago Med", rating=8.3, affinity=1.0)
        distant = self._candidate(5, "Traitors", rating=9.0, affinity=0.32)

        assert score(close) > score(distant), "a 9.0 from the tail must not beat an 8.3 from the top"

    def test_a_source_with_no_ranking_is_not_penalised(self):
        """discover / Trakt / the LLM sources have no list position to offer. Defaulting them to 0
        would zero them out — the same mistake the multiplicative seed weight made originally."""
        llm_pick = Candidate(tmdb_id=1, title="AI pick", media_type=MediaType.SHOW, rating=7.0, sources={"llm_web"})

        assert llm_pick.affinity == 1.0
        assert score(llm_pick) > 0


class TestNewFrom:
    @pytest.mark.parametrize(("recency", "year"), [(0.8, 2017), (0.5, 2011), (1.0, 2019), (0.35, 2005)])
    def test_it_is_the_oldest_year_that_keeps_half_its_score(self, recency, year):
        assert new_from(2027, recency) == year
        assert recency_factor(year, 2027, recency) >= 0.5
        assert recency_factor(year - 1, 2027, recency) < 0.5

    @pytest.mark.parametrize(("year_now", "recency"), [(2027, 0.0), (2027, -0.5), (0, 0.8)])
    def test_there_is_none_without_a_lean_to_newer_titles_or_a_year(self, year_now, recency):
        assert new_from(year_now, recency) is None


class TestLeanWords:
    @pytest.mark.parametrize(
        ("recency", "said"),
        [
            (0.0, ""),
            (0.33, "Lean a little towards newer titles"),
            (0.34, "Prefer newer titles"),
            (0.66, "Prefer newer titles"),
            (0.67, "Strongly prefer newer titles"),
            (-0.33, "Lean a little towards older titles"),
            (-1.0, "Strongly prefer older titles"),
        ],
    )
    def test_it_says_which_way_and_how_hard(self, recency, said):
        assert lean_words(recency) == said
