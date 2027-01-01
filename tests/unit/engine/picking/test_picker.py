"""The code-based picker that replaced the LLM curate step: reason templates + pick assembly.

`build_picks` itself is exercised end-to-end in test_pipeline_run.py; here we pin the reason WORDING,
whose three branches (genre / bare-seed / seedless) are otherwise only hit incidentally.
"""

import pytest

from shortlist.engine.models import Attribution, MediaType, Seed
from shortlist.engine.picking.picker import build_picks, reason_for
from tests.conftest import make_candidate


def _seed() -> Seed:
    return Seed(tmdb_id=1, title="Dune", media_type=MediaType.MOVIE, weight=1.0)


def _shared(genres: str) -> list[Attribution]:
    """The record a gather writes on a candidate compared with `_seed()` (`candidates.mark_shared_genres`)."""
    return [Attribution("genre", "Dune", 1, genres)]


def test_a_reason_the_source_wrote_is_the_picks_reason():
    candidate = make_candidate(2, "Dune: Part Two", seeds=[_seed()], sources={"just_finished"})
    candidate.reason = "Next in the Dune series"

    assert build_picks([candidate], 1)[0].reason == "Next in the Dune series"


class TestReasonFor:
    def test_genres_are_preferred_when_the_candidate_has_them(self):
        """The primary reason format: name the shared tastes AND the seeding title."""
        candidate = make_candidate(
            2, "Arrival", seeds=[_seed()], genres=["Sci-Fi", "Drama"], attributions=_shared("sci-fi and drama")
        )
        assert reason_for(candidate) == "Because you watched Dune: more sci-fi and drama"

    def test_a_candidate_nothing_compared_claims_no_genre(self):
        candidate = make_candidate(2, "Arrival", seeds=[_seed()], genres=["Sci-Fi", "Drama"])
        assert reason_for(candidate) == "Because you watched Dune"

    def test_bare_seed_when_no_genres(self):
        candidate = make_candidate(2, "Arrival", seeds=[_seed()], genres=[])
        assert reason_for(candidate) == "Because you watched Dune"

    def test_seedless_reason_names_the_source_it_came_from(self):
        """A seedless pick has no "because you watched X", but its reason must still be TRUE to its
        source — the old blanket "Popular in your library" was wrong for a web pick and contradicted
        the "suggested by AI web search" provenance shown right beneath it."""
        web = make_candidate(2, "Ron's Gone Wrong", seeds=[], genres=["Animation"], sources={"llm_web"})
        assert reason_for(web) == "Found by web search"

        discover = make_candidate(3, "Arrival", seeds=[], genres=["Sci-Fi"], sources={"tmdb_discover"})
        assert reason_for(discover) == "In genres you watch a lot"

    def test_a_season_pick_does_not_claim_a_genre_match(self):
        """A season candidate is admitted on SEASON fit, not on genre overlap — `candidates.py` weights
        fit 0.5-1.0 and lets a title in with no shared genre at all — and `reason_for` never sees the
        person's genre profile, so it cannot honestly assert one. A failed genre lookup left the claim
        empty for every title on the row."""
        no_genres = make_candidate(2, "Elf", seeds=[], genres=[], sources={"season"})
        assert reason_for(no_genres) == "Right for the season"

        unshared = make_candidate(3, "Krampus", seeds=[], genres=["Horror"], sources={"season"})
        assert reason_for(unshared) == "Right for the season"
        assert "genres you watch" not in reason_for(unshared)

    @pytest.mark.parametrize(
        ("sources", "reason"),
        [
            ({"season", "llm_web"}, "Right for the season"),
            ({"season", "tmdb_discover"}, "Right for the season"),
            ({"llm_web", "tmdb_discover"}, "Found by web search"),
        ],
    )
    def test_a_title_several_sources_found_names_the_most_telling_one(self, sources, reason):
        assert reason_for(make_candidate(2, "Elf", seeds=[], genres=[], sources=sources)) == reason

    def test_seedless_with_no_recognised_source_gets_a_safe_default(self):
        """Never fall back to a line that claims a provenance the pick doesn't have."""
        candidate = make_candidate(2, "Arrival", seeds=[], genres=["Sci-Fi"], sources=set())
        assert reason_for(candidate) == "Similar to what you watch"


class TestBuildPicks:
    def test_zero_k_yields_no_picks(self):
        pool = [make_candidate(i, f"t{i}") for i in range(3)]
        assert build_picks(pool, k=0) == []

    def test_titles_from_a_watch_come_first_when_asked_for(self):
        pool = [make_candidate(1, "Genre", seeds=[]), *(make_candidate(t, f"S{t}", seeds=[_seed()]) for t in (2, 3))]
        assert [p.tmdb_id for p in build_picks(pool, k=3, seeded_first=True)] == [2, 3, 1]
        assert [p.tmdb_id for p in build_picks(pool, k=3)] == [1, 2, 3]

    def test_the_titles_a_theme_named_go_before_those_from_a_watch(self):
        pool = [make_candidate(1, "Similar", seeds=[_seed()]), make_candidate(2, "Named", seeds=[])]
        named = frozenset({pool[1].key})
        assert [p.tmdb_id for p in build_picks(pool, k=2, theme_named=named, seeded_first=True)] == [2, 1]

    def test_each_pick_is_ranked_from_one_and_carries_its_reason(self):
        pool = [
            make_candidate(10, "A", seeds=[_seed()], genres=["Sci-Fi"], rating_key=100),
            make_candidate(11, "B", seeds=[_seed()], genres=[], rating_key=110),
        ]
        picks = build_picks(pool, k=2)
        assert [p.rank for p in picks] == [1, 2]
        assert all(p.reason for p in picks), "every pick explains itself"
        assert {p.tmdb_id for p in picks} == {10, 11}
