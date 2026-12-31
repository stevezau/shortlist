"""The durable job queue: claim, retry, recover, and stay out of a run's way.

Every maintenance action used to be a fire-and-forget executor call — no record, no retry, nowhere
an operator would see it fail. A disable cleanup lost to a Plex outage was never retried by anything,
because no run revisits a disabled user, so those rows stayed on Plex for ever.
"""

from __future__ import annotations

import asyncio
import inspect
import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import EngineConfig, RowSpec, RunReport, ShelfRecord
from shortlist.engine.plex.delivery import row_marker
from shortlist.server.db.models import Event, Job, User
from shortlist.server.services import job_catalog, jobs, write_audit
from shortlist.server.services.themes.season_catalogue import load_catalogue
from shortlist.server.settings_store import SettingsStore
from tests.plex_doubles import placement
from tests.write_events import announce

pytestmark = pytest.mark.usefixtures("isolate_handlers")


@pytest.fixture
def state(app_sessions):
    """Minimal app.state: the queue only needs sessions and (optionally) a run_service."""
    return SimpleNamespace(sessions=app_sessions, run_service=None)


PLEXTV_DOWN = "could not read the plex.tv user list: RuntimeError: plex.tv 503"


def _report(**overrides) -> RunReport:
    """What a stubbed `pipeline.run` hands back: the real report, with only the fields a test is about."""
    return RunReport(started_at=datetime.now(UTC), **overrides)


def drain(state) -> int:
    """`run_pending` is async; these tests are sync, so drive one full drain per call."""
    return asyncio.run(jobs.run_pending(state))


@pytest.fixture
def sessions_state_with_cap(app_sessions):
    """An app.state whose `jobs.max_parallel_readonly` is pinned to 1."""
    from shortlist.server.settings_store import SettingsStore

    with app_sessions() as session:
        SettingsStore(session).set("jobs.max_parallel_readonly", 1)
    return SimpleNamespace(sessions=app_sessions, run_service=None)


@pytest.fixture
def engine_run(monkeypatch) -> Callable[[Callable], None]:
    """Stands a fake in for `pipeline.run`."""
    return lambda fake: monkeypatch.setattr("shortlist.engine.pipeline.run", fake)


def _job(app_sessions, job_id: int) -> Job:
    with app_sessions() as session:
        return session.get(Job, job_id)


class TestEnqueue:
    def test_an_unknown_kind_is_refused_at_enqueue_time(self, app_sessions):
        """Better to fail at the call site than to queue something nothing can ever run."""
        with pytest.raises(ValueError, match="unknown job kind"):
            jobs.enqueue(app_sessions, "does.not.exist")

    def test_a_queued_job_runs_and_records_its_result(self, state, app_sessions):
        jobs.handler("t.ok")(lambda st, payload: {"detail": f"did {payload['what']}"})
        job_id = jobs.enqueue(app_sessions, "t.ok", {"what": "the thing"})

        assert drain(state) == 1

        job = _job(app_sessions, job_id)
        assert job.status == "done"
        assert job.detail == "did the thing"
        assert job.finished_at is not None


class TestRetry:
    def test_a_failure_goes_back_to_queued_while_attempts_remain(self, state, app_sessions):
        jobs.handler("t.flaky")(lambda st, payload: (_ for _ in ()).throw(RuntimeError("Plex is down")))
        job_id = jobs.enqueue(app_sessions, "t.flaky")

        drain(state)

        job = _job(app_sessions, job_id)
        assert job.status == "queued"  # will be retried
        assert job.attempts == 1
        assert "Plex is down" in job.error

    def test_it_gives_up_after_max_attempts_and_raises_a_notification(self, state, app_sessions):
        """A job that silently stops retrying is the old bug in a new hat — the operator must be told."""
        jobs.handler("t.doomed")(lambda st, payload: (_ for _ in ()).throw(RuntimeError("nope")))
        job_id = jobs.enqueue(app_sessions, "t.doomed", max_attempts=1)

        drain(state)

        assert _job(app_sessions, job_id).status == "failed"
        with app_sessions() as session:
            assert session.query(Event).filter_by(scope="job.failed").count() == 1

    def test_a_failed_job_backs_off_instead_of_hammering_a_sick_server(self, state, app_sessions):
        jobs.handler("t.flaky")(lambda st, payload: (_ for _ in ()).throw(RuntimeError("boom")))
        jobs.enqueue(app_sessions, "t.flaky")

        assert drain(state) == 1
        assert drain(state) == 0  # still inside the backoff window

    def test_every_failed_attempt_keeps_its_own_error_when_the_job_is_retried(self, state, app_sessions, monkeypatch):
        """`jobs.error` holds only the LATEST attempt, so a retried job's first failure was lost for
        good — production job 8150's was. Each attempt that goes back on the queue leaves its own
        event, and the final one is the `job.failed` event it always was."""
        monkeypatch.setattr(jobs, "_BACKOFF_S", (0,))
        errors = iter(["Plex is down", "plex.tv said 429"])

        def flaky(st, payload):
            raise RuntimeError(next(errors))

        jobs.handler("t.flaky")(flaky)
        job_id = jobs.enqueue(app_sessions, "t.flaky", max_attempts=2)

        drain(state)
        drain(state)

        assert _job(app_sessions, job_id).status == "failed"
        with app_sessions() as session:
            retried = session.query(Event).filter_by(scope="job.attempt_failed").one()
            gave_up = session.query(Event).filter_by(scope="job.failed").one()
        # Warning, not error: the bell counts error events, and a retry is not news.
        assert retried.level == "warning"
        assert retried.message == {
            "job_id": job_id,
            "kind": "t.flaky",
            "error": "RuntimeError: Plex is down",
            "attempts": 1,
            "max_attempts": 2,
        }
        assert gave_up.message["error"] == "RuntimeError: plex.tv said 429"
        assert gave_up.message["attempts"] == 2

    def test_a_job_that_succeeds_on_a_retry_drops_its_earlier_error(self, state, app_sessions, monkeypatch):
        """Every consumer reads a non-null `error` as a failure; the first attempt's text survives in
        its `job.attempt_failed` event, so the column carries nothing a done job should show."""
        monkeypatch.setattr(jobs, "_BACKOFF_S", (0,))
        outcomes = iter([RuntimeError("Plex is down"), None])

        def flaky_then_fine(st, payload):
            outcome = next(outcomes)
            if outcome:
                raise outcome
            return {}

        jobs.handler("t.flaky")(flaky_then_fine)
        job_id = jobs.enqueue(app_sessions, "t.flaky", max_attempts=2)

        drain(state)
        drain(state)

        job = _job(app_sessions, job_id)
        assert job.status == "done"
        assert job.error is None
        with app_sessions() as session:
            retried = session.query(Event).filter_by(scope="job.attempt_failed").one()
        assert retried.message["error"] == "RuntimeError: Plex is down"

    def test_a_job_that_fails_its_final_attempt_keeps_its_error(self, state, app_sessions):
        jobs.handler("t.doomed")(lambda st, payload: (_ for _ in ()).throw(RuntimeError("nope")))
        job_id = jobs.enqueue(app_sessions, "t.doomed", max_attempts=1)

        drain(state)

        job = _job(app_sessions, job_id)
        assert job.status == "failed"
        assert job.error == "RuntimeError: nope"

    def test_a_retried_attempts_error_is_stored_redacted(self, state, app_sessions):
        """The same redacted text `jobs.error` gets — a Plex error can carry a tokened URL (rule 9)."""
        jobs.handler("t.flaky")(
            lambda st, payload: (_ for _ in ()).throw(
                RuntimeError("GET http://pms:32400/library/sections?X-Plex-Token=abc123secretXYZ failed")
            )
        )
        jobs.enqueue(app_sessions, "t.flaky")

        drain(state)

        with app_sessions() as session:
            retried = session.query(Event).filter_by(scope="job.attempt_failed").one()
        assert "abc123secretXYZ" not in retried.message["error"]
        assert "X-Plex-Token=REDACTED" in retried.message["error"]


class TestRecovery:
    def test_a_job_abandoned_by_a_dead_process_is_requeued(self, app_sessions):
        """The whole point of the table: work must survive the process that started it."""
        jobs.handler("t.ok")(lambda st, payload: {})
        job_id = jobs.enqueue(app_sessions, "t.ok")
        with app_sessions() as session:  # simulate a process killed mid-job
            job = session.get(Job, job_id)
            job.status = "running"
            job.started_at = datetime.now(UTC) - jobs.STALE_AFTER - timedelta(minutes=1)
            session.commit()

        assert jobs.recover_stale(app_sessions) == 1
        assert _job(app_sessions, job_id).status == "queued"

    def test_boot_requeues_immediately_without_waiting_out_the_age_test(self, app_sessions):
        """At startup nothing is running in THIS process, so a `running` row is definitionally
        abandoned. Making a restart wait out STALE_AFTER is 30 minutes of doing nothing."""
        jobs.handler("t.ok")(lambda st, payload: {})
        job_id = jobs.enqueue(app_sessions, "t.ok")
        with app_sessions() as session:
            job = session.get(Job, job_id)
            job.status = "running"
            job.started_at = datetime.now(UTC)  # started a moment ago, then the process died
            session.commit()

        assert jobs.recover_stale(app_sessions, boot=True) == 1
        assert _job(app_sessions, job_id).status == "queued"

    def test_a_job_still_genuinely_running_is_left_alone(self, app_sessions):
        """Requeuing a merely-slow job would run it twice."""
        jobs.handler("t.ok")(lambda st, payload: {})
        job_id = jobs.enqueue(app_sessions, "t.ok")
        with app_sessions() as session:
            job = session.get(Job, job_id)
            job.status = "running"
            job.started_at = datetime.now(UTC)
            session.commit()

        assert jobs.recover_stale(app_sessions) == 0
        assert _job(app_sessions, job_id).status == "running"


class TestPlexContention:
    def test_a_kind_the_catalogue_does_not_describe_waits_for_a_run_like_a_writer(self, app_sessions):
        """`t.ok` is in no catalogue entry, so it is assumed to write Plex: the safe default, since a writer
        interleaved with a run could merge a share filter from a roster the run is mid-way through changing."""
        jobs.handler("t.ok")(lambda st, payload: {})
        jobs.enqueue(app_sessions, "t.ok")
        busy = SimpleNamespace(sessions=app_sessions, run_service=SimpleNamespace(is_running=lambda: True))

        assert drain(busy) == 0

    def test_a_cancelled_run_still_counts_as_busy(self, app_sessions):
        """Cancellation is cooperative: the engine stops taking new users, then falls through to the
        privacy merge and promote for everyone already delivered. Treating "cancel requested" as
        "finished" opens the queue inside the exact merge->promote window rule 1 protects."""
        from shortlist.server.services.runs.service import RunService

        jobs.handler("t.ok")(lambda st, payload: {})
        jobs.enqueue(app_sessions, "t.ok")
        service = RunService.__new__(RunService)
        cancel = threading.Event()
        cancel.set()  # cancel requested — but the run is still merging filters and promoting
        service._cancels = {7: cancel}
        cancelling = SimpleNamespace(sessions=app_sessions, run_service=service)

        assert drain(cancelling) == 0

    def test_the_job_runs_once_the_run_finishes(self, app_sessions):
        jobs.handler("t.ok")(lambda st, payload: {})
        jobs.enqueue(app_sessions, "t.ok")
        idle = SimpleNamespace(sessions=app_sessions, run_service=SimpleNamespace(is_running=lambda: False))

        assert drain(idle) == 1


class TestAJobQueuedDuringADrainStillRuns:
    def test_a_job_queued_while_the_drain_finishes_runs_without_waiting_for_the_tick(self, state):
        """A drain that finds another drain running returns at once. The running one had already
        finished claiming, so without a second pass the new job waited for the scheduler tick, and
        for ever in a test that pauses the scheduler."""
        started, release = threading.Event(), threading.Event()

        @jobs.handler("t.slow")
        def slow(st, payload) -> dict:
            started.set()
            release.wait(10)
            return {}

        jobs.handler("t.late")(lambda st, payload: {})
        jobs.enqueue(state.sessions, "t.slow")

        async def scenario() -> int:
            first = asyncio.create_task(jobs.run_pending(state))
            try:
                assert await asyncio.to_thread(started.wait, 5)
                late = jobs.enqueue(state.sessions, "t.late")
                assert await jobs.run_pending(state) == 0  # the drain is busy, so this caller leaves at once
            finally:
                release.set()
            await asyncio.wait_for(first, timeout=10)
            # The extra pass runs in its own task, so the caller above did not wait for it.
            await asyncio.wait_for(asyncio.gather(*jobs._drain_lifecycle(state).tasks), timeout=10)
            await jobs.shutdown_background(state)
            return late

        late = asyncio.run(scenario())

        assert _job(state.sessions, late).status == "done"

    @pytest.mark.parametrize("kind", ["library.index", "library.update", "trailers.choose"])
    def test_a_request_leaves_a_slow_read_for_its_own_tick(self, state, kind):
        jobs._HANDLERS[kind] = lambda st, payload: {}
        jobs._HANDLERS["backup.take"] = lambda st, payload: {}
        read, other = jobs.enqueue(state.sessions, kind), jobs.enqueue(state.sessions, "backup.take")

        asyncio.run(jobs.drain_now(state, "a row was edited"))
        assert (_job(state.sessions, read).status, _job(state.sessions, other).status) == ("queued", "done")

        drain(state)
        assert _job(state.sessions, read).status == "done"

    @pytest.mark.parametrize("background", [False, True])
    @pytest.mark.parametrize(("kind", "says"), [("library.index", "{'full': True}"), ("trailers.choose", "{}")])
    def test_a_slow_read_started_by_hand_runs_at_once(self, state, kind, says, background):
        jobs._HANDLERS[kind] = lambda st, payload: {"detail": str(payload)}

        async def start() -> int:
            report = await jobs.run_now(state, kind, background=background)
            if not background:
                assert report.status == "done"
            await asyncio.wait_for(asyncio.gather(*jobs._drain_lifecycle(state).tasks), timeout=10)
            await jobs.shutdown_background(state)
            return report.id

        job = _job(state.sessions, asyncio.run(start()))
        assert (job.status, job.detail) == ("done", says)

    def test_a_library_read_that_cannot_start_is_reported_as_still_queued(self, state, monkeypatch):
        async def locked(state, kind):
            raise OperationalError("BEGIN IMMEDIATE", {}, Exception("database is locked"))

        monkeypatch.setattr(jobs, "drain_kind", locked)

        report = asyncio.run(jobs.run_now(state, "library.index"))

        assert report.status == "queued"

    @pytest.mark.parametrize("kind", ["library.index", "trailers.choose"])
    def test_other_reads_do_not_wait_for_a_slow_read_when_only_one_may_run(
        self, app_sessions, sessions_state_with_cap, kind
    ):
        started, release = threading.Event(), threading.Event()

        def read(st, payload) -> dict:
            started.set()
            release.wait(10)
            return {}

        jobs._HANDLERS[kind] = read
        jobs._HANDLERS["backup.take"] = lambda st, payload: {}
        jobs.enqueue(app_sessions, kind)

        async def scenario() -> int:
            reading = asyncio.create_task(jobs.drain_kind(sessions_state_with_cap, kind))
            try:
                assert await asyncio.to_thread(started.wait, 5)
                backup = jobs.enqueue(app_sessions, "backup.take")
                await asyncio.wait_for(jobs.drain_now(sessions_state_with_cap, "a setting changed"), timeout=5)
                assert _job(app_sessions, backup).status == "done"
            finally:
                release.set()
            await asyncio.wait_for(reading, timeout=10)
            return backup

        asyncio.run(scenario())

    def test_a_long_job_holds_up_neither_reads_nor_the_request_that_queued_one(self, state):
        """A writer in progress must not delay a backup or a notification, and a second writer stays queued."""
        started, release = threading.Event(), threading.Event()

        @jobs.handler("t.slow")
        def slow(st, payload) -> dict:
            started.set()
            release.wait(10)
            return {}

        jobs.handler("t.writer")(lambda st, payload: {})
        jobs._HANDLERS["backup.take"] = lambda st, payload: {}
        jobs.enqueue(state.sessions, "t.slow")

        async def scenario() -> tuple[int, int]:
            first = asyncio.create_task(jobs.run_pending(state))
            try:
                assert await asyncio.to_thread(started.wait, 5)
                writer = jobs.enqueue(state.sessions, "t.writer")
                backup = jobs.enqueue(state.sessions, "backup.take")
                assert await asyncio.wait_for(jobs.run_pending(state), timeout=5) == 1
                assert _job(state.sessions, backup).status == "done"
                assert _job(state.sessions, writer).status == "queued"
            finally:
                release.set()
            await asyncio.wait_for(first, timeout=10)
            await asyncio.wait_for(asyncio.gather(*jobs._drain_lifecycle(state).tasks), timeout=10)
            await jobs.shutdown_background(state)
            return writer, backup

        writer, _ = asyncio.run(scenario())

        assert _job(state.sessions, writer).status == "done"

    def test_a_writer_that_drains_from_inside_itself_does_not_wait_for_its_own_turn(self, state):
        """`sync.users` queues a privacy pass and drains while it is still running."""
        queued: list[int] = []

        async def outer(st, payload) -> dict:
            queued.append(jobs.enqueue(st.sessions, "t.inner"))
            await jobs.run_pending(st)
            return {}

        jobs._HANDLERS["t.outer"] = outer
        jobs.handler("t.inner")(lambda st, payload: {})
        jobs.enqueue(state.sessions, "t.outer")

        async def scenario() -> None:
            await asyncio.wait_for(jobs.run_pending(state), timeout=5)
            await asyncio.wait_for(asyncio.gather(*jobs._drain_lifecycle(state).tasks), timeout=5)

        asyncio.run(scenario())

        assert _job(state.sessions, queued[0]).status == "done"

    def test_a_playback_wake_during_a_drain_starts_nothing_else(self, state):
        """A playback event may only run the read-only kind it asked for, so finding the drain busy must not
        turn into a full drain of everything queued behind it."""
        started, release = threading.Event(), threading.Event()

        @jobs.handler("t.slow")
        def slow(st, payload) -> dict:
            started.set()
            release.wait(10)
            return {}

        jobs.handler("t.late")(lambda st, payload: {})
        jobs.enqueue(state.sessions, "t.slow")

        async def scenario() -> int:
            first = asyncio.create_task(jobs.run_pending(state))
            try:
                assert await asyncio.to_thread(started.wait, 5)
                late = jobs.enqueue(state.sessions, "t.late")
                assert not jobs._plex_busy(state)  # so drain_kind reaches the busy drain, not its own run check
                assert await jobs.drain_kind(state, "watch.reconcile") == 0
            finally:
                release.set()
            await asyncio.wait_for(first, timeout=10)
            await jobs.shutdown_background(state)
            return late

        late = asyncio.run(scenario())

        assert _job(state.sessions, late).status == "queued"


class TestAClaimThatFailsPartWayThroughADrain:
    def test_the_jobs_already_started_finish_before_the_error_reaches_the_caller(self, state, monkeypatch):
        def slow(st, payload) -> dict:
            time.sleep(0.2)
            return {}

        jobs._HANDLERS["t.slow"] = slow
        job_id = jobs.enqueue(state.sessions, "t.slow")
        claim, claims = jobs._claim, []

        def claim_once(*args, **kwargs):
            claims.append(1)
            if len(claims) > 1:
                raise RuntimeError("database is locked")
            return claim(*args, **kwargs)

        monkeypatch.setattr(jobs, "_claim", claim_once)

        async def scenario() -> str:
            with pytest.raises(RuntimeError, match="database is locked"):
                await jobs.run_pending(state)
            return _job(state.sessions, job_id).status

        assert asyncio.run(scenario()) == "done"


