"""WatchSync's per-person fan-out: people are read in parallel, and each cache holds only their own history.

The fake PMS answers by TOKEN, the way a real one does, and the real `ShareTokenWatchSource` maps each
person to their token — so a read made with the wrong person's token shows up as the wrong titles in
somebody's cache, not as a count that happens to match.
"""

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
from loguru import logger

from shortlist.engine.clients.plex_pms import SectionNotShared, WatchedRead
from shortlist.engine.history import ShareTokenWatchSource
from shortlist.engine.models import MediaType, UserProfile, UserType, WatchedItem
from shortlist.server.db.adapters import DbCache
from shortlist.server.db.models import User, WatchedTitle
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.sse import EventBus
from shortlist.server.services.watch_cache import OnServer, WatchCache
from shortlist.server.services.watch_sync import WatchSync, _for_each_profile, _on_server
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


def _expected(account_id: int) -> set[tuple[str, int, str]]:
    return {(key, item.rating_key, item.title) for key in ("1", "2") for item in _history_of(account_id, key)}


class FakePms:
    """Serves watched titles by the token they are read with, and records how reads overlapped.

    The FIRST read waits (up to `gate_timeout`) for a second read to start. Code that reads people
    one at a time never starts one, so it times out with `peak == 1`; code that reads in parallel
    releases it at once. That is what makes "they ran concurrently" observable without a flat sleep.
    """

    def __init__(self, accounts: list[int], *, gate_timeout: float = 5.0, jitter_seed: int | None = None) -> None:
        self.tokens = {account: f"token-{account}" for account in accounts}
        self._account_by_token = {token: account for account, token in self.tokens.items()}
        self._gate_timeout = gate_timeout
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

    def watched_titles(self, section_key, media_type, token: str, *, since=None) -> WatchedRead:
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
        config=SimpleNamespace(min_completion=0.7),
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


def _cached(sessions) -> dict[int, set[tuple[str, int, str]]]:
    """Every cached watch row, grouped by the ACCOUNT whose user row it hangs off."""
    with sessions() as s:
        account_of = {u.id: u.plex_account_id for u in s.query(User)}
        cached: dict[int, set[tuple[str, int, str]]] = {}
        for row in s.query(WatchedTitle):
            cached.setdefault(account_of[row.user_id], set()).add((row.section_key, row.rating_key, row.title))
    return cached


def _held(profile: UserProfile) -> set[tuple[int, str]]:
    return {(item.rating_key, item.title) for item in profile.history}


def _own(account_id: int) -> set[tuple[int, str]]:
    return {(rating_key, title) for _key, rating_key, title in _expected(account_id)}


class TestAgregarrTrailers:
    """A trailer play carries the film's own tmdb id, so it must never sit in the watch cache (#151)."""

    def test_a_trailer_play_is_never_cached(self, sessions):
        (profile,) = _people(sessions, 1)
        pms = FakePms([1])
        trailer, real = (item.rating_key for item in _history_of(1, "1"))
        pms.trailers = {"1": frozenset({trailer})}

        _sync(WatchSync(sessions, EventBus()), _ctx(pms, concurrency=1), [profile])

        assert {key for section, key, _title in _cached(sessions)[1] if section == "1"} == {real}

    def test_a_trailer_play_cached_before_the_fix_goes_on_the_next_complete_read(self, sessions):
        (profile,) = _people(sessions, 1)
        pms = FakePms([1])
        trailer, real = (item.rating_key for item in _history_of(1, "1"))
        _sync(WatchSync(sessions, EventBus()), _ctx(pms, concurrency=1), [profile])
        assert {key for section, key, _title in _cached(sessions)[1] if section == "1"} == {trailer, real}

        pms.trailers = {"1": frozenset({trailer})}
        with sessions() as s:
            user_id = s.query(User.id).filter_by(plex_account_id=1).scalar()
            for section in SECTIONS:
                WatchCache(sessions).force_full_next_time(s, user_id, str(section.key))
            s.commit()
        _sync(WatchSync(sessions, EventBus()), _ctx(pms, concurrency=1), [profile])

        cached = _cached(sessions)[1]
        assert {key for section, key, _title in cached if section == "1"} == {real}
        assert {key for section, key, _title in cached if section == "2"} == {i.rating_key for i in _history_of(1, "2")}


