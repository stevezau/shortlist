"""The PMS notification socket — assembling anonymous position updates into sessions.

The event Plex pushes is thin: a session key, a rating key, an offset, a state. No user, no runtime.
Everything here is about what has to be added to that, and the failure modes measured on a live
server before the code was written (see the module docstring for the capture).
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

import shortlist.server.services.watching.stream as watch_stream
from shortlist.server.db.models import Job, WatchSession
from shortlist.server.services.watching.stream import MIN_START_SECONDS, WatchStream, _Live


@pytest.fixture
def sessions(threaded_sessions):
    return threaded_sessions


@pytest.fixture
def ctx():
    c = MagicMock()
    c.plex.active_sessions.return_value = {
        "556": {
            "account_id": 99,
            "rating_key": 456294,
            "show_rating_key": None,
            "media_type": "movie",
            "duration_ms": 6_000_000,
            "state": "playing",
        }
    }
    return c


def playing(session_key: str = "556", *, offset: int, state: str = "playing") -> dict:
    return {"sessionKey": session_key, "ratingKey": 456294, "viewOffset": offset, "state": state}


def run(coro):
    return asyncio.run(coro)


class TestIdentity:
    def test_a_session_is_resolved_to_an_account_from_status_sessions(self, sessions, ctx):
        """The event carries no user at all — this read is the only thing that can say who it was."""
        stream = WatchStream(sessions, MagicMock())

        run(stream._on_playing(ctx, playing(offset=1000)))

        assert stream._live["556"].account_id == 99
        assert stream._live["556"].duration_ms == 6_000_000

    def test_a_session_that_cannot_be_resolved_is_dropped_not_guessed(self, sessions, ctx):
        ctx.plex.active_sessions.return_value = {}
        stream = WatchStream(sessions, MagicMock())

        run(stream._on_playing(ctx, playing(offset=1000)))

        assert stream._live == {}

    def test_a_session_first_seen_as_stopped_is_ignored(self, sessions, ctx):
        """Measured live: a session whose only observed state was `stopped` had already left
        `/status/sessions`, so there was nothing left to identify it against. We only ever needed the
        start, so dropping it is correct rather than a loss."""
        stream = WatchStream(sessions, MagicMock())

        run(stream._on_playing(ctx, playing(offset=1000, state="stopped")))

        assert stream._live == {}
        ctx.plex.active_sessions.assert_not_called()

    def test_status_sessions_is_read_once_for_a_burst_of_new_sessions(self, sessions, ctx):
        """One read answers every session on the server, so a burst costs one call rather than one
        each — at ~1 event/second server-wide that difference is the whole load."""
        ctx.plex.active_sessions.return_value |= {
            "557": {
                "account_id": 88,
                "rating_key": 12,
                "show_rating_key": None,
                "media_type": "movie",
                "duration_ms": 100,
                "state": "playing",
            }
        }
        stream = WatchStream(sessions, MagicMock())

        run(stream._on_playing(ctx, playing("556", offset=1)))
        run(stream._on_playing(ctx, playing("557", offset=1)))

        assert ctx.plex.active_sessions.call_count == 1


class TestProgress:
    def test_the_furthest_point_is_kept_not_the_latest(self, sessions, ctx):
        """Someone who scrubs backwards has still watched the further point. Taking the last offset
        would report them as less engaged than they were."""
        stream = WatchStream(sessions, MagicMock())

        run(stream._on_playing(ctx, playing(offset=1000)))
        run(stream._on_playing(ctx, playing(offset=900_000)))
        run(stream._on_playing(ctx, playing(offset=5000)))

        assert stream._live["556"].max_offset_ms == 900_000

    def test_progress_is_not_written_on_every_event(self, sessions, ctx):
        """Events arrive about every 10s per session, ~1/second across the server. A write per event
        would be a write per second to record that ten seconds passed."""
        stream = WatchStream(sessions, MagicMock())

        for offset in range(1000, 6000, 1000):
            run(stream._on_playing(ctx, playing(offset=offset)))

        with sessions() as s:
            assert s.query(WatchSession).count() == 0, "still in memory, nothing flushed yet"


class TestClosing:
    def test_a_stopped_session_is_persisted_and_closed(self, sessions, ctx):
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=1000)))
        stream._live["556"].started_at -= timedelta(minutes=30)

        run(stream._on_playing(ctx, playing(offset=3_000_000, state="stopped")))

        with sessions() as s:
            row = s.query(WatchSession).one()
        assert row.end_reason == "stopped"
        assert row.ended_at is not None
        assert row.max_offset_ms == 3_000_000
        assert row.session_key == "556", "the session key must survive to the row"
        assert stream._live == {}

    def test_a_session_that_goes_quiet_is_closed_as_a_timeout_not_a_stop(self, sessions, ctx):
        """A client that crashes or drops off the network never sends `stopped`. Tautulli schedules a
        force-stop for the same reason. `end_reason` records which of the two actually happened."""
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=1000)))
        live = stream._live["556"]
        live.started_at -= timedelta(minutes=40)
        live.last_seen_at -= timedelta(minutes=30)

        run(stream._housekeep())

        with sessions() as s:
            row = s.query(WatchSession).one()
        assert row.end_reason == "timeout"
        assert stream._live == {}

    def test_a_misfire_shorter_than_the_floor_is_discarded(self, sessions, ctx):
        """A mis-click, an autoplay preview, a client probing the file. Recording those as "they
        started it" would turn noise into a signal the report then reasons about."""
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=500)))

        run(stream._on_playing(ctx, playing(offset=900, state="stopped")))

        with sessions() as s:
            assert s.query(WatchSession).count() == 0

    def test_a_real_watch_past_the_floor_is_kept(self, sessions, ctx):
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=500)))
        stream._live["556"].started_at -= timedelta(seconds=MIN_START_SECONDS + 5)

        run(stream._on_playing(ctx, playing(offset=400_000, state="stopped")))

        with sessions() as s:
            assert s.query(WatchSession).count() == 1


class TestPercent:
    def test_percent_is_computed_from_offset_and_runtime(self, sessions):
        row = WatchSession(max_offset_ms=1_294_833, duration_ms=6_000_000)
        assert row.percent == 22

    def test_percent_is_none_when_the_runtime_is_unknown(self, sessions):
        """A percentage of an unknown runtime is worse than none — it would read as 0%, which is a
        claim we cannot make."""
        assert WatchSession(max_offset_ms=500, duration_ms=None).percent is None

    def test_an_offset_past_the_runtime_caps_at_100(self, sessions):
        """Observed live on an on-deck item reading 145% of its duration; a re-scan or a bulk mark can
        leave the offset past the end."""
        assert WatchSession(max_offset_ms=9_000_000, duration_ms=6_000_000).percent == 100


class TestMessageHandling:
    def test_non_playing_notifications_are_ignored(self, sessions, ctx):
        """The socket carries transcode, activity and progress traffic too — 13 transcode updates and
        13 activity events in the same 20 seconds as 19 playing events."""
        stream = WatchStream(sessions, MagicMock())

        frame = {"type": "transcodeSession.update", "PlaySessionStateNotification": [playing(offset=1000)]}

        run(stream._on_message(ctx, json.dumps({"NotificationContainer": frame})))

        assert stream._live == {}
        ctx.plex.active_sessions.assert_not_called()

    def test_malformed_frames_do_not_break_the_listener(self, sessions, ctx):
        stream = WatchStream(sessions, MagicMock())

        run(stream._on_message(ctx, "not json at all"))

        assert stream._live == {}


class TestOrphanedSessions:
    def test_sessions_left_open_by_a_restart_are_closed_at_startup(self, sessions):
        """Live sessions live in memory. A restart empties that and leaves their rows reading as
        "still playing" for ever, because the socket only ever reports sessions that are still going —
        nothing else would close them."""
        started = datetime(2026, 8, 20, 20, 0, tzinfo=UTC)
        last_seen = started + timedelta(minutes=40)
        with sessions() as s:
            s.add(
                WatchSession(
                    plex_account_id=99,
                    session_key="1",
                    rating_key=10,
                    media_type="movie",
                    started_at=started,
                    last_seen_at=last_seen,
                    max_offset_ms=1000,
                    duration_ms=6000,
                )
            )
            s.commit()

        assert WatchStream(sessions, MagicMock()).close_orphans() == 1

        with sessions() as s:
            row = s.query(WatchSession).one()
        assert row.end_reason == "orphaned"
        # Compared naive: SQLite stores no offset, so everything read back is naive UTC. That is the
        # whole codebase's convention, not a quirk of this test.
        assert row.ended_at == last_seen, "ended when we last SAW it, not when we noticed"

    def test_already_closed_sessions_are_left_alone(self, sessions):
        ended = datetime(2026, 8, 20, 21, 0, tzinfo=UTC)
        with sessions() as s:
            s.add(
                WatchSession(
                    plex_account_id=99,
                    session_key="1",
                    rating_key=10,
                    media_type="movie",
                    started_at=ended - timedelta(hours=1),
                    last_seen_at=ended,
                    ended_at=ended,
                    end_reason="stopped",
                    max_offset_ms=1000,
                    duration_ms=6000,
                )
            )
            s.commit()

        assert WatchStream(sessions, MagicMock()).close_orphans() == 0

        with sessions() as s:
            assert s.query(WatchSession).one().end_reason == "stopped"


