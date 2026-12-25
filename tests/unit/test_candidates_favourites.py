"""Favourite-title searches and the taste text through the llm_web source (#152)."""

from types import SimpleNamespace

from shortlist.engine.candidates import GatherStats, gather_candidates
from shortlist.engine.curator.base import build_web_prompt
from shortlist.engine.taste import TastePrompt
from tests.unit.candidates_support import (
    DictCache,
    FakeExtractingSearch,
    NativeCurator,
    TextCurator,
    extracted,
    quiet_tmdb,
    seed,
)

TASTE = TastePrompt("What this person has watched. TASTE-MARKER", True)
RECENT = TastePrompt("Recently watched (most recent first):\n- Pinned (2020)", False)


def _gather(mock_tmdb, search, curator, seeds, stats, *, cache=None, **kwargs):
    return gather_candidates(
        quiet_tmdb(mock_tmdb),
        seeds,
        sources=["llm_web"],
        curator=curator,
        profile=SimpleNamespace(history=[]),
        search=search,
        web_search_mode="exa",
        web_search_cache=cache or DictCache(),
        stats=stats,
        **kwargs,
    )


def test_favourites_are_searched_after_the_recent_seeds_and_marked_in_the_trace(mock_tmdb):
    search = FakeExtractingSearch(titles=extracted("Silo"))
    stats = GatherStats()
    recent = [seed(1, "R1"), seed(2, "R2"), seed(3, "R3")]
    favourites = [seed(10, "F1"), seed(11, "F2")]
    _gather(
        mock_tmdb, search, TextCurator(), recent, stats, recent_count=2, favourite_seeds=favourites, favourite_count=2
    )
    queries = stats.trace["web"]["searches"]
    assert [(q["seed"], q["kind"]) for q in queries] == [
        ("R1", "recent"),
        ("R2", "recent"),
        ("F1", "favourite"),
        ("F2", "favourite"),
    ]


def test_favourites_are_capped_and_a_recent_seed_is_not_searched_twice(mock_tmdb):
    search = FakeExtractingSearch(titles=extracted("Silo"))
    stats = GatherStats()
    recent = [seed(1, "R1"), seed(2, "R2")]
    favourites = [seed(2, "R2"), seed(10, "F1"), seed(11, "F2"), seed(12, "F3")]
    _gather(
        mock_tmdb, search, TextCurator(), recent, stats, recent_count=2, favourite_seeds=favourites, favourite_count=2
    )
    assert [q["seed"] for q in stats.trace["web"]["searches"]] == ["R1", "R2", "F1", "F2"]


def test_without_favourites_every_search_is_recent(mock_tmdb):
    stats = GatherStats()
    _gather(mock_tmdb, FakeExtractingSearch(titles=extracted("Silo")), TextCurator(), [seed(1, "R1")], stats)
    assert [q["kind"] for q in stats.trace["web"]["searches"]] == ["recent"]


def test_a_favourite_search_shares_the_cache_with_a_recent_one(mock_tmdb):
    cache = DictCache()
    search = FakeExtractingSearch(titles=extracted("Silo"))
    _gather(mock_tmdb, search, TextCurator(), [seed(1, "R1")], GatherStats(), cache=cache)
    stats = GatherStats()
    _gather(
        mock_tmdb,
        search,
        TextCurator(),
        [seed(5, "Other")],
        stats,
        cache=cache,
        favourite_seeds=[seed(1, "R1")],
        favourite_count=1,
    )
    assert stats.exa_cache_hits == 1


def test_a_favourite_title_is_not_suggested_back(mock_tmdb):
    search = FakeExtractingSearch(titles=extracted("F1", "Silo"))
    stats, curator = GatherStats(), TextCurator()
    _gather(mock_tmdb, search, curator, [seed(1, "R1")], stats, favourite_seeds=[seed(10, "F1")], favourite_count=1)
    offered = curator.last_user.split("Titles recommended")[1]
    assert "Silo" in offered and "F1" not in offered


def test_a_title_found_twice_is_offered_once(mock_tmdb):
    search = FakeExtractingSearch(titles=extracted("Silo", "Silo", "Counterpart"))
    curator = TextCurator()
    _gather(mock_tmdb, search, curator, [seed(1, "R1"), seed(2, "R2")], GatherStats())
    offered = curator.last_user.split("Titles recommended")[1]
    assert offered.count("Silo") == 1 and offered.count("Counterpart") == 1


def test_the_taste_text_reaches_the_pick_prompt(mock_tmdb):
    curator = TextCurator()
    _gather(
        mock_tmdb, FakeExtractingSearch(titles=extracted("Silo")), curator, [seed(1, "R1")], GatherStats(), taste=TASTE
    )
    assert curator.last_user.startswith(TASTE.text)
    assert "viewing history" in curator.last_system


def test_no_taste_leaves_the_pick_prompt_as_it_was(mock_tmdb):
    curator = TextCurator()
    _gather(mock_tmdb, FakeExtractingSearch(titles=extracted("Silo")), curator, [seed(1, "R1")], GatherStats())
    assert curator.last_user.startswith("Recently watched (most recent first):")


def test_the_native_path_gets_the_taste_and_ignores_favourites(mock_tmdb):
    curator = NativeCurator()
    gather_candidates(
        quiet_tmdb(mock_tmdb),
        [seed(1, "R1")],
        sources=["llm_web"],
        curator=curator,
        profile=SimpleNamespace(history=[]),
        web_search_mode="native",
        taste=TASTE,
        favourite_seeds=[seed(10, "F1")],
        favourite_count=1,
    )
    assert [s.title for s in curator.seeds] == ["R1"]
    assert curator.kwargs == {"guidance": None, "taste": TASTE}


def test_the_native_path_passes_an_empty_taste_when_there_is_none(mock_tmdb):
    curator = NativeCurator()
    gather_candidates(
        quiet_tmdb(mock_tmdb),
        [seed(1, "R1")],
        sources=["llm_web"],
        curator=curator,
        profile=SimpleNamespace(history=[]),
        web_search_mode="native",
    )
    assert curator.kwargs["taste"] is None


def test_a_recent_taste_reaches_the_pick_prompt_without_the_wide_guide(mock_tmdb):
    curator = TextCurator()
    _gather(
        mock_tmdb, FakeExtractingSearch(titles=extracted("Silo")), curator, [seed(1, "R1")], GatherStats(), taste=RECENT
    )
    assert curator.last_user.startswith(RECENT.text)
    assert "viewing history" not in curator.last_system


def test_a_recent_taste_leaves_the_native_prompt_as_it_was(mock_tmdb):
    curator = NativeCurator()
    gather_candidates(
        quiet_tmdb(mock_tmdb),
        [seed(1, "R1")],
        sources=["llm_web"],
        curator=curator,
        profile=SimpleNamespace(history=[]),
        web_search_mode="native",
        taste=RECENT,
    )
    profile = SimpleNamespace(history=[])
    handed = curator.kwargs["taste"]
    seeds = [seed(1, "R1")]
    assert build_web_prompt(profile, seeds, 5, taste=handed) == build_web_prompt(profile, seeds, 5)