class TestAnIncrementalPassDeletesNothing:
    """With no complete read there is no `on_server`, so not even an un-watch is deleted."""

    def test_a_cached_row_the_read_no_longer_returns_is_kept(self, sessions):
        (profile,) = _people(sessions, 1)
        pms = FakePms([1])
        _sync(WatchSync(sessions, EventBus()), _ctx(pms, concurrency=1), [profile])
        with sessions() as s:
            user_id = s.query(User.id).filter_by(plex_account_id=1).scalar()
            s.add(
                WatchedTitle(
                    user_id=user_id,
                    section_key="1",
                    rating_key=999_999,
                    tmdb_id=999_999,
                    title="Left the library",
                    media_type="movie",
                    viewed_at=datetime.now(UTC),
                )
            )
            s.commit()

        WatchSync(sessions, EventBus()).refresh_watched(_ctx(pms, concurrency=1), profile)

        assert 999_999 in {key for _section, key, _title in _cached(sessions)[1]}


class TestOnServer:
    """`_on_server`: what a person's libraries hold, from the libraries they can read."""

    def _cache(self, sessions) -> DbCache:
        return DbCache(sessions, kind="library_index")

    def test_an_unreadable_placeholder_list_is_could_not_tell(self, sessions):
        pms = FakePms([1])
        pms.placeholder_keys = lambda section_key, media_type: None

        assert _on_server(pms, self._cache(sessions), SECTIONS, MediaType.MOVIE) is None

    def test_an_unreadable_library_index_is_could_not_tell(self, sessions):
        pms = FakePms([1])

        def broken(section, genre_counts=None):
            raise RuntimeError("scan failed")

        pms.build_library_index = broken

        assert _on_server(pms, self._cache(sessions), SECTIONS, MediaType.MOVIE) is None

    def test_a_placeholder_is_not_a_title_on_the_server_but_is_listed_as_one(self, sessions):
        pms = FakePms([1])
        pms.library = {"1": {10: 100, 11: 101}}
        pms.trailers = {"1": frozenset({101})}

        found = _on_server(pms, self._cache(sessions), SECTIONS, MediaType.MOVIE)

        assert found == OnServer(titles=frozenset({10}), placeholders=frozenset({101}))

    def test_libraries_of_the_other_media_type_are_skipped(self, sessions):
        pms = FakePms([1])
        pms.library = {"1": {10: 100}, "2": {20: 200}}

        found = _on_server(pms, self._cache(sessions), SECTIONS, MediaType.MOVIE)

        assert found is not None and found.titles == {10}

    def test_a_library_not_handed_in_is_not_asked(self, sessions):
        pms = FakePms([1])
        pms.library = {"1": {10: 100}, "3": {30: 300}}

        found = _on_server(pms, self._cache(sessions), [SECTIONS[0]], MediaType.MOVIE)

        assert found is not None and found.titles == {10}

    def test_a_watch_survives_when_the_title_is_left_only_in_a_library_not_shared_with_them(self, sessions):
        (profile,) = _people(sessions, 1)
        pms = FakePms([1])
        owner_only = SimpleNamespace(key="3", type="movie", title="4K")
        pms.sections = lambda: [*SECTIONS, owner_only]
        film = _history_of(1, "1")[0]
        pms.library = {"3": {film.tmdb_id: 777}}
        emptied = {"on": False}
        read = pms.watched_titles

        def watched_titles(section_key, media_type, token, *, since=None):
            if str(section_key) == "3":
                raise SectionNotShared("not shared")
            if emptied["on"] and str(section_key) == "1":
                return WatchedRead(items=[], covers_window=True)
            return read(section_key, media_type, token, since=since)

        pms.watched_titles = watched_titles
        _sync(WatchSync(sessions, EventBus()), _ctx(pms, concurrency=1), [profile])
        emptied["on"] = True
        _sync(WatchSync(sessions, EventBus()), _ctx(pms, concurrency=1), [profile])

        assert film.rating_key in {key for section, key, _title in _cached(sessions)[1] if section == "1"}