class TestImplausibleOffsets:
    """An offset past the end of the item is a reading that belongs to something else.

    Found by cross-checking a night of real captures against Tautulli, which watched the same socket:
    47 of 50 (person, title) pairs agreed within 3 points, and all three that did not were ours
    reading too high — one at 119%, an offset eight minutes past the end of the episode, on the same
    `sessionKey` as a sane 89% reading. Plex and Tautulli agreed on the runtime, so it was the offset
    that was wrong: auto-play moves it to the next item before `ratingKey` catches up.
    """

    def test_an_offset_past_the_runtime_is_not_recorded(self, sessions, ctx):
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=3_000_000)))  # half of a 6,000,000ms film

        run(stream._on_playing(ctx, playing(offset=7_500_000)))  # 125% — impossible

        assert stream._live["556"].max_offset_ms == 3_000_000

    def test_a_small_overshoot_at_the_end_is_still_accepted(self, sessions, ctx):
        """Genuine end-of-file overshoot happens; the guard must not reject a real completion."""
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=1000)))

        run(stream._on_playing(ctx, playing(offset=6_100_000)))  # ~102%

        assert stream._live["556"].max_offset_ms == 6_100_000


class FakeSocket:
    """A stand-in for the websocket — the BOUNDARY, not one of our own helpers.

    Every defect in the connection lifecycle lived here and none of it was reachable: the whole suite
    called the handlers directly, so the reconnect loop, the backoff reset, the boot sweep and the
    shutdown path had no coverage at all. `test_malformed_frames_do_not_break_the_listener` was even
    named for a property it never tested — it called `_on_message`, and a bad frame did break the
    listener.
    """

    def __init__(self, frames=(), fail_after=None):
        self._frames = list(frames)
        self._fail_after = fail_after
        self.sent = 0
        #: True once the listener has drained every frame and come back for more — the observable
        #: proof it survived them, which no fixed sleep can give.
        self.idle = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def recv(self):
        if self._fail_after is not None and self.sent >= self._fail_after:
            raise ConnectionError("socket dropped")
        if self._frames:
            self.sent += 1
            return self._frames.pop(0)
        self.idle = True
        await asyncio.sleep(3600)  # idle, like a real quiet server


