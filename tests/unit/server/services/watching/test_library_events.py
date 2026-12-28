"""The notification socket's library events, replayed from a recording of a real server."""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import shortlist.server.services.watching.stream as watch_stream
from shortlist.server.db.models import Job
from shortlist.server.services.library import live
from shortlist.server.services.watching.stream import WatchStream

FIXTURES = Path(__file__).parents[4] / "fixtures"
RECORDED = json.loads((FIXTURES / "pms_library_notifications.json").read_text())
DELETED = json.loads((FIXTURES / "pms_library_deleted.json").read_text())


@pytest.fixture
def sessions(threaded_sessions):
    return threaded_sessions


def frame(recorded: dict) -> str:
    return json.dumps({"NotificationContainer": recorded["NotificationContainer"]})


def timeline(*entries) -> str:
    return json.dumps({"NotificationContainer": {"type": "timeline", "TimelineEntry": list(entries)}})


FILM = {"identifier": "com.plexapp.plugins.library", "sectionID": "1", "itemID": "1", "type": 1, "state": 5}


def updates(sessions) -> list[dict]:
    with sessions() as session:
        return [job.payload for job in session.query(Job).filter_by(kind="library.update")]


def test_the_recorded_frames_queue_one_update_of_the_film_and_the_show(sessions):
    now = [0.0]
    stream = WatchStream(sessions, MagicMock())
    stream._library = live.PendingChanges(lambda: now[0])

    async def replay() -> None:
        for recorded in RECORDED:
            await stream._on_message(MagicMock(), frame(recorded))
        now[0] += live.QUIET_S
        await stream._housekeep()

    asyncio.run(replay())

    assert updates(sessions) == [{"sections": {"1": [1], "2": [8]}}]


def test_a_new_episode_changes_nothing(sessions):
    stream = WatchStream(sessions, MagicMock())

    for recorded in RECORDED:
        if recorded["step"] == "add episode":
            asyncio.run(stream._on_message(MagicMock(), frame(recorded)))

    assert stream._library.take() == {}


@pytest.mark.parametrize(
    "raw",
    [
        timeline("rubbish", None, {"identifier": "com.plexapp.plugins.library", "type": 1, "state": 5}, FILM),
        timeline(FILM | {"itemID": "not a number"}, FILM),
    ],
)
def test_a_bad_entry_is_skipped_and_the_rest_are_kept(sessions, raw):
    stream = WatchStream(sessions, MagicMock())

    asyncio.run(stream._on_message(MagicMock(), raw))

    assert stream._library.take() == {"1": [1]}


@pytest.mark.parametrize(
    "raw",
    [
        '{"NotificationContainer": []}',
        '{"NotificationContainer": {"type": "timeline", "TimelineEntry": 7}}',
        '{"NotificationContainer": {"type": "timeline"}}',
    ],
)
def test_a_frame_of_rubbish_does_not_raise(sessions, raw):
    stream = WatchStream(sessions, MagicMock())

    asyncio.run(stream._on_message(MagicMock(), raw))

    assert stream._library.take() == {}


def test_playback_is_still_tracked_between_library_events(sessions):
    ctx = MagicMock()
    ctx.plex.active_sessions.return_value = {"5": {"account_id": 9, "rating_key": 3, "media_type": "movie"}}
    stream = WatchStream(sessions, MagicMock())
    playing = {"sessionKey": "5", "ratingKey": "3", "viewOffset": 10, "state": "playing"}

    async def both() -> None:
        await stream._on_message(ctx, timeline(FILM))
        await stream._on_message(
            ctx, json.dumps({"NotificationContainer": {"type": "playing", "PlaySessionStateNotification": [playing]}})
        )

    asyncio.run(both())

    assert stream._live["5"].account_id == 9


class Socket:
    """One library frame, then silence."""

    def __init__(self) -> None:
        self.frames = [timeline(FILM)]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def recv(self) -> str:
        if self.frames:
            return self.frames.pop()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def listen(stream: WatchStream, monkeypatch, until) -> None:
    """Run the listener on a fake socket until `until` is true, then stop it."""
    monkeypatch.setattr(watch_stream.websockets, "connect", lambda *a, **k: Socket())

    async def scenario() -> None:
        task = asyncio.create_task(stream.run())
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(5):
                while not until():
                    await asyncio.sleep(0.02)
        stream.stop()
        await task
        await stream.shutdown()

    asyncio.run(scenario())


def test_a_quiet_socket_still_queues_the_update_when_the_burst_ends(sessions, monkeypatch):
    monkeypatch.setattr(live, "QUIET_S", 0.05)
    seen: list[dict] = []
    stream = WatchStream(sessions, MagicMock())

    def queued_before_the_stop() -> bool:
        seen[:] = updates(sessions)
        return bool(seen)

    listen(stream, monkeypatch, queued_before_the_stop)

    assert seen == [{"sections": {"1": [1]}}]


def test_stopping_queues_what_was_still_being_collected(sessions, monkeypatch):
    stream = WatchStream(sessions, MagicMock())

    listen(stream, monkeypatch, lambda: stream._library.wait_s() is not None)

    assert updates(sessions) == [{"sections": {"1": [1]}}]


def test_reconnecting_queues_one_index(sessions):
    stream = WatchStream(sessions, MagicMock())

    async def twice() -> None:
        await stream._mark_connected()
        await stream._mark_connected()

    asyncio.run(twice())

    with sessions() as session:
        assert [job.payload for job in session.query(Job).filter_by(kind="library.index")] == [
            {"connected": True, "automatic": True}
        ]


def test_a_deleted_library_queues_one_index_when_plex_is_done(sessions):
    stream = WatchStream(sessions, MagicMock())

    for recorded in DELETED[:-1]:
        asyncio.run(stream._on_message(MagicMock(), frame(recorded)))
    with sessions() as session:
        assert session.query(Job).count() == 0

    asyncio.run(stream._on_message(MagicMock(), frame(DELETED[-1])))

    with sessions() as session:
        assert [job.kind for job in session.query(Job)] == ["library.index"]


def test_a_reconnect_soon_after_the_last_index_still_gets_one_later(sessions):
    """What changed while the socket was down is reported by nothing else."""
    stream = WatchStream(sessions, MagicMock())

    def finish_all(created_at: datetime) -> None:
        with sessions() as session:
            session.query(Job).update({Job.status: "done", Job.created_at: created_at})
            session.commit()

    async def housekeep() -> int:
        stream._swept_at = None
        await stream._housekeep()
        with sessions() as session:
            return session.query(Job).filter_by(kind="library.index").count()

    async def scenario() -> list[int]:
        await stream._mark_connected()
        finish_all(datetime.now(UTC))
        await stream._mark_connected()
        counts = [await housekeep()]
        finish_all(datetime.now(UTC) - 2 * live.RECONNECT_GAP)
        counts += [await housekeep(), await housekeep()]
        finish_all(datetime.now(UTC) - 2 * live.RECONNECT_GAP)
        return [*counts, await housekeep()]

    assert asyncio.run(scenario()) == [1, 2, 2, 2]