class TestShutdown:
    def test_a_drain_that_has_just_finished_does_not_hang_shutdown(self):
        """A task that finished in the same loop step as shutdown began is done, but its tracking callback has not
        run yet. Python 3.12 completes a gather of done tasks at once, so shutdown never handed the loop back to
        run that callback, and spun for ever: the CI worker hangs in `shutdown_background` (2026-12-14)."""
        state = SimpleNamespace()

        async def scenario() -> None:
            async def finished_drain() -> None:
                return None

            jobs._track_drain(jobs._drain_lifecycle(state), asyncio.create_task(finished_drain()))
            await asyncio.sleep(0)  # the task finishes here; its tracking callback is queued behind this step
            await jobs.shutdown_background(state)

        worker = threading.Thread(target=asyncio.run, args=(scenario(),), daemon=True)
        worker.start()
        worker.join(timeout=5)

        assert not worker.is_alive(), "shutdown_background never returned"
        assert not jobs._drain_lifecycle(state).tasks


class TestReaderWriterConcurrency:
    """Read-only jobs run together; anything that writes to Plex does not.

    Share-filter writes are read-modify-write MERGES (plex-safety rule 3). Two running at once both
    read the same "before" and the second silently drops the first's excludes — a row stays visible
    to someone it should be hidden from, with nothing to catch it since the Privacy Check was
    removed. That is what the writer lock exists for, so it is asserted directly rather than inferred
    from a count.
    """

    @staticmethod
    def _tracker():
        """A handler factory recording overlap: max concurrent, and the order they ran."""
        state = {"live": 0, "peak": 0, "order": []}

        def make(name: str, delay: float = 0.05):
            async def handler(st, payload):
                state["live"] += 1
                state["peak"] = max(state["peak"], state["live"])
                state["order"].append(name)
                await asyncio.sleep(delay)
                state["live"] -= 1
                return {}

            return handler

        return state, make

    def test_read_only_jobs_run_at_the_same_time(self, app_sessions, state):
        tracked, make = self._tracker()
        jobs._HANDLERS["sync.history"] = make("history")
        jobs._HANDLERS["backup.take"] = make("backup")
        jobs.enqueue(app_sessions, "sync.history")
        jobs.enqueue(app_sessions, "backup.take")

        assert drain(state) == 2
        assert tracked["peak"] == 2, "read-only jobs should not be queueing behind each other"

    def test_plex_writers_never_overlap(self, app_sessions, state):
        tracked, make = self._tracker()
        jobs._HANDLERS["privacy.sync"] = make("privacy")
        jobs._HANDLERS["sync.check"] = make("check")
        jobs.enqueue(app_sessions, "privacy.sync")
        jobs.enqueue(app_sessions, "sync.check")

        assert drain(state) == 2
        assert tracked["peak"] == 1, "two share-filter merges ran at once — one of them lost its excludes"

    def test_a_reader_and_a_writer_may_overlap(self, app_sessions, state):
        # Only writers contend. Backing up the database while filters merge is harmless.
        tracked, make = self._tracker()
        jobs._HANDLERS["privacy.sync"] = make("privacy")
        jobs._HANDLERS["backup.take"] = make("backup")
        jobs.enqueue(app_sessions, "privacy.sync")
        jobs.enqueue(app_sessions, "backup.take")

        assert drain(state) == 2
        assert tracked["peak"] == 2

    def test_a_run_blocks_writers_but_not_readers(self, app_sessions):
        """The whole queue used to stop for the length of a run, so a server that ran for an hour did
        no maintenance at all in that time."""
        tracked, make = self._tracker()
        jobs._HANDLERS["privacy.sync"] = make("privacy")
        jobs._HANDLERS["backup.take"] = make("backup")
        jobs.enqueue(app_sessions, "privacy.sync")
        jobs.enqueue(app_sessions, "backup.take")
        busy = SimpleNamespace(sessions=app_sessions, run_service=SimpleNamespace(is_running=lambda: True))

        assert drain(busy) == 1
        assert tracked["order"] == ["backup"], "the writer ran while a run held Plex"
        # The writer is untouched and still queued — not failed, not counted as an attempt.
        with app_sessions() as session:
            writer = session.query(Job).filter_by(kind="privacy.sync").one()
            assert writer.status == "queued" and writer.attempts == 0

    def test_history_sync_waits_for_a_run_even_though_it_only_reads(self, app_sessions):
        """The run refreshes history itself and both saturate the same PMS endpoints, so running
        them together is pure waste."""
        tracked, make = self._tracker()
        jobs._HANDLERS["sync.history"] = make("history")
        jobs._HANDLERS["backup.take"] = make("backup")
        jobs.enqueue(app_sessions, "sync.history")
        jobs.enqueue(app_sessions, "backup.take")
        busy = SimpleNamespace(sessions=app_sessions, run_service=SimpleNamespace(is_running=lambda: True))

        assert drain(busy) == 1
        assert tracked["order"] == ["backup"]

    def test_a_writer_stands_down_while_a_run_holds_the_lock(self, app_sessions):
        """The mirror of `test_plex_writers_never_overlap`, and the half that was missing.

        Jobs deferring to runs via `_plex_busy` used to be one-directional: it stopped a job STARTING
        during a run, but a writer already mid-flight kept merging share filters straight through the
        start of one. Runs now hold the same lock, and a writer that finds a run in progress stands
        down rather than queueing behind it — a run holds the lock for its whole duration, so parking
        would hold every other writer behind it.
        """

        async def scenario():
            ran: list[str] = []
            jobs._HANDLERS["privacy.sync"] = lambda st, payload: ran.append("privacy") or {}
            jobs.enqueue(app_sessions, "privacy.sync")
            claimed = jobs._claim(app_sessions)
            assert claimed is not None
            job_id, kind = claimed
            busy = SimpleNamespace(sessions=app_sessions, run_service=SimpleNamespace(is_running=lambda: True))
            async with jobs.plex_writer_lock():  # a run, holding it
                await asyncio.wait_for(jobs._run_writer(busy, app_sessions, job_id, kind), timeout=2)
            return ran

        assert asyncio.run(scenario()) == [], "a writer merged share filters while a run held the lock"
        with app_sessions() as session:
            job = session.query(Job).filter_by(kind="privacy.sync").one()
            # Back on the queue with its attempt returned: losing the race is not a failure.
            assert job.status == "queued" and job.attempts == 0

    def test_a_writer_gives_up_on_the_lock_rather_than_parking_for_ever(self, app_sessions, state, monkeypatch):
        """Bounds the late race: a run can take the lock between a writer's `_plex_busy` check and its
        acquire. Without a cap the writer waits for the run's full duration, holding every other writer
        behind it."""
        monkeypatch.setattr(jobs, "WRITER_LOCK_WAIT_S", 0.2)

        async def scenario():
            ran: list[str] = []
            jobs._HANDLERS["privacy.sync"] = lambda st, payload: ran.append("privacy") or {}
            jobs.enqueue(app_sessions, "privacy.sync")
            claimed = jobs._claim(app_sessions)
            assert claimed is not None
            job_id, kind = claimed
            # Lock held, but nothing reports a run — so only the timeout can rescue this.
            async with jobs.plex_writer_lock():
                await asyncio.wait_for(jobs._run_writer(state, app_sessions, job_id, kind), timeout=5)
            return ran

        assert asyncio.run(scenario()) == []
        with app_sessions() as session:
            job = session.query(Job).filter_by(kind="privacy.sync").one()
            assert job.status == "queued" and job.attempts == 0

    def test_writers_still_run_serially_within_one_drain(self, app_sessions, state):
        """ "Disable everyone" queues one `user.cleanup` per person and drains them inline, so they
        must all run — serially. A writer that refused to wait for another JOB would leave all but the
        first requeued, and the UI would report one person cleaned out of five."""
        tracked, make = self._tracker()
        jobs._HANDLERS["user.cleanup"] = make("cleanup")
        jobs._HANDLERS["privacy.sync"] = make("privacy")
        jobs.enqueue(app_sessions, "user.cleanup", {"slug": "sarah"})
        jobs.enqueue(app_sessions, "privacy.sync")

        assert drain(state) == 2
        assert sorted(tracked["order"]) == ["cleanup", "privacy"], "a writer was left requeued"
        assert tracked["peak"] == 1, "and they still never overlapped"

    def test_a_reader_still_runs_while_a_run_holds_the_writer_lock(self, app_sessions, state):
        """The point of the lock being writer-only: a run must stop share-filter merges, not the
        database backup. Refusing everything for a run's duration is what this change removed."""

        async def scenario():
            done: list[str] = []
            jobs._HANDLERS["backup.take"] = lambda st, payload: done.append("backup") or {}
            jobs.enqueue(app_sessions, "backup.take")
            async with jobs.plex_writer_lock():
                await asyncio.wait_for(jobs.run_pending(state), timeout=5)
            return done

        assert asyncio.run(scenario()) == ["backup"]

    def test_a_writer_that_loses_the_race_keeps_its_attempts(self, app_sessions):
        """A run starting between the claim and the lock is not a failure. Burning one of three
        attempts for it would retire a healthy job after three unlucky nights."""
        started = {"n": 0}

        def racing_is_running():
            # Idle at claim time, busy by the time the writer makes its own check.
            started["n"] += 1
            return started["n"] > 1

        jobs._HANDLERS["privacy.sync"] = lambda st, payload: {}
        jobs.enqueue(app_sessions, "privacy.sync")
        racing = SimpleNamespace(sessions=app_sessions, run_service=SimpleNamespace(is_running=racing_is_running))

        assert drain(racing) == 1, "the job was claimed, so it is the writer that stood down"

        with app_sessions() as session:
            job = session.query(Job).filter_by(kind="privacy.sync").one()
            assert job.status == "queued"
            assert job.attempts == 0, "a lost race must not count against the retry budget"

    def test_a_writer_checks_for_a_run_again_once_it_holds_the_lock(self, app_sessions):
        """A run can be queued while the writer waits for another job to release the lock."""

        async def scenario():
            ran: list[str] = []
            run_queued = {"yes": False}
            jobs._HANDLERS["privacy.sync"] = lambda st, payload: ran.append("privacy") or {}
            jobs.enqueue(app_sessions, "privacy.sync")
            claimed = jobs._claim(app_sessions)
            assert claimed is not None
            job_id, kind = claimed
            state = SimpleNamespace(
                sessions=app_sessions, run_service=SimpleNamespace(is_running=lambda: run_queued["yes"])
            )
            lock = jobs.plex_writer_lock()
            async with lock:
                writer = asyncio.create_task(jobs._run_writer(state, app_sessions, job_id, kind))
                await asyncio.sleep(0.05)  # past the first check, now waiting for the lock
                assert not writer.done()
                run_queued["yes"] = True
            await asyncio.wait_for(writer, timeout=2)
            return ran

        assert asyncio.run(scenario()) == [], "the writer went ahead of a run queued while it waited"
        with app_sessions() as session:
            job = session.query(Job).filter_by(kind="privacy.sync").one()
            assert job.status == "queued" and job.attempts == 0

    def test_the_reader_pool_is_capped(self, app_sessions, sessions_state_with_cap):
        """`jobs.max_parallel_readonly` is the dial for a PMS that objects to the concurrency."""
        tracked, make = self._tracker()
        jobs._HANDLERS["sync.history"] = make("history")
        jobs._HANDLERS["backup.take"] = make("backup")
        jobs.enqueue(app_sessions, "sync.history")
        jobs.enqueue(app_sessions, "backup.take")

        assert drain(sessions_state_with_cap) == 2
        assert tracked["peak"] == 1, "the cap was ignored"


class TestHandlers:
    """The registered job kinds — what a real server actually queues — and what the catalogue says of each.

    Handlers are durable and safe to replay after a crash: the first ones used to be fire-and-forget, so a
    Plex outage at the moment of an edit lost the work with nothing left to revisit it.
    """

    def test_only_safe_kinds_are_triggerable_from_the_ui(self):
        """`user.cleanup`, `user.hide`, `user.restore` and `row.reconcile` all take a target and
        DELETE or hide that target's rows. A generic "run a job" button must never be able to aim
        them — every one of them is queued by the mutation handler that knows the target."""
        for targeted in (
            "user.cleanup",
            "user.hide",
            "user.restore",
            "row.reconcile",
            # Assistant work requires its saved exact operation, target scopes and spend contract.
            "assistant.converge",
            "assistant.run",
            "assistant.request_send",
        ):
            assert targeted not in job_catalog.KINDS, targeted
            assert not job_catalog.BY_KIND[targeted].manual, targeted
        # The manual kinds are all converge-to-desired-state passes that take no target.
        assert set(job_catalog.KINDS) == {
            "sync.check",
            "privacy.sync",
            "sync.users",
            "sync.history",
            "backup.take",
            "library.index",
            "maintenance.prune",
            # Takes no target either: it converges EVERY row onto the surfaces its own day schedule
            # asks for today, so aiming it at anything is meaningless (issue #102).
            "rows.visibility",
            # Takes no target: one pass over every explore row's people (#138).
            "themes.rotate",
            "watchlists.read",
            "email.send",
            "rows.suggest",
            "movie_night.end",
            "trailers.choose",
        }

    def test_the_catalog_describes_every_registered_handler(self):
        """The Jobs page renders straight from CATALOG, so a kind missing from it is a job the
        operator cannot see ran at all — and a CATALOG entry with no handler is a button that 500s."""
        assert set(job_catalog.BY_KIND) == set(jobs._HANDLERS)
        for entry in job_catalog.CATALOG:
            assert entry.label and entry.description, entry.kind
            # A kind no button can start has to say what DOES start it, or its card reads as broken.
            assert entry.manual or entry.trigger, entry.kind

    def test_the_theme_job_is_called_what_the_docs_and_the_web_call_it(self):
        assert job_catalog.BY_KIND["themes.rotate"].label == "Pick new row themes"

    def test_scheduled_kinds_point_at_a_real_scheduler_job_id(self):
        """`schedule_job_id` is how a card finds its next run. The ids are string literals here
        (importing scheduler would be circular), so this is what catches them drifting apart."""
        from shortlist.server import scheduler

        ids = {
            scheduler.WATCH_SYNC_JOB_ID,
            scheduler.USER_SYNC_JOB_ID,
            scheduler.BACKUP_JOB_ID,
            scheduler.PRIVACY_SYNC_JOB_ID,
            scheduler.SYNC_CHECK_JOB_ID,
            scheduler.MAINTENANCE_PRUNE_JOB_ID,
            scheduler.ROW_VISIBILITY_JOB_ID,
            scheduler.THEMES_ROTATE_JOB_ID,
            scheduler.WATCHLISTS_JOB_ID,
            scheduler.ROWS_SUGGEST_JOB_ID,
            scheduler.EMAIL_JOB_ID,
            scheduler.TRAILERS_JOB_ID,
            scheduler.LIBRARY_INDEX_JOB_ID,
        }
        scheduled = {e.schedule_job_id for e in job_catalog.CATALOG if e.schedule_job_id}
        assert scheduled == ids

    def test_every_scheduled_kind_names_the_setting_that_edits_its_cron(self):
        """The Schedule view edits crons by settings key. A kind with a timer but no key would
        render a schedule nobody can change."""
        from shortlist.server.settings_store import DEFAULTS

        for entry in job_catalog.CATALOG:
            if not entry.schedule_job_id:
                continue
            assert entry.schedule_setting, f"{entry.kind} is scheduled but names no settings key"
            assert entry.schedule_setting in DEFAULTS, entry.schedule_setting

    def test_every_kind_declares_whether_it_writes_to_plex(self):
        """The flag that keeps share-filter merges correct.

        A read-modify-write merge running twice at once loses one of the two sets of excludes — the
        bug class the audit in jobs-and-runs-design.md tracks. Adding a kind without thinking about this
        must fail here rather than defaulting quietly.
        """
        readers = {e.kind for e in job_catalog.CATALOG if not e.writes_plex}
        # Pinned by name, not counted: if a kind changes side, that is a decision someone has to
        # make here, in a diff, rather than a number quietly moving.
        # `watch.reconcile` is a reader of Plex and a writer of our OWN database only: it credits
        # picks from playback already recorded locally and never opens a Plex client.
        # `notify.send` touches neither Plex nor plex.tv — it POSTs one message to the owner's own
        # webhook. Classing it a writer would park every alert behind the Plex lock, so the news that
        # a run failed would wait on the very thing that just failed.
        assert readers == {
            "sync.history",
            # Reads Shortlist's database, TMDB and the AI; writes only suggestions.
            "rows.suggest",
            "backup.take",
            # Deletes the row from Shortlist's database; the queued change that follows removes it from Plex.
            "movie_night.end",
            "maintenance.prune",
            # Reads the libraries, writes only Shortlist's own library.db.
            "library.index",
            "library.update",
            # Reads Plex; writes Shortlist's database and, when chosen, asks the download apps.
            "watchlists.read",
            "watch.reconcile",
            # Reads Plex and plex.tv, writes Shortlist's database and sends mail.
            "email.send",
            "email.requests",
            # Asks the AI for titles and saves them; `trailers.prepare` makes the clips.
            "trailers.choose",
            # Decides which rows a finished playback owes a refresh; a run does the writing.
            "rows.watch_refresh",
            # Starts a run for the people a title arrived for; the run does the writing.
            "rows.watchlist",
            "notify.send",
            # Reads the libraries, writes only Shortlist's own database (#138).
            "themes.rotate",
            # Reads TMDB, writes only the request cards in Shortlist's own database (#303).
            "requests.card_text",
            # RunService owns the run's Plex lock; the other two never write Plex.
            "assistant.run",
            "assistant.request_send",
        }
        writers = {e.kind for e in job_catalog.CATALOG if e.writes_plex}
        assert "privacy.sync" in writers and "sync.check" in writers
        assert {"user.cleanup", "user.hide", "user.restore", "row.reconcile"} <= writers

    def test_sync_users_is_a_writer_because_it_renames_collections(self):
        """It reads a roster — and then renames Shortlist collections on the PMS in the same handler.

        Classed read-only, that rename could land mid-run. The run matches collections by rendered
        TITLE, so a rename during converge can make a live collection look orphaned (converge deletes
        orphans) or make delivery build a second collection beside the renamed one.
        """
        assert job_catalog.BY_KIND["sync.users"].writes_plex is True

    def test_hiding_a_paused_user_takes_every_row_off_every_surface(self, app_sessions):
        """Pause keeps the collection and its label — so everyone else's exclude still matches, and
        unpausing is a re-promote rather than a full LLM rebuild."""
        collection = SimpleNamespace(title="✨ Movies Picked for You")
        plex = SimpleNamespace(
            sections=lambda: ["movies"],
            find_owned_collections=lambda section, label: [collection] if label == "shortlist_sarah" else [],
            demote_all=lambda c: True,
        )
        ctx = SimpleNamespace(plex=plex, config=SimpleNamespace(dry_run=False))
        state = SimpleNamespace(
            sessions=app_sessions, run_service=SimpleNamespace(build_context=lambda dry_run, plex_only=False: ctx)
        )

        result = jobs._HANDLERS["user.hide"](state, {"slug": "sarah"})

        assert result["hidden"] == ["✨ Movies Picked for You"]
        with app_sessions() as session:
            assert session.query(Event).filter_by(scope="user.pause.hide").count() == 1

    def test_hiding_is_idempotent_when_the_rows_are_already_down(self, app_sessions):
        """Converge re-runs nightly over every collection; a no-op must cost reads, not writes."""
        collection = SimpleNamespace(title="✨ Movies Picked for You")
        plex = SimpleNamespace(
            sections=lambda: ["movies"],
            find_owned_collections=lambda section, label: [collection],
            demote_all=lambda c: False,  # already claims nothing
        )
        ctx = SimpleNamespace(plex=plex, config=SimpleNamespace(dry_run=False))
        state = SimpleNamespace(
            sessions=app_sessions, run_service=SimpleNamespace(build_context=lambda dry_run, plex_only=False: ctx)
        )

        assert jobs._HANDLERS["user.hide"](state, {"slug": "sarah"})["hidden"] == []


