"""What a watch sync leaves behind when part of it fails, and what it says about it.

Each failure is injected where production would raise it (the database, the PMS), so the real session and
the real read path decide what survives.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from shortlist.engine.clients.plex_pms import PlayEvent
from shortlist.server.api.schemas_events import SyncFinishedEvent, SyncProgressEvent
from shortlist.server.db.models import (
    Collection,
    Delivery,
    Run,
    RunSharedRow,
    Setting,
    SharedRowWatch,
    User,
    WatchedTitle,
    WatchEvent,
)
from shortlist.server.services.sse import EventBus
from shortlist.server.services.watching import cache as watch_cache
from shortlist.server.services.watching import sync
from shortlist.server.services.watching.sync import WatchSync, WatchSyncCounts
from shortlist.server.settings_store import SettingsStore
from tests.integration.api.api_events_support import assert_declared
from tests.log_support import captured_messages
from tests.unit.server.services.watching.watch_sync_support import FakePms, _ctx, _history_of, _people, _sync
from tests.watch_fixtures import shared_delivery


def _refresh(sessions, profile, pms: FakePms):
    return WatchSync(sessions, EventBus()).refresh_watched(_ctx(pms, concurrency=1), profile)


def _cached_keys(sessions, section_key: str) -> set[int]:
    with sessions() as s:
        return {row.rating_key for row in s.query(WatchedTitle).filter_by(section_key=section_key)}


def _lock_the_first_library(sessions) -> None:
    """Make every insert for library 1 fail inside the flush, which is what poisons a session."""
    with sessions() as s:
        s.execute(
            text(
                "CREATE TRIGGER refuse_library_1 BEFORE INSERT ON watched_titles WHEN NEW.section_key = '1' "
                "BEGIN SELECT RAISE(ABORT, 'database is locked'); END"
            )
        )
        s.commit()


def _keys_of(account_id: int, section_key: str) -> set[int]:
    return {item.rating_key for item in _history_of(account_id, section_key)}


class TestAFailedLibraryWrite:
    def test_a_failed_flush_costs_that_library_only(self, seeded_sessions):
        [profile] = _people(seeded_sessions, 1)
        _lock_the_first_library(seeded_sessions)

        history = _refresh(seeded_sessions, profile, FakePms([1]))

        assert _cached_keys(seeded_sessions, "2") == _keys_of(1, "2")
        assert _cached_keys(seeded_sessions, "1") == set()
        # The direct read answers for the person, and it is not claimed to be complete.
        assert {item.rating_key for item in history} == _keys_of(1, "1") | _keys_of(1, "2")
        assert profile.history_complete is False

    def test_a_half_written_library_is_not_committed(self, seeded_sessions, monkeypatch):
        [profile] = _people(seeded_sessions, 1)
        real_upsert = watch_cache._upsert
        written: list[str] = []

        def upsert(session, user_id, section_key, *args, **kwargs):
            if section_key == "1" and written:
                raise ValueError("an item the cache cannot store")
            written.append(section_key)
            real_upsert(session, user_id, section_key, *args, **kwargs)

        monkeypatch.setattr(watch_cache, "_upsert", upsert)

        _refresh(seeded_sessions, profile, FakePms([1]))

        assert _cached_keys(seeded_sessions, "1") == set()
        assert _cached_keys(seeded_sessions, "2") == _keys_of(1, "2")


class TestATransferredAccountGetsItsTrueDates:
    def test_the_sync_stamps_the_copied_dates_on_the_rows_it_creates(self, seeded_sessions):
        [profile] = _people(seeded_sessions, 1)
        movie, show = _history_of(1, "1")[0], _history_of(1, "2")[0]
        oldest, older = datetime(2019, 3, 1, tzinfo=UTC), datetime(2020, 5, 1, tzinfo=UTC)
        with seeded_sessions() as s:
            s.add(
                WatchEvent(
                    plex_account_id=1,
                    rating_key=movie.rating_key,
                    media_type="movie",
                    viewed_at=oldest,
                    source="transfer",
                )
            )
            s.add(
                WatchEvent(
                    plex_account_id=1,
                    rating_key=999_999,
                    show_rating_key=show.rating_key,
                    media_type="show",
                    viewed_at=older,
                    source="transfer",
                )
            )
            s.commit()

        history = _refresh(seeded_sessions, profile, FakePms([1]))

        dates = {item.rating_key: item.watched_at.replace(tzinfo=UTC) for item in history}
        assert dates[movie.rating_key] == oldest
        assert dates[show.rating_key] == older
        assert [item.rating_key for item in history][-2:] == [show.rating_key, movie.rating_key]


class LoggingPms(FakePms):
    """A fake whose server play log holds one play, or cannot be read."""

    def __init__(self, accounts: list[int], *, broken: bool = False) -> None:
        super().__init__(accounts, gate_timeout=0)
        self.broken = broken

    def play_history(self, *, since=None, limit: int = 20000) -> list[PlayEvent]:
        if self.broken:
            raise RuntimeError("the history endpoint failed")
        return [PlayEvent(2, 20_101, None, "movie", datetime(2026, 9, 2, tzinfo=UTC), "/status/sessions/history/1")]


class TestTheNightlySyncStoresThePlayLog:
    def test_the_servers_plays_are_stored(self, seeded_sessions):
        profiles = _people(seeded_sessions, 2)

        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(LoggingPms([1, 2]), concurrency=1), profiles)

        with seeded_sessions() as s:
            assert [(e.plex_account_id, e.rating_key, e.source) for e in s.query(WatchEvent)] == [
                (2, 20_101, "history")
            ]

    def test_a_logged_play_from_a_shared_row_is_credited_to_someone_the_sync_does_not_read(self, seeded_sessions):
        read, _paused = _people(seeded_sessions, 2)
        delivered = datetime(2026, 9, 1, tzinfo=UTC)
        with seeded_sessions() as s:
            run = Run(trigger="schedule", status="ok", started_at=delivered)
            s.add(Collection(slug="staff", name="Staff Picks", enabled=True, build="shared"))
            s.add(Delivery(collection_slug="staff", user_slug="shared_staff", library_key="1", rating_key=500))
            s.add(run)
            s.flush()
            s.add(
                RunSharedRow(
                    run_id=run.id,
                    collection_slug="staff",
                    row_title="Staff Picks",
                    status="ok",
                    picks=[{"tmdb_id": 550, "media_type": "movie", "rating_key": 20_101, "title": "Fight Club"}],
                )
            )
            shared_delivery(s, run.id)
            s.commit()

        _sync(WatchSync(seeded_sessions, EventBus()), _ctx(LoggingPms([1, 2]), concurrency=1), [read])

        with seeded_sessions() as s:
            credited = s.query(User.slug, SharedRowWatch.tmdb_id).join(User, User.id == SharedRowWatch.user_id).all()
        assert [tuple(row) for row in credited] == [("user2", 550)]

    def test_a_failed_credit_pass_is_a_warning_and_the_sync_still_counts(self, seeded_sessions, monkeypatch):
        def fail(_sessions):
            raise OperationalError("UPDATE picks", {}, Exception("database is locked"))

        monkeypatch.setattr(sync, "reconcile_from_events", fail)
        profiles = _people(seeded_sessions, 2)
        ctx = _ctx(LoggingPms([1, 2]), concurrency=1)
        with captured_messages() as lines:
            published = _run_sync(seeded_sessions, profiles, build_context=lambda **_: ctx)

        assert any("crediting logged plays failed" in line for line in lines)
        assert published[-1] == ("sync.finished", {"kind": "watched", "ok": True, "count": 2})
        assert _stamps(seeded_sessions)[0] is not None

    def test_an_unreadable_log_is_a_warning_and_watched_state_is_still_refreshed(self, seeded_sessions):
        profiles = _people(seeded_sessions, 2)
        with captured_messages() as lines:
            _sync(
                WatchSync(seeded_sessions, EventBus()), _ctx(LoggingPms([1, 2], broken=True), concurrency=1), profiles
            )

        assert any("play-history read failed" in line for line in lines)
        assert _cached_keys(seeded_sessions, "1") == _keys_of(1, "1") | _keys_of(2, "1")


class UnreadablePms(FakePms):
    """Serves no watched titles for the accounts in `refused`."""

    def __init__(self, accounts: list[int], refused: set[int]) -> None:
        super().__init__(accounts, gate_timeout=0)
        self.refused = refused

    def watched_titles(self, section_key, media_type, token: str):
        if self._account_by_token[token] in self.refused:
            raise ConnectionError("Plex is unreachable")
        return super().watched_titles(section_key, media_type, token)


def _connect_plex(sessions) -> None:
    with sessions() as s:
        SettingsStore(s).set("plex.url", "http://plex.invalid:32400")
        # Only whether a token is stored matters here, so it is written without a SecretBox.
        s.add(Setting(key="plex.token", value={"v": "stored"}))
        s.commit()


def _run_sync(sessions, profiles, *, build_context, reconcile=None) -> list[tuple[str, dict]]:
    """One whole sweep, returning what it published. Raises whatever the sweep raises."""
    bus = EventBus()
    published: list[tuple[str, dict]] = []
    bus.publish = lambda event, data: published.append((event, data))

    async def go() -> None:
        await WatchSync(sessions, bus).sync_watched(
            build_context=build_context,
            enabled_profiles=lambda session: list(profiles),
            reconcile_watched=reconcile or (lambda _profiles: None),
            run_lock=asyncio.Lock(),
        )

    asyncio.run(go())
    return published


def _stamps(sessions) -> tuple[object, object]:
    with sessions() as s:
        store = SettingsStore(s)
        return store.get("report.watch_synced_at"), store.get("report.watch_full_at")


def test_a_sync_that_stores_new_plays_publishes_only_declared_fields(seeded_sessions):
    profiles = _people(seeded_sessions, 2)
    _connect_plex(seeded_sessions)
    ctx = _ctx(LoggingPms([1, 2]), concurrency=1)

    published = _run_sync(seeded_sessions, profiles, build_context=lambda **_: ctx)

    with seeded_sessions() as s:
        assert s.query(WatchEvent).count() == 1, "no play was stored, so the frames prove nothing about that path"
    models = {"sync.progress": SyncProgressEvent, "sync.finished": SyncFinishedEvent}
    assert {event for event, _data in published} == set(models)
    for event, data in published:
        assert_declared(models[event], data)


class TestAFailedSyncSaysSo:
    def test_reading_nobody_raises_and_stamps_nothing(self, seeded_sessions):
        profiles = _people(seeded_sessions, 2)
        _connect_plex(seeded_sessions)
        ctx = _ctx(UnreadablePms([1, 2], refused={1, 2}), concurrency=1)

        with pytest.raises(RuntimeError, match="nobody"):
            _run_sync(seeded_sessions, profiles, build_context=lambda **_: ctx)

        assert not any(_stamps(seeded_sessions))

    def test_reading_nobody_stamps_nothing_even_when_every_cache_is_warm(self, seeded_sessions):
        profiles = _people(seeded_sessions, 2)
        _connect_plex(seeded_sessions)
        pms = UnreadablePms([1, 2], refused=set())
        ctx = _ctx(pms, concurrency=1)
        _run_sync(seeded_sessions, profiles, build_context=lambda **_: ctx)
        stamped = _stamps(seeded_sessions)
        pms.refused = {1, 2}
        reconciled: dict[str, set[int]] = {}

        def reconcile(people) -> None:
            reconciled.update({p.slug: {item.rating_key for item in p.history} for p in people})

        with pytest.raises(RuntimeError, match="nobody"):
            _run_sync(seeded_sessions, profiles, build_context=lambda **_: ctx, reconcile=reconcile)

        assert _stamps(seeded_sessions) == stamped
        # What the cache holds is still what gets built from.
        assert reconciled == {
            p.slug: _keys_of(p.plex_account_id, "1") | _keys_of(p.plex_account_id, "2") for p in profiles
        }

    def test_one_unreadable_library_with_a_warm_cache_is_only_partly_read(self, seeded_sessions):
        profiles = _people(seeded_sessions, 1)
        _connect_plex(seeded_sessions)
        pms = FakePms([1])
        ctx = _ctx(pms, concurrency=1)
        _run_sync(seeded_sessions, profiles, build_context=lambda **_: ctx)
        read = pms.watched_titles

        def watched_titles(section_key, media_type, token):
            if str(section_key) == "1":
                raise TimeoutError("library 1 is down")
            return read(section_key, media_type, token)

        pms.watched_titles = watched_titles

        counts = asyncio.run(
            WatchSync(seeded_sessions, EventBus()).sync_watched(
                build_context=lambda **_: ctx,
                enabled_profiles=lambda session: list(profiles),
                reconcile_watched=lambda _profiles: None,
                run_lock=asyncio.Lock(),
            )
        )

        assert counts == WatchSyncCounts(read=0, partly=1, unread=0)

    def test_one_unreadable_person_does_not_fail_the_sweep(self, seeded_sessions):
        profiles = _people(seeded_sessions, 2)
        _connect_plex(seeded_sessions)
        ctx = _ctx(UnreadablePms([1, 2], refused={1}), concurrency=1)

        published = _run_sync(seeded_sessions, profiles, build_context=lambda **_: ctx)

        assert ("sync.finished", {"kind": "watched", "ok": True, "count": 2}) in published
        assert all(_stamps(seeded_sessions))

    @pytest.mark.parametrize("stage", ["context", "reconcile"])
    def test_a_real_failure_is_published_and_raised(self, seeded_sessions, stage):
        profiles = _people(seeded_sessions, 1)
        _connect_plex(seeded_sessions)
        ctx = _ctx(FakePms([1]), concurrency=1)

        def fail(*args, **kwargs):
            raise OSError("boom")

        published: list[tuple[str, dict]] = []
        bus = EventBus()
        bus.publish = lambda event, data: published.append((event, data))

        async def go() -> None:
            await WatchSync(seeded_sessions, bus).sync_watched(
                build_context=fail if stage == "context" else (lambda **_: ctx),
                enabled_profiles=lambda session: list(profiles),
                reconcile_watched=fail,
                run_lock=asyncio.Lock(),
            )

        with pytest.raises(OSError):
            asyncio.run(go())

        assert published[-1] == ("sync.finished", {"kind": "watched", "ok": False, "error": "OSError"})

    def test_an_unconnected_plex_is_skipped(self, seeded_sessions):
        def unconfigured(**_):
            raise RuntimeError("Plex connection is not configured yet.")

        published = _run_sync(seeded_sessions, [], build_context=unconfigured)

        assert published == [("sync.finished", {"kind": "watched", "ok": False, "error": "RuntimeError"})]


def test_a_later_clean_sync_clears_an_earlier_failure():
    from shortlist.server.services.job_catalog import BY_KIND

    assert BY_KIND["sync.history"].later_success_clears_failure is True


def test_an_empty_roster_is_not_a_failed_sync(seeded_sessions):
    """Nobody to read is not a failed read: "pause all" leaves the list empty."""
    _connect_plex(seeded_sessions)
    with seeded_sessions() as s:
        assert s.query(User).count() == 0

    published = _run_sync(seeded_sessions, [], build_context=lambda **_: _ctx(FakePms([]), concurrency=1))

    assert ("sync.finished", {"kind": "watched", "ok": True, "count": 0}) in published