async def until(predicate, *, timeout: float = 5.0) -> None:
    """Wait for a CONDITION, never a duration.

    These scenarios used a flat `sleep(0.05)` to let `run()` get as far as connecting. That is a race
    the moment anything in the startup path gets slower — and it did: `close_orphans`, the context
    build and the health write all hop to the listener's single-thread pool, so under parallel test
    load fifty milliseconds stopped being enough and a connection test failed about
    two runs in three. Polling the condition is both faster in the common case and immune to it.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.005)


def connect_returning(*sockets):
    """Monkeypatch target for `websockets.connect`, handing out each socket in turn."""
    queue = list(sockets)
    calls = {"n": 0}

    def _connect(*_a, **_k):
        calls["n"] += 1
        return queue.pop(0) if queue else FakeSocket()

    _connect.calls = calls
    return _connect


class TestConnectionLifecycle:
    def test_a_failing_orphan_sweep_does_not_kill_the_listener(self, sessions, monkeypatch):
        """The one unguarded write at boot. A restart normally leaves orphans to close, so it commits
        — and a commit at boot races the other startup writers for SQLite's single writer slot. It
        used to exit `run()` before the loop was ever entered: no reconnect, no retry, no log line."""
        stream = WatchStream(sessions, lambda **kw: MagicMock())
        monkeypatch.setattr(stream, "close_orphans", MagicMock(side_effect=OSError("database is locked")))
        socket = FakeSocket()
        connect = connect_returning(socket)
        monkeypatch.setattr(watch_stream.websockets, "connect", connect)

        async def scenario():
            task = asyncio.ensure_future(stream.run())
            await until(lambda: connect.calls["n"] > 0)
            stream.stop()
            await asyncio.wait_for(task, timeout=2)

        asyncio.run(scenario())  # must not raise

    def test_a_dropped_socket_reconnects_rather_than_ending_the_listener(self, sessions, monkeypatch):
        stream = WatchStream(sessions, lambda **kw: MagicMock())
        connect = connect_returning(FakeSocket(fail_after=0), FakeSocket())
        monkeypatch.setattr(watch_stream.websockets, "connect", connect)
        monkeypatch.setattr(watch_stream, "logger", MagicMock())

        # The real backoff waits 5s before retrying, which is correct in production and useless in a
        # test — patched so the reconnect itself is what is being observed, not the delay.
        async def instant(_seconds):
            await asyncio.sleep(0)

        monkeypatch.setattr(stream, "_sleep", instant)

        async def scenario():
            task = asyncio.ensure_future(stream.run())
            await until(lambda: connect.calls["n"] >= 2)
            stream.stop()
            await asyncio.wait_for(task, timeout=3)

        asyncio.run(scenario())

        assert connect.calls["n"] >= 2, "it reconnected instead of giving up"

    def test_stop_returns_promptly_on_an_idle_socket(self, sessions, monkeypatch):
        """`recv()` is raced against the stop event, not waited on with a timeout. Parked in a 30s
        read on a quiet server — which is exactly when nobody is playing and a restart is likely —
        `run()` took up to 30s to notice, while the lifespan allows 5, so the graceful close never
        happened and every restart left orphans behind."""
        stream = WatchStream(sessions, lambda **kw: MagicMock())
        connect = connect_returning(FakeSocket())
        monkeypatch.setattr(watch_stream.websockets, "connect", connect)

        async def scenario():
            task = asyncio.ensure_future(stream.run())
            await until(lambda: connect.calls["n"] > 0)
            stream.stop()
            await asyncio.wait_for(task, timeout=2)  # 30s recv would blow this

        asyncio.run(scenario())

    def test_reconnect_drops_the_socket_and_writes_nothing_it_was_tracking(self, sessions, monkeypatch):
        """A replaced Plex server: what is tracked carries the old server's item keys."""
        built: list[MagicMock] = []
        stream = WatchStream(sessions, lambda **kw: built.append(MagicMock()) or built[-1])
        connect = connect_returning(FakeSocket(), FakeSocket())
        monkeypatch.setattr(watch_stream.websockets, "connect", connect)
        long_ago = datetime.now(UTC) - timedelta(seconds=MIN_START_SECONDS * 2)

        async def scenario():
            task = asyncio.ensure_future(stream.run())
            await until(lambda: connect.calls["n"] == 1)
            live = _Live("1", 201, 101, None, "movie", None, 0, long_ago)
            live.last_seen_at = datetime.now(UTC)  # long enough to be stored, were it closed
            stream._live["1"] = live
            await stream.reconnect()
            await until(lambda: connect.calls["n"] == 2)
            stream.stop()
            await asyncio.wait_for(task, timeout=3)

        asyncio.run(scenario())

        assert len(built) == 2, "the new socket uses the settings as they are now"
        with sessions() as session:
            assert session.query(WatchSession).count() == 0

    def test_reconnect_forgets_the_library_changes_the_old_server_reported(self, sessions):
        stream = WatchStream(sessions, lambda **_: None)
        changed = {"identifier": "com.plexapp.plugins.library", "sectionID": "1", "itemID": "42", "type": 1, "state": 5}
        stream._on_timeline([changed])
        assert stream._library.wait_s() is not None

        asyncio.run(stream.reconnect())

        assert stream._library.wait_s() is None, "its item keys name nothing on the new server"

    def test_the_libraries_are_followed_only_while_nothing_reported_can_be_missing(self, sessions):
        stream = WatchStream(sessions, lambda **_: None)
        changed = {"identifier": "com.plexapp.plugins.library", "sectionID": "1", "itemID": "42", "type": 1, "state": 5}
        assert stream.library_followed_since is None, "never connected"

        asyncio.run(stream._mark_connected())
        since = stream.library_followed_since
        assert since is not None

        stream._on_timeline([changed])
        assert stream.library_followed_since is None, "a change is held until its burst ends"
        stream._queue_library_update(stream._library.take())
        assert stream.library_followed_since == since

        asyncio.run(stream._mark_dropped())
        assert stream.library_followed_since is None

    def test_a_burst_being_saved_still_counts_as_missing(self, sessions, monkeypatch):
        stream = WatchStream(sessions, lambda **_: None)
        asyncio.run(stream._mark_connected())
        clock = [0.0]
        stream._library = watch_stream.library_live.PendingChanges(lambda: clock[0])
        changed = {"identifier": "com.plexapp.plugins.library", "sectionID": "1", "itemID": "42", "type": 1, "state": 5}
        stream._on_timeline([changed])
        clock[0] = 60.0
        during = []

        def queue_update(_sessions, sections):
            during.append((sections, stream._library.held, stream.library_followed_since))

        monkeypatch.setattr(watch_stream.library_live, "queue_update", queue_update)
        asyncio.run(stream._housekeep())

        assert during == [({"1": [42]}, False, None)]
        assert stream.library_followed_since is not None

    def test_a_replaced_server_is_not_followed_until_it_answers(self, sessions):
        stream = WatchStream(sessions, lambda **_: None)
        asyncio.run(stream._mark_connected())
        assert stream.library_followed_since is not None

        asyncio.run(stream.reconnect())

        assert stream.library_followed_since is None

    def test_a_change_that_could_not_be_queued_leaves_a_full_check_owed(self, sessions, monkeypatch):
        stream = WatchStream(sessions, lambda **_: None)
        asyncio.run(stream._mark_connected())
        with sessions() as session:
            session.query(Job).delete()  # the check that connecting queued has been and gone
            session.commit()

        def locked(*_):
            raise OperationalError("insert", {}, Exception("database is locked"))

        monkeypatch.setattr(watch_stream.library_live, "queue_update", locked)
        stream._queue_library_update({"1": [42]})
        assert stream.library_followed_since is None

        stream._queue_library_index()

        assert stream.library_followed_since is not None
        with sessions() as session:
            assert [kind for (kind,) in session.query(Job.kind)] == ["library.index"]

    def test_reconnect_cuts_short_the_wait_for_a_server_that_did_not_answer(self, sessions, monkeypatch):
        attempts: list[int] = []

        def unreachable(**kw):
            attempts.append(1)
            raise ConnectionError("gone")

        stream = WatchStream(sessions, unreachable)

        async def scenario():
            task = asyncio.ensure_future(stream.run())
            await until(lambda: attempts)
            await stream.reconnect()
            await until(lambda: len(attempts) == 2)  # well inside the 60s wait
            stream.stop()
            await asyncio.wait_for(task, timeout=3)

        asyncio.run(scenario())

    def test_reconnect_waits_for_a_write_under_way_but_not_for_a_connection_attempt(self, sessions):
        release = threading.Event()
        started = threading.Event()

        def stuck(**kw):
            started.set()
            release.wait(5)
            raise ConnectionError("gone")

        async def scenario():
            connecting = WatchStream(sessions, stuck)
            task = asyncio.ensure_future(connecting.run())
            await until(started.is_set)
            await asyncio.wait_for(connecting.reconnect(), timeout=1)
            assert not release.is_set()
            connecting.stop()
            release.set()
            await asyncio.wait_for(task, timeout=3)

            release.clear()
            storing = WatchStream(sessions, stuck)
            write = asyncio.ensure_future(storing._persist(release.wait, 5))
            await asyncio.sleep(0)
            reconnecting = asyncio.ensure_future(storing.reconnect())
            await asyncio.sleep(0.05)
            assert not reconnecting.done()
            release.set()
            await asyncio.wait_for(reconnecting, timeout=3)
            assert write.done()

        asyncio.run(scenario())

    @pytest.mark.parametrize(
        ("uptime_s", "waits"),
        [(watch_stream.STABLE_AFTER_S + 30, [5, 5, 5]), (1, [5, 10, 20])],
        ids=["after-a-stable-connection", "flapping"],
    )
    def test_the_reconnect_delay_shrinks_only_after_a_connection_that_lasted(
        self, sessions, monkeypatch, uptime_s: int, waits: list[int]
    ):
        """One blip after hours of uptime retries quickly; a socket that connects and drops at once
        backs off."""
        stream = WatchStream(sessions, lambda **kw: MagicMock())
        slept: list[float] = []

        class Drops(FakeSocket):
            async def recv(self):
                stream._up_since = datetime.now(UTC) - timedelta(seconds=uptime_s)
                raise ConnectionError("socket dropped")

        monkeypatch.setattr(watch_stream.websockets, "connect", connect_returning(Drops(), Drops(), Drops()))

        async def record(seconds):
            slept.append(seconds)
            if len(slept) == len(waits):
                stream.stop()

        monkeypatch.setattr(stream, "_sleep", record)

        asyncio.run(asyncio.wait_for(stream.run(), timeout=5))

        assert slept == waits

    def test_the_token_is_sent_as_a_header_and_not_in_the_address(self, sessions, monkeypatch, ctx):
        ctx.plex.token = "made-up-token"
        ctx.plex.notification_socket_url.return_value = "ws://plex.invalid/:/websockets/notifications"
        seen: list[tuple] = []
        socket = FakeSocket()

        def connect(*args, **kwargs):
            seen.append((args, kwargs))
            return socket

        monkeypatch.setattr(watch_stream.websockets, "connect", connect)
        stream = WatchStream(sessions, lambda **kw: ctx)

        async def scenario():
            task = asyncio.ensure_future(stream.run())
            await until(lambda: socket.idle)
            stream.stop()
            await asyncio.wait_for(task, timeout=2)

        asyncio.run(scenario())

        args, kwargs = seen[0]
        assert kwargs["additional_headers"] == {"X-Plex-Token": "made-up-token"}
        assert "made-up-token" not in str(args)

    def test_a_reconnect_ends_the_old_sessions_and_forgets_who_held_each_key(self, sessions, monkeypatch, ctx):
        """A restarted PMS numbers its sessions from the start again, and may not answer
        `/status/sessions` yet. The cached answer names whoever held the key before."""
        frame = json.dumps(
            {"NotificationContainer": {"type": "playing", "PlaySessionStateNotification": [playing(offset=1000)]}}
        )
        stream = WatchStream(sessions, lambda **kw: ctx)

        class ThenRestarts(FakeSocket):
            async def recv(self):
                if self.sent:
                    stream._live["556"].started_at -= timedelta(minutes=30)
                    ctx.plex.active_sessions.side_effect = ConnectionError("still booting")
                    raise ConnectionError("socket dropped")
                return await super().recv()

        after = FakeSocket([frame])
        monkeypatch.setattr(watch_stream.websockets, "connect", connect_returning(ThenRestarts([frame]), after))

        async def instant(_seconds):
            await asyncio.sleep(0)

        monkeypatch.setattr(stream, "_sleep", instant)
        tracked_after: list[dict] = []

        async def scenario():
            task = asyncio.ensure_future(stream.run())
            await until(lambda: after.idle)
            tracked_after.append(dict(stream._live))
            stream.stop()
            await asyncio.wait_for(task, timeout=3)

        asyncio.run(scenario())

        assert tracked_after == [{}], "the new play must not be credited to the previous account"
        with sessions() as s:
            assert [(r.plex_account_id, r.end_reason) for r in s.query(WatchSession).all()] == [(99, "replaced")]

    def test_a_malformed_frame_really_does_not_break_the_listener(self, sessions, monkeypatch, ctx):
        """Through the socket this time. `int(event["ratingKey"])` on a path-shaped value raised out
        to `run()`, which treated it as a dropped socket, reconnected, and closed every live session
        as `replaced` — one client's odd frame fragmenting everybody's watch."""
        bad = json.dumps(
            {
                "NotificationContainer": {
                    "type": "playing",
                    # A session the snapshot DOES know (556, in `ctx`), so the frame reaches `int(ratingKey)`.
                    # It used sessionKey "1", which the snapshot does not hold: `_open` returned before
                    # parsing anything, and the test passed with the per-event guard deleted.
                    "PlaySessionStateNotification": [
                        {"sessionKey": "556", "ratingKey": "/library/metadata/1", "viewOffset": 5, "state": "playing"}
                    ],
                }
            }
        )
        stream = WatchStream(sessions, lambda **kw: ctx)
        socket = FakeSocket([bad])
        connect = connect_returning(socket)
        monkeypatch.setattr(watch_stream.websockets, "connect", connect)

        async def scenario():
            task = asyncio.ensure_future(stream.run())
            # A CONDITION, not `sleep(0.15)`: startup hops through the listener's single-thread pool twice
            # before it connects, and on a loaded CI runner that outlasted the sleep — `stop()` landed
            # first, nothing ever connected, and this failed as `0 == 1` (see `until`). Coming back to
            # `recv` after the bad frame is the listener surviving it; a frame that broke it never does.
            await until(lambda: socket.idle)
            stream.stop()
            await asyncio.wait_for(task, timeout=2)

        asyncio.run(scenario())

        assert connect.calls["n"] == 1, "a bad frame must not cause a reconnect"
        assert stream._delay == 5, "a bad frame must not be treated as a dropped socket"