class TestRestoreAfterUnpause:
    """Un-pausing is the mirror of pausing: the collections were only DEMOTED, so putting them back is
    a re-promote, not a rebuild.

    Leaving it to "the next run" — which is what used to happen — was wrong twice over: a row whose
    schedule is blank has no next run at all, and neither does one while `paused_all` is on. An
    un-paused person could stay invisible indefinitely.
    """

    ROW = RowSpec(
        slug="picked",
        name_template="✨ {library_name} Picked for You",
        size=10,
        # Deliberately NOT the defaults: an assertion against `both/both` would pass with the row's
        # placement ignored entirely, which is what the no-spec fallback does.
        placement="off",  # the OWNER's own copy claims nothing
        placement_friends="library",  # everyone else's is Recommended-only, never Home
    )

    def _state(self, app_sessions, *, promoted: list, merged: list, rows=(), merge_fails=False):
        """A fake Plex + a stub `engine_run` that records the share-filter merge (or fails)."""
        config = EngineConfig(rows=list(rows), rows_defined=bool(rows))
        collection = SimpleNamespace(title="✨ Movies Picked for You" + row_marker(555000100), ratingKey=42)
        plex = SimpleNamespace(
            sections=lambda: [SimpleNamespace(title="Movies", key=1, type="movie")],
            find_owned_collections=lambda section, label: [collection] if label == "shortlist_sarah" else [],
            promote=lambda c, **kw: promoted.append((c.title, kw)),
        )
        ctx = SimpleNamespace(plex=plex, config=config, write_lock=None, delivered_seasons={}, previous_recipes={})

        def fake_engine_run(_ctx, users, **_):
            merged.append(users)
            # Shaped like the REAL return. `pipeline.run` never raises on a privacy failure — it
            # reports one on the returned report — and this stub used to raise, which is the same
            # false premise that let `user.restore` promote a row nobody's filter was hiding.
            return _report(error=PLEXTV_DOWN if merge_fails else None)

        self._engine_run(fake_engine_run)
        return SimpleNamespace(
            sessions=app_sessions, run_service=SimpleNamespace(build_context=lambda dry_run, plex_only=False: ctx)
        )

    @pytest.fixture(autouse=True)
    def _hold_engine_run(self, engine_run):
        self._engine_run = engine_run

    def _add_user(self, app_sessions, **overrides):
        from shortlist.server.db.models import User

        with app_sessions() as session:
            session.add(
                User(
                    plex_account_id=555000100,
                    username="sarah",
                    slug="sarah",
                    user_type=overrides.pop("user_type", "shared"),
                    **{"enabled": True, "prefs": {}, **overrides},
                )
            )
            session.commit()

    def test_the_share_filters_are_merged_before_anything_is_promoted(self, app_sessions):
        """plex-safety rule 1, outside a run. This used to be two queued jobs relying on the queue
        being FIFO — but `_claim` steps over a job whose retry backoff has not elapsed, so a filter
        pass that failed against a 503 plex.tv was skipped and the promotion behind it landed anyway."""
        calls: list = []  # one list for both, so their order shows
        self._add_user(app_sessions)

        jobs._HANDLERS["user.restore"](self._state(app_sessions, promoted=calls, merged=calls), {"slug": "sarah"})

        assert calls[0] == [], "engine_run(ctx, []) merges every filter and builds nothing, before anything else"
        assert [title for title, _kwargs in calls[1:]] == ["✨ Movies Picked for You" + row_marker(555000100)]

    def test_rows_a_restart_left_hidden_are_shown_only_after_the_merge(self, app_sessions):
        calls: list = []  # one list for both, so their order shows
        self._add_user(app_sessions)

        jobs._HANDLERS["run.promote"](self._state(app_sessions, promoted=calls, merged=calls), {"slugs": ["sarah"]})

        assert calls[0] == []
        assert [title for title, _kwargs in calls[1:]] == ["✨ Movies Picked for You" + row_marker(555000100)]

    def test_rows_a_restart_left_hidden_stay_hidden_when_the_merge_fails(self, app_sessions):
        promoted: list = []
        self._add_user(app_sessions)
        state = self._state(app_sessions, promoted=promoted, merged=[], merge_fails=True)

        with pytest.raises(RuntimeError, match="503"):
            jobs._HANDLERS["run.promote"](state, {"slugs": ["sarah"]})

        assert promoted == []

    def test_a_person_paused_since_the_restart_is_not_shown_their_rows(self, app_sessions):
        calls: list = []
        self._add_user(app_sessions, prefs={"paused": True})

        jobs._HANDLERS["run.promote"](self._state(app_sessions, promoted=calls, merged=calls), {"slugs": ["sarah"]})

        assert calls == []

    PAYLOADS = (("run.promote", {"slugs": ["sarah"]}), ("user.restore", {"slug": "sarah"}))

    def _record_delivery(self, app_sessions, row_slug: str) -> None:
        from shortlist.server.db.models import Delivery

        with app_sessions() as session:
            session.add(Delivery(collection_slug=row_slug, user_slug="sarah", library_key="1", rating_key=42))
            session.commit()

    @pytest.mark.parametrize(("kind", "payload"), PAYLOADS)
    def test_a_row_the_person_muted_is_not_shown_while_its_removal_waits(self, app_sessions, kind, payload):
        from shortlist.server.db.models import Collection, CollectionUserOverride, User

        promoted: list = []
        self._add_user(app_sessions)
        with app_sessions() as session:
            row = session.query(Collection).filter_by(slug="picked").one_or_none()
            if row is None:
                row = Collection(slug="picked", name="Picked")
                session.add(row)
                session.flush()
            user = session.query(User).filter_by(slug="sarah").one()
            session.add(CollectionUserOverride(collection_id=row.id, user_id=user.id, muted=True))
            session.commit()
        self._record_delivery(app_sessions, "picked")

        jobs._HANDLERS[kind](self._state(app_sessions, promoted=promoted, merged=[], rows=[self.ROW]), payload)

        assert promoted == []

    @pytest.mark.parametrize("title_shared", [False, True], ids=["own-title", "title-another-row-wears"])
    @pytest.mark.parametrize(("kind", "payload"), PAYLOADS)
    def test_a_switched_off_row_is_not_shown_while_its_removal_waits(self, app_sessions, kind, payload, title_shared):
        """A switched-off row is not among the run's rows, so nothing but the ledger names its collection."""
        promoted: list = []
        self._add_user(app_sessions)
        self._record_delivery(app_sessions, "switched-off")
        name = self.ROW.name_template if title_shared else "Something else"
        rows = [RowSpec(slug="other", name_template=name, size=10)]

        jobs._HANDLERS[kind](self._state(app_sessions, promoted=promoted, merged=[], rows=rows), payload)

        assert promoted == []

    def test_a_person_whose_rows_would_not_show_is_recorded_on_the_audit_entry(self, app_sessions):
        from shortlist.server.db.models import Event

        self._add_user(app_sessions)
        state = self._state(app_sessions, promoted=[], merged=[])

        def refuse(_collection, **_):
            raise RuntimeError("Plex said no")

        state.run_service.build_context(dry_run=False).plex.promote = refuse

        with pytest.raises(RuntimeError, match="sarah"):
            jobs._HANDLERS["run.promote"](state, {"slugs": ["sarah"]})

        with app_sessions() as session:
            [event] = session.query(Event).filter_by(scope="run.promote_after_restart").all()
        assert "sarah" in event.message["error"]
        assert event.level == "warning"

    def test_a_failed_filter_merge_promotes_nothing_at_all(self, app_sessions):
        """The whole point of doing the merge in this handler: if it cannot be proven private, the row
        stays down and the JOB fails, so the queue retries the pair together."""
        promoted: list = []
        merged: list = []
        self._add_user(app_sessions)
        state = self._state(app_sessions, promoted=promoted, merged=merged, merge_fails=True)

        with pytest.raises(RuntimeError, match="503"):
            jobs._HANDLERS["user.restore"](state, {"slug": "sarah"})

        assert promoted == []

    def test_one_account_refusing_its_filter_stops_the_promotion_for_everyone(self, app_sessions):
        """The likelier real shape, and the one the old stub could not produce.

        A privacy failure is reported on the RETURNED report, not raised — `_privacy_sync_phase`
        appends to `promotion_blockers` and `run()` returns normally. This handler discarded that
        return, so a plex.tv 503 for ONE account still promoted the row onto shared Home with nothing
        hiding it from the others. That is the leak direction, on the one job whose purpose is making
        something more visible.
        """
        promoted: list = []
        merged: list = []
        self._add_user(app_sessions)
        state = self._state(app_sessions, promoted=promoted, merged=merged)
        self._engine_run(lambda ctx, users, **_: _report(promotion_blockers=["dave (plex account 300): plex.tv 503"]))

        with pytest.raises(RuntimeError, match="dave"):
            jobs._HANDLERS["user.restore"](state, {"slug": "sarah"})

        assert promoted == [], "nothing may be promoted while any account's excludes are unwritten"

    def test_privacy_sync_leaves_the_recommended_shelf_order_alone(self, app_sessions):
        """Who can SEE a row is this job's business; where it SITS on the shelf is the nightly run's.

        `rows.visibility` already says so of itself and turns ordering off; this handler was missed.
        It is on a `*/30 * * * *` cron AND fires on every who-sees-what change, so it ran the whole
        placement phase 48 times a day on top of the run — ~7,000 hub-move requests a day against a
        real Plex (2026-09-08) for a position that only changes when a row is built.
        """
        seen: list[bool] = []
        state = self._state(app_sessions, promoted=[], merged=[])

        def fake_run(ctx, users, **_):
            seen.append(ctx.config.manage_shelf_order)
            return _report()

        self._engine_run(fake_run)

        jobs._HANDLERS["privacy.sync"](state, {"reason": "someone left a shared row"})

        assert seen == [False], "the privacy pass must not reorder the shelf"

    def test_privacy_sync_says_when_it_switched_an_owners_restriction_back_on(self, app_sessions):
        """This job persists no run, so if it is the pass that repairs a #116 filter, its detail line is
        the only place the owner is told an account's own Plex restriction applies again."""
        state = self._state(app_sessions, promoted=[], merged=[])
        self._engine_run(
            lambda ctx, users, **_: _report(
                restrictions_restored={201: "sarah"},
                unreadable_filters={
                    3: {"username": "mike", "found": "their Plex restriction uses the label 'Kids & Family'"}
                },
            )
        )

        result = jobs._HANDLERS["privacy.sync"](state, {"reason": "someone left a shared row"})

        assert "sarah" in result["detail"]
        assert "restriction" in result["detail"]
        with app_sessions() as session:
            from shortlist.server.db.models import Event

            restored = session.query(Event).filter_by(scope="privacy.restriction_restored").all()
            assert [e.message["username"] for e in restored] == ["sarah"], "the bell reads this, not the detail"
        assert "mike" in result["detail"], "an account nothing can hide must reach the Jobs page too"

    def test_user_restore_leaves_the_recommended_shelf_order_alone(self, app_sessions):
        """Un-pausing one person ran the WHOLE placement phase and audited none of it.

        This handler never calls `_audit_hub_orderings`, so every hub it moved on Plex was a write
        with no events row (plex-safety rule 10) — and its own docstring said it only merged filters.
        Restoring someone's rows is about who can see them, not where they sit; the nightly run owns
        the order, as `privacy.sync` and `rows.visibility` already say of themselves.
        """
        seen: list[bool] = []
        self._add_user(app_sessions)
        state = self._state(app_sessions, promoted=[], merged=[])

        def fake_run(ctx, users, **_):
            seen.append(ctx.config.manage_shelf_order)
            return _report()

        self._engine_run(fake_run)

        jobs._HANDLERS["user.restore"](state, {"slug": "sarah"})

        assert seen == [False], "restoring a user must not reorder the shelf"

    def test_a_failed_pass_names_the_blocked_account_even_when_verification_also_failed(self, app_sessions):
        """Round-9 audit: the read-back now runs after an earlier failure, and its `report.error` hid the
        named blocker — the account the owner actually has to go and fix."""
        state = self._state(app_sessions, promoted=[], merged=[])
        self._engine_run(
            lambda ctx, users, **_: _report(
                error="could not verify filters: RuntimeError",
                promotion_blockers=["kid (plex account 500): plex.tv 422"],
            )
        )

        with pytest.raises(RuntimeError) as raised:
            jobs._HANDLERS["privacy.sync"](state, {"reason": "test"})

        assert "could not verify filters" in str(raised.value)
        assert "kid (plex account 500)" in str(raised.value)

    def test_privacy_sync_does_not_report_success_when_no_filter_was_written(self, app_sessions):
        """It read only `swept_rows`/`converged` and returned a result dict, so `_finish` marked the
        job `done` — "Share filters merged for every account" — and retired an owed HIDE from the
        durable queue. Nothing retried it, and the Jobs page said it had worked."""
        state = self._state(app_sessions, promoted=[], merged=[])
        self._engine_run(lambda ctx, users, **_: _report(error=PLEXTV_DOWN))

        with pytest.raises(RuntimeError, match=re.escape("plex.tv 503")):
            jobs._HANDLERS["privacy.sync"](state, {"reason": "someone left a shared row"})

    @pytest.mark.parametrize(
        ("user_type", "expected"),
        [
            # The row says: owner sees it nowhere, friends see it on the Recommended shelf only.
            ("owner", {"shared": False, "home": False, "recommended": False}),
            ("shared", {"shared": False, "home": False, "recommended": True}),
            # MANAGED goes with SHARED, never the owner — Plex's own docs: promotedToSharedHome
            # "applies to all shared users, INCLUDING managed users".
            ("managed", {"shared": False, "home": False, "recommended": True}),
        ],
    )
    def test_it_promotes_onto_the_surfaces_the_row_actually_asks_for(self, app_sessions, user_type, expected):
        """Asserted against a REAL RowSpec with a non-default placement. With `rows=[]` the title lookup
        misses and every collection takes `_promote_one`'s no-spec fallback, so an assertion there would
        pass with the row's placement wrong in every field."""
        promoted: list = []
        merged: list = []
        self._add_user(app_sessions, user_type=user_type)

        jobs._HANDLERS["user.restore"](
            self._state(app_sessions, promoted=promoted, merged=merged, rows=[self.ROW]), {"slug": "sarah"}
        )

        assert [kwargs for _title, kwargs in promoted] == [expected]

    def test_a_users_own_row_name_override_still_finds_their_collection(self, app_sessions):
        """`resolve_row_template` puts a user's `row_name_tpl` ABOVE the global template, so a profile
        built without it renders the wrong title here, matches nothing, and drops the row onto the
        fallback's surfaces — which for a `placement=off` row means putting it somewhere the operator
        switched off.

        The DEFAULT row, deliberately: it is the only one with a blank `name_template`, and so the only
        one where the per-user override is consulted at all."""
        promoted: list = []
        merged: list = []
        self._add_user(app_sessions, prefs={"row_name_tpl": "🌟 My Own Picks"})
        default_row = replace(self.ROW, name_template="")
        state = self._state(app_sessions, promoted=promoted, merged=merged, rows=[default_row])
        # Their collection carries the title THEIR template renders to, not the global one.
        ctx = state.run_service.build_context(dry_run=False)
        collection = ctx.plex.find_owned_collections(None, "shortlist_sarah")[0]
        collection.title = "🌟 My Own Picks" + row_marker(555000100)

        jobs._HANDLERS["user.restore"](state, {"slug": "sarah"})

        assert [kwargs for _t, kwargs in promoted] == [{"shared": False, "home": False, "recommended": True}]

    def test_their_collection_is_found_under_the_name_rows_show(self, app_sessions):
        """A profile built with the owner's name for them would render "Sal's Picks" and match nothing."""
        promoted: list = []
        self._add_user(app_sessions)
        row = replace(self.ROW, name_template="{user}'s Picks")
        state = self._state(app_sessions, promoted=promoted, merged=[], rows=[row])
        with app_sessions() as session:
            SettingsStore(session).set("row.user_name", "username")
            session.query(User).filter_by(slug="sarah").one().nickname = "Sal"
            session.commit()
        ctx = state.run_service.build_context(dry_run=False)
        ctx.plex.find_owned_collections(None, "shortlist_sarah")[0].title = "sarah's Picks" + row_marker(555000100)

        jobs._HANDLERS["user.restore"](state, {"slug": "sarah"})

        assert [kwargs for _t, kwargs in promoted] == [{"shared": False, "home": False, "recommended": True}]

    def test_a_top_seed_row_is_placed_from_the_ledger_with_no_run_history_at_all(self, app_sessions):
        """The last gap the ledger closes. A `{top_seed}` title is different every run, so nothing can
        re-render it — and the run breakdown that used to answer "which row is this?" is scoped to one
        run and erased by `DELETE /api/runs`. The ratingKey is the only handle left, and without it the
        row takes `_promote_one`'s no-spec branch: onto its audience's Home, regardless of a placement
        that may say `off`.

        NO run history is set up here, deliberately."""
        from shortlist.server.db.models import Delivery

        promoted: list = []
        merged: list = []
        self._add_user(app_sessions)
        row = replace(self.ROW, name_template="Because you watched {top_seed}")
        state = self._state(app_sessions, promoted=promoted, merged=merged, rows=[row])
        ctx = state.run_service.build_context(dry_run=False)
        ctx.plex.find_owned_collections(None, "shortlist_sarah")[0].title = "Because you watched Dune" + row_marker(
            555000100
        )
        with app_sessions() as session:
            session.add(
                Delivery(collection_slug="picked", user_slug="sarah", library_key="1", rating_key=42, title="whatever")
            )
            session.commit()

        jobs._HANDLERS["user.restore"](state, {"slug": "sarah"})

        # The ROW's placement — off for the owner, Recommended-only for friends, pinned — not the
        # fallback's "show it on their Home".
        assert [kwargs for _t, kwargs in promoted] == [{"shared": False, "home": False, "recommended": True}]

    def test_an_unidentifiable_row_is_left_alone_when_a_row_is_hidden_today(self, app_sessions):
        """Un-pausing someone on a row's day off. A `{top_seed}` collection with no ledger key and no
        recorded title matches no row, and the no-spec fallback would put it on their Home on the very
        day its schedule hides it. `_promote_phase` and `rows.visibility` both leave such a collection
        alone whenever a row is hidden today; the restore has to agree with them."""
        promoted: list = []
        merged: list = []
        self._add_user(app_sessions)
        hidden_today = replace(
            self.ROW, name_template="Because you watched {top_seed}", placement="off", placement_friends="off"
        )
        state = self._state(app_sessions, promoted=promoted, merged=merged, rows=[hidden_today])
        ctx = state.run_service.build_context(dry_run=False)
        ctx.plex.find_owned_collections(None, "shortlist_sarah")[0].title = "Because you watched Dune" + row_marker(
            555000100
        )

        jobs._HANDLERS["user.restore"](state, {"slug": "sarah"})

        assert promoted == []

    def test_an_unidentifiable_row_is_still_shown_when_no_row_is_hidden_today(self, app_sessions):
        """The other cell. With nothing scheduled off, the fallback showing the row is the safe direction:
        leaving it alone would make an un-paused person's row silently stay missing."""
        promoted: list = []
        merged: list = []
        self._add_user(app_sessions)
        # `placement="both"`: `ROW`'s owner copy is `off`, which counts as a row placed nowhere.
        row = replace(self.ROW, name_template="Because you watched {top_seed}", placement="both")
        state = self._state(app_sessions, promoted=promoted, merged=merged, rows=[row])
        ctx = state.run_service.build_context(dry_run=False)
        ctx.plex.find_owned_collections(None, "shortlist_sarah")[0].title = "Because you watched Dune" + row_marker(
            555000100
        )

        jobs._HANDLERS["user.restore"](state, {"slug": "sarah"})

        # The no-spec fallback for a shared account: their own Home, never the owner's shelf.
        assert [kwargs for _t, kwargs in promoted] == [{"shared": True, "home": False, "recommended": False}]

    def test_the_ledger_wins_over_a_stale_recorded_title(self, app_sessions):
        """Both sources can disagree — a title recorded before a rename, against a ratingKey that
        cannot go stale. Identity has to win, or a renamed row is placed by whatever it used to be."""
        from shortlist.server.db.models import Delivery, Run, RunUser, User

        promoted: list = []
        merged: list = []
        self._add_user(app_sessions)
        # Two configured rows, placed differently, and neither template renders to the collection's title.
        ledger_row = replace(self.ROW, name_template="Because you watched {top_seed}")
        title_row = replace(ledger_row, slug="stale", placement="both", placement_friends="both")
        state = self._state(app_sessions, promoted=promoted, merged=merged, rows=[ledger_row, title_row])
        ctx = state.run_service.build_context(dry_run=False)
        ctx.plex.find_owned_collections(None, "shortlist_sarah")[0].title = "Renamed Since" + row_marker(555000100)
        with app_sessions() as session:
            user = session.query(User).filter_by(slug="sarah").one()
            run = Run(trigger="manual", status="ok")
            session.add(run)
            session.flush()
            # The last run recorded this title under one row…
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user.id,
                    status="ok",
                    breakdown=[{"row_slug": "stale", "row_title": "Renamed Since", "library_key": "1"}],
                )
            )
            # …while the ledger says the collection is another row's.
            session.add(
                Delivery(collection_slug="picked", user_slug="sarah", library_key="1", rating_key=42, title="x")
            )
            session.commit()

        jobs._HANDLERS["user.restore"](state, {"slug": "sarah"})

        assert [kwargs for _t, kwargs in promoted] == [{"shared": False, "home": False, "recommended": True}]

    def test_a_top_seed_row_is_placed_from_what_the_last_run_delivered(self, app_sessions):
        """A `{top_seed}` title is different every run, so it cannot be re-rendered from the template.
        The last run's breakdown is the only record of which row a collection belongs to — without it
        the row takes the no-spec fallback and lands on a surface its placement switched off."""
        from shortlist.server.db.models import Run, RunUser, User

        promoted: list = []
        merged: list = []
        self._add_user(app_sessions)
        row = replace(self.ROW, name_template="Because you watched {top_seed}")
        state = self._state(app_sessions, promoted=promoted, merged=merged, rows=[row])
        ctx = state.run_service.build_context(dry_run=False)
        ctx.plex.find_owned_collections(None, "shortlist_sarah")[0].title = "Because you watched Dune" + row_marker(
            555000100
        )
        with app_sessions() as session:
            user = session.query(User).filter_by(slug="sarah").one()
            run = Run(trigger="manual", status="ok")
            session.add(run)
            session.flush()
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user.id,
                    status="ok",
                    # `library_key` as every breakdown since v1.0.0 carries it: a title is only a row's
                    # within one library (issue #121).
                    breakdown=[{"row_slug": "picked", "row_title": "Because you watched Dune", "library_key": "1"}],
                )
            )
            session.commit()

        jobs._HANDLERS["user.restore"](state, {"slug": "sarah"})

        assert [kwargs for _t, kwargs in promoted] == [{"shared": False, "home": False, "recommended": True}]

    def test_a_replayed_job_does_nothing_once_the_user_is_paused_again(self, app_sessions):
        """Jobs are replayed after a crash with no way to know how far they got. This is the one
        handler that makes rows MORE visible, so a stale replay must not un-hide someone the owner
        has since paused."""
        promoted: list = []
        merged: list = []
        self._add_user(app_sessions, prefs={"paused": True})

        result = jobs._HANDLERS["user.restore"](
            self._state(app_sessions, promoted=promoted, merged=merged), {"slug": "sarah"}
        )

        assert promoted == [] and merged == []
        assert "no longer an un-paused user" in result["detail"]

    def test_a_replayed_job_does_nothing_once_the_user_is_disabled(self, app_sessions):
        promoted: list = []
        merged: list = []
        self._add_user(app_sessions, enabled=False)

        jobs._HANDLERS["user.restore"](self._state(app_sessions, promoted=promoted, merged=merged), {"slug": "sarah"})

        assert promoted == []

    def test_a_user_deleted_since_the_job_was_queued_is_not_an_error(self, app_sessions):
        """A failed handler is retried three times and then raises a notification. "The user is gone"
        is a correct outcome, not a failure to escalate."""
        promoted: list = []
        merged: list = []

        result = jobs._HANDLERS["user.restore"](
            self._state(app_sessions, promoted=promoted, merged=merged), {"slug": "ghost"}
        )

        assert promoted == [] and result["restored"] == []


