"""Turning Plex's library events into queued reads: burst timing, merging and not piling jobs up."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from shortlist.server.db.models import Job
from shortlist.server.services.library import live


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def entry(item: int, *, section: str = "1", kind: int = 1, state: int = 5) -> dict:
    return {
        "identifier": "com.plexapp.plugins.library",
        "sectionID": section,
        "itemID": str(item),
        "type": kind,
        "state": state,
    }


def queued(sessions) -> list[tuple[str, dict]]:
    with sessions() as session:
        return [(job.kind, job.payload) for job in session.query(Job).order_by(Job.id)]


class TestPendingChanges:
    def test_only_finished_and_deleted_films_and_shows_are_kept(self):
        changes = live.PendingChanges(Clock())

        for item in (
            entry(1),
            entry(2, section="2", kind=2, state=9),
            entry(3, kind=3),
            entry(4, kind=4),
            entry(5, section="-1", kind=12, state=0),
            entry(6, state=0),
            entry(7, state=4),
            entry(8) | {"identifier": "com.plexapp.plugins.other"},
        ):
            changes.add(item)

        assert changes.take() == {"1": [1], "2": [2]}

    def test_a_burst_is_due_once_it_has_been_quiet_for_ten_seconds(self):
        clock = Clock()
        changes = live.PendingChanges(clock)
        assert changes.wait_s() is None

        changes.add(entry(1))
        clock.now += 6
        changes.add(entry(2))
        clock.now += 9

        assert changes.take_due() == {}
        assert changes.wait_s() == pytest.approx(1)
        clock.now += 1
        assert changes.take_due() == {"1": [1, 2]}
        assert changes.wait_s() is None

    def test_a_long_stream_is_due_after_sixty_seconds(self):
        clock = Clock()
        changes = live.PendingChanges(clock)

        for item in range(12):
            changes.add(entry(item))
            clock.now += 5
            if item < 11:
                assert changes.take_due() == {}

        assert changes.take_due() == {"1": list(range(12))}

    def test_a_refresh_of_a_whole_library_is_due_once_when_it_is_over(self):
        clock = Clock()
        changes = live.PendingChanges(clock)
        for item in range(300):
            changes.add(entry(item))
            clock.now += 0.2
        for item in range(300, 320):
            changes.add(entry(item))
            assert changes.take_due() == {}
            clock.now += 60

        clock.now += 60
        assert changes.take_due() == {"1": list(range(320))}

    def test_a_refresh_that_never_goes_quiet_is_due_after_half_an_hour(self):
        clock = Clock()
        changes = live.PendingChanges(clock)
        start, due = clock.now, []
        for item in range(5 * 2400):
            changes.add(entry(item))
            clock.now += 0.2
            if changes.take_due():
                due.append(clock.now - start)

        assert due == [pytest.approx(1800, abs=0.3)]

    def test_an_item_reported_again_does_not_hold_the_burst_open(self):
        clock = Clock()
        changes = live.PendingChanges(clock)
        changes.add(entry(1))

        clock.now += 8
        changes.add(entry(1))
        clock.now += 2

        assert changes.take_due() == {"1": [1]}


class TestQueueUpdate:
    def test_changes_are_added_to_a_job_that_has_not_started(self, threaded_sessions):
        live.queue_update(threaded_sessions, {"1": [3, 1]})

        live.queue_update(threaded_sessions, {"1": [1, 2], "2": [9]})

        assert queued(threaded_sessions) == [("library.update", {"sections": {"1": [1, 2, 3], "2": [9]}})]

    @pytest.mark.parametrize("status", ["running", "done"])
    def test_a_job_already_started_is_not_added_to(self, threaded_sessions, status):
        live.queue_update(threaded_sessions, {"1": [1]})
        with threaded_sessions() as session:
            job = session.query(Job).one()
            job.status, job.started_at = status, datetime.now(UTC)
            session.commit()

        live.queue_update(threaded_sessions, {"1": [2]})

        assert [payload for _, payload in queued(threaded_sessions)] == [
            {"sections": {"1": [1]}},
            {"sections": {"1": [2]}},
        ]

    def test_more_than_two_hundred_changes_queue_an_index_instead(self, threaded_sessions):
        live.queue_update(threaded_sessions, {"1": list(range(201))})

        assert queued(threaded_sessions) == [("library.index", {"relist": ["1"], "automatic": True})]

    def test_a_merge_past_two_hundred_replaces_the_update_with_one_index(self, threaded_sessions):
        live.queue_update(threaded_sessions, {"1": list(range(150))})
        live.queue_update(threaded_sessions, {"2": list(range(150))})
        live.queue_update(threaded_sessions, {"3": list(range(201))})

        assert queued(threaded_sessions) == [("library.index", {"relist": ["1", "2", "3"], "automatic": True})]

    def test_an_index_already_waiting_is_told_which_libraries_changed(self, threaded_sessions):
        live.queue_index_on_connect(threaded_sessions)
        live.queue_update(threaded_sessions, {"1": list(range(201))})

        assert queued(threaded_sessions) == [("library.index", {"connected": True, "automatic": True, "relist": ["1"]})]


def test_an_index_shortlist_queues_itself_is_marked_as_one_nobody_asked_for(threaded_sessions):
    """The web app puts up a message for a job without the mark, over whatever page is open."""
    live.queue_index(threaded_sessions)

    assert queued(threaded_sessions) == [("library.index", {"automatic": True})]


class TestQueueIndexOnConnect:
    def test_a_flapping_connection_queues_one_index_a_minute(self, threaded_sessions):
        live.queue_index_on_connect(threaded_sessions)
        with threaded_sessions() as session:
            session.query(Job).one().status = "done"
            session.commit()
        assert live.queue_index_on_connect(threaded_sessions) is False, "still owed"

        assert len(queued(threaded_sessions)) == 1

        with threaded_sessions() as session:
            session.query(Job).one().created_at = datetime.now(UTC) - timedelta(minutes=2)
            session.commit()
        live.queue_index_on_connect(threaded_sessions)

        assert len(queued(threaded_sessions)) == 2

    @pytest.mark.parametrize(("status", "covered"), [("queued", True), ("running", False)])
    def test_never_two_at_a_time(self, threaded_sessions, status, covered):
        with threaded_sessions() as session:
            session.add(Job(kind="library.index", payload={}, status=status))
            session.commit()

        assert live.queue_index_on_connect(threaded_sessions) is covered

        assert len(queued(threaded_sessions)) == 1