class TestCloseAllIsAllOrNothingInMemory:
    def test_one_failing_write_does_not_leave_other_sessions_tracked(self, sessions, ctx, monkeypatch):
        """A busy database is the condition most likely to coincide with a reconnect, so an early
        abort here defeated the guard exactly when it mattered — survivors then absorb a new play's
        offsets under a reused key."""
        stream = WatchStream(sessions, MagicMock())
        ctx.plex.active_sessions.return_value |= {
            "557": {
                "account_id": 88,
                "rating_key": 12,
                "show_rating_key": None,
                "media_type": "movie",
                "duration_ms": 100,
                "state": "playing",
            }
        }
        run(stream._on_playing(ctx, playing("556", offset=1)))
        run(stream._on_playing(ctx, playing("557", offset=1)))
        for live in stream._live.values():
            live.started_at -= timedelta(minutes=5)
        monkeypatch.setattr(stream, "_flush", MagicMock(side_effect=OSError("database is locked")))

        stream._close_all("replaced")

        assert stream._live == {}, "memory state must be correct even when persistence is not"


class TestTheOwnerIsToldWhenTrackingIsOffline:
    """A dropped socket is normal and self-healing, so nothing escalates a blip. But a listener that
    is quietly dead stops the ONE signal Plex cannot give us — partial watches — while every number on
    the dashboard still looks plausible. "Nobody abandoned anything this week" reads as a healthy week.
    """

    def test_a_healthy_listener_raises_no_alert(self, sessions):
        from shortlist.server.notifications import _playback_listener_down
        from shortlist.server.settings_store import SettingsStore

        with sessions() as s:
            assert _playback_listener_down(SettingsStore(s)) is None

    def test_a_brief_outage_raises_no_alert(self, sessions):
        """A container recreate takes seconds and a Plex restart a minute or two. Alerting on those
        would train the owner to ignore the bell."""
        from shortlist.server.notifications import _playback_listener_down
        from shortlist.server.services.watching.stream import STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        with sessions() as s:
            SettingsStore(s).set(STREAM_DOWN_SINCE_KEY, (datetime.now(UTC) - timedelta(minutes=5)).isoformat())
            s.commit()
        with sessions() as s:
            assert _playback_listener_down(SettingsStore(s)) is None

    def test_a_long_outage_raises_a_warning_that_cannot_be_dismissed(self, sessions):
        from shortlist.server.notifications import _playback_listener_down
        from shortlist.server.services.watching.stream import STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        with sessions() as s:
            SettingsStore(s).set(STREAM_DOWN_SINCE_KEY, (datetime.now(UTC) - timedelta(hours=6)).isoformat())
            s.commit()
        # Through `build_notifications`, the real entry point — asserting on the builder alone passes
        # even when it is never wired into the list the bell renders.
        import shortlist
        from shortlist.server.notifications import build_notifications

        with sessions() as s:
            store = SettingsStore(s)
            alert = next(
                (n for n in build_notifications(s, store, shortlist.__version__) if "playback" in n["id"]), None
            )
            assert _playback_listener_down(store) is not None
        assert alert is not None, "the bell must actually carry it"
        assert alert["severity"] == "warning"
        assert alert["dismissable"] is False, "silencing it would hide a feature that has stopped"
        assert "6 hours" in alert["body"]

    def test_connecting_clears_the_outage(self, sessions):
        from shortlist.server.notifications import _playback_listener_down
        from shortlist.server.services.watching.stream import STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        with sessions() as s:
            SettingsStore(s).set(STREAM_DOWN_SINCE_KEY, (datetime.now(UTC) - timedelta(hours=6)).isoformat())
            s.commit()

        asyncio.run(WatchStream(sessions, lambda **_: None)._mark_connected())

        import shortlist
        from shortlist.server.notifications import build_notifications

        with sessions() as s:
            assert _playback_listener_down(SettingsStore(s)) is None
            assert not [
                n for n in build_notifications(s, SettingsStore(s), shortlist.__version__) if "playback" in n["id"]
            ]

    def test_the_outage_is_dated_from_its_START_not_the_latest_retry(self, sessions):
        """The retry loop fires every few seconds. Re-stamping on each one would reset the age and the
        alert could never cross its threshold, however long the outage ran."""
        from shortlist.server.services.watching.stream import STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        stream = WatchStream(sessions, lambda **_: None)
        stream._write_health(connected=False)
        with sessions() as s:
            first = SettingsStore(s).get(STREAM_DOWN_SINCE_KEY)
        for _ in range(3):
            stream._write_health(connected=False)

        with sessions() as s:
            assert SettingsStore(s).get(STREAM_DOWN_SINCE_KEY) == first

    def test_health_reporting_cannot_take_down_the_listener(self, sessions):
        """It runs inside the reconnect loop. A failure here must never be what stops the retries."""

        attempts: list[bool] = []

        def boom():
            attempts.append(True)
            raise RuntimeError("db is gone")

        stream = WatchStream(boom, lambda **_: None)
        stream._write_health(connected=False)  # must not raise
        asyncio.run(stream._mark_connected())  # must not raise
        assert len(attempts) >= 2, "the health write never reached the database"


class TestAnUnreachablePlexIsAnOutageToo:
    """`build_plex_only` reaches the PMS (`plex.machine_id`), so a CONFIGURED-but-unreachable server
    raises in the same place as a never-configured one. Treated alike, the single case the alert
    exists for was the one case that never alerted."""

    def test_an_install_that_never_finished_setup_is_not_an_outage(self, sessions):

        stream = WatchStream(sessions, lambda **_: None)
        assert stream._plex_is_configured() is False, "no url/token — nothing to be down"

    def test_a_half_finished_setup_is_not_an_outage(self, sessions):
        from shortlist.server.db.models import Setting

        with sessions() as s:
            s.add(Setting(key="plex.url", value={"v": "http://plex.local:32400"}))  # token missing
            s.commit()
        assert WatchStream(sessions, lambda **_: None)._plex_is_configured() is False

    def test_a_database_failure_does_not_raise_an_alert(self, sessions):
        """Cannot tell — stay quiet rather than alert on a database blip."""

        def boom():
            raise RuntimeError("db gone")

        assert WatchStream(boom, lambda **_: None)._plex_is_configured() is False


class TestTheReconnectLoopActuallyRecordsTheOutage:
    """Driving `run()`, not `_write_health` directly. Asserting on the writer alone passes even when
    the loop never calls it — which is the shape of half the fake tests found in this feature already.
    """

    def _configured(self, sessions):
        """Raw rows: `plex.token` is a secret key, and `SettingsStore` without a `SecretBox` raises on it."""
        from shortlist.server.db.models import Setting

        with sessions() as s:
            s.add(Setting(key="plex.url", value={"v": "http://plex.local:32400"}))
            s.add(Setting(key="plex.token", value={"v": "encrypted"}))
            s.commit()

    def _run_one_pass(self, stream):
        """One trip round the loop, then stop — `run()` otherwise reconnects for ever."""

        async def stop_instead_of_sleeping(_seconds):
            stream._stop.set()

        stream._sleep = stop_instead_of_sleeping
        asyncio.run(stream.run())

    def test_a_context_failure_on_a_configured_server_is_recorded(self, sessions):
        from shortlist.server.services.watching.stream import STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        self._configured(sessions)

        def unreachable(**_):
            raise OSError("connection refused")

        self._run_one_pass(WatchStream(sessions, unreachable))

        with sessions() as s:
            assert SettingsStore(s).get(STREAM_DOWN_SINCE_KEY), "the loop must record what it could not do"

    def test_a_context_failure_before_setup_is_not_recorded(self, sessions):
        from shortlist.server.services.watching.stream import STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        def not_set_up(**_):
            raise RuntimeError("Plex connection is not configured yet — finish setup first")

        self._run_one_pass(WatchStream(sessions, not_set_up))

        with sessions() as s:
            assert not SettingsStore(s).get(STREAM_DOWN_SINCE_KEY), "nothing to be down before setup"