class TestSafeMode:
    """`SHORTLIST_DRY_RUN=1` must make EVERY Plex write a preview (plex-safety rule 8).

    `build_context` ORs the env flag into `ctx.config.dry_run`, so a handler passing `dry_run=False`
    still gets a dry-run context — but neither `PlexClient.promote` nor `demote_all` has a dry-run
    branch of its own, so the guard has to be at the call site. `_promote_phase` had one and
    `promote_user_rows` did not, which stayed invisible until `user.restore` became a second caller:
    un-pausing someone previewed the hiding and performed the showing.
    """

    def _ctx(self, *, wrote: list):
        collection = SimpleNamespace(title="✨ Movies Picked for You" + row_marker(555000100), ratingKey=42)
        plex = SimpleNamespace(
            sections=lambda: [SimpleNamespace(title="Movies", key=1, type="movie")],
            find_owned_collections=lambda section, label: [collection] if label == "shortlist_sarah" else [],
            promote=lambda c, **kw: wrote.append(("promote", kw)),
            demote_all=lambda c, **kw: wrote.append(("demote", kw)) or True,
            claims_any_surface=lambda c: True,
        )
        return SimpleNamespace(
            plex=plex, config=EngineConfig(dry_run=True), write_lock=None, delivered_seasons={}, previous_recipes={}
        )

    def _state(self, app_sessions, ctx):
        return SimpleNamespace(
            sessions=app_sessions, run_service=SimpleNamespace(build_context=lambda dry_run, plex_only=False: ctx)
        )

    def _add_sarah(self, app_sessions, **overrides):
        from shortlist.server.db.models import User

        with app_sessions() as session:
            session.add(
                User(
                    plex_account_id=555000100,
                    username="sarah",
                    slug="sarah",
                    user_type="shared",
                    **{"enabled": True, "prefs": {}, **overrides},
                )
            )
            session.commit()

    def test_restoring_an_un_paused_user_promotes_nothing(self, app_sessions, monkeypatch):
        wrote: list = []
        self._add_sarah(app_sessions)
        import shortlist.engine.pipeline as pipeline_mod

        # A clean report — the real shape. `run()` returns one; it does not return None.
        monkeypatch.setattr(
            pipeline_mod,
            "run",
            lambda ctx, users, **_: _report(),
        )

        result = jobs._HANDLERS["user.restore"](self._state(app_sessions, self._ctx(wrote=wrote)), {"slug": "sarah"})

        assert wrote == []
        assert result["dry_run"] is True
        assert result["restored"] == [42]
        assert result["detail"] == "Would put 1 row back for sarah"

    def test_hiding_a_paused_user_writes_nothing_but_still_reports_the_plan(self, app_sessions):
        """A preview has to say what WOULD change, or an operator cannot tell "nothing to do" from
        "safe mode swallowed it"."""
        wrote: list = []
        self._add_sarah(app_sessions)

        result = jobs._HANDLERS["user.hide"](self._state(app_sessions, self._ctx(wrote=wrote)), {"slug": "sarah"})

        assert wrote == []
        assert len(result["hidden"]) == 1 and result["dry_run"] is True
        assert result["detail"].startswith("Would hide")


class TestCleanupForgetsTheLedger:
    """Disabling someone removes their WHOLE label from Plex in one go — which the per-row
    `_forget_deliveries` never sees, because it is scoped to a row.

    Left alone, the ledger keeps pointing at ratingKeys that no longer exist. Not a correctness
    problem (a removal still has to find the collection under one of OUR labels first, so a stale key
    cannot reach anything) but it grows for ever and makes the audit lie. Found by running a disable
    against a real PMS, not by these tests — which is why this one exists.
    """

    def _state(self, app_sessions, *, removed: list[str]):
        plex = SimpleNamespace(
            sections=lambda: [SimpleNamespace(title="Movies", key=1, type="movie")],
            find_owned_collections=lambda section, label: (
                [SimpleNamespace(title=t, ratingKey=i) for i, t in enumerate(removed, start=900)]
                if label == "shortlist_sarah"
                else []
            ),
            delete_owned_collection=lambda c: None,
        )

        def build_context(dry_run, plex_only=False):
            # The stub reproduces the chokepoint, because that is where safe mode is applied: the
            # handler no longer calls `force_dry_run()` itself, so a context that ignored the flag
            # would make this test pass for a handler that had stopped honouring it.
            from shortlist.server.safe_mode import force_dry_run

            return SimpleNamespace(
                plex=plex,
                config=EngineConfig(dry_run=force_dry_run() or dry_run),
                write_lock=None,
                delivered_seasons={},
                previous_recipes={},
            )

        return SimpleNamespace(sessions=app_sessions, run_service=SimpleNamespace(build_context=build_context))

    def _ledger(self, app_sessions) -> list[tuple]:
        from shortlist.server.db.models import Delivery

        with app_sessions() as session:
            return [(d.user_slug, d.library_key) for d in session.query(Delivery)]

    def _seed(self, app_sessions):
        from shortlist.server.db.models import Delivery

        with app_sessions() as session:
            session.add(Delivery(collection_slug="picked", user_slug="sarah", library_key="1", rating_key=900))
            session.add(Delivery(collection_slug="picked", user_slug="mike", library_key="1", rating_key=901))
            session.commit()

    def test_it_forgets_that_users_rows_and_nobody_elses(self, app_sessions):
        self._seed(app_sessions)

        jobs._HANDLERS["user.cleanup"](self._state(app_sessions, removed=["✨ Picked for You"]), {"slug": "sarah"})

        assert self._ledger(app_sessions) == [("mike", "1")]

    def test_a_dry_run_leaves_the_ledger_alone(self, app_sessions, monkeypatch):
        """A preview removed nothing, so the ledger must still be able to address what it previewed."""
        import shortlist.server.safe_mode as safe_mode

        monkeypatch.setattr(safe_mode, "force_dry_run", lambda: True)
        self._seed(app_sessions)

        jobs._HANDLERS["user.cleanup"](self._state(app_sessions, removed=["✨ Picked for You"]), {"slug": "sarah"})

        assert sorted(self._ledger(app_sessions)) == [("mike", "1"), ("sarah", "1")]

    def test_a_later_library_failing_still_forgets_and_audits_what_was_deleted(self, app_sessions):
        from shortlist.server.db.models import Delivery, Event

        self._seed(app_sessions)
        with app_sessions() as session:
            session.add(Delivery(collection_slug="picked", user_slug="sarah", library_key="2", rating_key=902))
            session.commit()
        state = self._state(app_sessions, removed=["✨ Picked for You"])
        plex = state.run_service.build_context(dry_run=False).plex
        plex.sections = lambda: [SimpleNamespace(title="Movies", key=1), SimpleNamespace(title="TV Shows", key=2)]
        movies_only = plex.find_owned_collections

        def find(section, label):
            if section.key == 2:
                raise RuntimeError("PMS stalled")
            return movies_only(section, label)

        plex.find_owned_collections = find

        with pytest.raises(RuntimeError):
            jobs._HANDLERS["user.cleanup"](state, {"slug": "sarah"})

        assert sorted(self._ledger(app_sessions)) == [("mike", "1"), ("sarah", "2")]
        with app_sessions() as session:
            event = session.query(Event).filter_by(scope="user.disable.cleanup").one()
        assert event.message["removed"] == ["✨ Picked for You"]


class TestStaleSweepDoesNotDuplicate:
    """The periodic sweep exists to reclaim work a DEAD process abandoned. It must not touch work
    this process is still holding."""

    def _job(self, app_sessions, **kw):
        from shortlist.server.db.models import Job

        with app_sessions() as session:
            job = Job(kind="user.cleanup", status="running", payload={}, **kw)
            session.add(job)
            session.commit()
            return job.id

    def test_a_job_waiting_on_the_writer_lock_is_not_requeued(self, app_sessions):
        """`_claim` leaves `started_at` unset until `_execute` stamps it, so a writer waiting up to
        WRITER_LOCK_WAIT_S for the Plex lock sits at running/None. Requeuing that is not recovery,
        it is duplication — the original coroutine is alive and about to run it, and the requeued
        copy gets picked up by the next drain, so one job executes twice against Plex.
        """
        from shortlist.server.db.models import Job
        from shortlist.server.services.jobs import recover_stale

        job_id = self._job(app_sessions, started_at=None, attempts=1)

        assert recover_stale(app_sessions, boot=False) == 0
        with app_sessions() as session:
            assert session.get(Job, job_id).status == "running"

    def test_boot_DOES_reclaim_one_because_no_coroutine_survived_the_restart(self, app_sessions):
        """Same state, opposite meaning: after a restart nothing is holding it."""
        from shortlist.server.db.models import Job
        from shortlist.server.services.jobs import recover_stale

        job_id = self._job(app_sessions, started_at=None, attempts=1)

        assert recover_stale(app_sessions, boot=True) == 1
        with app_sessions() as session:
            assert session.get(Job, job_id).status == "queued"


class TestTheAuditRecordsTheEffectiveDryRun:
    """Under `SHORTLIST_DRY_RUN`, an audit row must never describe a preview as a real write.

    Safe mode is applied by `build_context`, BELOW the handler that asked for a live run — so the
    value a handler asks for and the value that governs the writes are two different things. Three
    handlers audited the one they asked for (`row.reconcile` hardcoded `False` outright), which meant
    that under safe mode the events feed recorded somebody's row as DELETED when nothing had been
    touched. That feed is the whole of rule 10's "what changed on whose server at 03:31".

    The chokepoint here is the REAL one: only the client stack below it is stubbed.
    """

    @pytest.fixture
    def state(self, app_sessions, monkeypatch):

        from shortlist.server.services.runs import service as run_service_mod
        from shortlist.server.services.runs.service import RunService
        from shortlist.server.services.sse import EventBus

        monkeypatch.setattr(run_service_mod, "force_dry_run", lambda: True)  # SHORTLIST_DRY_RUN=1
        service = RunService(app_sessions, EventBus(), None)
        plex = SimpleNamespace(
            sections=lambda: [SimpleNamespace(title="Movies", key=1, type="movie")],
            find_owned_collections=lambda section, label: [],
            claims_any_surface=lambda c: False,
            demote_all=lambda c: False,
        )
        monkeypatch.setattr(
            service._ctx,
            "build_plex_only",
            lambda *, dry_run: SimpleNamespace(plex=plex, config=EngineConfig(dry_run=dry_run)),
        )
        return SimpleNamespace(sessions=app_sessions, run_service=service, secrets=None)

    def _audited(self, app_sessions, scope: str) -> list[bool]:
        with app_sessions() as session:
            return [e.message.get("dry_run") for e in session.query(Event).filter_by(scope=scope)]

    def test_removing_a_disabled_persons_rows(self, state, app_sessions):
        result = jobs._HANDLERS["user.cleanup"](state, {"slug": "sarah", "dry_run": False})

        assert result["dry_run"] is True
        assert self._audited(app_sessions, "user.disable.cleanup") == [True]

    def test_hiding_a_paused_persons_rows(self, state, app_sessions):
        result = jobs._HANDLERS["user.hide"](state, {"slug": "sarah", "dry_run": False})

        assert result["dry_run"] is True
        assert self._audited(app_sessions, "user.pause.hide") == [True]

    def test_reconciling_a_changed_row(self, state, app_sessions):
        """The one that hardcoded `"dry_run": False` into its Event."""
        payload = {"slug": "picked", "build": "per_person", "scope": "collection.disable"}
        result = jobs._HANDLERS["row.reconcile"](state, payload)

        assert result["dry_run"] is True
        assert self._audited(app_sessions, "collection.disable") == [True]
        assert result["detail"].startswith("Would remove")

    def test_no_audit_row_claims_a_timestamp_of_its_own(self, state, app_sessions):
        """`Event.ts` is the column the API sorts and filters on. A second copy in the JSON only ever
        drifts from it, and only some writers ever emitted one — so "when did this happen" was
        answered from a different field depending on who wrote the row."""
        jobs._HANDLERS["user.hide"](state, {"slug": "sarah"})

        with app_sessions() as session:
            event = session.query(Event).filter_by(scope="user.pause.hide").one()
            assert "at" not in event.message
            assert event.ts is not None


