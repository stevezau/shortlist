"""Builders the taste-profile and row-policy tests share."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from shortlist.engine.context import EngineContext
from shortlist.engine.history import RatingsPolicy
from shortlist.engine.models import EngineConfig, MediaType, RowSpec, WatchedItem
from shortlist.engine.rows import RowPolicy, _rating_key_resolver
from tests.conftest import MemorySnapshotStore, make_profile

NOW = datetime(2026, 10, 1, tzinfo=UTC)


def movie(title, days_ago=0, *, plays=1, year=2000, tmdb_id=None, rating=None) -> WatchedItem:
    return WatchedItem(
        title=title,
        media_type=MediaType.MOVIE,
        watched_at=NOW - timedelta(days=days_ago),
        year=year,
        tmdb_id=tmdb_id,
        watch_count=plays,
        user_rating=rating,
    )


def show(title, days_ago=0, *, seen=3, total=10, year=2010, tmdb_id=None, rating=None) -> WatchedItem:
    return WatchedItem(
        title=title,
        media_type=MediaType.SHOW,
        watched_at=NOW - timedelta(days=days_ago),
        year=year,
        tmdb_id=tmdb_id,
        watch_count=seen,
        viewed_leaf_count=seen,
        leaf_count=total,
        user_rating=rating,
    )


def titles(items) -> list[str]:
    return [i.title for i in items]


def make_policy(*, sources: list[str], cfg_overrides: dict | None = None, curator=None) -> RowPolicy:
    """A RowPolicy for one person whose effective sources are ``sources``, built as
    `test_seasonal_rows.py::TestWhatDecidesARebuild` builds its own."""
    cfg = EngineConfig(
        row_size=5,
        min_history=3,
        candidates_pre_rank=10,
        max_seeds=10,
        candidate_sources=list(sources),
        **(cfg_overrides or {}),
    )
    ctx = EngineContext(
        config=cfg,
        plex=MagicMock(),
        plextv=MagicMock(),
        tmdb=MagicMock(),
        history_source=MagicMock(),
        curator=curator if curator is not None else MagicMock(),
        snapshots=MemorySnapshotStore(),
    )
    return RowPolicy(
        ctx=ctx,
        user=make_profile("sarah", account_id=100),
        cfg=ctx.config,
        specs=[],
        library_index={},
        report=MagicMock(),
        resolve=_rating_key_resolver({}),
    )


class _NativeCurator:
    """A curator with its own web search, recording the guidance each call was handed."""

    name = "native"
    supports_native_web_search = True
    can_complete = True
    last_tokens = 0
    last_output_tokens = 0

    def __init__(self):
        self.guidance_seen: list = []

    def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
        self.guidance_seen.append(guidance)
        return []

    def complete(self, system, user):
        raise AssertionError("native search never asks for a plain completion")


def _history() -> list[WatchedItem]:
    return [
        WatchedItem(
            title=f"Film {n}",
            media_type=MediaType.MOVIE,
            watched_at=NOW - timedelta(days=n),
            tmdb_id=100 + n,
            year=2000 + n,
            watch_count=3 if n == 15 else 1,
        )
        for n in range(20)
    ]


def _policy(*, sources=("llm_web",), favourite_count=4, older_count=0, **cfg):
    policy = make_policy(
        sources=list(sources),
        cfg_overrides={
            "favourite_count": favourite_count,
            "older_count": older_count,
            "web_search_provider": "native",
            **cfg,
        },
    )
    policy.user.history = _history()
    return policy


def _row(**kw) -> RowSpec:
    return RowSpec(slug="r", name_template="R", size=5, **kw)


TRUSTED = RatingsPolicy(threshold=2, trusted=True)
