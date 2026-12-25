"""A fake PMS, people and context for the watch sync tests."""

from __future__ import annotations

import asyncio
import random
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from shortlist.engine.clients.plex_pms import WatchedRead
from shortlist.engine.history import ShareTokenWatchSource
from shortlist.engine.models import MediaType, UserProfile, UserType, WatchedItem
from shortlist.server.db.models import User
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.watch_sync import WatchSync
from tests.db_helpers import disposing_engine

SECTIONS = [
    SimpleNamespace(key="1", type="movie", title="Movies"),
    SimpleNamespace(key="2", type="show", title="TV Shows"),
]


@pytest.fixture
def sessions(tmp_path: Path):
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        yield make_session_factory(engine)


def _people(sessions, count: int) -> list[UserProfile]:
    with sessions() as s:
        for i in range(1, count + 1):
            s.add(User(username=f"user{i}", slug=f"user{i}", plex_account_id=i, user_type="shared", enabled=True))
        s.commit()
    return [
        UserProfile(username=f"user{i}", plex_account_id=i, user_type=UserType.SHARED, slug=f"user{i}")
        for i in range(1, count + 1)
    ]


def _history_of(account_id: int, section_key: str) -> list[WatchedItem]:
    """Titles only this account watched in this library. Sizes differ per person, so a swapped set is
    also the wrong size, and no two (person, library) pairs share a rating key."""
    media = MediaType.MOVIE if section_key == "1" else MediaType.SHOW
    return [
        WatchedItem(
            title=f"acct{account_id}-lib{section_key}-{n}",
            media_type=media,
            watched_at=datetime(2026, 9, 1, tzinfo=UTC) - timedelta(days=n),
            tmdb_id=account_id * 10_000 + int(section_key) * 100 + n,
            rating_key=account_id * 10_000 + int(section_key) * 100 + n,
        )
        for n in range(1, account_id + 2)
    ]


class FakePms:
    """Serves watched titles by the token they are read with, and records how reads overlapped.

    The FIRST read waits (up to `gate_timeout`) for a second read to start. Code that reads people
    one at a time never starts one, so it times out with `peak == 1`; code that reads in parallel
    releases it at once. That is what makes "they ran concurrently" observable without a flat sleep.
    """

    def __init__(self, accounts: list[int], *, gate_timeout: float = 5.0, jitter_seed: int | None = None) -> None:
        self.tokens = {account: f"token-{account}" for account in accounts}
        self._account_by_token = {token: account for account, token in self.tokens.items()}
        # One account has no second reader to wait for, so the gate would only burn its whole timeout.
        self._gate_timeout = gate_timeout if len(accounts) > 1 else 0
        self._rng = random.Random(jitter_seed) if jitter_seed is not None else None
        self._lock = threading.Lock()
        self._in_flight = 0
        self._first_taken = False
        self._overlapped = threading.Event()
        self.peak = 0
        self.started: list[tuple[int, str]] = []
        #: Agregarr trailers per library, as `PlexClient.placeholder_keys` answers (#151).
        self.trailers: dict[str, frozenset[int]] = {}
        #: Which titles each library holds, as `PlexClient.build_library_index` answers: tmdb id to ratingKey.
        self.library: dict[str, dict[int, int]] = {}

    def sections(self) -> list[SimpleNamespace]:
        return list(SECTIONS)

    def placeholder_keys(self, section_key, media_type) -> frozenset[int]:
        return self.trailers.get(str(section_key), frozenset())

    def section_signature(self, section) -> str:
        return f"{id(self)}:{section.key}:{sum(len(titles) for titles in self.library.values())}"

    def build_library_index(self, section, genre_counts=None) -> dict[int, int]:
        return dict(self.library.get(str(section.key), {}))

    def watched_titles(self, section_key, media_type, token: str) -> WatchedRead:
        account = self._account_by_token[token]
        with self._lock:
            self.started.append((account, str(section_key)))
            self._in_flight += 1
            self.peak = max(self.peak, self._in_flight)
            if self._in_flight >= 2:
                self._overlapped.set()
            first, self._first_taken = not self._first_taken, True
            delay = self._rng.uniform(0, 0.02) if self._rng else 0.0
        try:
            if first:
                self._overlapped.wait(self._gate_timeout)
            if delay:
                time.sleep(delay)  # jitter only, so completions interleave; nothing waits on it
            return WatchedRead(items=_history_of(account, str(section_key)), covers_window=True)
        finally:
            with self._lock:
                self._in_flight -= 1


def _ctx(pms: FakePms, *, concurrency: int) -> SimpleNamespace:
    plextv = SimpleNamespace(shared_server_tokens=lambda: dict(pms.tokens))
    return SimpleNamespace(
        plex=pms,
        history_source=ShareTokenWatchSource(pms, plextv, owner_token="owner-token"),
        config=SimpleNamespace(),
        concurrency=concurrency,
    )


def _sync(
    watch_sync: WatchSync,
    ctx: SimpleNamespace,
    profiles: list[UserProfile],
    reconcile: Callable[[list], None] = lambda _profiles: None,
) -> None:
    async def go() -> None:
        await watch_sync.sync_watched(
            build_context=lambda **_kwargs: ctx,
            enabled_profiles=lambda _session: profiles,
            reconcile_watched=reconcile,
            run_lock=asyncio.Lock(),
        )

    asyncio.run(go())
