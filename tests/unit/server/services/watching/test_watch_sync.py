"""WatchSync's per-person fan-out: people are read in parallel, and each cache holds only their own history.

The fake PMS answers by TOKEN, the way a real one does, and the real `ShareTokenWatchSource` maps each
person to their token — so a read made with the wrong person's token shows up as the wrong titles in
somebody's cache, not as a count that happens to match.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from types import SimpleNamespace

from shortlist.engine.clients.plex_pms import SectionNotShared, WatchedRead
from shortlist.engine.models import UserProfile
from shortlist.server.db.models import User, WatchedTitle
from shortlist.server.services.sse import EventBus
from shortlist.server.services.watching.cache import WatchCache
from shortlist.server.services.watching.sync import WatchSync, _for_each_profile
from tests.log_support import captured_messages
from tests.unit.server.services.watching.watch_sync_support import SECTIONS, FakePms, _ctx, _history_of, _people, _sync
from tests.watch_fixtures import watch_context


def _expected(account_id: int) -> set[tuple[str, int, str]]:
    return {(key, item.rating_key, item.title) for key in ("1", "2") for item in _history_of(account_id, key)}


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

    def test_a_trailer_play_is_never_cached(self, seeded_sessions):
        (profile,) = _people(seeded_sessions, 1)
        pms = FakePms([1])
        trailer, real = (item.rating_key for item in _history_of(1, "1"))
        pms.trailers = {"1": frozenset({trailer})}

        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(pms, concurrency=1), [profile])

        assert {key for section, key, _title in _cached(seeded_sessions)[1] if section == "1"} == {real}

    def test_a_trailer_play_cached_before_the_fix_goes_on_the_next_complete_read(self, seeded_sessions):
        (profile,) = _people(seeded_sessions, 1)
        pms = FakePms([1])
        trailer, real = (item.rating_key for item in _history_of(1, "1"))
        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(pms, concurrency=1), [profile])
        assert {key for section, key, _title in _cached(seeded_sessions)[1] if section == "1"} == {trailer, real}

        pms.trailers = {"1": frozenset({trailer})}
        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(pms, concurrency=1), [profile])

        cached = _cached(seeded_sessions)[1]
        assert {key for section, key, _title in cached if section == "1"} == {real}
        assert {key for section, key, _title in cached if section == "2"} == {i.rating_key for i in _history_of(1, "2")}


class TestAWatchSurvivesAnUnsharedLibrary:
    """A watch survives when the library it was read from is not one the person can read."""

    def test_a_watch_survives_when_the_title_is_left_only_in_a_library_not_shared_with_them(self, seeded_sessions):
        (profile,) = _people(seeded_sessions, 1)
        pms = FakePms([1])
        owner_only = SimpleNamespace(key="3", type="movie", title="4K")
        pms.sections = lambda: [*SECTIONS, owner_only]
        film = _history_of(1, "1")[0]
        pms.library = {"3": {film.tmdb_id: 777}}
        emptied = {"on": False}
        read = pms.watched_titles

        def watched_titles(section_key, media_type, token):
            if str(section_key) == "3":
                raise SectionNotShared("not shared")
            if emptied["on"] and str(section_key) == "1":
                return WatchedRead(items=[], covers_window=True)
            return read(section_key, media_type, token)

        pms.watched_titles = watched_titles
        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(pms, concurrency=1), [profile])
        emptied["on"] = True
        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(pms, concurrency=1), [profile])

        assert film.rating_key in {key for section, key, _title in _cached(seeded_sessions)[1] if section == "1"}


class TestAPartialReadServesTheCache:
    def test_a_library_that_stops_answering_keeps_what_was_cached_from_it(self, seeded_sessions):
        (profile,) = _people(seeded_sessions, 1)
        pms = FakePms([1])
        watch_sync = WatchSync(seeded_sessions, EventBus())
        ctx = _ctx(pms, concurrency=1)
        watch_sync.refresh_watched(ctx, profile)
        read = pms.watched_titles

        def watched_titles(section_key, media_type, token):
            if str(section_key) == "1":
                raise TimeoutError("library 1 is down")
            return read(section_key, media_type, token)

        pms.watched_titles = watched_titles
        profile.take_history(watch_sync.refresh_watched(ctx, profile))

        assert _held(profile) == _own(1)
        assert (profile.history_read_failed, profile.history_complete) == (False, False)

    def test_the_direct_read_still_holds_what_plex_cannot_report(self, seeded_sessions):
        (profile,) = _people(seeded_sessions, 1)
        pms = FakePms([1])
        watch_sync = WatchSync(seeded_sessions, EventBus())
        ctx = _ctx(pms, concurrency=1)
        when = datetime(2026, 1, 1, tzinfo=UTC)
        with seeded_sessions() as session:
            user = session.query(User).filter_by(slug=profile.slug).one()
            session.add(
                WatchedTitle(
                    user_id=user.id,
                    section_key="previous-movie",
                    rating_key=-77,
                    tmdb_id=77,
                    media_type="movie",
                    title="Kept",
                    viewed_at=when,
                    source_viewed_at=when,
                )
            )
            session.commit()
        read = pms.watched_titles

        def watched_titles(section_key, media_type, token):
            if str(section_key) == "1":
                raise TimeoutError("library 1 is down")
            return read(section_key, media_type, token)

        pms.watched_titles = watched_titles

        history = watch_sync.refresh_watched(ctx, profile)

        assert [item.tmdb_id for item in history if item.title == "Kept"] == [77]
        assert history == sorted(history, key=lambda item: item.watched_at, reverse=True)


class TestParallelSync:
    def test_each_person_caches_exactly_their_own_history_when_reads_interleave(self, seeded_sessions):
        profiles = _people(seeded_sessions, 6)
        pms = FakePms([p.plex_account_id for p in profiles], jitter_seed=7)

        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(pms, concurrency=4), profiles)

        assert pms.peak >= 2, "reads never overlapped, so this proved nothing about parallel reads"
        assert _cached(seeded_sessions) == {p.plex_account_id: _expected(p.plex_account_id) for p in profiles}
        for profile in profiles:
            assert _held(profile) == _own(profile.plex_account_id), profile.slug
            assert profile.history_complete is True

    def test_people_are_read_concurrently_up_to_the_run_concurrency(self, seeded_sessions):
        profiles = _people(seeded_sessions, 6)
        pms = FakePms([p.plex_account_id for p in profiles])

        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(pms, concurrency=2), profiles)

        # Exactly 2: reaching it proves the reads overlapped, and not exceeding it proves the pool is
        # bounded by `run.concurrency` rather than one thread per person.
        assert pms.peak == 2

    def test_the_cache_write_step_is_never_entered_by_two_people_at_once(self, seeded_sessions, monkeypatch):
        """SQLite takes one writer at a time and makes the rest wait out `busy_timeout` (5s), which a
        cold-cache bulk insert can outlast. Reads may overlap; the step that writes must not."""
        profiles = _people(seeded_sessions, 4)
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

        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(pms, concurrency=4), profiles)

        assert pms.peak >= 2, "reads never overlapped, so the write step was never contended"
        assert state["peak"] == 1
        assert _cached(seeded_sessions) == {p.plex_account_id: _expected(p.plex_account_id) for p in profiles}

    def test_one_person_failing_does_not_stop_the_others_and_is_reported_as_before(self, seeded_sessions, monkeypatch):
        profiles = _people(seeded_sessions, 4)
        pms = FakePms([p.plex_account_id for p in profiles])
        bus = EventBus()
        published: list[tuple[str, dict]] = []
        monkeypatch.setattr(bus, "publish", lambda event, data: published.append((event, data)))
        watch_sync = WatchSync(seeded_sessions, bus)
        real_refresh = watch_sync.refresh_watched

        def refresh(ctx, profile, **kwargs):
            if profile.slug == "user1":
                raise RuntimeError("the PMS went away")
            return real_refresh(ctx, profile, **kwargs)

        monkeypatch.setattr(watch_sync, "refresh_watched", refresh)
        reconciled: list[list] = []
        with captured_messages() as lines:
            _sync(watch_sync, _ctx(pms, concurrency=4), profiles, reconcile=reconciled.append)

        assert _cached(seeded_sessions) == {p.plex_account_id: _expected(p.plex_account_id) for p in profiles[1:]}
        assert profiles[0].history == []
        failed = "watch-sync: history fetch failed for user1 (RuntimeError: the PMS went away"
        assert any(line.startswith(failed) for line in lines), lines
        # Everyone still reaches the reconcile, the failed person included, exactly as the serial loop did.
        assert reconciled == [profiles]
        progress = [data["done"] for event, data in published if event == "sync.progress"]
        assert progress == [0, 1, 2, 3, 4]
        assert ("sync.finished", {"kind": "watched", "ok": True, "count": 4}) in published

    def test_progress_counts_finished_people_in_order_while_they_run_in_parallel(self, seeded_sessions, monkeypatch):
        profiles = _people(seeded_sessions, 6)
        pms = FakePms([p.plex_account_id for p in profiles], jitter_seed=11)
        bus = EventBus()
        published: list[tuple[str, dict]] = []
        monkeypatch.setattr(bus, "publish", lambda event, data: published.append((event, data)))

        _sync(WatchSync(seeded_sessions, bus), _ctx(pms, concurrency=4), profiles)

        progress = [data for event, data in published if event == "sync.progress"]
        assert [data["done"] for data in progress] == [0, 1, 2, 3, 4, 5, 6]
        assert all(data == {"kind": "watched", "done": data["done"], "total": 6} for data in progress)

    def test_a_concurrency_of_one_reads_people_one_at_a_time_in_roster_order(self, seeded_sessions, monkeypatch):
        profiles = _people(seeded_sessions, 3)
        # Half a second for a wrongly-parallel loop to start a second read before the first finishes.
        pms = FakePms([p.plex_account_id for p in profiles], gate_timeout=0.5)
        bus = EventBus()
        published: list[tuple[str, dict]] = []
        monkeypatch.setattr(bus, "publish", lambda event, data: published.append((event, data)))

        _sync(WatchSync(seeded_sessions, bus), _ctx(pms, concurrency=1), profiles)

        assert pms.peak == 1
        assert pms.started == [(account, key) for account in (1, 2, 3) for key in ("1", "2")]
        assert [data["done"] for event, data in published if event == "sync.progress"] == [0, 1, 2, 3]
        assert _cached(seeded_sessions) == {p.plex_account_id: _expected(p.plex_account_id) for p in profiles}


class TestParallelPrefill:
    def test_a_run_prefills_people_concurrently_each_with_their_own_history(self, seeded_sessions):
        profiles = _people(seeded_sessions, 4)
        pms = FakePms([p.plex_account_id for p in profiles], jitter_seed=3)

        WatchSync(seeded_sessions, EventBus()).prefill_history(_ctx(pms, concurrency=2), profiles)

        assert pms.peak == 2
        for profile in profiles:
            assert _held(profile) == _own(profile.plex_account_id), profile.slug
            assert profile.history_complete is True


class TestSectionsAreReadOncePerSync:
    def test_sections_are_read_once_before_people_run_in_parallel(self):
        calls: list[str] = []
        seen_before_work: list[list[str]] = []
        ctx = watch_context(SimpleNamespace(sections=lambda: calls.append("sections")), concurrency=4)

        _for_each_profile(ctx, [1, 2, 3], lambda _profile: seen_before_work.append(list(calls)))

        # Once, and before anyone runs: `PlexClient`'s sections cache is unlocked, so a pool that reached
        # it cold would fetch it once per person, and a dead-library sweep could see different answers.
        assert calls == ["sections"]
        assert seen_before_work == [["sections"]] * 3

    def test_a_failed_sections_pre_read_still_runs_everyone(self):
        def unreachable() -> None:
            raise RuntimeError("PMS down")

        ran: list[int] = []
        ctx = watch_context(SimpleNamespace(sections=unreachable), concurrency=4)

        _for_each_profile(ctx, [1, 2], ran.append)

        assert sorted(ran) == [1, 2]


class TestACompletedSyncDropsTheCachedReport:
    def test_a_watch_sync_clears_the_cached_report(self, seeded_sessions):
        from shortlist.server.services import report_cache

        pms = FakePms([1])
        profiles = _people(seeded_sessions, 1)
        report_cache.store_report("30", {"stale": True})

        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(pms, concurrency=1), profiles)

        assert report_cache.get_cached_report("30") is None