class TestRetentionPruning:
    """Retention runs as its own job, in its own transaction.

    It used to run INSIDE the run-persist transaction: a bulk delete that failed there rolled back
    the persist with it, discarding the record of a run that had already written to Plex.
    """

    def _seed_old_run(self, app_sessions, *, age_days: int = 400) -> int:
        from datetime import UTC, datetime, timedelta

        from shortlist.server.db.models import Event as EventRow
        from shortlist.server.db.models import Run

        old = datetime.now(UTC) - timedelta(days=age_days)
        with app_sessions() as session:
            run = Run(trigger="scheduled", status="ok", started_at=old)
            session.add(run)
            session.add(EventRow(scope="run.user", level="info", message={}, ts=old))
            session.commit()
            return run.id

    def test_it_deletes_past_the_retention_window_and_says_what_it_did(self, app_sessions):
        from shortlist.server.db.models import Run
        from shortlist.server.settings_store import SettingsStore

        run_id = self._seed_old_run(app_sessions)
        with app_sessions() as session:
            SettingsStore(session).set("runs.retention", 1)
            SettingsStore(session).set("events.retention", 1)

        result = jobs._HANDLERS["maintenance.prune"](SimpleNamespace(sessions=app_sessions), {})

        assert result["runs"] == 1 and result["events"] == 1
        assert result["detail"] == "Cleared out 1 run and 1 change log entry"
        with app_sessions() as session:
            assert session.get(Run, run_id) is None

    def test_pruning_drops_the_cached_dashboard_report(self, app_sessions):
        from shortlist.server.services import report_cache
        from shortlist.server.settings_store import SettingsStore

        self._seed_old_run(app_sessions)
        with app_sessions() as session:
            SettingsStore(session).set("runs.retention", 1)
            SettingsStore(session).set("events.retention", 1)
        report_cache.store_report("30", {"x": 1})

        jobs._HANDLERS["maintenance.prune"](SimpleNamespace(sessions=app_sessions), {})

        assert report_cache.get_cached_report("30") is None

    def test_watch_history_ages_out_on_the_same_cutoff(self, app_sessions):
        """The two new tables are not tied to a run, so the run prune cannot reach them — and without
        their own sweep they are the only tables here that grow for ever (Plex's own log holds 101,604
        rows over six years on a real server, and we ingest ~100 a day from it).

        An event older than the oldest retained run can never be attributed to anything anyway: the
        delivery it would have been judged against is gone."""
        from shortlist.server.db.models import WatchEvent, WatchSession
        from shortlist.server.settings_store import SettingsStore

        old = datetime.now(UTC) - timedelta(days=400)
        recent = datetime.now(UTC) - timedelta(days=1)
        self._seed_old_run(app_sessions)
        with app_sessions() as session:
            for when, key in ((old, "old"), (recent, "new")):
                session.add(
                    WatchEvent(
                        plex_account_id=99,
                        rating_key=1,
                        media_type="movie",
                        viewed_at=when,
                        source="history",
                        history_key=key,
                    )
                )
                session.add(
                    WatchSession(
                        plex_account_id=99,
                        session_key="1",
                        rating_key=1,
                        media_type="movie",
                        started_at=when,
                        last_seen_at=when,
                        max_offset_ms=1,
                        duration_ms=2,
                    )
                )
            SettingsStore(session).set("runs.retention", 1)
            session.commit()

        jobs._HANDLERS["maintenance.prune"](SimpleNamespace(sessions=app_sessions), {})

        with app_sessions() as session:
            assert [e.history_key for e in session.query(WatchEvent).all()] == ["new"]
            assert session.query(WatchSession).count() == 1, "the 400-day-old session went with it"

    @pytest.mark.parametrize("key", ["runs.retention", "events.retention"])
    def test_a_null_retention_row_does_not_raise(self, app_sessions, key: str):
        """`int(store.get(key))` had no `or 0` guard — and it raised inside the run's persist transaction,
        where the cost of a TypeError was the whole run's record."""
        self._seed_old_run(app_sessions)
        with app_sessions() as session:
            SettingsStore(session).set(key, None)

        result = jobs._HANDLERS["maintenance.prune"](SimpleNamespace(sessions=app_sessions), {})

        assert result[key.split(".")[0]] == 0  # unreadable retention means keep everything


class TestSyncCheckPreviewsWhatItWouldDelete:
    """The sync check's preview has to NAME the collections a real pass would destroy.

    Deleting a collection is the one irreversible thing Shortlist does to a Plex server, and the UI's
    "this will delete N collections … this cannot be undone" callout renders off the `orphans` list
    this handler returns. `may_delete=confirmed and not dry_run` withheld delete authority from the
    preview, so converge filed every orphan under `converged` instead and `orphans` came back empty
    on every preview ever run — the warning could not render, and Fix deleted unannounced.

    A dry run holding that authority cannot delete anything: `ctx.config.dry_run` is True whenever
    `dry_run` is, and converge checks that flag before every delete
    (`test_delivery_sweep.py::TestSweepBrokenRows::test_dry_run_reports_the_deletion_without_making_it`).
    """

    def _state(self, *, forced_dry_run: bool = False, sections: list | None = None):
        # A REAL EngineConfig and a plex client, because the handler now also places rows on the
        # Recommended shelf and reads both. A namespace carrying only `dry_run` was a fake easier
        # than the thing it stood for, and it hid the shelf pass from every test here.
        built: list = []

        def build_context(dry_run: bool, plex_only: bool = False):
            plex = MagicMock()
            plex.sections.return_value = list(sections or [])
            plex.place_rows.return_value = placement(skipped=False, moved=["row"], verified=True)
            ctx = SimpleNamespace(
                config=EngineConfig(
                    dry_run=dry_run or forced_dry_run,
                    rows=[RowSpec(slug="picked", name_template="Picked for You", size=10)],
                    rows_defined=True,
                ),
                plex=plex,
                delivery_sections=[],
                # A ledger entry, because a row with no delivered collection has nothing to place —
                # the handler reports that rather than moving hubs, and a fake without one was
                # asserting against a state no live server is ever in.
                delivered_keys={("sarah", "picked", "1"): 4242},
                write_lock=threading.Lock(),
            )
            built.append(ctx)
            return ctx

        # `sessions` because the handler audits the shelf pass through `write_audit`, which opens one; a mock
        # is enough here, as the tests that care about the audit replace `write_audit` itself.
        return SimpleNamespace(
            run_service=SimpleNamespace(build_context=build_context), contexts=built, sessions=MagicMock()
        )

    def _converge_spy(self, monkeypatch) -> list[bool]:
        """Record the `may_delete` each call is given, and report one orphan when it is allowed."""
        from shortlist.engine import pipeline

        seen: list[bool] = []

        def fake_converge(ctx, promoted, report, *, may_delete=None):
            seen.append(may_delete)
            if may_delete:
                report.orphans_removed = ["shortlist_ghost"]
            else:
                report.converged = ["shortlist_ghost"]

        monkeypatch.setattr(pipeline, "converge_phase", fake_converge)
        return seen

    def test_a_preview_lists_the_orphans_it_would_remove(self, monkeypatch):
        seen = self._converge_spy(monkeypatch)
        state = self._state(sections=[MagicMock(type="movie", key="1", title="Movies")])

        result = jobs._HANDLERS["sync.check"](state, {"dry_run": True})

        assert seen == [True], "a preview must be allowed to REPORT what a real pass would delete"
        assert result["orphans"] == ["shortlist_ghost"]
        # Worded as a warning about the future, not a record of a deletion that happened.
        assert "1 orphaned collection to remove" in result["detail"]
        # "Press Run and it tells you what it would change without touching anything" — the
        # shelf pass is inside that promise too, so it must be asked for as a DRY RUN and worded so.
        ctx = state.contexts[0]
        assert ctx.plex.place_rows.call_args.kwargs["dry_run"] is True
        assert "would reposition rows on the shelf in Movies" in result["detail"]

    def test_it_also_puts_the_rows_back_in_place_on_the_shelf(self, monkeypatch):
        """ "Check and fix rows on Plex" has to fix a row stranded at the bottom of the Recommended shelf.

        That is the literal complaint this button is pressed for, and it did nothing about it: the
        handler only converged. On a big server it was pressed against a shelf holding 14 rows at the bottom
        and reported success without issuing a single move (2026-08-12).
        """
        self._converge_spy(monkeypatch)
        movies = MagicMock(type="movie", key="1", title="Movies")
        state = self._state(sections=[movies])

        result = jobs._HANDLERS["sync.check"](state, {"confirmed": True})

        ctx = state.contexts[0]
        # The library rows live in was named without reading a single item inside it...
        assert [s.title for s in ctx.delivery_sections] == ["Movies"]
        ctx.plex.build_library_index.assert_not_called()
        # ...and the shelf placement really was asked for, not just reported.
        ctx.plex.place_rows.assert_called_once()
        assert ctx.plex.place_rows.call_args.kwargs["dry_run"] is False
        # The arguments the PIPELINE is responsible for computing, not just that a call happened.
        # Only `dry_run` was ever asserted here, so emptying `sequence` — the entire arrangement —
        # broke nothing in this suite (testing rule: "if removing a parameter from the SUT wouldn't
        # break the test, the test isn't covering that parameter").
        kwargs = ctx.plex.place_rows.call_args.kwargs
        assert kwargs["sequence"] == [("top", ""), ("rows", {4242})], (
            "the ledger's one delivered key, with its own position marker"
        )
        assert ctx.plex.place_rows.call_args.args[0] is movies
        assert "repositioned rows on the shelf in Movies" in result["detail"]

    def test_the_audit_records_how_many_hubs_were_repositioned_in_total(self, monkeypatch):
        """`moved` names only OUR rows. A bottom-build writes to the backbone as well, so without the
        total the events feed understates what reached Plex (plex-safety rule 10)."""
        self._converge_spy(monkeypatch)
        state = self._state(sections=[MagicMock(type="movie", key="1", title="Movies")])
        original = state.run_service.build_context

        def build(dry_run: bool, plex_only: bool = False):
            ctx = original(dry_run=dry_run, plex_only=plex_only)
            ctx.plex.place_rows.return_value = placement(
                skipped=False,
                moved=["row"],
                repositioned=94,
                verified=True,
            )
            return ctx

        state.run_service.build_context = build
        written: list = []
        monkeypatch.setattr(write_audit, "add_audit", lambda s, scope, level, **kw: written.append((scope, kw)))

        jobs._HANDLERS["sync.check"](state, {"confirmed": True})

        shelf = [kw for scope, kw in written if scope == "shelf.order"]
        assert shelf and shelf[0]["repositioned"] == 94

    def test_the_shelf_pass_is_audited_even_though_no_run_is_persisted(self, monkeypatch):
        """`runs.persistence` only audits a PERSISTED run, and this handler persists none.

        So without its own audit the `verified: False` record — the one thing that makes a shelf Plex
        refused to reorder visible to anyone — exists only on the path that never needed it
        (plex-safety rule 10).
        """
        self._converge_spy(monkeypatch)
        audits: list[tuple] = []
        monkeypatch.setattr(write_audit, "add_audit", lambda s, scope, level, **f: audits.append((scope, level, f)))
        state = self._state(sections=[MagicMock(type="movie", key="1", title="Movies")])

        jobs._HANDLERS["sync.check"](state, {"confirmed": True})

        shelf = [a for a in audits if a[0] == "shelf.order"]
        assert len(shelf) == 1
        _, level, fields = shelf[0]
        assert level == "info" and fields["verified"] is True and fields["library"] == "Movies"

    def test_an_unverified_shelf_pass_is_audited_as_a_warning(self, monkeypatch):
        """A shelf we asked for and did not get has to reach the operator, not just the log."""
        self._converge_spy(monkeypatch)
        audits: list[tuple] = []
        monkeypatch.setattr(write_audit, "add_audit", lambda s, scope, level, **f: audits.append((scope, level, f)))
        state = self._state(sections=[MagicMock(type="movie", key="1", title="Movies")])

        original = state.run_service.build_context

        def unverified_context(dry_run: bool, plex_only: bool = False):
            ctx = original(dry_run, plex_only)
            ctx.plex.place_rows.return_value = placement(skipped=False, moved=["row"], verified=False)
            return ctx

        state.run_service.build_context = unverified_context
        jobs._HANDLERS["sync.check"](state, {"confirmed": True})

        shelf = [a for a in audits if a[0] == "shelf.order"]
        assert [a[1] for a in shelf] == ["warning"]
        assert shelf[0][2]["verified"] is False

    def test_a_placement_we_could_not_apply_is_audited_under_its_own_scope(self, monkeypatch):
        """Issue #106's second half. A configured placement we cannot honour was a container-log
        warning and nothing else, so the Rows page went on showing a setting that had silently done
        nothing since the night it was saved.

        Its OWN scope, not `shelf.order`: `_shelf_contention` counts repeated MOVES within a bounded
        event budget, and one stale anchor re-reported on every privacy sync has nothing to tell it.
        And no `verified` — nothing was asked of Plex, so that question has no answer here.
        """
        self._converge_spy(monkeypatch)
        audits: list[tuple] = []
        monkeypatch.setattr(write_audit, "add_audit", lambda s, scope, level, **f: audits.append((scope, level, f)))
        state = self._state(sections=[MagicMock(type="movie", key="1", title="Movies")])
        original = state.run_service.build_context

        def unplaceable_context(dry_run: bool, plex_only: bool = False):
            ctx = original(dry_run, plex_only)
            # The real shape: `place_rows` NAMES the anchors it refused, so the audit can report each
            # one on its own. It used to return for the whole library on the first bad anchor.
            ctx.plex.place_rows.return_value = placement(
                anchor="top",
                moved=[],
                repositioned=0,
                skipped=True,
                reason="anchor not found",
                refused=["Archive 2019"],
            )
            return ctx

        state.run_service.build_context = unplaceable_context
        result = jobs._HANDLERS["sync.check"](state, {"confirmed": True})

        assert [a[0] for a in audits if a[0].startswith("shelf.")] == ["shelf.unplaced"]
        _, level, fields = next(a for a in audits if a[0] == "shelf.unplaced")
        assert level == "warning"
        assert fields["reason"] == "anchor not found"
        assert fields["anchor"] == "Archive 2019", "the owner must be told WHICH anchor is doing nothing"
        assert fields["verified"] is None  # never fabricated: we asked Plex for nothing
        # And the operator's line says so instead of claiming a reposition.
        assert "could NOT place rows in Movies" in result["detail"]
        assert "repositioned rows on the shelf" not in result["detail"]

    def test_a_dry_run_never_files_an_unplaceable_row_as_a_warning(self, monkeypatch):
        """A dry run asked Plex for nothing, so it is a preview either way — the rule
        `write_audit.audit_hub_orderings` already states for `verified`.

        Driven through `_audit_hub_orderings` directly: `sync.check` without `confirmed` previews
        DELETES but still writes, so it is not a dry run and cannot exercise this branch.
        """
        from types import SimpleNamespace

        audits: list[tuple] = []
        monkeypatch.setattr(write_audit, "add_audit", lambda s, scope, level, **f: audits.append((scope, level, f)))
        report = SimpleNamespace(
            hub_orderings=[
                ShelfRecord("Movies", 0, placed=False, reason="anchor not found"),
                ShelfRecord("TV", 1, moved=["row"], verified=False),
            ]
        )

        jobs._audit_hub_orderings(SimpleNamespace(sessions=MagicMock()), report, dry_run=True, job="sync.check")

        assert [(a[0], a[1]) for a in audits] == [("shelf.unplaced", "info"), ("shelf.order", "info")]

    def test_a_row_with_nothing_built_yet_is_not_reported_as_a_failed_placement(self):
        report = SimpleNamespace(hub_orderings=[ShelfRecord("TV", 0, placed=False, nothing_built=True)] * 2)

        assert jobs._shelf_detail(report, False) == "; no row built yet to place in TV"

    def test_the_unattended_nightly_pass_still_has_no_delete_authority(self, monkeypatch):
        """The scheduled pass sends neither flag. It must demote and report, never destroy — upgrading
        must not turn on a job that silently deletes from somebody's Plex server."""
        seen = self._converge_spy(monkeypatch)

        result = jobs._HANDLERS["sync.check"](self._state(), {})

        assert seen == [False]
        assert result["orphans"] == []
        assert result["fixed"] == ["shortlist_ghost"]  # taken off the shelves, left in place

    def test_pressing_fix_authorises_the_deletion(self, monkeypatch):
        seen = self._converge_spy(monkeypatch)

        result = jobs._HANDLERS["sync.check"](self._state(), {"confirmed": True})

        assert seen == [True]
        assert "removed 1 orphaned collection" in result["detail"]

    def test_safe_mode_downgrades_a_confirmed_fix_back_to_a_preview(self, monkeypatch):
        """SHORTLIST_DRY_RUN forces the context dry, and the handler's `dry_run` picks that up — so
        Fix reports rather than removes, and the detail must not claim a deletion that never happened."""
        seen = self._converge_spy(monkeypatch)
        state = self._state(forced_dry_run=True, sections=[MagicMock(type="movie", key="1", title="Movies")])

        result = jobs._HANDLERS["sync.check"](state, {"confirmed": True})

        assert seen == [True]
        assert "1 orphaned collection to remove" in result["detail"]
        assert "removed" not in result["detail"]
        # Safe mode has to reach the shelf pass too — it is a Plex write like any other here.
        assert state.contexts[0].plex.place_rows.call_args.kwargs["dry_run"] is True
        assert "would reposition" in result["detail"]


class TestWatchReconcileTellsTheDashboard:
    """Crediting the watch is only half of it. Without the SSE the owner watches something, the credit
    lands in the database seconds later, and the page in front of them still says nothing until they
    reload — which reads as the feature not working.

    Driven against REAL data, not a stubbed `reconcile_from_events`. Stubbing it made the second test
    assert a return value the real function did not produce: it counted "users who have a credit",
    recomputed from the whole event log, so one person pressing stop reported all 47 users and every
    dashboard on the server refetched for nothing.
    """

    def _world(self, app_sessions):
        """One user, one live row, one pick, one session that reached 30%."""
        from datetime import UTC, datetime, timedelta

        from shortlist.server.db.models import Collection, Delivery, PickRow, Run, User, WatchSession
        from tests.watch_fixtures import personal_delivery

        now = datetime.now(UTC)
        with app_sessions() as s:
            # Ids assigned by the DATABASE, not pinned: this fixture's schema is migrated, so a
            # seeded default row already owns `collections.id = 1`.
            user = User(plex_account_id=99, username="alex", slug="alex")
            row = Collection(slug="mine", name="Mine", enabled=True)
            run = Run(trigger="schedule", status="ok", started_at=now - timedelta(days=2))
            s.add_all([user, row, run])
            s.flush()
            s.add(Delivery(collection_slug="mine", user_slug="alex", library_key="1", rating_key=7))
            s.add(
                PickRow(
                    run_id=run.id,
                    user_id=user.id,
                    collection_slug="mine",
                    section_key="1",
                    library="Movies",
                    tmdb_id=550,
                    media_type="movie",
                    rating_key=9001,
                    rank=1,
                    title="Fight Club",
                    created_at=now - timedelta(days=1),
                )
            )
            s.add(
                WatchSession(
                    plex_account_id=99,
                    session_key="1",
                    rating_key=9001,
                    media_type="movie",
                    started_at=now - timedelta(hours=2),
                    last_seen_at=now - timedelta(hours=1),
                    ended_at=now - timedelta(hours=1),
                    max_offset_ms=1_800_000,
                    duration_ms=6_000_000,
                    end_reason="stopped",
                )
            )
            personal_delivery(s, run.id, user_id=user.id, slug="mine")
            s.commit()

    def _state(self, app_sessions):
        published: list[tuple[str, dict]] = []
        bus = SimpleNamespace(publish=lambda event, data: published.append((event, data)))
        return SimpleNamespace(sessions=app_sessions, run_service=None, bus=bus), published

    def test_it_credits_and_publishes_the_event_the_report_listens_for(self, app_sessions):
        """`sync.finished` / `kind="credited"` is one of the kinds `useSyncWatched` refreshes the report on."""
        from shortlist.server.db.models import PickRow

        self._world(app_sessions)
        state, published = self._state(app_sessions)

        result = jobs._HANDLERS["watch.reconcile"](state, {})

        assert result == {"users_credited": 1, "detail": "Credited 1 person"}
        assert published == [("sync.finished", {"kind": "credited", "ok": True, "count": 1})], (
            "its own kind — sent as 'watched' it made the Jobs page announce a sync that never ran"
        )
        with app_sessions() as s:
            pick = s.query(PickRow).filter_by(tmdb_id=550).one()
            assert pick.watched_at is not None and pick.max_percent == 30

    @pytest.mark.parametrize(("account_id", "credited"), [(99, 1), (98, 0)])
    def test_it_credits_only_the_person_it_was_queued_for(self, app_sessions, account_id, credited):
        self._world(app_sessions)
        state, _ = self._state(app_sessions)

        assert jobs._HANDLERS["watch.reconcile"](state, {"account_id": account_id})["users_credited"] == credited

    def test_a_second_pass_over_the_same_data_says_nothing(self, app_sessions):
        """A session ends every time anyone stops anything, and this recomputes from the whole event
        log. Announcing a refresh that moved no number has every dashboard on the server refetch for
        nothing — and it is what the previous version of this test could not see, because it stubbed
        the function whose return value was wrong."""
        self._world(app_sessions)
        state, published = self._state(app_sessions)

        jobs._HANDLERS["watch.reconcile"](state, {})
        published.clear()
        second = jobs._HANDLERS["watch.reconcile"](state, {})

        assert second == {"users_credited": 0, "detail": "Nothing new to credit"}
        assert published == []


