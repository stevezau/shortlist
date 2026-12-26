"""Lookups made while gathering candidates: one failure is one title lost, and no search is bought twice."""

import threading
from collections import Counter
from concurrent.futures import Future
from unittest.mock import MagicMock

import pytest

from shortlist.engine.models import Candidate, MediaType, Seed
from shortlist.engine.picking import candidates as candidates_mod
from shortlist.engine.picking.candidates import GatherStats, WebSearchRequest, gather_candidates
from tests.unit.engine.picking.candidates_support import (
    DictCache,
    FakeCurator,
    FakeExtractingSearch,
    TextCurator,
    make_result,
    search_results,
    seed,
    web_profile,
)


def _item(tmdb_id: int) -> dict:
    return {"id": tmdb_id, "title": f"Title {tmdb_id}", "genre_ids": [], "vote_average": 7.0}


def _failing_for(*bad_ids: int):
    def suggestions(tmdb_id, media_type):
        if tmdb_id in bad_ids:
            raise RuntimeError("tmdb 503")
        return [(_item(100 + tmdb_id), 1.0)]

    return suggestions


def _source(stats: GatherStats, name: str) -> dict:
    return next(s for s in stats.trace["sources"] if s["source"] == name)


def test_one_failed_seed_does_not_end_the_similar_source(mock_tmdb):
    mock_tmdb.suggestions.side_effect = _failing_for(2)
    stats = GatherStats()

    pool = gather_candidates(mock_tmdb, [seed(1), seed(2, "Arrival"), seed(3)], stats=stats)

    assert {c.tmdb_id for c in pool} == {101, 103}
    source = _source(stats, "tmdb_similar")
    assert source["status"] == "ok"
    assert "1 lookup failed: Arrival" in source["detail"]


def test_an_outage_stops_after_five_failures_in_a_row(mock_tmdb):
    mock_tmdb.suggestions.side_effect = RuntimeError("tmdb 503")

    with pytest.raises(RuntimeError, match="every candidate source failed"):
        gather_candidates(mock_tmdb, [seed(n) for n in range(1, 13)])

    assert mock_tmdb.suggestions.call_count == 5


def test_one_failed_seed_does_not_end_the_trakt_source(mock_tmdb):
    def related(tmdb_id, media_type):
        if tmdb_id == 1:
            raise RuntimeError("trakt 503")
        return [{"tmdb_id": 500 + tmdb_id, "title": "Related", "year": 2020, "genres": []}]

    trakt = MagicMock()
    trakt.related.side_effect = related
    stats = GatherStats()

    pool = gather_candidates(mock_tmdb, [seed(1), seed(2)], sources=["trakt"], trakt=trakt, stats=stats)

    assert {c.tmdb_id for c in pool} == {502}
    assert _source(stats, "trakt")["status"] == "ok"


def test_discover_keeps_one_media_type_when_the_other_fails(mock_tmdb):
    mock_tmdb.genre_ids_for.return_value = [18]

    def discover(media_type, genre_ids):
        if media_type is MediaType.MOVIE:
            raise RuntimeError("tmdb 503")
        return [_item(7)]

    mock_tmdb.discover.side_effect = discover
    show = Seed(tmdb_id=2, title="Show", media_type=MediaType.SHOW, weight=1.0)
    stats = GatherStats()

    pool = gather_candidates(mock_tmdb, [seed(1), show], sources=["tmdb_discover"], stats=stats)

    assert {(c.tmdb_id, c.media_type) for c in pool} == {(7, MediaType.SHOW)}
    assert _source(stats, "tmdb_discover")["status"] == "ok"


def test_discover_reads_the_other_seeds_genres_when_one_fails(mock_tmdb):
    def genre_ids(tmdb_id, media_type):
        if tmdb_id == 1:
            raise RuntimeError("tmdb 503")
        return [35]

    mock_tmdb.genre_ids_for.side_effect = genre_ids
    mock_tmdb.discover.return_value = [_item(7)]

    gather_candidates(mock_tmdb, [seed(1), seed(2)], sources=["tmdb_discover"])

    mock_tmdb.discover.assert_called_once_with(MediaType.MOVIE, [35])


def test_one_failed_proposal_lookup_keeps_the_rest_of_a_paid_web_reply(mock_tmdb):
    def search(title, media_type, year=None):
        if title == "Broken":
            raise RuntimeError("tmdb 503")
        return {**_item({"First": 1, "Last": 3}[title]), "title": title}

    mock_tmdb.search_all.side_effect = search_results(search)

    class _Native(FakeCurator):
        supports_native_web_search = True

        def recommend_web(self, profile, seeds, k, **kwargs):
            return [{"title": t, "media": "movie"} for t in ("First", "Broken", "Last")]

    stats = GatherStats()
    pool = gather_candidates(
        mock_tmdb, [seed(9)], sources=["llm_web"], curator=_Native(), profile=web_profile(), stats=stats
    )

    assert {c.tmdb_id for c in pool} == {1, 3}
    assert stats.trace["web"]["resolved"] == ["First [movie]", "Last [movie]"]
    assert stats.trace["web"]["unresolved"] == []
    assert "1 lookup failed: Broken" in _source(stats, "llm_web")["detail"]


