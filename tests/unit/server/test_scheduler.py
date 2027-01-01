"""Per-row scheduler: each enabled row is grouped by its own cron; rows sharing a cron fire together,
and a blank/disabled/invalid cron never fires. There is no global schedule."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from apscheduler.events import EVENT_JOB_ERROR, JobExecutionEvent

from shortlist.server import notifications
from shortlist.server import scheduler as scheduler_mod
from shortlist.server.catalogs import get_setting_definition
from shortlist.server.db.models import Collection, Event, Job, Run, Setting
from shortlist.server.schedule_defaults import DEFAULT_CRONS, SCHEDULE_FAILED_SCOPE
from shortlist.server.scheduler import (
    _OFF_ABLE,
    _SETTINGS_JOBS,
    _make_job,
    _queue_and_drain,
    build_scheduler,
    crontab_trigger,
    rebuild_schedule,
    schedule_groups,
)
from shortlist.server.services import job_catalog, jobs
from shortlist.server.services.backup import _saved_backup_limit
from shortlist.server.settings_store import SettingsStore
from tests.log_support import captured_messages

_SCHEDULED = [entry for entry in job_catalog.CATALOG if entry.schedule_job_id]


@pytest.fixture
def app(threaded_sessions):
    return SimpleNamespace(state=SimpleNamespace(sessions=threaded_sessions))


def _add(factory, slug: str, schedule: str, *, enabled: bool = True) -> None:
    with factory() as session:
        session.add(Collection(slug=slug, name=slug, schedule=schedule, enabled=enabled))
        session.commit()


class TestScheduleGroups:
    def test_rows_sharing_a_cron_group_and_blank_schedules_never_fire(self, app):
        factory = app.state.sessions
        _add(factory, "a", "30 3 * * *")
        _add(factory, "b", "30 3 * * *")  # same cron as a -> one job fires both
        _add(factory, "c", "0 6 * * *")  # its own cron -> its own job
        _add(factory, "d", "")  # no schedule -> never fires

        groups = schedule_groups(app)

        assert set(groups) == {"30 3 * * *", "0 6 * * *"}  # 'd' contributes no job
        assert len(groups["30 3 * * *"]) == 2  # a + b run together
        assert len(groups["0 6 * * *"]) == 1

    def test_disabled_and_invalid_crons_are_skipped_not_crashed(self, app):
        factory = app.state.sessions
        _add(factory, "off", "30 3 * * *", enabled=False)  # disabled -> excluded
        _add(factory, "bad", "not a valid cron")  # invalid -> skipped, never raises
        _add(factory, "good", "0 4 * * *")

        groups = schedule_groups(app)

        assert set(groups) == {"0 4 * * *"}


class TestSchedulerLateness:
    @staticmethod
    def _missed_events(app: SimpleNamespace) -> list[Event]:
        with app.state.sessions() as session:
            return session.query(Event).filter(Event.scope == "schedule.missed").all()

    @staticmethod
    async def _submit(scheduler, job, run_times: list[datetime]) -> None:
        """The executor's own submit path, so APScheduler applies its lateness check and dispatches the event."""
        executor = scheduler._lookup_executor("default")
        executor.submit_job(job, run_times)
        for _ in range(100):
            if not executor._pending_futures:
                break
            await asyncio.sleep(0)
        assert not executor._pending_futures

    def test_a_row_run_still_starts_when_it_is_minutes_late(
        self, app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Owner decision 2026-10-02: a row run is never skipped for being late."""
        from apscheduler.executors import base

        from tests.conftest import freeze_clock

        cron = "0 2 * * *"
        _add(app.state.sessions, "a", cron)
        start_run = AsyncMock()
        app.state.run_service = SimpleNamespace(start_run=start_run)
        due = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
        freeze_clock(monkeypatch, base, due + timedelta(minutes=10))

        async def execute() -> None:
            scheduler = build_scheduler(app)
            scheduler.start(paused=True)
            try:
                await self._submit(scheduler, scheduler.get_job(f"row-schedule::{cron}"), [due])
            finally:
                scheduler.shutdown(wait=False)
                await asyncio.sleep(0)

        asyncio.run(execute())

        start_run.assert_awaited_once_with(trigger="schedule", dry_run=False, collection_ids=schedule_groups(app)[cron])
        assert self._missed_events(app) == []

    def test_a_non_row_job_later_than_the_grace_is_still_skipped_and_recorded(
        self, app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apscheduler.executors import base

        from shortlist.server import scheduler as scheduler_module
        from tests.conftest import freeze_clock

        queue = AsyncMock()
        monkeypatch.setattr(scheduler_module, "_queue_and_drain", queue)
        due = datetime(2026, 1, 1, 4, 17, tzinfo=UTC)
        now = due + timedelta(seconds=31)
        freeze_clock(monkeypatch, base, now)
        freeze_clock(monkeypatch, scheduler_module, now)

        async def execute() -> None:
            scheduler = scheduler_module.build_scheduler(app)
            scheduler.start(paused=True)
            try:
                job = scheduler.get_job(scheduler_module.WATCH_SYNC_JOB_ID)
                assert job.misfire_grace_time == 30
                await self._submit(scheduler, job, [due])
            finally:
                scheduler.shutdown(wait=False)
                await asyncio.sleep(0)

        asyncio.run(execute())

        queue.assert_not_awaited()
        assert [(e.level, e.message) for e in self._missed_events(app)] == [
            (
                "warning",
                {
                    "job": "watch-sync",
                    "name": "Sync watch history",
                    "scheduled_for": "2026-01-01T04:17:00+00:00",
                    "late_by_s": 31,
                },
            )
        ]

    def test_the_missed_job_audit_is_written_off_the_event_loop(
        self, app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A miss happens when the loop is already congested; a blocking SQLite commit there would stall it further."""
        from apscheduler.executors import base

        from shortlist.server import scheduler as scheduler_module
        from shortlist.server.services import audit
        from tests.conftest import freeze_clock

        monkeypatch.setattr(scheduler_module, "_queue_and_drain", AsyncMock())
        due = datetime(2026, 1, 1, 4, 17, tzinfo=UTC)
        now = due + timedelta(seconds=31)
        freeze_clock(monkeypatch, base, now)
        freeze_clock(monkeypatch, scheduler_module, now)
        real_write_audit = audit.write_audit
        written_on_loop: list[bool] = []

        def spy(*args, **kwargs) -> None:
            try:
                asyncio.get_running_loop()
                written_on_loop.append(True)
            except RuntimeError:
                written_on_loop.append(False)
            real_write_audit(*args, **kwargs)

        monkeypatch.setattr(audit, "write_audit", spy)

        async def execute() -> None:
            scheduler = scheduler_module.build_scheduler(app)
            scheduler.start(paused=True)
            try:
                await self._submit(scheduler, scheduler.get_job(scheduler_module.WATCH_SYNC_JOB_ID), [due])
                deadline = asyncio.get_running_loop().time() + 5
                while not self._missed_events(app) and asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(0.01)
            finally:
                scheduler.shutdown(wait=False)
                await asyncio.sleep(0)

        asyncio.run(execute())

        assert written_on_loop == [False]
        assert [(e.level, e.message) for e in self._missed_events(app)] == [
            (
                "warning",
                {
                    "job": "watch-sync",
                    "name": "Sync watch history",
                    "scheduled_for": "2026-01-01T04:17:00+00:00",
                    "late_by_s": 31,
                },
            )
        ]

    def test_several_missed_row_fire_times_start_one_run(
        self, app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An event loop blocked across several fire times catches up with ONE run, for the newest of them."""
        from apscheduler.events import EVENT_JOB_EXECUTED, EVENT_JOB_MISSED
        from apscheduler.executors import base as executor_base
        from apscheduler.schedulers import base as scheduler_base

        from tests.conftest import freeze_clock

        cron = "0 2 * * *"
        _add(app.state.sessions, "a", cron)
        start_run = AsyncMock()
        app.state.run_service = SimpleNamespace(start_run=start_run)
        outcomes: list[tuple[int, datetime]] = []

        def record(event: JobExecutionEvent) -> None:
            outcomes.append((event.code, event.scheduled_run_time))

        async def execute() -> datetime:
            scheduler = build_scheduler(app)
            scheduler.add_listener(record, EVENT_JOB_EXECUTED | EVENT_JOB_MISSED)
            scheduler.start(paused=True)
            try:
                job = scheduler.get_job(f"row-schedule::{cron}")
                first = job.trigger.get_next_fire_time(None, datetime(2026, 1, 1, tzinfo=UTC))
                second = job.trigger.get_next_fire_time(first, first)
                third = job.trigger.get_next_fire_time(second, second)
                job.modify(next_run_time=first)
                now = third + timedelta(minutes=10)
                freeze_clock(monkeypatch, scheduler_base, now)
                freeze_clock(monkeypatch, executor_base, now)
                # The real wakeup path: `_process_jobs` finds all three fire times due at once.
                scheduler.resume()
                executor = scheduler._lookup_executor("default")
                for _ in range(100):
                    await asyncio.sleep(0)
                    if outcomes and not executor._pending_futures:
                        break
                return third
            finally:
                scheduler.shutdown(wait=False)
                await asyncio.sleep(0)

        newest = asyncio.run(execute())

        assert outcomes == [(EVENT_JOB_EXECUTED, newest)]
        start_run.assert_awaited_once_with(trigger="schedule", dry_run=False, collection_ids=schedule_groups(app)[cron])

    def test_row_jobs_keep_the_never_skip_rule_after_a_schedule_rebuild(
        self, app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apscheduler.executors import base

        from tests.conftest import freeze_clock

        cron = "0 2 * * *"
        _add(app.state.sessions, "a", cron)
        start_run = AsyncMock()
        app.state.run_service = SimpleNamespace(start_run=start_run)
        due = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)
        freeze_clock(monkeypatch, base, due + timedelta(minutes=10))

        async def execute() -> None:
            scheduler = build_scheduler(app)
            app.state.scheduler = scheduler
            scheduler.start(paused=True)
            try:
                # One cron re-registered with a new member, and one registered for the first time.
                _add(app.state.sessions, "b", cron)
                _add(app.state.sessions, "c", "30 5 * * 1")
                rebuild_schedule(app)
                grace = {job.id: job.misfire_grace_time for job in scheduler.get_jobs()}
                rows = {job_id: g for job_id, g in grace.items() if job_id.startswith("row-schedule::")}
                assert rows == {f"row-schedule::{cron}": None, "row-schedule::30 5 * * 1": None}
                assert {g for job_id, g in grace.items() if job_id not in rows} == {30}
                await self._submit(scheduler, scheduler.get_job(f"row-schedule::{cron}"), [due])
            finally:
                scheduler.shutdown(wait=False)
                await asyncio.sleep(0)

        asyncio.run(execute())

        start_run.assert_awaited_once_with(trigger="schedule", dry_run=False, collection_ids=schedule_groups(app)[cron])
        assert len(schedule_groups(app)[cron]) == 2
        assert self._missed_events(app) == []

    def test_a_due_row_job_still_fires_after_a_schedule_rebuild(self, app: SimpleNamespace) -> None:
        """A rebuild that lands while the loop is stalled used to recompute the fire time from now, which
        dropped a job that was due but not yet dispatched."""

        cron = "0 2 * * *"
        _add(app.state.sessions, "a", cron)
        due = datetime.now(UTC) - timedelta(minutes=10)

        async def execute() -> datetime | None:
            scheduler = build_scheduler(app)
            app.state.scheduler = scheduler
            scheduler.start(paused=True)
            try:
                scheduler.get_job(f"row-schedule::{cron}").modify(next_run_time=due)
                _add(app.state.sessions, "b", cron)
                rebuild_schedule(app)
                return scheduler.get_job(f"row-schedule::{cron}").next_run_time
            finally:
                scheduler.shutdown(wait=False)
                await asyncio.sleep(0)

        assert asyncio.run(execute()) == due

    @pytest.mark.parametrize(("new_cron", "carried"), [("0 3 * * *", True), ("0 5 * * *", False)])
    def test_a_rebuild_keeps_a_due_fixed_job_due_unless_its_cron_changed(
        self, app: SimpleNamespace, new_cron: str, carried: bool
    ) -> None:
        due = datetime.now(UTC) - timedelta(minutes=10)

        async def execute() -> datetime:
            scheduler = build_scheduler(app)
            app.state.scheduler = scheduler
            scheduler.start(paused=True)
            try:
                scheduler.get_job("db-backup").modify(next_run_time=due)
                with app.state.sessions() as session:
                    SettingsStore(session).set("backup.cron", new_cron)
                rebuild_schedule(app)
                return scheduler.get_job("db-backup").next_run_time
            finally:
                scheduler.shutdown(wait=False)
                await asyncio.sleep(0)

        assert (asyncio.run(execute()) == due) is carried

    def test_a_missed_timer_job_is_named_from_the_jobs_catalogue(self, app: SimpleNamespace) -> None:
        from apscheduler.events import EVENT_JOB_MISSED, JobExecutionEvent

        scheduler = build_scheduler(app)
        due = datetime(2026, 1, 1, 4, 17, tzinfo=UTC)

        scheduler._dispatch_event(JobExecutionEvent(EVENT_JOB_MISSED, "watch-sync", "default", due))

        [event] = self._missed_events(app)
        assert event.message["job"] == "watch-sync"
        assert event.message["name"] == "Sync watch history"
        assert event.message["scheduled_for"] == "2026-01-01T04:17:00+00:00"

    def test_a_missed_job_is_queued_for_the_webhook_when_the_owner_chose_it(self, app: SimpleNamespace) -> None:
        from apscheduler.events import EVENT_JOB_MISSED, JobExecutionEvent

        with app.state.sessions() as session:
            store = SettingsStore(session)
            store.set("notify.webhook.enabled", True)
            store.set("notify.webhook.events", ["job.skipped"])
        scheduler = build_scheduler(app)
        due = datetime(2026, 1, 1, 4, 17, tzinfo=UTC)

        scheduler._dispatch_event(JobExecutionEvent(EVENT_JOB_MISSED, "watch-sync", "default", due))

        with app.state.sessions() as session:
            [job] = session.query(Job).filter(Job.kind == "notify.send").all()
        assert job.payload["item"]["event"] == "job.skipped"
        assert "Sync watch history" in job.payload["item"]["title"]

    def test_the_slow_reads_have_ticks_of_their_own(self, app: SimpleNamespace, monkeypatch) -> None:
        """A share-filter fix waiting to be tried again must not wait out the AI choosing everyone's titles."""
        whole, narrow = AsyncMock(), AsyncMock()
        monkeypatch.setattr(jobs, "run_pending", whole)
        monkeypatch.setattr(jobs, "drain_kind", narrow)
        scheduler = build_scheduler(app)

        ran = {}
        for job_id in ("jobs.drain", "library.drain", "trailers.drain"):
            narrow.reset_mock()
            asyncio.run(scheduler.get_job(job_id).func())
            ran[job_id] = {call.args[1] for call in narrow.await_args_list}

        whole.assert_awaited_once_with(app.state, leave=jobs.SLOW_READS)
        assert ran == {"jobs.drain": set(), "library.drain": jobs.LIBRARY_READS, "trailers.drain": {"trailers.choose"}}

    @pytest.mark.parametrize(
        "job_id",
        ["jobs.drain", "library.drain", "trailers.drain", "jobs.sweep", "request-landings", "runs-catch-up"],
    )
    def test_a_drain_tick_missed_or_skipped_writes_nothing(self, app: SimpleNamespace, job_id: str) -> None:
        """The worker ticks every minute; `jobs.drain` hit max_instances 27 times in 8 days on a live server."""
        from apscheduler.events import (
            EVENT_JOB_MAX_INSTANCES,
            EVENT_JOB_MISSED,
            JobExecutionEvent,
            JobSubmissionEvent,
        )

        _add(app.state.sessions, "a", "0 2 * * *")
        scheduler = build_scheduler(app)
        due = datetime(2026, 1, 1, 2, 0, tzinfo=UTC)

        scheduler._dispatch_event(JobExecutionEvent(EVENT_JOB_MISSED, job_id, "default", due))
        # A row run that could not start because the last one is still going is not a missed schedule.
        for skipped in (job_id, "row-schedule::0 2 * * *"):
            scheduler._dispatch_event(JobSubmissionEvent(EVENT_JOB_MAX_INSTANCES, skipped, "default", [due]))

        assert self._missed_events(app) == []

    def test_a_failed_run_is_looked_for_every_5_minutes_and_a_tick_that_raises_is_logged(
        self, app: SimpleNamespace, monkeypatch
    ) -> None:
        from shortlist.server.scheduler import CATCH_UP_JOB_ID
        from shortlist.server.services.runs import catch_up

        tick = AsyncMock(side_effect=RuntimeError("no"))
        monkeypatch.setattr(catch_up, "tick", tick)
        job = build_scheduler(app).get_job(CATCH_UP_JOB_ID)

        with captured_messages("ERROR") as lines:
            asyncio.run(job.func())

        assert str(job.trigger) == str(crontab_trigger("*/5 * * * *"))
        tick.assert_awaited_once_with(app)
        assert any("the next tick will try" in line for line in lines)

    def test_the_listener_is_registered_once_after_a_schedule_rebuild(self, app: SimpleNamespace) -> None:
        from apscheduler.events import EVENT_JOB_MISSED, JobExecutionEvent

        cron = "0 2 * * *"
        _add(app.state.sessions, "a", cron)
        app.state.scheduler = build_scheduler(app)
        rebuild_schedule(app)
        rebuild_schedule(app)

        app.state.scheduler._dispatch_event(
            JobExecutionEvent(EVENT_JOB_MISSED, f"row-schedule::{cron}", "default", datetime(2026, 1, 1, 2, tzinfo=UTC))
        )

        assert len(self._missed_events(app)) == 1

    def test_a_failed_audit_write_does_not_raise_out_of_the_listener(self, app: SimpleNamespace) -> None:
        """APScheduler swallows listener errors itself, so the listener is called directly to prove its own guard."""
        from apscheduler.events import EVENT_JOB_MISSED, JobExecutionEvent

        scheduler = build_scheduler(app)
        [listener] = [callback for callback, mask in scheduler._listeners if mask == EVENT_JOB_MISSED]

        def locked():
            raise RuntimeError("database is locked")

        app.state.sessions = locked
        with captured_messages() as lines:
            listener(JobExecutionEvent(EVENT_JOB_MISSED, "db-backup", "default", datetime(2026, 1, 1, 3, tzinfo=UTC)))

        assert any("db-backup" in line for line in lines), lines


class TestBuildScope:
    """A per-row scheduled run rebuilds ONLY its rows (`build_only`), but the config still exposes
    EVERY row to privacy classification, the share-filter sync, the sweep, and shelf promotion — so
    an out-of-scope SHARED row is never misclassified and over-hidden (the leak-safe guarantee)."""

    def _cfg(self, build_only):
        from shortlist.engine.models import EngineConfig, RowSpec

        personal = RowSpec(slug="picked", name_template="", size=10)
        shared = RowSpec(slug="popular", name_template="Popular", size=10, shared=True)
        cfg = EngineConfig(rows=[personal, shared], rows_defined=True, build_only=build_only)
        return cfg, personal, shared

    def test_scope_limits_should_build_but_not_the_row_view(self):
        cfg, personal, shared = self._cfg(frozenset({"picked"}))
        assert cfg.should_build(personal) is True
        assert cfg.should_build(shared) is False  # out of scope -> not rebuilt this run
        # ...yet BOTH stay visible to the classification/promotion helpers (they iterate the full lists),
        # so the out-of-scope shared row is never dropped from the "what's shared" set and over-hidden.
        assert cfg.per_person_rows() == [personal]
        assert cfg.shared_rows() == [shared]

    def test_a_full_run_builds_every_row(self):
        cfg, personal, shared = self._cfg(None)
        assert cfg.should_build(personal) is True
        assert cfg.should_build(shared) is True


class TestScheduledWorkIsDurable:
    """The three scheduled tasks that keep a server correct BETWEEN runs — roster reconcile, watch
    history, backups — were bare coroutines whose only failure path was `logger.exception`.

    That made them the least observable code in the app and the most consequential when broken: the
    roster sync is what notices a new account and writes the filters that stop them seeing everyone
    else's rows, and the backup is the one thing nobody checks until they need it.
    """

    @pytest.fixture
    def _app_state(self, tmp_path: Path):
        """A real `app.state` — sessions, run_service, config_dir — so the handlers run for real."""
        from starlette.testclient import TestClient

        from tests.shared_app import app_for

        application = app_for(tmp_path / "live")
        with TestClient(application):
            self._state = application.state
            yield

    def _fire(self, app, job_id: str):
        """Run the scheduler job registered under `job_id`, synchronously."""

        job = build_scheduler(app).get_job(job_id)
        assert job is not None, f"no scheduled job {job_id!r}"
        asyncio.run(job.func())

    @pytest.mark.parametrize(("job_id", "kind"), [(entry.schedule_job_id, entry.kind) for entry in _SCHEDULED])
    def test_each_scheduled_task_lands_on_the_queue(self, app, job_id, kind, monkeypatch):

        queued: list[tuple[str, dict]] = []
        monkeypatch.setattr(jobs, "enqueue", lambda sessions, k, payload=None, **kw: queued.append((k, payload or {})))

        async def no_drain(state, reason):
            return None

        monkeypatch.setattr(jobs, "drain_now", no_drain)

        self._fire(app, job_id)

        # Only a scheduled pass may count as quiet and stay out of Recent. Nothing else is in the payload: a backup
        # reads its keep limit when it runs, so a saved change applies at once, and labels itself "scheduled".
        assert queued == [(kind, {"scheduled": True})]

    def test_a_scheduled_privacy_sync_is_not_queued_behind_one_still_waiting(self, app, monkeypatch):
        """Every 30 minutes, and writer jobs wait out a run: a two-hour run used to leave four passes queued,
        run back to back afterwards, each redoing the merge the run itself had just done."""

        async def no_drain(state, reason):
            return None

        monkeypatch.setattr(jobs, "drain_now", no_drain)

        self._fire(app, "privacy-sync")
        self._fire(app, "privacy-sync")

        with app.state.sessions() as session:
            assert session.query(Job).filter_by(kind="privacy.sync").count() == 1

    def test_a_scheduled_privacy_sync_is_not_queued_beside_one_waiting_to_retry(self, app, monkeypatch):
        """A pass that failed (plex.tv down) goes back to `queued` with its `started_at` kept while it backs
        off, and it re-reads everything when it retries. Counting only never-started jobs queued a fresh
        pass beside it on every tick of an outage: more plex.tv reads while it is failing, more failure cards."""

        async def no_drain(state, reason):
            return None

        monkeypatch.setattr(jobs, "drain_now", no_drain)
        with app.state.sessions() as session:
            session.add(
                Job(
                    kind="privacy.sync",
                    status="queued",
                    attempts=1,
                    started_at=datetime.now(UTC),
                    finished_at=datetime.now(UTC),
                    error="RuntimeError: could not read the plex.tv user list",
                )
            )
            session.commit()

        self._fire(app, "privacy-sync")

        with app.state.sessions() as session:
            assert session.query(Job).filter_by(kind="privacy.sync").count() == 1

    def test_a_scheduled_privacy_sync_is_queued_once_the_last_one_finished(self, app, monkeypatch):

        async def no_drain(state, reason):
            return None

        monkeypatch.setattr(jobs, "drain_now", no_drain)
        with app.state.sessions() as session:
            for status in ("done", "failed"):
                session.add(Job(kind="privacy.sync", status=status, attempts=1, started_at=datetime.now(UTC)))
            session.commit()

        self._fire(app, "privacy-sync")

        with app.state.sessions() as session:
            assert session.query(Job).filter_by(kind="privacy.sync", status="queued").count() == 1

    @pytest.mark.parametrize("kind", ["sync.users", "sync.history", "backup.take", "maintenance.prune"])
    def test_each_handler_actually_runs(self, kind, _app_state):
        """Mocking `enqueue`/`drain_now` proves the scheduler CALLS the queue and nothing more — it
        passes whether the handler exists, is registered, or raises on its first line.

        That is not hypothetical: `sync.users` shipped reading `state.app`, an attribute nothing ever
        sets, and burned its three attempts every night behind a green suite. This is the probe that
        catches it — enqueue for real, drain for real, and look at what came back.
        """

        state = self._state
        job_id = jobs.enqueue(state.sessions, kind, {"label": "test"})

        asyncio.run(jobs.run_pending(state))

        with state.sessions() as session:
            job = session.get(Job, job_id)
            status, error = job.status, job.error

        assert (status, error) == ("done", None), f"{kind} did not finish: {error}"

    def test_a_failure_to_queue_never_kills_the_scheduler(self, app, monkeypatch):
        """A scheduler job that raises stops firing. Whatever goes wrong here, the next tick must
        still come round."""

        attempts: list[bool] = []

        def locked(*a, **k):
            attempts.append(True)
            raise RuntimeError("db locked")

        monkeypatch.setattr(jobs, "enqueue", locked)

        self._fire(app, "user-sync")  # must not raise
        assert attempts, "the scheduler never tried to queue, so the failure was never injected"


class TestSyncUsersOnAnUnlinkedServer:
    """A nightly false alarm is how an owner learns to ignore the notification bell.

    Making `sync.users` a durable job turned "Plex is not connected yet" from a silent log line into
    three retries, a `failed` job and a bell notification — every night, on any install whose wizard
    is unfinished or whose token was revoked. `sync.history` already treats the same condition as a
    skip; the two must not disagree about what "not connected" means.
    """

    def test_it_skips_rather_than_failing(self, tmp_path: Path):

        from starlette.testclient import TestClient

        from tests.shared_app import app_for

        application = app_for(tmp_path / "unlinked")
        with TestClient(application):
            state = application.state
            job_id = jobs.enqueue(state.sessions, "sync.users", {})

            asyncio.run(jobs.run_pending(state))

            with state.sessions() as session:
                job = session.get(Job, job_id)
                status, detail, error = job.status, job.detail, job.error
                raised = session.query(Event).filter_by(scope="job.failed").count()

        assert status == "done", f"a not-connected server must not fail the job ({error})"
        assert "not connected" in detail.lower()
        assert raised == 0, "and must not ring the bell"


class TestPrivacySyncSchedule:
    """The scheduled share-filter re-merge (every 30 minutes by default).

    It exists because the automatic Privacy Check + write gate was removed on 2026-07-16 at the
    owner's request: nothing verifies hiding after the fact any more, so leak-safe write ORDERING is
    the only remaining guarantee. This pass is the cheapest safety net against drift, and it only
    ever makes the server more private.
    """

    def test_the_prune_runs_after_every_other_schedule(self, app):
        """Order matters: it trims runs and events, so a pass that fired before the night's syncs
        and drift check would be trimming a database still being appended to."""

        def minutes(cron: str) -> int:
            minute, hour = cron.split()[:2]
            return int(hour) * 60 + int(minute)

        def daily(cron: str) -> bool:
            minute, hour = cron.split()[:2]
            return minute.isdigit() and hour.isdigit()

        # A schedule that repeats through the day (the privacy sync, every 30 minutes) has no "after".
        others = {
            key: minutes(cron) for key, cron in DEFAULT_CRONS.items() if key != "maintenance.prune_cron" and daily(cron)
        }
        assert minutes(DEFAULT_CRONS["maintenance.prune_cron"]) > max(others.values()), others

    def test_the_privacy_sync_runs_every_30_minutes_out_of_the_box(self, app):
        """It also reads the plex.tv account list, so it is what hides everyone's rows from an account
        newly shared with the server. Once a day left such an account able to browse every row in the
        Collections tab for up to 24 hours; a clean pass takes ~20s and writes nothing."""

        assert DEFAULT_CRONS["privacy.sync_cron"] == "*/30 * * * *"

    def test_every_off_able_schedule_is_removed_by_a_rebuild_that_finds_it_blank(self, app):
        """Over every key in `_OFF_ABLE`, so a schedule added there cannot show Off while its job keeps firing."""

        job_ids = {key: job_id for key, job_id, _task in _SETTINGS_JOBS}
        app.state.scheduler = build_scheduler(app)
        assert all(app.state.scheduler.get_job(job_ids[key]) for key in _OFF_ABLE)
        with app.state.sessions() as session:
            for key in _OFF_ABLE:
                SettingsStore(session).set(key, "")

        rebuild_schedule(app)

        assert [key for key in _OFF_ABLE if app.state.scheduler.get_job(job_ids[key])] == []
        assert all(app.state.scheduler.get_job(job_ids[key]) for key in set(job_ids) - _OFF_ABLE)


class TestEachScheduleFollowsItsOwnSetting:
    """Each timer reads its own settings key and falls back to its own default.

    A blank or mistyped value means the default, except for the `_OFF_ABLE` schedules, where it means off: their
    screen offers to switch them off, and falling back to the built-in time would switch one back on. The drift
    check is one and writes to Plex. A typo in any box must never stop the app booting.
    """

    def test_every_timer_job_has_a_catalogue_entry(self):
        assert {entry.schedule_job_id for entry in _SCHEDULED} == {job_id for _key, job_id, _task in _SETTINGS_JOBS}

    @pytest.mark.parametrize("entry", _SCHEDULED, ids=lambda entry: entry.kind)
    @pytest.mark.parametrize("stored", [None, "7 2 * * *", "", "not a cron"], ids=["unset", "custom", "blank", "typo"])
    def test_the_live_trigger(self, app, entry, stored):
        key = entry.schedule_setting
        if stored is not None:
            with app.state.sessions() as session:
                SettingsStore(session).set(key, stored)

        job = build_scheduler(app).get_job(entry.schedule_job_id)

        if stored in ("", "not a cron") and key in _OFF_ABLE:
            assert job is None
            return
        expected = stored if stored == "7 2 * * *" else DEFAULT_CRONS[key]
        assert str(job.trigger) == str(crontab_trigger(expected))


class TestThereIsOneSourceOfTruthForEveryCronDefault:
    """`DEFAULT_CRONS` owns each expression; `settings_store.DEFAULTS` derives blank placeholders
    from it. The second copy that used to sit beside the settings defaults is what let the drift
    check be documented as off-by-default for months while it ran nightly at 05:45."""

    def test_the_settings_defaults_carry_no_cron_literal_of_their_own(self):
        from shortlist.server.settings_store import DEFAULTS

        assert {key: DEFAULTS[key] for key in DEFAULT_CRONS} == dict.fromkeys(DEFAULT_CRONS, "")

    def test_every_schedulable_key_is_writable_through_the_settings_api(self):
        """`PUT /api/settings` builds its allowlist from `DEFAULTS`, so a cron the scheduler honours
        but the settings dict has never heard of is a schedule the owner cannot change."""
        from shortlist.server.settings_store import KNOWN_KEYS

        assert set(DEFAULT_CRONS) <= KNOWN_KEYS

    def test_an_unset_cron_resolves_to_the_one_declared_default(self, app):
        """The claim a comment cannot make: what each schedule ACTUALLY runs on out of the box."""
        from shortlist.server.scheduler import effective_cron

        assert {key: effective_cron(app, key) for key in DEFAULT_CRONS} == DEFAULT_CRONS


class TestCronResolverEdges:
    """The two ways a settings row can be wrong, both of which run at BOOT."""

    @pytest.mark.parametrize("planted", ["7 2 * * *", ["7 2 * * *"], 5, {"wrong": "shape"}])
    def test_a_row_of_any_wrong_shape_reads_as_unset(self, app, planted):
        from shortlist.server.scheduler import effective_cron

        with app.state.sessions() as session:
            session.add(Setting(key="backup.cron", value=planted))
            session.commit()

        assert build_scheduler(app) is not None
        assert effective_cron(app, "backup.cron") == DEFAULT_CRONS["backup.cron"]


class TestRowVisibilitySchedule:
    """The midnight tick behind "When it appears" (issue #102).

    Rows build at 03:30. If a run were the only thing that turned a row over, a Monday row would sit
    on people's Home until 03:30 Tuesday — and a row rebuilding weekly would be days late. So this
    schedule is not a convenience; without it a day schedule does not mean what the screen says.
    """

    def test_it_fires_at_midnight(self, app):
        """Not 03:30 with the runs, and not an arbitrary quiet minute: a day schedule that turned over
        at 04:17 would show a Monday row for four hours of Tuesday."""

        assert DEFAULT_CRONS["rows.visibility_cron"] == "0 0 * * *"


class TestCrontabWeekdays:
    """Cron counts weekdays from 0 = Sunday; APScheduler 3's `from_crontab` counts from 0 = Monday, so
    every numeric weekday fired a day late (issue #123: `0 4 * * 1,4` ran Tuesday and Friday)."""

    @pytest.mark.parametrize(
        ("cron", "expected"),
        [
            ("0 4 * * 1,4", ["Mon", "Thu", "Mon", "Thu"]),
            ("0 4 * * 0", ["Sun", "Sun", "Sun", "Sun"]),
            ("0 4 * * 7", ["Sun", "Sun", "Sun", "Sun"]),
            ("0 4 * * 1-5", ["Mon", "Tue", "Wed", "Thu"]),
            ("0 4 * * 0-2", ["Mon", "Tue", "Sun", "Mon"]),
            ("0 4 * * 5-7", ["Fri", "Sat", "Sun", "Fri"]),
            ("0 4 * * 0,6", ["Sat", "Sun", "Sat", "Sun"]),
            ("0 4 * * */2", ["Tue", "Thu", "Sat", "Sun"]),
            ("0 4 * * mon,thu", ["Mon", "Thu", "Mon", "Thu"]),
            ("0 4 * * *", ["Mon", "Tue", "Wed", "Thu"]),
            # A named range may END on Sunday. `sun` is 0, so read literally `sat-sun` is 6-0 and was
            # refused, silently stopping a schedule APScheduler's own names had always accepted.
            ("0 4 * * sat-sun", ["Sat", "Sun", "Sat", "Sun"]),
            ("0 4 * * fri-sun", ["Fri", "Sat", "Sun", "Fri"]),
            ("0 4 * * mon-sun", ["Mon", "Tue", "Wed", "Thu"]),
            ("0 4 * * SAT-SUN", ["Sat", "Sun", "Sat", "Sun"]),
            ("0 4 * * sun-sat", ["Mon", "Tue", "Wed", "Thu"]),
        ],
    )
    def test_weekdays_fire_on_the_day_cron_means_when_numbered_from_sunday(self, cron, expected):

        trigger = crontab_trigger(cron, timezone=UTC)
        now, previous, fired = datetime(2026, 9, 6, 12, tzinfo=UTC), None, []  # a Sunday, after 04:00
        for _ in expected:
            previous = trigger.get_next_fire_time(previous, now)
            fired.append(previous.strftime("%a"))
            now = previous + timedelta(seconds=1)
        assert fired == expected

    @pytest.mark.parametrize(
        "cron",
        ["0 4 * * 8", "0 4 * * 5-2", "0 4 * *", "0 4 * * funday", "0 4 * * 1/", "0 4 * * */0", "0 4 * * sat-mon"],
    )
    def test_an_invalid_weekday_raises_value_error_when_parsed(self, cron):

        with pytest.raises(ValueError):
            crontab_trigger(cron)

    def test_nothing_calls_from_crontab_directly_when_the_wrapper_exists(self):
        root = Path(__file__).resolve().parents[3] / "shortlist"
        offenders = [str(p) for p in root.rglob("*.py") if "from_crontab(" in p.read_text()]
        assert offenders == []


class TestCrontabDayOfMonthAndWeekday:
    """Cron runs a job when the day of the month OR the weekday matches, if both are restricted.
    APScheduler requires both, so `0 4 1 * 1` ran only on a 1st that was a Monday (next: 2027-02-01),
    not every Monday and every 1st. A field that starts with `*` is not a restriction (Vixie cron's
    DOM_STAR/DOW_STAR), so `*/2` still combines with AND."""

    @staticmethod
    def _fires(cron: str, count: int) -> list[str]:

        trigger = crontab_trigger(cron, timezone=UTC)
        now, previous, fired = datetime(2026, 9, 6, 12, tzinfo=UTC), None, []  # a Sunday, after 04:00
        for _ in range(count):
            previous = trigger.get_next_fire_time(previous, now)
            fired.append(previous.strftime("%a %m-%d"))
            now = previous + timedelta(seconds=1)
        return fired

    def test_both_restricted_fires_on_either(self):
        assert self._fires("0 4 1 * 1", 6) == [
            "Mon 09-07",
            "Mon 09-14",
            "Mon 09-21",
            "Mon 09-28",
            "Thu 10-01",
            "Mon 10-05",
        ]

    def test_a_list_of_days_or_a_weekday_range(self):
        assert self._fires("0 4 12,13 * sat-sun", 5) == [
            "Sat 09-12",
            "Sun 09-13",
            "Sat 09-19",
            "Sun 09-20",
            "Sat 09-26",
        ]

    def test_a_starred_day_of_month_still_means_both(self):
        """`*/2` is 1, 3, 5, … AND Monday — Mondays on odd dates only."""
        assert self._fires("0 4 */2 * 1", 3) == ["Mon 09-07", "Mon 09-21", "Mon 10-05"]

    def test_a_starred_weekday_still_means_both(self):
        """`*/2` weekdays are Sun, Tue, Thu, Sat; with the 1st, only a 1st that falls on one of them."""
        assert self._fires("0 4 1 * */2", 2) == ["Thu 10-01", "Sun 11-01"]

    def test_only_a_day_of_month_fires_on_that_day(self):
        assert self._fires("0 4 1 * *", 2) == ["Thu 10-01", "Sun 11-01"]

    def test_an_invalid_day_of_month_still_raises_value_error(self):

        with pytest.raises(ValueError):
            crontab_trigger("0 4 32 * 1")


class TestClockChanges:
    """A cron with a set hour runs once for each day it names, through a skipped and a repeated hour."""

    @staticmethod
    def _fires(cron: str, zone: str, start: datetime, count: int) -> list[str]:
        trigger = crontab_trigger(cron, timezone=ZoneInfo(zone))
        now, previous, fired = start, None, []
        for _ in range(count):
            previous = trigger.get_next_fire_time(previous, now)
            fired.append(previous.astimezone(UTC).strftime("%m-%d %H:%M"))
            # Added in UTC: adding to the local time would drop which pass of a repeated hour it was.
            now = previous.astimezone(UTC) + timedelta(seconds=1)
        return fired

    @pytest.mark.parametrize("cron", ["0 0 * * *", "0 0 1,23,24,25 * 1", "0,30 0 * * *"])
    def test_a_midnight_the_clocks_jump_over_runs_at_the_first_minute_after_it(self, cron):
        # Cairo jumps 2026-04-24 00:00 -> 01:00, which is 22:00 UTC on the 23rd.
        fired = self._fires(cron, "Africa/Cairo", datetime(2026, 4, 23, 12, tzinfo=UTC), 2)

        assert fired[0] == "04-23 22:00"
        assert fired[1] > "04-23 22:00", "two slots inside the gap are still one run"

    def test_a_cron_inside_the_repeated_hour_runs_on_the_first_pass_only(self):
        # Sydney falls back 2027-04-04 03:00 -> 02:00: 02:30 is 15:30 UTC and again 16:30 UTC on the 3rd.
        fired = self._fires("30 2 * * *", "Australia/Sydney", datetime(2027, 4, 3, 12, tzinfo=UTC), 2)

        assert fired == ["04-03 15:30", "04-04 16:30"]

    def test_asking_again_inside_the_second_pass_does_not_bring_the_first_back(self):
        trigger = crontab_trigger("30 2 * * *", timezone=ZoneInfo("Australia/Sydney"))

        due = trigger.get_next_fire_time(None, datetime(2027, 4, 3, 16, 0, tzinfo=UTC))

        assert due.astimezone(UTC) == datetime(2027, 4, 4, 16, 30, tzinfo=UTC)

    def test_an_interval_cron_keeps_running_every_half_hour_through_both_passes(self):
        fired = self._fires("*/30 * * * *", "Australia/Sydney", datetime(2027, 4, 3, 14, 45, tzinfo=UTC), 5)

        assert fired == ["04-03 15:00", "04-03 15:30", "04-03 16:00", "04-03 16:30", "04-03 17:00"]


class TestRequestLandingsJob:
    """The poll behind "update my requests row soon after a request lands" (#191)."""

    def test_it_is_registered_every_five_minutes(self, app: SimpleNamespace) -> None:
        from shortlist.server.scheduler import REQUEST_LANDINGS_JOB_ID

        job = build_scheduler(app).get_job(REQUEST_LANDINGS_JOB_ID)

        assert job is not None
        assert str(job.trigger) == str(crontab_trigger("*/5 * * * *"))
        assert job.max_instances == 1
        start = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
        fires = []
        when = None
        for _ in range(3):
            when = job.trigger.get_next_fire_time(when, when or start)
            fires.append(when.minute)
            when = when + timedelta(seconds=1)
        assert fires == [5, 10, 15]

    def test_a_fire_runs_the_tick(self, app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
        from shortlist.server.scheduler import REQUEST_LANDINGS_JOB_ID
        from shortlist.server.services.requests import landings as request_landings

        tick = AsyncMock()
        monkeypatch.setattr(request_landings, "tick", tick)

        job = build_scheduler(app).get_job(REQUEST_LANDINGS_JOB_ID)
        asyncio.run(job.func())

        tick.assert_awaited_once_with(app)

    def test_a_failing_tick_is_logged_and_not_raised_or_retried(
        self, app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from shortlist.server.scheduler import REQUEST_LANDINGS_JOB_ID
        from shortlist.server.services.requests import landings as request_landings

        tick = AsyncMock(side_effect=RuntimeError("overseerr down"))
        monkeypatch.setattr(request_landings, "tick", tick)

        job = build_scheduler(app).get_job(REQUEST_LANDINGS_JOB_ID)
        with captured_messages("ERROR") as messages:
            asyncio.run(job.func())

        assert tick.await_count == 1
        assert any("request-landings poll failed" in m for m in messages)


class TestBackupLimit:
    def test_the_catalog_advertises_the_range_a_backup_honours(self, app):
        """Outside it a backup falls back to the default, so an assistant must not be told it can go there."""
        advertised = get_setting_definition("backup.max_keep").range

        def honoured(value: int) -> bool:
            with app.state.sessions() as session:
                SettingsStore(session).set("backup.max_keep", value)
            return _saved_backup_limit(Path(app.state.sessions.kw["bind"].url.database)) == value

        assert advertised is not None
        low, high = int(advertised.minimum), int(advertised.maximum)
        assert [honoured(v) for v in (low - 1, low, high, high + 1)] == [False, True, True, False]


class TestScheduledRunsDoNotPileUp:
    """A cron shorter than its run queued one more identical run per fire, and a queued run blocks writer jobs."""

    CRON = "*/30 * * * *"

    @pytest.fixture
    def rows(self, app: SimpleNamespace) -> list[int]:
        _add(app.state.sessions, "a", self.CRON)
        _add(app.state.sessions, "b", self.CRON)
        return schedule_groups(app)[self.CRON]

    @staticmethod
    def _run(app: SimpleNamespace, *, status="queued", trigger="schedule", dry_run=False, rows=("a", "b")) -> None:
        with app.state.sessions() as session:
            session.add(
                Run(status=status, trigger=trigger, dry_run=dry_run, stats={"scope": {"row_slugs": list(rows)}})
            )
            session.commit()

    @staticmethod
    def _fire(app: SimpleNamespace, rows: list[int], *, running: bool = True) -> AsyncMock:
        start_run = AsyncMock()
        app.state.run_service = SimpleNamespace(start_run=start_run, is_running=lambda: running)
        asyncio.run(_make_job(app, TestScheduledRunsDoNotPileUp.CRON, rows)())
        return start_run

    def test_a_fire_behind_an_identical_queued_run_queues_nothing(self, app, rows):
        self._run(app, status="running")
        self._run(app)

        self._fire(app, rows).assert_not_awaited()

    @pytest.mark.parametrize(
        "other",
        [{"status": "running"}, {"rows": ("a",)}, {"trigger": "manual"}, {"dry_run": True}],
        ids=["already-started", "other-rows", "started-by-hand", "dry"],
    )
    def test_any_other_run_does_not_stop_it(self, app, rows, other):
        self._run(app, **other)

        self._fire(app, rows).assert_awaited_once()

    def test_a_queued_record_with_nothing_in_flight_does_not_stop_it(self, app, rows):
        self._run(app)

        self._fire(app, rows, running=False).assert_awaited_once()


class TestAStartThatFailsIsRecorded:
    @pytest.fixture(autouse=True)
    def no_wait_before_the_retry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(scheduler_mod, "_START_RETRY_S", 0)

    @staticmethod
    def _events(app: SimpleNamespace) -> list[Event]:
        with app.state.sessions() as session:
            return session.query(Event).filter(Event.scope == SCHEDULE_FAILED_SCOPE).all()

    @staticmethod
    def _failing_run(app: SimpleNamespace) -> None:
        app.state.run_service = SimpleNamespace(start_run=AsyncMock(side_effect=RuntimeError("database is locked")))

        async def fire_and_wait() -> None:
            await _make_job(app, "0 2 * * *", [1])()
            # The record is written off the loop; `asyncio.run` waits for the default executor on exit.

        asyncio.run(fire_and_wait())

    def test_a_row_run_that_cannot_start_leaves_an_event_and_an_alert(self, app):
        self._failing_run(app)

        (event,) = self._events(app)
        assert (event.level, event.message["name"]) == ("warning", "Scheduled run")
        with app.state.sessions() as session:
            alert = notifications._scheduled_jobs_failed(session)
        assert alert["id"] == f"schedule-failed-{event.id}"
        assert '"Scheduled run" due at' in alert["body"].replace("“", '"')
        assert "busy" not in alert["body"]

    def test_a_start_that_works_the_second_time_is_not_recorded(self, app):
        start_run = AsyncMock(side_effect=[RuntimeError("database is locked"), None])
        app.state.run_service = SimpleNamespace(start_run=start_run)

        asyncio.run(_make_job(app, "0 2 * * *", [1])())

        assert start_run.await_count == 2
        assert self._events(app) == []

    def test_a_job_that_cannot_be_queued_once_is_queued_on_the_retry(self, app, monkeypatch):
        attempts: list[str] = []
        drained = AsyncMock()

        def locked_once(sessions, kind, payload):
            attempts.append(kind)
            if len(attempts) == 1:
                raise RuntimeError("database is locked")

        monkeypatch.setattr(jobs, "enqueue", locked_once)
        monkeypatch.setattr(jobs, "drain_now", drained)

        asyncio.run(_queue_and_drain(app, "backup.take"))

        assert attempts == ["backup.take", "backup.take"]
        drained.assert_awaited_once()
        assert self._events(app) == []

    def test_a_start_that_fails_is_sent_to_the_webhook(self, app):
        with app.state.sessions() as session:
            store = SettingsStore(session)
            store.set("notify.webhook.enabled", True)
            store.set("notify.webhook.events", ["job.skipped"])

        self._failing_run(app)

        with app.state.sessions() as session:
            (job,) = session.query(Job).filter(Job.kind == "notify.send").all()
        assert job.payload["item"]["title"] == "Scheduled job didn't start: Scheduled run"
        assert "too late" not in job.payload["item"]["body"]

    def test_nothing_is_recorded_while_the_app_is_shutting_down(self, app):
        app.state.shutting_down = True

        self._failing_run(app)

        assert self._events(app) == []

    def test_a_job_that_cannot_be_queued_is_recorded(self, app, monkeypatch):
        def locked(*args, **kwargs):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(jobs, "enqueue", locked)

        asyncio.run(_queue_and_drain(app, "backup.take"))

        (event,) = self._events(app)
        assert event.message["job"] == "db-backup"

    def test_a_timer_that_raises_is_recorded(self, app):
        async def execute() -> None:
            scheduler = build_scheduler(app)
            scheduler.start(paused=True)
            try:
                scheduler._dispatch_event(
                    JobExecutionEvent(EVENT_JOB_ERROR, "privacy-sync", "default", datetime.now(UTC))
                )
            finally:
                scheduler.shutdown(wait=False)
                await asyncio.sleep(0)

        asyncio.run(execute())

        (event,) = self._events(app)
        assert event.message["job"] == "privacy-sync"