class TestParallelSync:
    def test_each_person_caches_exactly_their_own_history_when_reads_interleave(self, sessions):
        profiles = _people(sessions, 6)
        pms = FakePms([p.plex_account_id for p in profiles], jitter_seed=7)

        _sync(WatchSync(sessions, EventBus()), _ctx(pms, concurrency=4), profiles)

        assert pms.peak >= 2, "reads never overlapped, so this proved nothing about parallel reads"
        assert _cached(sessions) == {p.plex_account_id: _expected(p.plex_account_id) for p in profiles}
        for profile in profiles:
            assert _held(profile) == _own(profile.plex_account_id), profile.slug
            assert profile.history_complete is True

    def test_people_are_read_concurrently_up_to_the_run_concurrency(self, sessions):
        profiles = _people(sessions, 6)
        pms = FakePms([p.plex_account_id for p in profiles])

        _sync(WatchSync(sessions, EventBus()), _ctx(pms, concurrency=2), profiles)

        # Exactly 2: reaching it proves the reads overlapped, and not exceeding it proves the pool is
        # bounded by `run.concurrency` rather than one thread per person.
        assert pms.peak == 2

    def test_the_cache_write_step_is_never_entered_by_two_people_at_once(self, sessions, monkeypatch):
        """SQLite takes one writer at a time and makes the rest wait out `busy_timeout` (5s), which a
        cold-cache bulk insert can outlast. Reads may overlap; the step that writes must not."""
        profiles = _people(sessions, 4)
        pms = FakePms([p.plex_account_id for p in profiles])
        real_sync_section = WatchCache.sync_section
        lock = threading.Lock()
        state = {"in_flight": 0, "peak": 0, "first": True}
        second_entered = threading.Event()

        def watched_sync_section(self, *args, **kwargs):
            with lock:
                state["in_flight"] += 1
                state["peak"] = max(state["peak"], state["in_flight"])
                if state["in_flight"] >= 2:
                    second_entered.set()
                first, state["first"] = state["first"], False
            try:
                if first:
                    # Give an unserialized second writer every chance to arrive.
                    second_entered.wait(0.5)
                return real_sync_section(self, *args, **kwargs)
            finally:
                with lock:
                    state["in_flight"] -= 1

        monkeypatch.setattr(WatchCache, "sync_section", watched_sync_section)

        _sync(WatchSync(sessions, EventBus()), _ctx(pms, concurrency=4), profiles)

        assert pms.peak >= 2, "reads never overlapped, so the write step was never contended"
        assert state["peak"] == 1
        assert _cached(sessions) == {p.plex_account_id: _expected(p.plex_account_id) for p in profiles}

    def test_one_person_failing_does_not_stop_the_others_and_is_reported_as_before(self, sessions, monkeypatch):
        profiles = _people(sessions, 4)
        pms = FakePms([p.plex_account_id for p in profiles])
        bus = EventBus()
        published: list[tuple[str, dict]] = []
        monkeypatch.setattr(bus, "publish", lambda event, data: published.append((event, data)))
        watch_sync = WatchSync(sessions, bus)
        real_refresh = watch_sync.refresh_watched

        def refresh(ctx, profile, **kwargs):
            if profile.slug == "user1":
                raise RuntimeError("the PMS went away")
            return real_refresh(ctx, profile, **kwargs)

        monkeypatch.setattr(watch_sync, "refresh_watched", refresh)
        reconciled: list[list] = []
        lines: list[str] = []
        sink = logger.add(lambda message: lines.append(str(message).strip()), level="WARNING", format="{message}")
        try:
            _sync(watch_sync, _ctx(pms, concurrency=4), profiles, reconcile=reconciled.append)
        finally:
            logger.remove(sink)

        assert _cached(sessions) == {p.plex_account_id: _expected(p.plex_account_id) for p in profiles[1:]}
        assert profiles[0].history == []
        assert "watch-sync: history fetch failed for user1: RuntimeError" in lines
        # Everyone still reaches the reconcile, the failed person included, exactly as the serial loop did.
        assert reconciled == [profiles]
        progress = [data["done"] for event, data in published if event == "sync.progress"]
        assert progress == [0, 1, 2, 3, 4]
        assert ("sync.finished", {"kind": "watched", "ok": True, "count": 4}) in published

    def test_progress_counts_finished_people_in_order_while_they_run_in_parallel(self, sessions, monkeypatch):
        profiles = _people(sessions, 6)
        pms = FakePms([p.plex_account_id for p in profiles], jitter_seed=11)
        bus = EventBus()
        published: list[tuple[str, dict]] = []
        monkeypatch.setattr(bus, "publish", lambda event, data: published.append((event, data)))

        _sync(WatchSync(sessions, bus), _ctx(pms, concurrency=4), profiles)

        progress = [data for event, data in published if event == "sync.progress"]
        assert [data["done"] for data in progress] == [0, 1, 2, 3, 4, 5, 6]
        assert all(data == {"kind": "watched", "done": data["done"], "total": 6} for data in progress)

    def test_a_concurrency_of_one_reads_people_one_at_a_time_in_roster_order(self, sessions, monkeypatch):
        profiles = _people(sessions, 3)
        # Half a second for a wrongly-parallel loop to start a second read before the first finishes.
        pms = FakePms([p.plex_account_id for p in profiles], gate_timeout=0.5)
        bus = EventBus()
        published: list[tuple[str, dict]] = []
        monkeypatch.setattr(bus, "publish", lambda event, data: published.append((event, data)))

        _sync(WatchSync(sessions, bus), _ctx(pms, concurrency=1), profiles)

        assert pms.peak == 1
        assert pms.started == [(account, key) for account in (1, 2, 3) for key in ("1", "2")]
        assert [data["done"] for event, data in published if event == "sync.progress"] == [0, 1, 2, 3]
        assert _cached(sessions) == {p.plex_account_id: _expected(p.plex_account_id) for p in profiles}