class TestScheduledRowVisibility:
    """The midnight `rows.visibility` tick (issue #102).

    Rows build at 03:30, so a run is far too late to turn a row over: a Monday row would sit on
    people's Home until 03:30 Tuesday, and a weekly-rebuilding row for days. This job is what makes a
    day schedule mean anything, so its ordering, its no-op case and its refusal to promote anything it
    cannot identify are all load-bearing.
    """

    ON = RowSpec(slug="picked", name_template="✨ Picked for You", size=10, placement="both", placement_friends="both")
    OFF = RowSpec(slug="gems", name_template="✨ Hidden Gems", size=10, placement="off", placement_friends="off")
    #: A row whose title cannot be re-rendered without picks, so it matches no spec by title.
    SEEDED = RowSpec(
        slug="seeded",
        name_template="✨ Because you watched {top_seed}",
        size=10,
        placement="off",
        placement_friends="off",
    )
    SHARED = RowSpec(
        slug="crowd",
        name_template="✨ Popular Here",
        size=10,
        shared=True,
        placement="off",
        placement_friends="off",
    )

    ACCOUNT = 555000100
    #: 2026-08-31 is a Monday. Frozen so "shown on Monday" is a fact in these tests, not a coin toss.
    MONDAY = datetime(2026, 8, 31, 12, 0)
    TUESDAY = 2

    @pytest.fixture(autouse=True)
    def _hold_fixtures(self, engine_run, tmp_path):
        self._engine_run = engine_run
        self._scratch = tmp_path

    @pytest.fixture(autouse=True)
    def _freeze_today(self, monkeypatch):
        import shortlist.server.services.runs.context_builder as cb

        monkeypatch.setattr(cb, "local_now", lambda: self.MONDAY)

    def _state(
        self,
        app_sessions,
        *,
        calls: list,
        rows,
        merge_fails=False,
        collections=None,
        paused_all=False,
        dry_run=False,
        delivered_seasons=None,
    ):
        """A fake Plex plus a stub `engine_run`, both recording into ONE ordered list.

        One list, not two: the claim this suite has to be able to make is that the share-filter merge
        happened BEFORE any promote, and two separate lists can only show that both occurred.
        """
        marker = row_marker(self.ACCOUNT)
        owned = collections if collections is not None else [("✨ Picked for You" + marker, 42, "shortlist_sarah")]
        objects = [SimpleNamespace(title=title, ratingKey=key) for title, key, _ in owned]
        by_label: dict[str, list] = {}
        for obj, (_, _, label) in zip(objects, owned, strict=True):
            by_label.setdefault(label, []).append(obj)

        config = EngineConfig(rows=list(rows), rows_defined=True, dry_run=dry_run)
        plex = SimpleNamespace(
            sections=lambda: [SimpleNamespace(title="Movies", key=1, type="movie")],
            find_owned_collections=lambda section, label: by_label.get(label, []),
            promote=lambda c, **kw: calls.append(("promote", c.title, kw)),
            demote_all=lambda c, **kw: calls.append(("demote", c.title, kw)) or True,
        )
        ctx = SimpleNamespace(
            plex=plex, config=config, write_lock=None, delivered_seasons=delivered_seasons or {}, previous_recipes={}
        )

        def fake_engine_run(_ctx, users, **_):
            calls.append(("merge", users))
            return _report(error=PLEXTV_DOWN if merge_fails else None)

        self._engine_run(fake_engine_run)

        from shortlist.server.services.runs.context_builder import ContextBuilder
        from shortlist.server.services.settings.secrets import SecretBox
        from shortlist.server.services.sse import EventBus

        secrets = SecretBox(self._scratch)
        builder = ContextBuilder(app_sessions, secrets, EventBus())
        if paused_all:
            with app_sessions() as session:
                SettingsStore(session, secrets).set("paused_all", True)
                session.commit()

        run_service = SimpleNamespace(
            build_context=lambda dry_run, plex_only=False: ctx,
            enabled_profiles=lambda session, user_ids=None: builder.enabled_profiles(session, user_ids),
            builder=builder,
        )
        return SimpleNamespace(sessions=app_sessions, run_service=run_service, secrets=secrets)

    def _seed(self, app_sessions, *, rows: dict, paused=False, user_type="shared", deliveries=()):
        from shortlist.server.db.models import Collection, Delivery, User

        with app_sessions() as session:
            session.query(Collection).delete()
            session.add(
                User(
                    plex_account_id=self.ACCOUNT,
                    username="sarah",
                    slug="sarah",
                    user_type=user_type,
                    enabled=True,
                    prefs={"paused": True} if paused else {},
                )
            )
            for slug, show_days in rows.items():
                session.add(
                    Collection(
                        slug=slug,
                        name=slug,
                        build="shared" if slug == "crowd" else "per_person",
                        enabled=True,
                        show_days=show_days,
                    )
                )
            for slug, key in deliveries:
                session.add(
                    Delivery(collection_slug=slug, user_slug="sarah", library_key="1", rating_key=key, title="x")
                )
            session.commit()

    def _promotes(self, calls):
        return [c for c in calls if c[0] == "promote"]

    # ---- seasonal rows (discussion #124) ----------------------------------------------------

    def _seed_seasonal(self, app_sessions, monkeypatch, *, today: datetime):
        import shortlist.server.services.runs.context_builder as cb
        from shortlist.server.db.models import Collection, User

        monkeypatch.setattr(cb, "local_now", lambda: today)
        with app_sessions() as session:
            session.query(Collection).delete()
            session.add(User(plex_account_id=self.ACCOUNT, username="sarah", slug="sarah", enabled=True, prefs={}))
            session.add(Collection(slug="seasonal", name="seasonal", enabled=True, seasons=["halloween"]))
            session.commit()

    def test_a_seasonal_row_on_an_ordinary_night_of_its_season_makes_no_work(self, app_sessions, monkeypatch):
        """A server whose only scheduled row is seasonal should pay for a converge on the handful of nights
        a season opens or closes — not all 365."""
        self._seed_seasonal(app_sessions, monkeypatch, today=datetime(2026, 10, 15, 0, 0))
        state = self._state(app_sessions, calls=[], rows=[self.ON])
        state.run_service.build_context = lambda dry_run, plex_only=False: (_ for _ in ()).throw(
            AssertionError("no season opened or closed tonight")
        )

        assert jobs._HANDLERS["rows.visibility"](state, {})["changed"] == []

    def test_the_night_a_season_closes_the_row_is_converged(self, app_sessions, monkeypatch):
        calls: list = []
        self._seed_seasonal(app_sessions, monkeypatch, today=datetime(2026, 11, 1, 0, 0))
        state = self._state(app_sessions, calls=calls, rows=[self.OFF])

        result = jobs._HANDLERS["rows.visibility"](state, {})

        assert result["changed"] == ["seasonal"]
        assert ("merge", []) in calls

    def test_the_night_a_season_closes_its_collection_comes_off_every_surface(self, app_sessions, monkeypatch):
        """The one place an out-of-season row is sure to be hidden when its own cron does not run that night:
        runs scoped to other rows leave it alone. Specs come from the real ContextBuilder, so the row is
        `off` because the season closed, not because a test said so."""
        from shortlist.server.db.models import Collection, Delivery

        calls: list = []
        self._seed_seasonal(app_sessions, monkeypatch, today=datetime(2026, 11, 1, 0, 0))
        with app_sessions() as session:
            row = session.query(Collection).filter_by(slug="seasonal").one()
            row.name_template, row.placement, row.placement_friends = "{season_emoji} {season} picks", "both", "both"
            session.add(
                Delivery(collection_slug="seasonal", user_slug="sarah", library_key="1", rating_key=4242, title="x")
            )
            session.commit()
        state = self._state(
            app_sessions,
            calls=calls,
            rows=[],
            collections=[("🎃 Halloween picks" + row_marker(self.ACCOUNT), 4242, "shortlist_sarah")],
        )
        with app_sessions() as session:
            specs = state.run_service.builder._build_rows(
                session, SettingsStore(session, state.secrets), catalogue=load_catalogue(session)
            )
        state.run_service.build_context(False).config.rows[:] = specs

        jobs._HANDLERS["rows.visibility"](state, {})

        assert calls[0] == ("merge", [])
        assert self._promotes(calls) == [
            (
                "promote",
                "🎃 Halloween picks" + row_marker(self.ACCOUNT),
                {"shared": False, "home": False, "recommended": False},
            )
        ]

    @pytest.mark.parametrize(
        ("built_for", "shown"),
        [("halloween@2026-10-31", False), ("christmas@2026-12-25", True)],
        ids=["last_seasons_collection", "built_for_tonight"],
    )
    def test_the_night_a_season_opens_only_a_collection_built_for_it_is_shown(
        self, app_sessions, monkeypatch, built_for, shown
    ):
        """#137 C-1. Christmas opens on 25 Nov. If the row found no Christmas films in this library, the library
        still holds the Halloween collection, and showing it would put "🎃 Halloween picks" on Home until
        Christmas. The ledger says what each collection was built for; specs come from the real ContextBuilder."""
        from shortlist.server.db.models import Collection, Delivery

        calls: list = []
        self._seed_seasonal(app_sessions, monkeypatch, today=datetime(2026, 11, 25, 0, 0))
        with app_sessions() as session:
            row = session.query(Collection).filter_by(slug="seasonal").one()
            row.seasons = ["halloween", "christmas"]
            row.name_template, row.placement, row.placement_friends = "{season_emoji} {season} picks", "both", "both"
            session.add(
                Delivery(collection_slug="seasonal", user_slug="sarah", library_key="1", rating_key=4242, title="x")
            )
            session.commit()
        title = "🎃 Halloween picks" if not shown else "🎄 Christmas picks"
        state = self._state(
            app_sessions,
            calls=calls,
            rows=[],
            collections=[(title + row_marker(self.ACCOUNT), 4242, "shortlist_sarah")],
            delivered_seasons={("sarah", "seasonal", "1"): built_for},
        )
        with app_sessions() as session:
            specs = state.run_service.builder._build_rows(
                session, SettingsStore(session, state.secrets), catalogue=load_catalogue(session)
            )
        state.run_service.build_context(False).config.rows[:] = specs

        assert jobs._HANDLERS["rows.visibility"](state, {})["changed"] == ["seasonal"]

        assert calls[0] == ("merge", [])
        assert self._promotes(calls) == [
            (
                "promote",
                title + row_marker(self.ACCOUNT),
                {"shared": True, "home": False, "recommended": True}
                if shown
                else {"shared": False, "home": False, "recommended": False},
            )
        ]

    def test_a_turnover_a_failed_pass_missed_is_still_converged_the_following_nights(self, app_sessions, monkeypatch):
        """Halloween closed on 1 Nov. If that night's pass failed and its retry ran past the next midnight, a
        gate asking only about yesterday would drop the row and leave it up all of November."""
        calls: list = []
        self._seed_seasonal(app_sessions, monkeypatch, today=datetime(2026, 11, 4, 0, 0))
        state = self._state(app_sessions, calls=calls, rows=[self.OFF])

        assert jobs._HANDLERS["rows.visibility"](state, {})["changed"] == ["seasonal"]

    def test_a_week_after_a_turnover_the_row_makes_no_work(self, app_sessions, monkeypatch):
        self._seed_seasonal(app_sessions, monkeypatch, today=datetime(2026, 11, 9, 0, 0))
        state = self._state(app_sessions, calls=[], rows=[self.OFF])
        state.run_service.build_context = lambda dry_run, plex_only=False: (_ for _ in ()).throw(
            AssertionError("the turnover was more than a week ago")
        )

        assert jobs._HANDLERS["rows.visibility"](state, {})["changed"] == []

    def test_the_night_a_season_opens_the_row_is_converged(self, app_sessions, monkeypatch):
        calls: list = []
        self._seed_seasonal(app_sessions, monkeypatch, today=datetime(2026, 10, 1, 0, 0))
        state = self._state(app_sessions, calls=calls, rows=[self.ON])

        result = jobs._HANDLERS["rows.visibility"](state, {})

        assert result["changed"] == ["seasonal"]

    # ---- the cheap night ------------------------------------------------------------------

    def test_a_server_that_schedules_nothing_touches_nothing_at_all(self, app_sessions):
        """The gate that keeps this free for everybody who does not use the feature — which is every
        server until somebody picks days. It has to sit before the Plex client is even built, or the
        "costs nothing" claim in the docs and the job description is false on every night."""
        calls: list = []
        self._seed(app_sessions, rows={"picked": [], "gems": []})
        built: list = []
        state = self._state(app_sessions, calls=calls, rows=[self.ON, self.OFF])
        state.run_service.build_context = lambda dry_run, plex_only=False: (
            built.append(1)
            or (_ for _ in ()).throw(AssertionError("build_context must not be reached on a night with no work"))
        )

        result = jobs._HANDLERS["rows.visibility"](state, {})

        assert result["changed"] == []
        assert built == [], "the Plex/plex.tv/TMDB clients must not be constructed for a no-op tick"
        assert calls == []

    # ---- the write path -------------------------------------------------------------------

    def test_a_row_whose_collection_matches_no_spec_is_left_alone(self, app_sessions):
        """A `{top_seed}` title cannot be re-rendered without picks, so if the
        delivery ledger has no key for it the collection matches nothing — and promotion's no-spec
        fallback PROMOTES, which would put a row scheduled OFF onto Home. Under-showing is the safe
        direction for this job, unlike a run."""
        calls: list = []
        marker = row_marker(self.ACCOUNT)
        self._seed(app_sessions, rows={"seeded": [2]}, deliveries=())  # no ledger key
        state = self._state(
            app_sessions,
            calls=calls,
            rows=[self.SEEDED],
            collections=[("✨ Because you watched Heat" + marker, 77, "shortlist_sarah")],
        )

        jobs._HANDLERS["rows.visibility"](state, {})

        assert self._promotes(calls) == [], "an unidentifiable collection must not be promoted onto Home"

    def test_the_share_filters_are_merged_before_anything_is_promoted(self, app_sessions):
        """plex-safety rule 1, asserted as ORDER rather than as "both happened"."""
        calls: list = []
        self._seed(app_sessions, rows={"picked": [1]}, deliveries=(("picked", 42),))
        state = self._state(app_sessions, calls=calls, rows=[self.ON])

        jobs._HANDLERS["rows.visibility"](state, {})

        kinds = [c[0] for c in calls]
        assert "merge" in kinds and "promote" in kinds
        assert kinds.index("merge") < kinds.index("promote"), "a row must never appear before its excludes"

    def test_a_failed_filter_merge_promotes_nothing_at_all(self, app_sessions):
        calls: list = []
        self._seed(app_sessions, rows={"picked": [1]}, deliveries=(("picked", 42),))
        state = self._state(app_sessions, calls=calls, rows=[self.ON], merge_fails=True)

        with pytest.raises(RuntimeError, match="503"):
            jobs._HANDLERS["rows.visibility"](state, {})

        assert self._promotes(calls) == []

    # ---- the exclusions -------------------------------------------------------------------

    def test_a_paused_persons_rows_are_not_put_back_by_a_schedule(self, app_sessions):
        """Two independent reasons a row is hidden, and only one of them is lifting."""
        calls: list = []
        self._seed(app_sessions, rows={"picked": [1]}, paused=True, deliveries=(("picked", 42),))
        state = self._state(app_sessions, calls=calls, rows=[self.ON])

        jobs._HANDLERS["rows.visibility"](state, {})

        assert self._promotes(calls) == []

    def test_a_restricted_managed_account_is_skipped(self, app_sessions):
        """Plex refuses a label filter for an account with a parental profile, so it can never have a
        private row. `enabled_profiles` drops it; a hand-rolled roster did not."""
        from shortlist.server.db.models import User

        calls: list = []
        self._seed(app_sessions, rows={"picked": [1]}, deliveries=(("picked", 42),))
        with app_sessions() as session:
            session.query(User).filter_by(slug="sarah").update(
                {"user_type": "managed", "restricted": True, "restriction_profile": "little_kid"}
            )
            session.commit()
        state = self._state(app_sessions, calls=calls, rows=[self.ON])

        jobs._HANDLERS["rows.visibility"](state, {})

        assert self._promotes(calls) == []

    # ---- shared rows, and the preview -----------------------------------------------------

    def test_a_shared_row_is_converged_too(self, app_sessions):
        """A shared row is ONE public collection under its own label, so it goes through a different
        promote path than a per-person row — and nothing exercised it."""
        calls: list = []
        self._seed(app_sessions, rows={"crowd": [2]})
        state = self._state(
            app_sessions,
            calls=calls,
            rows=[self.SHARED],
            collections=[("✨ Popular Here", 99, self.SHARED.label)],
        )

        jobs._HANDLERS["rows.visibility"](state, {})

        promoted = self._promotes(calls)
        assert promoted, "the shared row's public collection was never converged"
        assert promoted[0][2]["home"] is False and promoted[0][2]["shared"] is False

    def _three_rows(self, app_sessions, calls: list):
        marker = row_marker(self.ACCOUNT)
        self._seed(
            app_sessions, rows={"picked": [1], "gems": [2], "crowd": [2]}, deliveries=(("picked", 42), ("gems", 43))
        )
        return self._state(
            app_sessions,
            calls=calls,
            rows=[self.ON, self.OFF, self.SHARED],
            collections=[
                ("✨ Picked for You" + marker, 42, "shortlist_sarah"),
                ("✨ Hidden Gems" + marker, 43, "shortlist_sarah"),
                ("✨ Popular Here", 99, self.SHARED.label),
            ],
        )

    @pytest.mark.parametrize(
        ("row", "title"),
        [
            pytest.param("gems", "✨ Hidden Gems", id="per-person-row"),
            pytest.param("crowd", "✨ Popular Here", id="shared-row"),
        ],
    )
    def test_a_pass_queued_for_one_row_promotes_only_that_row(self, app_sessions, row: str, title: str):
        """Saving one row's seasons re-promoted every row on the server (seen live, 2026-09-27). The row editor
        queues this with the row it changed; the merge still runs first (an account added since the last run
        has no exclude yet), but only that row's collections are touched."""
        calls: list = []
        state = self._three_rows(app_sessions, calls)

        result = jobs._HANDLERS["rows.visibility"](state, {"row": row})

        assert calls[0][0] == "merge", "rule 1: the filters are merged before anything is promoted"
        assert [c[1].removesuffix(row_marker(self.ACCOUNT)) for c in self._promotes(calls)] == [title]
        assert result["changed"] == [row]

    def test_a_pass_for_a_seasonal_row_out_of_season_reports_it_hidden(self, app_sessions, monkeypatch):
        """Making a row seasonal in August queues a pass for it while it is out of season. A row with no day
        schedule is missing from `scheduled`, which the summary read as "shown"."""
        self._seed_seasonal(app_sessions, monkeypatch, today=datetime(2026, 8, 15, 0, 0))
        state = self._state(app_sessions, calls=[], rows=[self.OFF])

        result = jobs._HANDLERS["rows.visibility"](state, {"row": "seasonal"})

        assert result["detail"] == "Today's schedule: hiding seasonal"

    def test_a_pass_for_a_row_that_is_gone_applies_nothing(self, app_sessions):
        """Disabled or deleted between being queued and running: its collections are another job's to remove."""
        calls: list = []
        self._seed(app_sessions, rows={"picked": [1]}, deliveries=(("picked", 42),))
        state = self._state(app_sessions, calls=calls, rows=[self.ON])

        result = jobs._HANDLERS["rows.visibility"](state, {"row": "gone"})

        assert calls == []
        assert result["changed"] == []

    def test_the_midnight_pass_still_promotes_every_row(self, app_sessions):
        calls: list = []
        state = self._three_rows(app_sessions, calls)

        jobs._HANDLERS["rows.visibility"](state, {})

        assert len(self._promotes(calls)) == 3

    def test_a_dry_run_writes_nothing_and_still_records_what_it_would_do(self, app_sessions):
        """Rule 8 for the preview, rule 10 for the audit — a dry run that leaves no event is a
        visibility change nobody can account for."""
        calls: list = []
        self._seed(app_sessions, rows={"picked": [1]}, deliveries=(("picked", 42),))
        state = self._state(app_sessions, calls=calls, rows=[self.ON])

        result = jobs._HANDLERS["rows.visibility"](state, {"dry_run": True})

        assert calls == [], "a dry run must not merge filters or promote anything"
        assert result["dry_run"] is True
        assert result["changed"] == ["picked"]
        with app_sessions() as session:
            audited = [e.message.get("dry_run") for e in session.query(Event).filter_by(scope="rows.visibility")]
        assert audited == [True]

    def test_every_scheduled_row_is_converged_on_the_same_pass(self, app_sessions):
        """One pass settles every scheduled row, each with its OWN placement — the case that only
        exists once a server has more than one schedule."""
        calls: list = []
        marker = row_marker(self.ACCOUNT)
        self._seed(app_sessions, rows={"picked": [1], "gems": [2]}, deliveries=(("picked", 42), ("gems", 43)))
        state = self._state(
            app_sessions,
            calls=calls,
            rows=[self.ON, self.OFF],
            collections=[
                ("✨ Picked for You" + marker, 42, "shortlist_sarah"),
                ("✨ Hidden Gems" + marker, 43, "shortlist_sarah"),
            ],
        )

        result = jobs._HANDLERS["rows.visibility"](state, {})

        assert result["changed"] == ["gems", "picked"]
        on = next(c for c in self._promotes(calls) if "Picked for You" in c[1])[2]
        off = next(c for c in self._promotes(calls) if "Hidden Gems" in c[1])[2]
        assert on["shared"] is True, "the row on today"
        assert (off["shared"], off["home"], off["recommended"]) == (False, False, False), "the row off today"

    def test_pause_all_leaves_the_work_owed_rather_than_recording_it_as_done(self, app_sessions):
        """Found by live testing. The pass must stop BEFORE the filter merge and record nothing, so
        lifting the pause simply recomputes and applies it. An earlier version cached the answer here
        and left the row visible on its off day for good."""
        calls: list = []
        self._seed(app_sessions, rows={"picked": [2]}, deliveries=(("picked", 42),))
        state = self._state(app_sessions, calls=calls, rows=[self.OFF], paused_all=True)

        result = jobs._HANDLERS["rows.visibility"](state, {})

        assert calls == [], "pause all must stop the merge too, not just the promote"
        assert "paused" in result["detail"].lower()

    def test_the_owners_own_row_uses_the_owner_flags_not_the_friends_ones(self, app_sessions):
        """`_promote_one` branches three ways on user type and only the `shared` cell was covered.

        Asserted on a row that is ON today, because that is the only state where the branches differ:
        an off row is all-False whoever it belongs to, so an off row cannot tell them apart.
        """
        calls: list = []
        marker = row_marker(self.ACCOUNT)
        self._seed(app_sessions, rows={"picked": [1]}, user_type="owner", deliveries=(("picked", 42),))
        state = self._state(
            app_sessions,
            calls=calls,
            rows=[self.ON],
            collections=[("✨ Picked for You" + marker, 42, "shortlist_sarah")],
        )

        jobs._HANDLERS["rows.visibility"](state, {})

        flags = next(c for c in self._promotes(calls) if "Picked for You" in c[1])[2]
        assert flags["home"] is True, "the owner's own row belongs on the OWNER's Home"
        assert flags["shared"] is False, "and never on Friends' Home"

    def test_an_unrestricted_managed_user_goes_through_the_friends_flags(self, app_sessions):
        """Plex's own docs are explicit that Shared Users' Home covers managed users too, so a managed
        account without a parental profile is treated like a friend here, not like the owner. Routing
        it through the owner flag would hide its row from the person it belongs to."""
        calls: list = []
        marker = row_marker(self.ACCOUNT)
        self._seed(app_sessions, rows={"picked": [1]}, user_type="managed", deliveries=(("picked", 42),))
        state = self._state(
            app_sessions,
            calls=calls,
            rows=[self.ON],
            collections=[("✨ Picked for You" + marker, 42, "shortlist_sarah")],
        )

        jobs._HANDLERS["rows.visibility"](state, {})

        flags = next(c for c in self._promotes(calls) if "Picked for You" in c[1])[2]
        assert flags["shared"] is True
        assert flags["home"] is False, "a managed user's row must never land on the OWNER's Home"

    def test_a_collection_two_rows_claim_is_left_alone_rather_than_arbitrated(self, app_sessions):
        """The midnight job is where guessing wrong is worst: arbitrating an ambiguous ledger key
        hands the collection the OTHER row's placement, which can show a row scheduled off.

        Dropping it sends it to the title map; with no title stamped either, `skip_unmatched` leaves
        it exactly as it is — the conservative end of the branch.
        """
        calls: list = []
        marker = row_marker(self.ACCOUNT)
        self._seed(
            app_sessions,
            rows={"picked": [1], "gems": [2]},
            # Both rows name the SAME collection: a stale entry that survived an out-of-band delete,
            # plus Plex handing the freed rowid to a new collection.
            deliveries=(("picked", 42), ("gems", 42)),
        )
        state = self._state(
            app_sessions,
            calls=calls,
            rows=[self.ON, self.OFF],
            collections=[("✨ Because you watched Heat" + marker, 42, "shortlist_sarah")],
        )

        jobs._HANDLERS["rows.visibility"](state, {})

        assert self._promotes(calls) == [], "an ambiguous key must not decide a row's surfaces"

    def test_clearing_the_last_schedule_on_the_server_still_puts_that_row_back(self, app_sessions):
        """The gate asks "does any row narrow its days" — and after a clear, none does. Without the
        row named in the payload the pass would skip, and the row it was meant to restore would stay
        hidden until 03:30. This is the ONLY path that covers it.
        """
        calls: list = []
        marker = row_marker(self.ACCOUNT)
        self._seed(app_sessions, rows={"picked": []}, deliveries=(("picked", 42),))
        state = self._state(
            app_sessions,
            calls=calls,
            rows=[self.ON],
            collections=[("✨ Picked for You" + marker, 42, "shortlist_sarah")],
        )

        result = jobs._HANDLERS["rows.visibility"](state, {"row": "picked"})

        assert self._promotes(calls), "the row whose schedule was just cleared was never put back"
        assert result["collections"] == 1

    def test_the_shelf_order_is_left_to_the_nightly_run(self, app_sessions):
        """`engine_run` would otherwise run its ordering phase here EVERY night, writing the
        `shelf.order` events that the "something else is reordering your shelf" notification counts
        (3 in a day trips it) — and ordering before promoting, so a row shown today moves again at
        03:30. Position is the run's job; this pass only decides visibility."""
        calls: list = []
        seen: list = []
        self._seed(app_sessions, rows={"picked": [1]}, deliveries=(("picked", 42),))
        state = self._state(app_sessions, calls=calls, rows=[self.ON])
        inner = state.run_service.build_context
        state.run_service.build_context = lambda dry_run, plex_only=False: (
            seen.append(inner(dry_run=dry_run)) or seen[-1]
        )

        jobs._HANDLERS["rows.visibility"](state, {})

        assert seen[0].config.manage_shelf_order is False