class TestHealthWritesStayOffTheEventLoop:
    """This listener has its own single-thread pool so that a DB write can never park the socket
    reader. A SQLite write here can wait up to five seconds on `busy_timeout` — doing that inline
    would make the health reporting a cause of the missed playback it reports on."""

    def test_the_connect_write_runs_on_the_pool_thread(self, sessions):
        import threading

        stream = WatchStream(sessions, lambda **_: None)
        seen: dict[str, str] = {}
        real = stream._write_health

        def record(**kw):
            seen["thread"] = threading.current_thread().name
            return real(**kw)

        stream._write_health = record

        async def drive():
            seen["loop"] = threading.current_thread().name
            await stream._mark_connected()

        asyncio.run(drive())

        assert seen["thread"].startswith("watch-stream"), f"ran on {seen['thread']}"
        assert seen["thread"] != seen["loop"], "the write must not be on the loop's thread"


class TestAFlappingSocketStillRaisesTheAlarm:
    """The health signal is "the handshake succeeded", not "frames are arriving", and those come
    apart. A PMS under memory pressure — or a proxy with a short idle timeout — ACCEPTS the socket and
    drops it seconds later. Every such cycle cleared `down_since` and re-stamped it at now, and since
    the backoff caps at 120s every cycle is shorter than the 45-minute threshold: the clock could
    never run out, and a server flapping all night looked perfectly healthy."""

    def test_repeated_connect_then_immediate_drop_keeps_the_original_outage(self, sessions):
        from shortlist.server.services.watching.stream import STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        stream = WatchStream(sessions, lambda **_: None)
        stream._write_health(connected=False)  # the outage begins
        with sessions() as s:
            began = SettingsStore(s).get(STREAM_DOWN_SINCE_KEY)

        for _ in range(4):  # connect ... drop ... connect ... drop
            asyncio.run(stream._mark_connected())
            asyncio.run(stream._mark_dropped())

        with sessions() as s:
            assert SettingsStore(s).get(STREAM_DOWN_SINCE_KEY) == began, "a flap is not a recovery"

    def test_a_connection_that_survives_is_a_real_recovery(self, sessions):
        from shortlist.server.services.watching.stream import STABLE_AFTER_S, STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        stream = WatchStream(sessions, lambda **_: None)
        stream._write_health(connected=False)
        asyncio.run(stream._mark_connected())
        # It has been up comfortably longer than the stability window.
        stream._up_since = datetime.now(UTC) - timedelta(seconds=STABLE_AFTER_S + 30)
        asyncio.run(stream._mark_dropped())

        with sessions() as s:
            down = SettingsStore(s).get(STREAM_DOWN_SINCE_KEY)
        assert down, "the drop still starts an outage"
        began = datetime.fromisoformat(str(down))
        assert (datetime.now(UTC) - began).total_seconds() < 5, "but a NEW one, dated now"


class TestTheAlertSaysHowLongInPlainEnglish:
    """Copy the owner reads. The unit was picked from the raw value and the number rounded
    independently, so 60-89 minutes rendered "1 hours" and 59.6 rendered "60 minutes"."""

    @pytest.mark.parametrize(
        ("minutes", "expected"),
        [
            (45, "45 minutes"),
            (59.6, "an hour"),
            (60, "an hour"),
            (89, "an hour"),
            (90, "2 hours"),
            (1440, "a day"),
            (4300, "3 days"),
        ],
    )
    def test_it_reads_as_english(self, minutes, expected):
        from shortlist.server.notifications import _spell_duration

        assert _spell_duration(minutes) == expected

    def test_the_alert_body_carries_it(self, sessions):
        from shortlist.server.notifications import _playback_listener_down
        from shortlist.server.services.watching.stream import STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        with sessions() as s:
            SettingsStore(s).set(STREAM_DOWN_SINCE_KEY, (datetime.now(UTC) - timedelta(minutes=70)).isoformat())
            s.commit()
        with sessions() as s:
            assert "for an hour." in _playback_listener_down(SettingsStore(s))["body"]