class TestParallelPrefill:
    def test_a_run_prefills_people_concurrently_each_with_their_own_history(self, sessions):
        profiles = _people(sessions, 4)
        pms = FakePms([p.plex_account_id for p in profiles], jitter_seed=3)

        WatchSync(sessions, EventBus()).prefill_history(_ctx(pms, concurrency=2), profiles)

        assert pms.peak == 2
        for profile in profiles:
            assert _held(profile) == _own(profile.plex_account_id), profile.slug
            assert profile.history_complete is True


class TestSectionsAreReadOncePerSync:
    def test_sections_are_read_once_before_people_run_in_parallel(self):
        calls: list[str] = []
        seen_before_work: list[list[str]] = []
        ctx = SimpleNamespace(plex=SimpleNamespace(sections=lambda: calls.append("sections")), concurrency=4)

        _for_each_profile(ctx, [1, 2, 3], lambda _profile: seen_before_work.append(list(calls)))

        # Once, and before anyone runs: `PlexClient`'s sections cache is unlocked, so a pool that reached
        # it cold would fetch it once per person, and a dead-library sweep could see different answers.
        assert calls == ["sections"]
        assert seen_before_work == [["sections"]] * 3

    def test_a_failed_sections_pre_read_still_runs_everyone(self):
        def unreachable() -> None:
            raise RuntimeError("PMS down")

        ran: list[int] = []
        ctx = SimpleNamespace(plex=SimpleNamespace(sections=unreachable), concurrency=4)

        _for_each_profile(ctx, [1, 2], ran.append)

        assert sorted(ran) == [1, 2]


class TestACompletedSyncDropsTheCachedReport:
    def test_a_watch_sync_clears_the_cached_report(self, sessions):
        from shortlist.server.services import report_cache

        pms = FakePms([1])
        profiles = _people(sessions, 1)
        report_cache.store_report("30", {"stale": True})

        _sync(WatchSync(sessions, EventBus()), _ctx(pms, concurrency=1), profiles)

        assert report_cache.get_cached_report("30") is None