class TestAPrivacySyncSaysWhenItWasQuiet:
    """The header's Recent list hides a privacy sync only when the pass says it was quiet: started by the
    schedule, and nothing changed or went wrong since the last pass. Anything else is news."""

    SCHEDULED: ClassVar[dict] = {"scheduled": True}

    def _run(self, monkeypatch, app_sessions, payload: dict, **report_fields) -> dict:
        from shortlist.engine import pipeline
        from shortlist.server.services import jobs

        report = RunReport(started_at=datetime.now(UTC))
        for name, value in report_fields.items():
            setattr(report, name, value)
        monkeypatch.setattr(pipeline, "run", lambda ctx, users, **_: report)
        ctx = SimpleNamespace(config=SimpleNamespace(dry_run=False, manage_shelf_order=True))
        state = SimpleNamespace(run_service=SimpleNamespace(build_context=lambda dry_run: ctx), sessions=app_sessions)
        return jobs._privacy_sync(state, payload)

    def _previous_pass(self, app_sessions, result: dict) -> None:
        from shortlist.server.db.models import Job

        with app_sessions() as session:
            session.add(
                Job(kind="privacy.sync", status="done", payload={}, result=result, finished_at=datetime.now(UTC))
            )
            session.commit()

    def test_a_scheduled_pass_that_changed_nothing_is_quiet(self, monkeypatch, app_sessions):
        assert self._run(monkeypatch, app_sessions, self.SCHEDULED)["quiet"] is True

    def test_a_pass_started_without_the_schedule_is_not_quiet(self, monkeypatch, app_sessions):
        """The Jobs page button, the new-account pass and the crash-recovery pass carry no `scheduled`; the
        owner who pressed the button still needs to see it ran."""
        assert self._run(monkeypatch, app_sessions, {})["quiet"] is False

    @pytest.mark.parametrize(
        "news",
        [
            {"reason": "a person was switched off"},
            {"swept_rows": {"sarah": ["✨ Movies Picked for You"]}},
            {"swept_rows": {"freed-name helper:sarah": ["Shortlist freed name 0123456789ab"]}},
            {"filter_writes": {100: {"username": "sarah", "fields": {"filterMovies": ("", "label!=Shortlist_mike")}}}},
            {"converged": ["sarah's row taken off your Home"]},
            {"left_alone_failures": {300: "mike: plex.tv refused the write"}},
            {"restrictions_restored": {201: "sarah"}},
            {"unreadable_filters": {100: {"username": "sarah", "found": "Movies: a&b"}}},
            {"filters_not_enforced": {100: {"username": "sarah", "found": [5001]}}},
            {"unhideable_rows": {200: {"username": "kid", "found": [5001]}}},
        ],
        ids=[
            "caused by a change",
            "swept unhidable rows",
            "removed a leftover helper",
            "wrote a filter",
            "converged",
            "could not leave an account alone",
            "restored an owner restriction",
            "unreadable filter",
            "filter not enforced",
            "unhideable rows",
        ],
    )
    def test_a_scheduled_pass_with_news_is_not_quiet(self, monkeypatch, app_sessions, news):
        # `hub_orderings` has no row: this job switches shelf ordering off, so that list is always empty.
        news = dict(news)  # parametrised values are shared between runs of a case
        payload = {**self.SCHEDULED, **({"reason": news.pop("reason")} if "reason" in news else {})}
        assert self._run(monkeypatch, app_sessions, payload, **news)["quiet"] is False

    def test_a_leftover_helper_it_deleted_is_said_apart_from_rows(self, monkeypatch, app_sessions):
        """This job writes no run, so its detail line is the only record of the delete (rule 10), and a helper
        is not a row of anyone's."""
        detail = self._run(
            monkeypatch,
            app_sessions,
            self.SCHEDULED,
            swept_rows={"freed-name helper:sarah": ["Shortlist freed name 0123456789ab"]},
        )["detail"]

        assert "removed 1 leftover name-freeing helper" in detail
        assert "unhidable row" not in detail

    def test_a_warning_the_last_pass_already_gave_is_not_news_again(self, monkeypatch, app_sessions):
        """A kid profile Plex will not take a hide-list for is reported by EVERY pass. Counting it as news each
        time would put all 48 passes a day in Recent on exactly the server that has one."""
        first = self._run(
            monkeypatch, app_sessions, self.SCHEDULED, unhideable_rows={200: {"username": "kid", "found": [5001]}}
        )
        self._previous_pass(app_sessions, first)

        again = self._run(
            monkeypatch, app_sessions, self.SCHEDULED, unhideable_rows={200: {"username": "kid", "found": [5001]}}
        )

        assert first["quiet"] is False
        assert again["quiet"] is True

    def test_a_warning_about_someone_new_is_news(self, monkeypatch, app_sessions):
        self._previous_pass(
            app_sessions,
            self._run(
                monkeypatch, app_sessions, self.SCHEDULED, unhideable_rows={200: {"username": "kid", "found": [5001]}}
            ),
        )

        later = self._run(
            monkeypatch,
            app_sessions,
            self.SCHEDULED,
            unhideable_rows={200: {"username": "kid", "found": [5001]}, 201: {"username": "teen", "found": [5002]}},
        )

        assert later["quiet"] is False

    def test_the_baseline_is_the_newest_successful_pass_not_a_failed_or_older_one(self, monkeypatch, app_sessions):
        from shortlist.server.db.models import Job

        now = datetime.now(UTC)
        with app_sessions() as session:
            session.add(
                Job(
                    kind="privacy.sync",
                    status="done",
                    payload={},
                    result={"standing": []},
                    finished_at=now - timedelta(hours=1),
                )
            )
            session.add(
                Job(
                    kind="privacy.sync",
                    status="done",
                    payload={},
                    result={"standing": ["can see others' rows: kid"]},
                    finished_at=now - timedelta(minutes=30),
                )
            )
            session.add(Job(kind="privacy.sync", status="failed", payload={}, result={"standing": []}, finished_at=now))
            session.commit()

        again = self._run(
            monkeypatch, app_sessions, self.SCHEDULED, unhideable_rows={200: {"username": "kid", "found": [5001]}}
        )

        assert again["quiet"] is True


class TestRunlessPrivacyPassesAuditFilterWrites:
    """Three jobs run `engine_run(ctx, [])` and persist no run, so the run persister's `run.privacy_sync`
    events never fired for the share filters they wrote. On 2026-09-27 a `privacy.sync` took a deleted
    shared row's exclude off ~46 accounts and the events table recorded none of it (plex-safety rule 10)."""

    KINDS: ClassVar[dict[str, dict]] = {
        "privacy.sync": {"reason": "a shared row was deleted"},
        "user.restore": {"slug": "sarah"},
        "rows.visibility": {"row": "picked"},
    }
    WRITTEN: ClassVar[dict] = {
        "filterMovies": ("label!=shortlist__shared_gone", ""),
        "filterTelevision": ("label!=shortlist__shared_gone&label!=shortlist_mike", "label!=shortlist_mike"),
    }

    def _state(self, app_sessions, monkeypatch, *, filter_writes: dict, blocked: bool = False, swept_rows=None):
        """The real handler over a stub `engine_run` that returns a REAL `RunReport`, stamped with the
        context's dry-run flag the way `pipeline.run` stamps it."""
        import shortlist.engine.pipeline as pipeline_mod
        from shortlist.server.db.models import Collection, User

        def fake_engine_run(ctx, users, **_):
            report = RunReport(started_at=datetime.now(UTC), dry_run=ctx.config.dry_run)
            report.filter_writes = filter_writes
            report.swept_rows = swept_rows or {}
            announce(ctx, report)
            if blocked:
                report.promotion_blockers = ["kid (plex account 500): plex.tv 503"]
            return report

        monkeypatch.setattr(pipeline_mod, "run", fake_engine_run)
        with app_sessions() as session:
            # `user.restore` needs an un-paused person and `rows.visibility` an enabled row, or each
            # returns before its privacy pass.
            session.query(Collection).delete()
            session.add(User(plex_account_id=555000100, username="sarah", slug="sarah", enabled=True, prefs={}))
            session.add(Collection(slug="picked", name="picked", build="per_person", enabled=True))
            session.commit()
        plex = SimpleNamespace(
            sections=lambda: [SimpleNamespace(title="Movies", key=1, type="movie")],
            find_owned_collections=lambda section, label: [],
        )
        run_service = SimpleNamespace(
            build_context=lambda dry_run, plex_only=False: SimpleNamespace(
                plex=plex,
                config=EngineConfig(dry_run=dry_run),
                write_lock=None,
                delivered_seasons={},
                previous_recipes={},
            ),
            enabled_profiles=lambda session, user_ids=None: [],
        )
        return SimpleNamespace(sessions=app_sessions, run_service=run_service, secrets=None)

    def _audited(self, app_sessions) -> list[tuple[str, dict]]:
        with app_sessions() as session:
            return [(e.level, e.message) for e in session.query(Event).filter_by(scope="run.privacy_sync")]

    def _expected(self, kind: str, *, dry_run: bool) -> dict:
        return {
            "run_id": None,
            "dry_run": dry_run,
            "plex_account_id": 300,
            "username": "dave",
            "fields": {
                "filterMovies": {"before": "label!=shortlist__shared_gone", "after": ""},
                "filterTelevision": {
                    "before": "label!=shortlist__shared_gone&label!=shortlist_mike",
                    "after": "label!=shortlist_mike",
                },
            },
            "job": kind,
        }

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_a_sweep_is_audited_when_the_pass_then_raises(self, app_sessions, monkeypatch, kind):
        """The row is gone from Plex and the retry's sweep finds nothing, so this is the only chance to record it."""
        import shortlist.engine.pipeline as pipeline_mod

        state = self._state(app_sessions, monkeypatch, filter_writes={})

        def sweep_then_fail(ctx, users, *, report):
            report.dry_run = ctx.config.dry_run
            report.swept_rows = {"mike": ["Picked for mike"]}
            announce(ctx, report)
            raise ConnectionError("plex went away")

        monkeypatch.setattr(pipeline_mod, "run", sweep_then_fail)

        with pytest.raises(ConnectionError):
            jobs._HANDLERS[kind](state, self.KINDS[kind])

        with app_sessions() as session:
            [event] = session.query(Event).filter_by(scope="run.sweep")
            assert event.message["job"] == kind
            assert "Picked for mike" in str(event.message)

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_each_filter_write_is_audited_with_its_diff(self, app_sessions, monkeypatch, kind):
        writes = {300: {"username": "dave", "fields": dict(self.WRITTEN), "at": 12.5}}
        state = self._state(app_sessions, monkeypatch, filter_writes=writes)

        jobs._HANDLERS[kind](state, self.KINDS[kind])

        assert self._audited(app_sessions) == [("info", self._expected(kind, dry_run=False))]

    @pytest.mark.parametrize("kind", ["privacy.sync", "user.restore"])
    def test_a_dry_run_pass_audits_the_write_it_would_have_made(self, app_sessions, monkeypatch, kind):
        """`rows.visibility` has no cell: a dry run of it returns before the privacy pass runs at all."""
        writes = {300: {"username": "dave", "fields": dict(self.WRITTEN), "at": 12.5}}
        state = self._state(app_sessions, monkeypatch, filter_writes=writes)

        jobs._HANDLERS[kind](state, {**self.KINDS[kind], "dry_run": True})

        assert self._audited(app_sessions) == [("info", self._expected(kind, dry_run=True))]

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_a_filter_write_is_audited_when_another_account_blocked_the_pass(self, app_sessions, monkeypatch, kind):
        """The handler raises on the blocker, but dave's write already landed on plex.tv and the retry will find
        nothing left to write for him — so a record written only on success would be lost for good. Driven
        through the queue and read back from a fresh session, so the failed job's close-out is in the path."""
        writes = {300: {"username": "dave", "fields": dict(self.WRITTEN), "at": 12.5}}
        state = self._state(app_sessions, monkeypatch, filter_writes=writes, blocked=True)
        job_id = jobs.enqueue(app_sessions, kind, self.KINDS[kind], max_attempts=1)

        drain(state)

        assert _job(app_sessions, job_id).status == "failed"
        assert self._audited(app_sessions) == [("info", self._expected(kind, dry_run=False))]

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_a_pass_that_wrote_no_filter_adds_no_event(self, app_sessions, monkeypatch, kind):
        """Nearly every scheduled `privacy.sync` writes nothing; at every 30 minutes the table must not fill
        with empty records."""
        state = self._state(app_sessions, monkeypatch, filter_writes={})

        jobs._HANDLERS[kind](state, self.KINDS[kind])

        assert self._audited(app_sessions) == []