@pytest.mark.parametrize("sources", [["tmdb_similar"], ["tmdb_similar", "tmdb_discover"]])
def test_a_missing_genre_list_for_one_type_leaves_the_other_type_alone(mock_tmdb, sources):
    def genre_names(media_type):
        if media_type is MediaType.MOVIE:
            raise RuntimeError("tmdb 503")
        return {18: "Drama"}

    mock_tmdb.genre_names.side_effect = genre_names
    mock_tmdb.suggestions.side_effect = _failing_for()
    mock_tmdb.genre_ids_for.return_value = [18]
    mock_tmdb.discover.return_value = [_item(7)]
    show = Seed(tmdb_id=2, title="Show", media_type=MediaType.SHOW, weight=1.0)
    stats = GatherStats()

    pool = gather_candidates(mock_tmdb, [seed(1), show], sources=sources, stats=stats)

    assert pool and {c.media_type for c in pool} == {MediaType.SHOW}
    assert "no movie genre list (RuntimeError)" in _source(stats, "tmdb_similar")["detail"]


def test_a_missing_genre_list_with_nothing_else_fails_the_gather(mock_tmdb):
    mock_tmdb.genre_names.side_effect = RuntimeError("tmdb 503")

    with pytest.raises(RuntimeError, match="no movie genre list"):
        gather_candidates(mock_tmdb, [seed(1)])


class _CountingCache(DictCache):
    """Signals once a second read has arrived."""

    def __init__(self):
        super().__init__()
        self.reads = 0
        self.both_read = threading.Event()

    def get(self, key):
        self.reads += 1
        if self.reads >= 2:
            self.both_read.set()
        return super().get(key)


class _SlowSearch(FakeExtractingSearch):
    """Holds its one search open until the test says the second person is waiting on it."""

    def __init__(self, *, error: Exception | None = None):
        super().__init__([make_result("a", "b")], [])
        self.release = threading.Event()
        self.error = error
        self.calls = 0

    def search_detailed(self, query, *, num_results=8):
        self.calls += 1
        assert self.release.wait(10)
        if self.error:
            raise self.error
        return super().search_detailed(query, num_results=num_results)


def _two_at_once(search, cache, monkeypatch) -> list[GatherStats]:
    """Two people whose one watched title is the same, gathering together."""
    waiting = threading.Event()

    class _Watched(Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout)

    monkeypatch.setattr(candidates_mod, "Future", _Watched)
    stats = [GatherStats(), GatherStats()]

    def gather(mine: GatherStats) -> None:
        tmdb = MagicMock()
        tmdb.genre_names.return_value = {}
        try:
            gather_candidates(
                tmdb,
                [seed(1, "Arrival")],
                sources=["llm_web"],
                curator=TextCurator("[]"),
                profile=web_profile(),
                search=search,
                web=WebSearchRequest(mode="exa", cache=cache),
                stats=mine,
            )
        except RuntimeError:
            mine.trace["raised"] = True

    threads = [threading.Thread(target=gather, args=(mine,)) for mine in stats]
    for thread in threads:
        thread.start()
    assert cache.both_read.wait(10)
    waiting.wait(2)
    search.release.set()
    for thread in threads:
        thread.join(10)
    return stats


def test_two_people_at_once_buy_one_search_between_them(monkeypatch):
    search = _SlowSearch()

    stats = _two_at_once(search, _CountingCache(), monkeypatch)

    assert search.calls == 1
    assert Counter((s.exa_searches, s.exa_cache_hits) for s in stats) == Counter({(1, 0): 1, (0, 1): 1})


def test_a_person_waiting_on_a_search_that_fails_shares_the_failure(monkeypatch):
    search = _SlowSearch(error=RuntimeError("524 Origin Time-out"))

    stats = _two_at_once(search, _CountingCache(), monkeypatch)

    assert search.calls == 1
    assert [s.trace.get("raised") for s in stats] == [True, True]


def test_each_franchise_seed_is_looked_up_once():
    seeds = [Seed(tmdb_id=n, title=f"Seed {n}", media_type=MediaType.MOVIE, weight=1.0) for n in (1, 2)]
    pool = [Candidate(tmdb_id=n, title=str(n), media_type=MediaType.MOVIE, seeds=list(seeds)) for n in range(10, 14)]
    tmdb = MagicMock()

    def details(tmdb_id, media_type):
        if tmdb_id == 2:
            raise RuntimeError("tmdb 503")
        return {"belongs_to_collection": None}

    tmdb.details.side_effect = details

    candidates_mod.mark_franchise_members(pool, tmdb)

    assert sorted(c.args[0] for c in tmdb.details.call_args_list) == [1, 2]


def test_genre_penalties_count_each_watched_title_once(mock_tmdb):
    """A seed's weight is a recency decay in (0, 1], so it was never a watch count."""
    mock_tmdb.genre_names.return_value = {27: "Horror", 18: "Drama"}
    mock_tmdb.genre_ids_for.side_effect = lambda tmdb_id, media_type: [18]
    library = {"Horror": 50, "Drama": 50}
    horror = Candidate(tmdb_id=5, title="x", media_type=MediaType.MOVIE, genres=["Horror"])
    seeds = [Seed(tmdb_id=n, title=str(n), media_type=MediaType.MOVIE, weight=0.01) for n in range(1, 4)]

    candidates_mod.stamp_genre_penalties(mock_tmdb, [horror], seeds, {MediaType.MOVIE: library})

    expected = candidates_mod.genre_avoidance_profile({"Drama": 3}, library)["Horror"]
    assert horror.genre_penalty == pytest.approx(expected)