class TestTheAlertSurvivesBadStoredValues:
    """It runs on every bell poll. A parse error here would take out every OTHER notification too."""

    def test_a_garbage_timestamp_raises_nothing(self, sessions):
        from shortlist.server.notifications import _playback_listener_down
        from shortlist.server.services.watching.stream import STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        with sessions() as s:
            SettingsStore(s).set(STREAM_DOWN_SINCE_KEY, "not a timestamp")
            s.commit()
        with sessions() as s:
            assert _playback_listener_down(SettingsStore(s)) is None

    def test_a_naive_timestamp_is_read_as_utc(self, sessions):
        """Every timestamp in this database is UTC; one written without a tzinfo must not be compared
        as though it were local, which on a +10 server would read six hours as sixteen."""
        from shortlist.server.notifications import _playback_listener_down
        from shortlist.server.services.watching.stream import STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        naive = (datetime.now(UTC) - timedelta(hours=2)).replace(tzinfo=None)
        with sessions() as s:
            SettingsStore(s).set(STREAM_DOWN_SINCE_KEY, naive.isoformat())
            s.commit()
        with sessions() as s:
            assert "2 hours" in _playback_listener_down(SettingsStore(s))["body"]

    def test_the_threshold_boundary(self, sessions):
        from shortlist.server.notifications import _playback_listener_down
        from shortlist.server.services.watching.stream import STREAM_DOWN_ALERT_MINUTES, STREAM_DOWN_SINCE_KEY
        from shortlist.server.settings_store import SettingsStore

        for minutes, fires in ((STREAM_DOWN_ALERT_MINUTES - 1, False), (STREAM_DOWN_ALERT_MINUTES + 1, True)):
            with sessions() as s:
                SettingsStore(s).set(
                    STREAM_DOWN_SINCE_KEY, (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()
                )
                s.commit()
            with sessions() as s:
                assert (_playback_listener_down(SettingsStore(s)) is not None) is fires, f"at {minutes} minutes"


class TestTheDiagnosticBreadcrumb:
    def test_connecting_records_when_it_last_worked(self, sessions):
        """`watch.stream_connected_at` answers "when did this last work" from the settings table once
        the log has rotated past the answer. It is the only record of that, so it is kept — and a key
        that is written but never asserted is a key that can be deleted without anything noticing."""
        from shortlist.server.services.watching.stream import STREAM_CONNECTED_KEY
        from shortlist.server.settings_store import SettingsStore

        asyncio.run(WatchStream(sessions, lambda **_: None)._mark_connected())

        with sessions() as s:
            recorded = SettingsStore(s).get(STREAM_CONNECTED_KEY)
        assert recorded, "nothing else records when the socket last came up"
        assert (datetime.now(UTC) - datetime.fromisoformat(str(recorded))).total_seconds() < 5

    def test_it_is_not_writable_through_the_settings_api(self, sessions):
        """It raises a NON-dismissable alert, so a settings write that could clear it would be a way
        to silence exactly the warning that must not be silenceable."""
        from shortlist.server.settings_store import KNOWN_KEYS

        assert "watch.stream_down_since" not in KNOWN_KEYS
        assert "watch.stream_connected_at" not in KNOWN_KEYS


class TestBlankPlexFieldsAreNotConfigured:
    """Clearing the Plex fields in Settings leaves `{"v": ""}` rows behind. An EXISTENCE test called
    that configured while `build_plex_only` — which tests the values — raises "not configured yet", so
    the listener stamped an outage every 60s and 45 minutes later raised an undismissable warning that
    could never clear, telling the owner to check a server that was not broken."""

    def test_a_blank_url_is_not_configured(self, sessions):
        from shortlist.server.db.models import Setting

        with sessions() as s:
            s.add(Setting(key="plex.url", value={"v": ""}))
            s.add(Setting(key="plex.token", value={"v": "encrypted"}))
            s.commit()
        assert WatchStream(sessions, lambda **_: None)._plex_is_configured() is False

    def test_a_blank_token_is_not_configured(self, sessions):
        from shortlist.server.db.models import Setting

        with sessions() as s:
            s.add(Setting(key="plex.url", value={"v": "http://plex.local:32400"}))
            s.add(Setting(key="plex.token", value={"v": ""}))
            s.commit()
        assert WatchStream(sessions, lambda **_: None)._plex_is_configured() is False

    def test_a_null_value_row_is_not_configured(self, sessions):
        from shortlist.server.db.models import Setting

        with sessions() as s:
            s.add(Setting(key="plex.url", value={"v": None}))
            s.add(Setting(key="plex.token", value={"v": None}))
            s.commit()
        assert WatchStream(sessions, lambda **_: None)._plex_is_configured() is False


def a_live_session(
    *, watched: timedelta = timedelta(minutes=20), offset_ms: int = 1_800_000, row_id: int | None = None
) -> _Live:
    """A film session that started ``watched`` ago and was last heard from just now."""
    now = datetime.now(UTC)
    live = _Live(
        session_key="1",
        account_id=99,
        rating_key=10,
        show_rating_key=None,
        media_type="movie",
        duration_ms=6_000_000,
        offset_ms=offset_ms,
        now=now - watched,
    )
    live.last_seen_at = now
    live.row_id = row_id
    live.flushed_at = now
    return live


def a_stored_session(sessions) -> int:
    """The row an earlier flush of `a_live_session` would have left. Returns its id."""
    now = datetime.now(UTC)
    with sessions() as s:
        row = WatchSession(
            plex_account_id=99,
            session_key="1",
            rating_key=10,
            media_type="movie",
            started_at=now - timedelta(minutes=20),
            last_seen_at=now,
            max_offset_ms=1_800_000,
            duration_ms=6_000_000,
        )
        s.add(row)
        s.commit()
        return row.id


class TestStoppingPlaybackAsksForTheCreditNow:
    """Without this the fact sat in `watch_sessions` until the nightly sync hours later — so someone
    who watched a pick and looked at the dashboard saw nothing, and concluded tracking was broken."""

    def test_closing_a_session_queues_the_credit_pass(self, sessions):

        stream = WatchStream(sessions, lambda **_: None)
        stream._close("1", a_live_session(row_id=a_stored_session(sessions)), "stopped")

        with sessions() as s:
            queued = s.query(Job).filter_by(kind="watch.reconcile").all()
        assert len(queued) == 1

    def test_four_streams_stopping_at_once_queue_one_pass(self, sessions):
        """A household stopping four streams wants one credit pass, not four identical ones."""

        stream = WatchStream(sessions, lambda **_: None)
        for _ in range(4):
            stream._close("1", a_live_session(row_id=a_stored_session(sessions)), "stopped")

        with sessions() as s:
            assert s.query(Job).filter_by(kind="watch.reconcile").count() == 1

    def test_two_people_stopping_together_each_get_a_pass(self, sessions):
        stream = WatchStream(sessions, lambda **_: None)
        for account_id in (99, 98, 99):
            live = a_live_session(row_id=a_stored_session(sessions))
            live.account_id = account_id
            stream._close("1", live, "stopped")

        with sessions() as s:
            queued = [job.payload for job in s.query(Job).filter_by(kind="watch.reconcile").order_by(Job.id)]
        assert queued == [{"account_id": 99}, {"account_id": 98}]

    def test_a_pass_for_everyone_is_queued_behind_one_for_a_person(self, sessions):
        stream = WatchStream(sessions, lambda **_: None)
        stream._queue_reconcile(99)
        stream._queue_reconcile()

        with sessions() as s:
            queued = [job.payload for job in s.query(Job).filter_by(kind="watch.reconcile").order_by(Job.id)]
        assert queued == [{"account_id": 99}, {}]

    def test_a_pass_for_everyone_covers_the_next_person_to_stop(self, sessions):
        stream = WatchStream(sessions, lambda **_: None)
        stream._queue_reconcile()
        stream._close("1", a_live_session(row_id=a_stored_session(sessions)), "stopped")

        with sessions() as s:
            assert [job.payload for job in s.query(Job).filter_by(kind="watch.reconcile")] == [{}]

    def test_a_queue_failure_never_reaches_the_listener(self, sessions):
        """A credit that does not happen now happens at the nightly sync. A listener that dies because
        a queue insert failed loses every partial watch until the process restarts."""

        stream = WatchStream(sessions, lambda **_: None)

        attempts: list[bool] = []

        def boom():
            attempts.append(True)
            raise RuntimeError("db gone")

        stream._sessions = boom
        stream._queue_reconcile()  # must not raise
        assert attempts, "the queue insert was never attempted, so the failure was never injected"

    def test_a_session_too_short_to_persist_queues_nothing(self, sessions):
        """A mis-click is not a watch, and it does not deserve a pass over the whole event log."""

        stream = WatchStream(sessions, lambda **_: None)
        brief = a_live_session(watched=timedelta(seconds=MIN_START_SECONDS - 1), offset_ms=1000)
        stream._close("1", brief, "stopped")

        with sessions() as s:
            assert s.query(Job).filter_by(kind="watch.reconcile").count() == 0


class TestCoalescingDoesNotSwallowTheNewestSession:
    """A pass that is already RUNNING has read `watch_sessions` — so skipping because of it drops
    this session's final offset with nothing left to re-queue it. The household case that motivates
    coalescing at all is two people stopping seconds apart, which is exactly when that bites."""

    def _closed(self, sessions, stream):
        stream._close("1", a_live_session(row_id=a_stored_session(sessions)), "stopped")

    def test_a_running_pass_does_not_block_the_next_one(self, sessions):

        stream = WatchStream(sessions, lambda **_: None)
        self._closed(sessions, stream)
        with sessions() as s:
            s.query(Job).filter_by(kind="watch.reconcile").one().status = "running"
            s.commit()

        self._closed(sessions, stream)

        with sessions() as s:
            assert s.query(Job).filter_by(kind="watch.reconcile").count() == 2, (
                "the running pass already read the table — this session needs its own"
            )


class TestAPartialWatchIsNotLostToOneSlowWrite:
    """`_persist` swallows the `OperationalError` a >5s writer lock produces, so a slow database can
    never take the listener down. But if the FIRST flush is the one that fails, no `watch_sessions`
    row exists at all and `_close` returned — losing the session outright.

    Every other gap in this feature self-heals off the play log. This one cannot: the log records
    completions only, so a partial watch exists nowhere else."""

    def test_a_first_flush_that_fails_once_is_retried(self, sessions):

        stream = WatchStream(sessions, lambda **_: None)
        calls = {"n": 0}
        real = stream._flush

        def flaky(live):
            calls["n"] += 1
            if calls["n"] == 1:
                # RAISES. That is what a SQLite writer lock held past `busy_timeout` does, and the
                # only failure production can actually produce here. Mocking it as a quiet return —
                # which the first version of this test did — passes against code where the retry is
                # unreachable, because a bare `self._flush(live)` would simply propagate.
                raise OperationalError("database is locked", None, Exception())
            real(live)

        stream._flush = flaky
        stream._close("1", a_live_session(), "stopped")

        assert calls["n"] == 2, "it must try again before giving up"
        with sessions() as s:
            row = s.query(WatchSession).one()
            assert row.max_offset_ms == 1_800_000
            assert row.end_reason == "stopped"

    def test_two_failures_give_up_loudly_rather_than_silently(self, sessions, monkeypatch):

        stream = WatchStream(sessions, lambda **_: None)

        attempts: list[bool] = []

        def always_locked(_live):
            attempts.append(True)
            raise OperationalError("database is locked", None, Exception())

        logged: list[tuple[str, str]] = []
        monkeypatch.setattr(watch_stream, "log_failure", lambda what, error, level: logged.append((what, level)))
        stream._flush = always_locked
        stream._close("1", a_live_session(), "stopped")  # must not raise

        assert len(attempts) == 2
        [(what, level)] = logged
        assert level == "WARNING" and "a partial watch is lost" in what
        with sessions() as s:
            assert s.query(WatchSession).count() == 0

    def test_a_normal_close_still_writes_once(self, sessions):
        """The retry must not double-write the happy path."""

        stream = WatchStream(sessions, lambda **_: None)
        calls = {"n": 0}
        real = stream._flush

        def counted(live):
            calls["n"] += 1
            real(live)

        stream._flush = counted
        stream._close("1", a_live_session(), "stopped")

        assert calls["n"] == 1
        with sessions() as s:
            assert s.query(WatchSession).count() == 1


class TestPlexReusesSessionKeys:
    """`sessionKey` is not unique over time — Plex recycles a number once that session ends. Two
    guards keep a recycled key from feeding the previous title's tally, and only a test that reuses a key
    can see them: every other fixture here sends one rating key and one snapshot that agrees with it.
    """

    def test_a_recycled_key_playing_a_different_title_is_not_fed_to_the_old_session(self, sessions, ctx):
        """Without the ratingKey check, the new film's offsets land on the OLD film's session — and
        on the old account, since `_Live` carries the account resolved when it opened."""
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=1_000)))
        assert stream._live["556"].rating_key == 456294

        # Same session key, a different title. Plex handed the number to somebody else's play.
        run(
            stream._on_playing(
                ctx, {"sessionKey": "556", "ratingKey": 999999, "viewOffset": 5_000_000, "state": "playing"}
            )
        )

        live = stream._live.get("556")
        assert live is None or live.max_offset_ms < 5_000_000, (
            "the second title's offset was recorded against the first title's session"
        )

    def test_a_snapshot_describing_another_title_never_names_the_account(self, sessions, ctx):
        """`_current_sessions` deliberately serves its STALE cache when the re-read fails — which is
        exactly what a booting PMS does, and a PMS that restarted has renumbered its keys. Taking
        `account_id` from a snapshot about a different title credits the wrong person."""
        # The snapshot still describes the pre-restart title under this key.
        ctx.plex.active_sessions.return_value = {
            "556": {
                "account_id": 99,
                "rating_key": 111111,  # not what the event says is playing
                "show_rating_key": None,
                "media_type": "movie",
                "duration_ms": 6_000_000,
                "state": "playing",
            }
        }

        run(stream_on(stream := WatchStream(sessions, MagicMock()), ctx, rating_key=456294))

        assert "556" not in stream._live, "credited a play to the account from a stale, unrelated snapshot"