class TestRunlessPrivacyPassesAuditTheirSweep:
    """The same three jobs also run the sweep, which DELETES rows Plex cannot hide and the helpers a stopped
    run left behind. The run persister's `run.sweep` never fired for them either: `privacy.sync` put a count
    in its detail line and the other two recorded nothing — a collection deleted from someone's server with
    no event (plex-safety rule 10). Same harness as the filter-write class above."""

    KINDS = TestRunlessPrivacyPassesAuditFilterWrites.KINDS
    _state = TestRunlessPrivacyPassesAuditFilterWrites._state
    SWEPT: ClassVar[dict[str, list[str]]] = {
        "sarah": ["Picked for Sarah"],
        "freed-name helper:mike": ["Picked for Mike ~freeing"],
    }
    REASON = (
        "row was broken beyond repair in place: no share filter could hide it (wrong type for its library, or no "
        "shortlist label at all, an orphan from an interrupted run), or it shared a collection tag with other "
        "people's rows and held their picks. Keys starting 'freed-name helper:' are not rows: a helper a stopped run "
        "left behind while freeing a row's name"
    )

    def _audited(self, app_sessions) -> list[tuple[str, dict]]:
        with app_sessions() as session:
            return [(e.level, e.message) for e in session.query(Event).filter_by(scope="run.sweep")]

    def _expected(self, kind: str, *, dry_run: bool) -> dict:
        return {"run_id": None, "dry_run": dry_run, "reason": self.REASON, "deleted": self.SWEPT, "job": kind}

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_each_sweep_is_audited_with_what_it_deleted(self, app_sessions, monkeypatch, kind):
        state = self._state(app_sessions, monkeypatch, filter_writes={}, swept_rows=dict(self.SWEPT))

        jobs._HANDLERS[kind](state, self.KINDS[kind])

        assert self._audited(app_sessions) == [("warning", self._expected(kind, dry_run=False))]

    @pytest.mark.parametrize("kind", ["privacy.sync", "user.restore"])
    def test_a_dry_run_sweep_is_audited_as_a_preview(self, app_sessions, monkeypatch, kind):
        """`rows.visibility` has no cell: a dry run of it returns before the privacy pass runs at all."""
        state = self._state(app_sessions, monkeypatch, filter_writes={}, swept_rows=dict(self.SWEPT))

        jobs._HANDLERS[kind](state, {**self.KINDS[kind], "dry_run": True})

        assert self._audited(app_sessions) == [("warning", self._expected(kind, dry_run=True))]

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_a_sweep_is_audited_when_another_account_blocked_the_pass(self, app_sessions, monkeypatch, kind):
        """The rows are already gone from Plex when the blocker raises, and the retry's sweep finds nothing left
        to delete — so a record written only on success would be lost for good. Driven through the queue and
        read back from a fresh session."""
        state = self._state(app_sessions, monkeypatch, filter_writes={}, swept_rows=dict(self.SWEPT), blocked=True)
        job_id = jobs.enqueue(app_sessions, kind, self.KINDS[kind], max_attempts=1)

        drain(state)

        assert _job(app_sessions, job_id).status == "failed"
        assert self._audited(app_sessions) == [("warning", self._expected(kind, dry_run=False))]

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_a_pass_that_swept_nothing_adds_no_event(self, app_sessions, monkeypatch, kind):
        state = self._state(app_sessions, monkeypatch, filter_writes={}, swept_rows={})

        jobs._HANDLERS[kind](state, self.KINDS[kind])

        assert self._audited(app_sessions) == []


class TestRunlessPrivacyPassesAuditTheirDemotions:
    """The same three jobs run converge, which takes rows off Home — a paused person's, a switched-off shared
    row's, one whose owner is unknown. `privacy.sync` put a count in its detail line and the other two recorded
    nothing (plex-safety rule 10). They never DELETE an orphan — `engine_run(ctx, [])` gives converge no delete
    authority (`test_pipeline_privacy_order.py` `TestConvergeRecordsEachRowItTouched`) — so there is no
    `run.orphan_delete` for them to write. Same harness as the filter-write class above."""

    KINDS = TestRunlessPrivacyPassesAuditFilterWrites.KINDS
    DEMOTED: ClassVar[list[dict]] = [
        {
            "label": "Shortlist_ghost",
            "title": "Picked for Ghost",
            "rating_key": 4103,
            "library_key": "1",
            "library": "Movies",
            "reason": "unknown_owner",
        }
    ]

    def _state(self, app_sessions, monkeypatch, *, demoted: list[dict], blocked: bool = False):
        """The filter-write harness, with the stub's report also carrying what converge demoted."""
        import shortlist.engine.pipeline as pipeline_mod

        state = TestRunlessPrivacyPassesAuditFilterWrites._state(
            self, app_sessions, monkeypatch, filter_writes={}, blocked=blocked
        )
        stub = pipeline_mod.run

        def engine_run_that_demoted(ctx, users, **_):
            report = stub(ctx, users)
            report.converge_demotions = [dict(entry) for entry in demoted]
            report.converged = sorted(entry["label"] for entry in demoted)
            announce(ctx, RunReport(started_at=report.started_at, converge_demotions=report.converge_demotions))
            return report

        monkeypatch.setattr(pipeline_mod, "run", engine_run_that_demoted)
        return state

    def _audited(self, app_sessions) -> list[tuple[str, dict]]:
        with app_sessions() as session:
            return [(e.level, e.message) for e in session.query(Event).filter_by(scope="run.demote")]

    def _expected(self, kind: str, *, dry_run: bool) -> dict:
        return {"run_id": None, "dry_run": dry_run, "demoted": self.DEMOTED, "job": kind}

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_each_demotion_is_audited_with_its_collection_and_reason(self, app_sessions, monkeypatch, kind):
        state = self._state(app_sessions, monkeypatch, demoted=self.DEMOTED)

        jobs._HANDLERS[kind](state, self.KINDS[kind])

        assert self._audited(app_sessions) == [("info", self._expected(kind, dry_run=False))]

    @pytest.mark.parametrize("kind", ["privacy.sync", "user.restore"])
    def test_a_dry_run_demotion_is_audited_as_a_preview(self, app_sessions, monkeypatch, kind):
        """`rows.visibility` has no cell: a dry run of it returns before the privacy pass runs at all."""
        state = self._state(app_sessions, monkeypatch, demoted=self.DEMOTED)

        jobs._HANDLERS[kind](state, {**self.KINDS[kind], "dry_run": True})

        assert self._audited(app_sessions) == [("info", self._expected(kind, dry_run=True))]

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_a_demotion_is_audited_when_another_account_blocked_the_pass(self, app_sessions, monkeypatch, kind):
        """The row is already off Home when the blocker raises, and the retry's converge finds nothing left to
        demote — so a record written only on success would be lost for good. Driven through the queue and read
        back from a fresh session."""
        state = self._state(app_sessions, monkeypatch, demoted=self.DEMOTED, blocked=True)
        job_id = jobs.enqueue(app_sessions, kind, self.KINDS[kind], max_attempts=1)

        drain(state)

        assert _job(app_sessions, job_id).status == "failed"
        assert self._audited(app_sessions) == [("info", self._expected(kind, dry_run=False))]

    @pytest.mark.parametrize("kind", list(KINDS))
    def test_a_pass_that_demoted_nothing_adds_no_event(self, app_sessions, monkeypatch, kind):
        """`privacy.sync` can fire every 30 minutes; a pass that moved nothing must not add a record."""
        state = self._state(app_sessions, monkeypatch, demoted=[])

        jobs._HANDLERS[kind](state, self.KINDS[kind])

        assert self._audited(app_sessions) == []


class TestSyncCheckAuditsWhatItConverged:
    """`sync.check` runs converge on its own — no sweep, no share filters — and persists no run, so neither the
    rows it took off Home nor the orphans it DELETED once the owner pressed Fix became events; the deletes were
    named only in the job's result (plex-safety rule 10).

    A pass without `confirmed` is not a preview: the nightly one still demotes for real, orphans included. Only
    a dry run is marked as one, the way `run.sweep` and `run.privacy_sync` mark theirs. Same harness as the
    preview class above, over a real database, with converge recording exactly what the engine records."""

    _base_state = TestSyncCheckPreviewsWhatItWouldDelete._state
    ORPHAN: ClassVar[dict] = {
        "label": "Shortlist_ghost",
        "title": "Picked for Ghost",
        "rating_key": 4103,
        "library_key": "1",
        "library": "Movies",
    }
    PAUSED: ClassVar[dict] = {
        "label": "Shortlist_sarah",
        "title": "Picked for Sarah",
        "rating_key": 4101,
        "library_key": "1",
        "library": "Movies",
        "reason": "paused",
    }
    REASON = (
        "its label names no one Shortlist knows (the person was removed from the server or from Shortlist) "
        "and the roster read was complete, so the collection was deleted"
    )

    def _state(self, app_sessions, monkeypatch, *, orphan: bool, paused: bool, forced_dry_run: bool = False):
        from shortlist.engine import pipeline

        def fake_converge(ctx, promoted, report, *, may_delete=None):
            # The real converge's recording, branch for branch: an orphan is deleted only with authority (in a
            # dry run, recorded as the delete it would be) and demoted without it.
            if paused:
                report.converge_demotions.append(dict(self.PAUSED))
            if orphan and may_delete:
                report.orphan_deletions.append(dict(self.ORPHAN))
            elif orphan:
                report.converge_demotions.append({**self.ORPHAN, "reason": "unknown_owner"})
            report.converged = sorted(entry["label"] for entry in report.converge_demotions)
            report.orphans_removed = [entry["label"] for entry in report.orphan_deletions]
            announce(ctx, report)

        monkeypatch.setattr(pipeline, "converge_phase", fake_converge)
        state = self._base_state(
            forced_dry_run=forced_dry_run, sections=[MagicMock(type="movie", key="1", title="Movies")]
        )
        state.sessions = app_sessions
        return state

    def _audited(self, app_sessions) -> list[tuple[str, str, dict]]:
        with app_sessions() as session:
            events = session.query(Event).filter(Event.scope.in_(("run.demote", "run.orphan_delete")))
            return [(e.scope, e.level, e.message) for e in events.order_by(Event.id)]

    def _deleted(self, *, dry_run: bool) -> tuple[str, str, dict]:
        fields = {"run_id": None, "dry_run": dry_run, "reason": self.REASON, "deleted": [self.ORPHAN]}
        return ("run.orphan_delete", "warning", {**fields, "job": "sync.check"})

    @staticmethod
    def _demoted(entries: list[dict], *, dry_run: bool) -> tuple[str, str, dict]:
        return ("run.demote", "info", {"run_id": None, "dry_run": dry_run, "demoted": entries, "job": "sync.check"})

    def test_pressing_fix_audits_the_orphan_it_deleted(self, app_sessions, monkeypatch):
        state = self._state(app_sessions, monkeypatch, orphan=True, paused=False)

        jobs._HANDLERS["sync.check"](state, {"confirmed": True})

        assert self._audited(app_sessions) == [self._deleted(dry_run=False)]

    def test_pressing_fix_audits_the_row_it_took_off_home(self, app_sessions, monkeypatch):
        state = self._state(app_sessions, monkeypatch, orphan=False, paused=True)

        jobs._HANDLERS["sync.check"](state, {"confirmed": True})

        assert self._audited(app_sessions) == [self._demoted([self.PAUSED], dry_run=False)]

    def test_a_converge_that_raises_has_already_audited_what_it_deleted(self, app_sessions, monkeypatch):
        from shortlist.engine import pipeline

        state = self._state(app_sessions, monkeypatch, orphan=True, paused=False)
        converge = pipeline.converge_phase

        def converge_then_fail(ctx, promoted, report, **kwargs):
            converge(ctx, promoted, report, **kwargs)
            raise ConnectionError("plex went away")

        monkeypatch.setattr(pipeline, "converge_phase", converge_then_fail)

        with pytest.raises(ConnectionError):
            jobs._HANDLERS["sync.check"](state, {"confirmed": True})

        assert self._audited(app_sessions) == [self._deleted(dry_run=False)]

    def test_the_nightly_pass_audits_its_demotions_as_real_writes(self, app_sessions, monkeypatch):
        """No `confirmed` withholds the DELETE, not the write: the orphan is still taken off every surface, so
        it is audited as a demotion that happened — and there is no delete to record."""
        state = self._state(app_sessions, monkeypatch, orphan=True, paused=True)

        jobs._HANDLERS["sync.check"](state, {})

        demoted = [self.PAUSED, {**self.ORPHAN, "reason": "unknown_owner"}]
        assert self._audited(app_sessions) == [self._demoted(demoted, dry_run=False)]

    @pytest.mark.parametrize(
        ("payload", "forced"),
        [({"dry_run": True}, False), ({"confirmed": True}, True)],
        ids=["preview", "fix-under-safe-mode"],
    )
    def test_a_dry_run_audits_what_it_would_do_as_a_preview(self, app_sessions, monkeypatch, payload, forced):
        """Safe mode turns a pressed Fix into a preview, so the marking follows the flag that governed the
        writes, not the one the caller sent."""
        state = self._state(app_sessions, monkeypatch, orphan=True, paused=True, forced_dry_run=forced)

        jobs._HANDLERS["sync.check"](state, payload)

        assert self._audited(app_sessions) == [
            self._demoted([self.PAUSED], dry_run=True),
            self._deleted(dry_run=True),
        ]

    def test_a_delete_is_audited_when_the_shelf_pass_after_it_fails(self, app_sessions, monkeypatch):
        """The collection is gone from Plex before the shelf pass reads the libraries, and the retry's converge
        finds nothing left to delete — so a record written only on success would be lost for good. Driven
        through the queue and read back from a fresh session."""
        from shortlist.engine.plex import indexes

        state = self._state(app_sessions, monkeypatch, orphan=True, paused=False)

        def unreachable(*args, **kwargs):
            raise RuntimeError("PMS went away")

        monkeypatch.setattr(indexes, "build_indexes", unreachable)
        job_id = jobs.enqueue(app_sessions, "sync.check", {"confirmed": True}, max_attempts=1)

        drain(state)

        assert _job(app_sessions, job_id).status == "failed"
        assert self._audited(app_sessions) == [self._deleted(dry_run=False)]

    @pytest.mark.parametrize("payload", [{}, {"confirmed": True}, {"dry_run": True}], ids=["nightly", "fix", "preview"])
    def test_a_check_with_nothing_to_fix_adds_no_event(self, app_sessions, monkeypatch, payload):
        """The nightly pass usually finds nothing; it must not add an empty record every night."""
        state = self._state(app_sessions, monkeypatch, orphan=False, paused=False)

        jobs._HANDLERS["sync.check"](state, payload)

        assert self._audited(app_sessions) == []


class TestLibraryIndexJob:
    def _state(self, app_sessions, table, sections, signature="1:1"):
        plex = MagicMock()
        plex.sections.return_value = sections
        plex.section_signature.return_value = signature
        plex.placeholder_keys.return_value = frozenset()
        ctx = SimpleNamespace(plex=plex, library_table=table, config=SimpleNamespace(dry_run=False))
        service = SimpleNamespace(build_context=lambda **kwargs: ctx, embedder=None)
        return SimpleNamespace(sessions=app_sessions, run_service=service)

    def test_it_indexes_every_library_and_forgets_gone_ones(self, app_sessions, tmp_path):
        table = LibraryTable(tmp_path / "library.db")
        table.replace_section("9", "old", [])
        films = MagicMock(key="1", type="movie", title="Films")
        films.all.return_value = []

        result = jobs._HANDLERS["library.index"](self._state(app_sessions, table, [films]), {})

        assert table.section_keys() == {"1"}
        assert "0 titles" in result["detail"]

    @pytest.mark.parametrize(
        ("running", "kind"),
        [
            ("library.index", "library.index"),
            ("library.index", "library.update"),
            ("watchlists.read", "watchlists.read"),
        ],
    )
    def test_one_waits_for_the_other_to_finish(self, state, running, kind):
        jobs._HANDLERS[kind] = lambda st, payload: {}
        with state.sessions() as session:
            session.add(Job(kind=running, status="running", payload={}))
            session.commit()
        job_id = jobs.enqueue(state.sessions, kind)

        drain(state)
        assert (_job(state.sessions, job_id).status, _job(state.sessions, job_id).attempts) == ("queued", 0)

        with state.sessions() as session:
            session.query(Job).filter_by(status="running").delete()
            session.commit()
        drain(state)
        assert _job(state.sessions, job_id).status == "done"

    def test_waiting_watchlist_reads_leave_the_job_slots_free(self, state):
        """Each used to be claimed at once, and three of them held every slot a backup or an email needs."""
        for kind in ("watchlists.read", "backup.take"):
            jobs._HANDLERS[kind] = lambda st, payload: {}
        with state.sessions() as session:
            session.add(Job(kind="watchlists.read", status="running", payload={}))
            session.commit()
        waiting = [jobs.enqueue(state.sessions, "watchlists.read") for _ in range(3)]
        backup = jobs.enqueue(state.sessions, "backup.take")

        drain(state)

        assert _job(state.sessions, backup).status == "done"
        assert [_job(state.sessions, job_id).status for job_id in waiting] == ["queued"] * 3

    def test_a_library_that_cannot_be_read_fails_the_job(self, app_sessions, tmp_path):
        films = MagicMock(key="1", type="movie", title="Films")
        films.all.side_effect = RuntimeError("Plex is down")
        state = self._state(app_sessions, LibraryTable(tmp_path / "library.db"), [films])

        with pytest.raises(RuntimeError, match="could not index 1 of 1"):
            jobs._HANDLERS["library.index"](state, {})


@pytest.mark.parametrize(("payload", "quiet"), [({"scheduled": True}, True), ({}, False)])
def test_a_clear_out_with_nothing_to_clear_is_quiet_only_on_the_timer(app_sessions, payload, quiet):
    """Pressed by hand, its result has to reach the Jobs page, or the spinner there never ends."""
    result = jobs._HANDLERS["maintenance.prune"](SimpleNamespace(sessions=app_sessions), payload)

    assert result["detail"] == jobs.NOTHING_TO_CLEAR
    assert result["quiet"] is quiet


@pytest.mark.parametrize("payload", [{"scheduled": True}, {}], ids=["timer", "by hand"])
@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize(
    ("kind", "work"),
    [
        ("watchlists.read", "requests.watchlists.run_watchlists"),
        ("trailers.choose", "trailers.ask_ai.run_choose"),
        ("trailers.prepare", "trailers.prepare.run_prepare"),
        ("email.send", "email.sender.run_email"),
    ],
)
def test_a_pass_that_changed_nothing_is_quiet_only_on_the_timer(monkeypatch, kind, work, changed, payload):
    """A tab that saw it start by hand shows a spinner until the finished job reaches it."""
    monkeypatch.setattr(
        f"shortlist.server.services.{work}", lambda state, *_, **__: {"detail": "Done", "quiet": not changed}
    )

    result = jobs._HANDLERS[kind](SimpleNamespace(), payload)
    if inspect.iscoroutine(result):
        result = asyncio.run(result)

    assert result == {"detail": "Done", "quiet": bool(payload) and not changed}
