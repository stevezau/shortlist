"""Lookups made while gathering candidates: one failure is one title lost, and no search is bought twice."""

import threading
from collections import Counter
from concurrent.futures import Future
from unittest.mock import MagicMock

import pytest

from shortlist.engine import candidates as candidates_mod
from shortlist.engine.candidates import GatherStats, gather_candidates
from shortlist.engine.models import Candidate, MediaType, Seed
from tests.unit.test_candidates import _FakeExtractingSearch, _NonNativeCurator, make_result, seed, web_profile


class _DictCache:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.reads = 0
        self.both_read = threading.Event()

    def get(self, key):
        self.reads += 1
        if self.reads >= 2:
            self.both_read.set()
        return self.store.get(key)

    def set(self, key, value, ttl):
        self.store[key] = value


class _SlowSearch(_FakeExtractingSearch):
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
                curator=_NonNativeCurator("[]"),
                profile=web_profile(),
                search=search,
                web_search_mode="exa",
                web_search_cache=cache,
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

    stats = _two_at_once(search, _DictCache(), monkeypatch)

    assert search.calls == 1
    assert Counter((s.exa_searches, s.exa_cache_hits) for s in stats) == Counter({(1, 0): 1, (0, 1): 1})


def test_a_person_waiting_on_a_search_that_fails_shares_the_failure(monkeypatch):
    search = _SlowSearch(error=RuntimeError("524 Origin Time-out"))

    stats = _two_at_once(search, _DictCache(), monkeypatch)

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

    candidates_mod.stamp_genre_penalties(mock_tmdb, [horror], seeds, library)

    expected = candidates_mod.genre_avoidance_profile({"Drama": 3}, library)["Horror"]
    assert horror.genre_penalty == pytest.approx(expected)