def stream_on(stream, ctx, *, rating_key: int, session_key: str = "556", offset: int = 1_000):
    """One `playing` event for an explicit rating key."""
    return stream._on_playing(
        ctx, {"sessionKey": session_key, "ratingKey": rating_key, "viewOffset": offset, "state": "playing"}
    )


class TestAnOffsetPastTheEndIsNeverProgress:
    """The overshoot guard covered the SECOND event of a session and not the first.

    `_open` assigned the opening offset straight onto `_Live.max_offset_ms`, so a session first seen
    mid-flight stored a bad reading as its high-water mark — and `_flush` only ever raises that mark.
    Found on a real server 2026-08-24: `watch_sessions` row 257 held 3,244,592 ms
    against a 2,938,496 ms runtime (110%), written four hours after the guard was deployed. Capped at
    100 by `WatchSession.percent`, it reads as "they finished it" — exactly the claim the guard exists
    to stop.
    """

    def _snapshot(self, ctx, *, duration_ms: int):
        ctx.plex.active_sessions.return_value = {
            "556": {
                "account_id": 99,
                "rating_key": 456294,
                "show_rating_key": None,
                "media_type": "episode",
                "duration_ms": duration_ms,
                "state": "playing",
            }
        }

    def test_the_opening_offset_is_checked_like_every_other(self, sessions, ctx):
        """The real shape: the first event we ever see for this session is already past the end."""
        self._snapshot(ctx, duration_ms=2_630_435)

        run(stream_on(stream := WatchStream(sessions, MagicMock()), ctx, rating_key=456294, offset=3_132_562))

        assert stream._live["556"].max_offset_ms == 0, (
            "stored an offset eight minutes past the end as the session's high-water mark"
        )

    def test_a_credible_opening_offset_is_kept(self, sessions, ctx):
        """The other side — someone genuinely resuming at 89% must not be zeroed."""
        self._snapshot(ctx, duration_ms=2_630_435)

        run(stream_on(stream := WatchStream(sessions, MagicMock()), ctx, rating_key=456294, offset=2_341_087))

        assert stream._live["556"].max_offset_ms == 2_341_087

    def test_a_little_end_of_file_overshoot_is_still_believed(self, sessions, ctx):
        """Container padding and imprecise metadata put a genuine finish slightly past the runtime."""
        self._snapshot(ctx, duration_ms=1_000_000)

        run(stream_on(stream := WatchStream(sessions, MagicMock()), ctx, rating_key=456294, offset=1_040_000))

        assert stream._live["556"].max_offset_ms == 1_040_000, "4% over is ordinary, not a bad reading"

    def test_an_unknown_runtime_rejects_nothing(self, sessions, ctx):
        """Unknowable overshoot: with no duration there is nothing to compare against, and throwing
        the offset away would lose the only progress signal we have."""
        self._snapshot(ctx, duration_ms=None)

        run(stream_on(stream := WatchStream(sessions, MagicMock()), ctx, rating_key=456294, offset=9_999_999))

        assert stream._live["556"].max_offset_ms == 9_999_999


class TestACreditIsAskedForWhileStillWatching:
    """`_queue_reconcile` was reachable only from `_close`, so a credit was computed when a session
    ENDED and at no other time.

    Reported live 2026-08-24: Guest started Moxie and the dashboard showed nothing. It appeared
    about seventy seconds later — but only because an unrelated viewer stopped something else, and
    that pass swept this still-playing session up on the way past. On a server with one person
    watching, nothing would have appeared until they stopped, which for a two-hour film is two hours
    of the feature looking broken.
    """

    def _queued(self, sessions) -> int:
        with sessions() as s:
            return s.query(Job).filter(Job.kind == "watch.reconcile").count()

    def test_the_first_persist_asks_for_the_credit(self, sessions, ctx):
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=1_000)))
        live = stream._live["556"]
        assert self._queued(sessions) == 0, "nothing is written until the session is worth a row"

        stream._flush(live)

        assert self._queued(sessions) == 1, "a session on record earned a credit pass; none was asked for"

    def test_later_progress_writes_do_not_ask_again(self, sessions, ctx, monkeypatch):
        """Only the FIRST insert asks.

        Asserted on the CALL, not on the resulting job count: `_queue_reconcile` coalesces, so asking
        on every flush still leaves one queued job and a count-based test cannot tell the two apart
        (it did not — this test passed against the every-flush version until it was rewritten). What
        it costs is real though: a two-hour film flushes about 120 times, and each needless ask opens
        a session and queries the job table to be told it already knew.
        """
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=1_000)))
        live = stream._live["556"]

        calls = {"n": 0}
        real = stream._queue_reconcile
        monkeypatch.setattr(
            stream, "_queue_reconcile", lambda *who: (calls.__setitem__("n", calls["n"] + 1), real(*who))[1]
        )

        stream._flush(live)
        assert calls["n"] == 1, "the first insert must ask"
        for _ in range(3):
            live.max_offset_ms += 60_000
            stream._flush(live)

        assert calls["n"] == 1, f"asked {calls['n']} times — every progress write is asking again"

    def test_ending_the_session_still_asks_again(self, sessions, ctx):
        """The close pass is not replaced by the open one — it is what picks up the FINAL offset, and
        the percentage only matters once it has stopped moving."""
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=1_000)))
        live = stream._live["556"]
        live.max_offset_ms = 3_000_000
        stream._flush(live)
        with sessions() as s:
            s.query(Job).delete()  # ignore the open-time pass; this test is about the close
            s.commit()

        stream._close("556", live, "stopped")

        assert self._queued(sessions) == 1, "no credit pass when the session ended"


