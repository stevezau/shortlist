"""The queue's own bookkeeping: who owns a claimed job, and what a locked database or a dead process may cost."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from loguru import logger
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from shortlist.server.db.models import Event, Job
from shortlist.server.services import jobs


@pytest.fixture(autouse=True)
def _isolate_handlers():
    original = dict(jobs._HANDLERS)
    yield
    jobs._HANDLERS.clear()
    jobs._HANDLERS.update(original)


@pytest.fixture
def state(app_sessions):
    return SimpleNamespace(sessions=app_sessions, run_service=None)


@pytest.fixture
def log_lines() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lines.append, format="{message}\n{exception}")
    yield lines
    logger.remove(sink)


def _locked() -> OperationalError:
    return OperationalError("UPDATE jobs", {}, Exception("database is locked"))


def _get(sessions, job_id: int) -> Job:
    with sessions() as session:
        return session.get(Job, job_id)


def _running(sessions, *, attempts: int, max_attempts: int, started_at: datetime | None) -> int:
    with sessions() as session:
        job = Job(
            kind="user.cleanup",
            payload={},
            status="running",
            attempts=attempts,
            max_attempts=max_attempts,
            started_at=started_at,
        )
        session.add(job)
        session.commit()
        return job.id


class TestAJobThatKillsTheProcess:
    @pytest.mark.parametrize(("attempts", "max_attempts"), [(1, 1), (3, 3)])
    def test_it_gets_one_recovery_pass_beyond_its_limit(self, app_sessions, attempts, max_attempts):
        job_id = _running(app_sessions, attempts=attempts, max_attempts=max_attempts, started_at=datetime.now(UTC))

        assert jobs.recover_stale(app_sessions, boot=True) == 1
        assert _get(app_sessions, job_id).status == "queued"

    @pytest.mark.parametrize(("attempts", "max_attempts"), [(2, 1), (4, 3)])
    def test_past_that_it_fails_and_alerts_instead_of_running_again(self, app_sessions, attempts, max_attempts):
        job_id = _running(app_sessions, attempts=attempts, max_attempts=max_attempts, started_at=datetime.now(UTC))

        assert jobs.recover_stale(app_sessions, boot=True) == 0

        job = _get(app_sessions, job_id)
        assert job.status == "failed"
        assert "stopped while running" in job.error
        with app_sessions() as session:
            assert session.query(Event).filter_by(scope="job.failed").count() == 1

    def test_a_job_claimed_but_never_started_gets_its_attempt_back(self, app_sessions):
        job_id = _running(app_sessions, attempts=2, max_attempts=1, started_at=None)

        assert jobs.recover_stale(app_sessions, boot=True) == 1

        job = _get(app_sessions, job_id)
        assert (job.status, job.attempts) == ("queued", 1)


class TestTheSweepLeavesThisProcesssJobsAlone:
    def test_a_claimed_job_older_than_the_stale_age_is_not_requeued(self, app_sessions):
        jobs.handler("t.ok")(lambda st, payload: {})
        job_id = jobs.enqueue(app_sessions, "t.ok")
        assert jobs._claim(app_sessions) == (job_id, "t.ok")
        with app_sessions() as session:
            session.get(Job, job_id).started_at = datetime.now(UTC) - jobs.STALE_AFTER - timedelta(hours=1)
            session.commit()

        assert jobs.recover_stale(app_sessions) == 0
        assert _get(app_sessions, job_id).status == "running"


class TestALockedDatabase:
    def _two_writers(self, sessions, ran: list[str]) -> tuple[int, int]:
        jobs._HANDLERS["user.cleanup"] = lambda st, payload: ran.append(payload["slug"]) or {}
        first = jobs.enqueue(sessions, "user.cleanup", {"slug": "sarah"})
        second = jobs.enqueue(sessions, "user.cleanup", {"slug": "mike"})
        return first, second

    def _fail_start_of(self, monkeypatch, job_id: int) -> None:
        real = jobs._start

        def start(sessions, wanted):
            if wanted == job_id:
                raise _locked()
            return real(sessions, wanted)

        monkeypatch.setattr(jobs, "_start", start)

    def test_a_writer_that_cannot_start_is_put_back_and_the_next_one_still_runs(
        self, state, app_sessions, monkeypatch, log_lines
    ):
        ran: list[str] = []
        first, second = self._two_writers(app_sessions, ran)
        self._fail_start_of(monkeypatch, first)

        asyncio.run(jobs.run_pending(state))

        assert ran == ["mike"]
        put_back = _get(app_sessions, first)
        assert (put_back.status, put_back.attempts) == ("queued", 0)
        assert _get(app_sessions, second).status == "done"
        assert any("OperationalError" in line for line in log_lines)

    def test_a_job_that_cannot_be_put_back_either_is_reclaimed_by_the_sweep(self, state, app_sessions, monkeypatch):
        ran: list[str] = []
        first, _ = self._two_writers(app_sessions, ran)
        self._fail_start_of(monkeypatch, first)

        def release(sessions, job_id):
            raise _locked()

        monkeypatch.setattr(jobs, "_release", release)
        asyncio.run(jobs.run_pending(state))

        assert ran == ["mike"]
        assert jobs.recover_stale(app_sessions) == 1
        put_back = _get(app_sessions, first)
        assert (put_back.status, put_back.attempts) == ("queued", 0)

    def test_recording_a_success_is_retried_and_never_turns_into_a_failure(self, state, app_sessions, monkeypatch):
        ran: list[str] = []
        jobs.handler("t.ok")(lambda st, payload: ran.append("ran") or {})
        job_id = jobs.enqueue(app_sessions, "t.ok")
        real = jobs._finish
        calls: list[dict] = []

        def finish(sessions, wanted, **outcome):
            calls.append(outcome)
            if len(calls) == 1:
                raise _locked()
            real(sessions, wanted, **outcome)

        monkeypatch.setattr(jobs, "_finish", finish)
        asyncio.run(jobs.run_pending(state))

        assert ran == ["ran"]
        assert calls == [{"result": {}}, {"result": {}}]
        assert _get(app_sessions, job_id).status == "done"

    def test_an_outcome_that_never_lands_is_left_for_the_sweep(self, state, app_sessions, monkeypatch):
        jobs.handler("t.ok")(lambda st, payload: {})
        job_id = jobs.enqueue(app_sessions, "t.ok")

        def finish(sessions, wanted, **outcome):
            raise _locked()

        monkeypatch.setattr(jobs, "_finish", finish)
        asyncio.run(jobs.run_pending(state))

        assert jobs.recover_stale(app_sessions) == 1
        assert _get(app_sessions, job_id).status == "queued"


class TestTheQueueStaysOffTheEventLoop:
    def test_claim_start_and_finish_run_on_another_thread(self, state, app_sessions, monkeypatch):
        jobs.handler("t.ok")(lambda st, payload: {})
        jobs.enqueue(app_sessions, "t.ok")
        seen: dict[str, int] = {}
        for name in ("_claim", "_start", "_finish"):
            real = getattr(jobs, name)

            def spy(*args, _name=name, _real=real, **kwargs):
                seen[_name] = threading.get_ident()
                return _real(*args, **kwargs)

            monkeypatch.setattr(jobs, name, spy)

        async def scenario() -> int:
            await jobs.run_pending(state)
            return threading.get_ident()

        loop_thread = asyncio.run(scenario())

        assert set(seen) == {"_claim", "_start", "_finish"}
        assert loop_thread not in seen.values()

    def test_an_empty_queue_never_takes_the_write_lock(self, app_sessions):
        statements: list[str] = []
        engine = app_sessions.kw["bind"]

        def record(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            assert jobs._claim(app_sessions) is None
        finally:
            event.remove(engine, "before_cursor_execute", record)

        assert statements
        assert not any("BEGIN IMMEDIATE" in s for s in statements)


class TestARunStartingMidway:
    def test_a_history_sync_claimed_before_a_run_goes_back_on_the_queue(self, app_sessions, monkeypatch):
        ran: list[str] = []

        async def sync(st, payload):
            ran.append("history")
            return {}

        jobs._HANDLERS["sync.history"] = sync
        job_id = jobs.enqueue(app_sessions, "sync.history")
        running = {"now": False}
        service = SimpleNamespace(is_running=lambda: running["now"])
        state = SimpleNamespace(sessions=app_sessions, run_service=service)
        real = jobs._start

        def start(sessions, wanted):
            running["now"] = True  # the run starts after the claim
            return real(sessions, wanted)

        monkeypatch.setattr(jobs, "_start", start)
        asyncio.run(jobs.run_pending(state))

        assert ran == []
        job = _get(app_sessions, job_id)
        assert (job.status, job.attempts) == ("queued", 0)

    def test_a_playback_wake_credits_the_play_during_a_run(self, app_sessions):
        ran: list[str] = []
        jobs._HANDLERS["watch.reconcile"] = lambda st, payload: ran.append("credit") or {}
        jobs.enqueue(app_sessions, "watch.reconcile")
        busy = SimpleNamespace(sessions=app_sessions, run_service=SimpleNamespace(is_running=lambda: True))

        assert asyncio.run(jobs.drain_kind(busy, "watch.reconcile")) == 1
        assert ran == ["credit"]
