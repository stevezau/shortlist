"""A credited AI web-search title ranks and reads like a similar title from its watch (#152)."""

from shortlist.engine.models import Attribution, Candidate, MediaType, Seed
from shortlist.engine.picking import ranking
from shortlist.engine.picking.picker import build_picks, reason_for


def _seed(n: int) -> Seed:
    return Seed(tmdb_id=n, title=f"Watched {n}", media_type=MediaType.MOVIE, weight=1.0)


def _similar(n: int, affinity: float = 0.8) -> Candidate:
    return Candidate(
        tmdb_id=1000 + n,
        title=f"Similar {n}",
        media_type=MediaType.MOVIE,
        rating=7.0,
        genres=["Drama"],
        seeds=[_seed(n)],
        sources={"tmdb_similar"},
        affinity=affinity,
    )


def _web(n: int, *, credited: bool) -> Candidate:
    seed = _seed(100 + n)
    return Candidate(
        tmdb_id=5000 + n,
        title=f"Web {n}",
        media_type=MediaType.MOVIE,
        rating=7.0,
        genres=["Drama"],
        seeds=[seed] if credited else [],
        web_seeds=[seed] if credited else [],
        sources={"llm_web"},
    )


# The first ten similar titles outrank a credited web title (1.0, discounted to 0.7); the other ten do not.
_STRONGER = [f"Similar {n}" for n in range(10)]


def _row(web: list[Candidate], keep: int = 15) -> list[Candidate]:
    similar = [_similar(n, 0.9 if n < 10 else 0.5) for n in range(20)]
    ranked = ranking.pre_rank([*similar, *ranking.discount_web_only(web)], 40)
    return ranking.diversify_by_seed(ranked, keep)


def test_only_a_credited_title_no_other_source_scored_is_discounted():
    alone, uncredited, shared = _web(1, credited=True), _web(2, credited=False), _web(3, credited=True)
    shared.affinity = shared.pre_web_affinity = 0.6
    out = ranking.discount_web_only([alone, uncredited, shared])
    assert [c.affinity for c in out] == [0.7, 1.0, 0.6]
    assert [c.affinity for c in (alone, uncredited, shared)] == [1.0, 1.0, 0.6], "the gathered pool is left as it was"


def test_an_uncredited_web_title_gets_no_slot_among_seeded_ones():
    row = _row([_web(n, credited=False) for n in range(4)])
    assert not [c for c in row if "llm_web" in c.sources]


def test_a_credited_web_title_competes_with_the_similar_titles_of_its_watch():
    web = [_web(n, credited=True) for n in range(4)]
    web_titles = [c.title for c in web]

    assert sorted(c.title for c in _row(web, keep=14)) == sorted([*_STRONGER, *web_titles])  # beats the weaker
    assert sorted(c.title for c in _row(web, keep=10)) == sorted(_STRONGER)  # loses to the stronger


def test_a_credited_title_scores_like_a_seeded_one():
    assert ranking.score(_web(0, credited=True)) > ranking.score(_web(0, credited=False))
    assert ranking.score(_web(0, credited=True)) == ranking.score(_web(0, credited=False)) * 2 * 2


def test_the_reason_names_the_watch_that_found_a_credited_title():
    credited = _web(1, credited=True)
    # What the gather records once it has compared the title with the watch the reason names.
    credited.attributions.append(Attribution("genre", "Watched 101", 101, "drama"))

    assert reason_for(credited) == "Because you watched Watched 101: more drama"
    assert reason_for(_web(1, credited=False)) == "Found by web search"


def test_the_pick_keeps_its_ai_source_and_credits_the_seed_in_its_reason_but_not_its_name():
    pick = build_picks([_web(1, credited=True)], 1)[0]
    assert "Watched 101" in pick.reason and "llm_web" in pick.sources
    assert pick.seed_title is None, "a row is named only from seeds a similarity source gave"