class TestTheWorkerIsWokenNotWaitedFor:
    """A queued credit pass used to sit out the job worker's 60s tick.

    Measured on a real server: 87 seconds from pressing play to the dashboard, of which
    58.6s was queue wait and 0.5s was the actual work. The queue itself is right — it survives a
    crash, coalesces a household stopping four streams into one pass, and keeps the credit scan off
    the socket's thread. The TRIGGER was what was lazy.
    """

    def test_queueing_a_pass_wakes_the_worker(self, sessions, ctx):
        # Records what the drain would SEE, not merely that it ran. Asserting `woken` alone passed
        # even with the wake moved above the enqueue — the drain would then find an empty queue and
        # the credit would wait out the tick, which is the exact regression this exists to stop.
        seen: list[int] = []

        async def drain():
            with sessions() as s:
                seen.append(s.query(Job).filter(Job.kind == "watch.reconcile", Job.status == "queued").count())

        stream = WatchStream(sessions, MagicMock(), drain=drain)
        stream._loop = asyncio.new_event_loop()
        try:
            run(stream._on_playing(ctx, playing(offset=1_000)))
            stream._flush(stream._live["556"])
            # `run_coroutine_threadsafe` only SCHEDULES; the loop has to turn for the coroutine to
            # execute.
            stream._loop.run_until_complete(until(lambda: seen))
        finally:
            stream._loop.close()

        assert seen, "the pass was queued and the worker left to find it on its next tick"
        assert seen[0] == 1, "the worker was woken before the job existed — it would find nothing"

    def test_a_listener_with_no_drain_still_queues(self, sessions, ctx):
        """The nudge is optional — without it the job still runs, just on the next tick. A test or a
        context that cannot supply one must not lose the credit."""
        stream = WatchStream(sessions, MagicMock())  # no drain
        run(stream._on_playing(ctx, playing(offset=1_000)))
        stream._flush(stream._live["556"])

        with sessions() as s:
            assert s.query(Job).filter(Job.kind == "watch.reconcile").count() == 1


class TestTheWakeKnowsWhenNotToFire:
    """`_wake_the_worker` grew three refusals, each from a measured or traced failure."""

    def _stream(self, sessions, drain=None):
        stream = WatchStream(sessions, MagicMock(), drain=drain)
        stream._loop = asyncio.new_event_loop()
        return stream

    def _turn(self, stream):
        """Run everything a wake scheduled. A wake is a callback, then a task, then that task's first step,
        so a few loop turns run all of it, and a fixed number of them can also show that nothing ran."""
        for _ in range(5):
            stream._loop.run_until_complete(asyncio.sleep(0))

    def test_it_does_not_wake_while_shutting_down(self, sessions, ctx):
        """`run()`'s last act closes every live session, and each close queues a credit pass. Waking
        then races a lifespan that has already stopped the scheduler on purpose — which let pressing
        play begin a plex.tv write on the way out of the process."""
        woken: list[int] = []

        async def drain():
            woken.append(1)

        stream = self._stream(sessions, drain)
        try:
            run(stream._on_playing(ctx, playing(offset=1_000)))
            stream.stop()  # sets _stopping before _stop
            stream._flush(stream._live["556"])
            self._turn(stream)
        finally:
            stream._loop.close()

        assert woken == [], "woke the worker while the process was shutting down"
        with sessions() as s:
            assert s.query(Job).filter(Job.kind == "watch.reconcile").count() == 1, (
                "the credit must still be QUEUED — it runs at the next boot"
            )

    def test_a_second_session_re_wakes_even_when_a_pass_is_already_queued(self, sessions, ctx):
        """A wake can fail and leave its job sitting. Returning early on the coalesce meant nothing ever
        retried the nudge."""
        woken: list[int] = []

        async def drain():
            woken.append(1)

        stream = self._stream(sessions, drain)
        try:
            run(stream._on_playing(ctx, playing(offset=1_000)))
            stream._flush(stream._live["556"])  # queues, and wakes
            stream._queue_reconcile()  # already queued — must STILL wake
            self._turn(stream)
        finally:
            stream._loop.close()

        assert len(woken) >= 2, "the coalesced path returned without nudging the worker"

    def test_a_closed_loop_is_not_a_crash(self, sessions, ctx):
        woken: list[int] = []

        async def drain():
            woken.append(1)

        stream = self._stream(sessions, drain)
        run(stream._on_playing(ctx, playing(offset=1_000)))
        stream._loop.close()

        stream._flush(stream._live["556"])  # must not raise

        assert woken == []


class TestWhatIsRefreshedOnATimer:
    def test_progress_is_written_once_the_flush_interval_has_passed(self, sessions, ctx):
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=1000)))
        stream._live["556"].flushed_at -= watch_stream.FLUSH_EVERY

        run(stream._on_playing(ctx, playing(offset=2000)))

        with sessions() as s:
            assert s.query(WatchSession).one().max_offset_ms == 2000

    def test_the_session_list_is_read_again_once_it_is_old(self, sessions, ctx):
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=1000)))
        stream._snapshot_at -= watch_stream.SESSION_CACHE_TTL
        stream._live.clear()

        run(stream._on_playing(ctx, playing(offset=1000)))

        assert ctx.plex.active_sessions.call_count == 2


def _commits_fail(sessions, times: int) -> None:
    """Make the next `times` commits raise as a held SQLite writer does."""
    left = {"n": times}

    def fail(_session):
        if left["n"]:
            left["n"] -= 1
            raise OperationalError("database is locked", None, Exception())

    event.listen(sessions, "before_commit", fail)


class TestClosingWhileTheDatabaseIsBusy:
    def _watching(self, sessions, ctx, *, saved: bool) -> WatchStream:
        stream = WatchStream(sessions, MagicMock())
        run(stream._on_playing(ctx, playing(offset=1000)))
        live = stream._live["556"]
        live.started_at -= timedelta(minutes=30)
        if saved:
            stream._flush(live)
        live.max_offset_ms = 900_000
        return stream

    @pytest.mark.parametrize("saved", [True, False], ids=["stored-session", "new-session"])
    def test_one_failed_commit_loses_nothing(self, sessions, ctx, saved: bool):
        stream = self._watching(sessions, ctx, saved=saved)
        _commits_fail(sessions, 1)

        stream._close("556", stream._live["556"], "stopped")

        with sessions() as s:
            row = s.query(WatchSession).one()
            assert (row.max_offset_ms, row.end_reason) == (900_000, "stopped")
            assert row.ended_at is not None

    def test_a_session_that_could_not_be_closed_is_ended_by_the_sweep(self, sessions, ctx):
        stream = self._watching(sessions, ctx, saved=True)
        _commits_fail(sessions, 2)
        stream._close("556", stream._live["556"], "stopped")
        with sessions() as s:
            row = s.query(WatchSession).one()
            assert row.ended_at is None
            row.last_seen_at -= watch_stream.SESSION_TIMEOUT
            s.query(Job).delete()
            s.commit()

        run(stream._housekeep())

        with sessions() as s:
            row = s.query(WatchSession).one()
            assert (row.ended_at, row.end_reason) == (row.last_seen_at, "orphaned")
            assert s.query(Job).filter_by(kind="watch.reconcile").count() == 1

    def test_the_sweep_leaves_tracked_and_recent_sessions_and_runs_at_most_once_an_interval(self, sessions, ctx):
        stream = self._watching(sessions, ctx, saved=True)
        long_ago = datetime.now(UTC) - watch_stream.SESSION_TIMEOUT * 2

        def stored(session_key: str, last_seen: datetime) -> None:
            with sessions() as s:
                s.add(
                    WatchSession(
                        plex_account_id=99,
                        session_key=session_key,
                        rating_key=1,
                        media_type="movie",
                        started_at=long_ago,
                        last_seen_at=last_seen,
                        max_offset_ms=1,
                    )
                )
                s.commit()

        with sessions() as s:
            s.query(WatchSession).one().last_seen_at = long_ago  # stale on disk, still tracked in memory
            s.commit()
        stored("recent", datetime.now(UTC))

        run(stream._housekeep())
        stored("abandoned", long_ago)
        run(stream._housekeep())

        with sessions() as s:
            assert [r.ended_at for r in s.query(WatchSession).all()] == [None, None, None]


class TestAFailureInOurOwnCodeIsVisible:
    def test_an_unexpected_error_is_logged_as_an_error_once_and_a_bad_frame_stays_quiet(
        self, sessions, ctx, monkeypatch
    ):
        logged: list[tuple[str, str]] = []
        monkeypatch.setattr(watch_stream, "log_failure", lambda what, error, level: logged.append((what, level)))
        stream = WatchStream(sessions, MagicMock())
        frame = json.dumps(
            {"NotificationContainer": {"type": "playing", "PlaySessionStateNotification": [playing(offset=1)]}}
        )

        for error in (AttributeError("no such thing"), AttributeError("no such thing"), ValueError("bad frame")):
            monkeypatch.setattr(stream, "_on_playing", AsyncMock(side_effect=error))
            run(stream._on_message(ctx, frame))

        assert [level for _what, level in logged] == ["ERROR", "DEBUG", "DEBUG"]
