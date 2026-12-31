"""Which of a person's missing titles a run keeps, and when it may replace what is stored."""

from __future__ import annotations

from types import SimpleNamespace

from shortlist.engine.models import Candidate, MediaType
from shortlist.engine.requests.offers import MIN_VOTES
from shortlist.engine.rows.demand import POOL_SIZE, Found, keep_pool


def candidate(tmdb_id: int, **kwargs) -> Candidate:
    values = {"rating": 7.0, "vote_count": 900, **kwargs}
    return Candidate(tmdb_id=tmdb_id, title=f"Film {tmdb_id}", media_type=MediaType.MOVIE, **values)


def policy(*, failures=None, failed=(), blocked=(), excluded=()):
    cfg = SimpleNamespace(per_person_rows=list, should_build=lambda _spec: True)
    user = SimpleNamespace(plex_account_id=1, excluded_genres=set(excluded), blocked_seeds=set(blocked))
    report = SimpleNamespace(failed_sources=set(failed), missing_picks=None)
    return SimpleNamespace(cfg=cfg, user=user, report=report, pool_failures=failures or {})


def keep(found: list[Candidate], **kwargs):
    stub = policy(**kwargs)
    keep_pool(stub, {c.key: Found(c, "picked") for c in found}, gathered=True)
    return stub.report.missing_picks


def test_the_best_are_kept_up_to_the_limit():
    pool = keep([candidate(i, rating=i / 100) for i in range(1, POOL_SIZE + 20)])

    assert len(pool.titles) == POOL_SIZE
    assert (pool.titles[0].tmdb_id, pool.titles[0].row_slug) == (POOL_SIZE + 19, "picked")
    assert pool.partial is False


def test_titles_with_too_few_votes_to_offer_take_no_place():
    obscure = [candidate(i, rating=9.5, vote_count=20) for i in range(1, POOL_SIZE + 1)]

    pool = keep([*obscure, candidate(100, rating=6.0, vote_count=MIN_VOTES)])

    assert [t.tmdb_id for t in pool.titles] == [100]


def test_blocked_titles_and_genres_are_never_kept():
    pool = keep([candidate(1), candidate(2, genres=["Horror"]), candidate(3)], blocked=[1], excluded=["horror"])

    assert [t.tmdb_id for t in pool.titles] == [3]


def test_a_failed_source_adds_to_the_pool_instead_of_replacing_it():
    assert keep([], failed=["tmdb_similar"]).partial is True
    assert keep([], failures={"key": "down"}).partial is True


def test_a_run_that_gathered_nothing_says_nothing():
    stub = policy()

    keep_pool(stub, {}, gathered=False)

    assert stub.report.missing_picks is None
