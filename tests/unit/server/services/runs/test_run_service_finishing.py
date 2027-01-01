"""How a run ends: the shutdown drain, a cancel while queued, stored row titles and a failed error write."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event as sa_event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from shortlist.server.api import runs as runs_api
from shortlist.server.api.schemas_events import RunFinishedEvent, RunProgressEvent
from shortlist.server.db.models import DEFAULT_SLUG, Collection, Job, Run, User
from shortlist.server.services.runs import service as run_service_mod
from shortlist.server.services.runs.service import RunService
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.sse import EventBus
from shortlist.server.settings_store import SettingsStore
from tests.integration.api.api_events_support import assert_declared


class _RecordingBus(EventBus):
    def __init__(self) -> None:
        super().__init__()
        self.published: list[tuple[str, dict]] = []

    def publish(self, event: str, data: dict) -> None:
        self.published.append((event, data))
        super().publish(event, data)


@pytest.fixture
def service(seeded_sessions: sessionmaker, tmp_path: Path) -> Iterator[RunService]:
    with seeded_sessions() as session:
        session.add(User(plex_account_id=555000100, username="sarah", slug="sarah", enabled=True))
        session.commit()
    yield RunService(seeded_sessions, _RecordingBus(), SecretBox(tmp_path))


def _queued_run(service: RunService) -> int:
    with service._sessions() as session:
        run = Run(trigger="manual", status="queued", stats={})
        session.add(run)
        session.commit()
        return run.id


class _BoundedSet(set):
    """A task set that fails, instead of hanging the worker, when a drain loop stops yielding."""

    reads = 0

    def __iter__(self):
        self.reads += 1
        if self.reads > 50:
            raise AssertionError("shutdown is spinning on finished tasks")
        return super().__iter__()


def test_shutdown_returns_when_a_task_has_finished_but_not_yet_been_discarded(service: RunService) -> None:
    async def scenario() -> None:
        async def finished_at_once() -> None:
            return None

        service._tasks = _BoundedSet()
        task = asyncio.create_task(finished_at_once())
        service._tasks.add(task)
        task.add_done_callback(service._tasks.discard)
        await asyncio.sleep(0)
        assert task.done() and task in set.copy(service._tasks), "the window this test is about"

        await service.shutdown()

        assert not service._tasks

    asyncio.run(scenario())


def test_a_run_cancelled_while_queued_is_finished_and_announced_once(service: RunService) -> None:
    run_id = _queued_run(service)
    service._cancels[run_id] = threading.Event()
    assert asyncio.run(service.cancel_run_off_loop(run_id)) is True
    with service._sessions() as session:
        stopped_at = session.get(Run, run_id).finished_at

    async def reach_the_lock() -> None:
        await service._run_locked(run_id, False, None, None, asyncio.get_running_loop())

    asyncio.run(reach_the_lock())

    with service._sessions() as session:
        assert session.get(Run, run_id).finished_at == stopped_at
    assert service._bus.published == [("run.finished", {"run_id": run_id, "status": "aborted"})]
    assert not service.is_running()


def test_cancelling_publishes_only_declared_fields(service: RunService) -> None:
    queued = _queued_run(service)
    running = _queued_run(service)
    with service._sessions() as session:
        session.get(Run, running).status = "running"
        session.commit()
    for run_id in (queued, running):
        service._cancels[run_id] = threading.Event()
        assert asyncio.run(service.cancel_run_off_loop(run_id)) is True

    assert [event for event, _data in service._bus.published] == ["run.finished", "run.progress"]
    for event, data in service._bus.published:
        assert_declared({"run.finished": RunFinishedEvent, "run.progress": RunProgressEvent}[event], data)


def test_a_queued_cancel_that_could_not_be_written_is_finished_when_the_run_reaches_the_lock(
    service: RunService,
) -> None:
    run_id = _queued_run(service)
    service._cancels[run_id] = threading.Event()
    service._cancels[run_id].set()

    async def reach_the_lock() -> None:
        await service._run_locked(run_id, False, None, None, asyncio.get_running_loop())

    asyncio.run(reach_the_lock())

    with service._sessions() as session:
        run = session.get(Run, run_id)
        assert run.status == "aborted"
        assert run.finished_at is not None
    assert service._bus.published == [("run.finished", {"run_id": run_id, "status": "aborted"})]


def test_a_queued_run_stores_the_title_each_row_wears(service: RunService) -> None:
    with service._sessions() as session:
        SettingsStore(session, service._secrets).set("row.name_template", "Renamed for {user}")
        session.add(Collection(slug="comedy", name="Comedy", name_template="{user}'s laughs", sort_order=9))
        session.commit()
        run = service.queue_run_in_session(session, trigger="manual", dry_run=True)
        titles = {row["slug"]: row["title"] for row in run.stats["expected_rows"]}

    assert titles[DEFAULT_SLUG] == "Renamed for {user}"
    assert titles["comedy"] == "{user}'s laughs"


def test_a_run_for_chosen_people_does_not_claim_the_shared_rows_it_never_builds(service: RunService) -> None:
    with service._sessions() as session:
        session.add(Collection(slug="popular", name="Popular", build="shared", sort_order=9))
        session.commit()
        everyone = service.queue_run_in_session(session, trigger="manual", dry_run=True)
        one_person = service.queue_run_in_session(session, trigger="manual", dry_run=True, user_ids=[1])

        assert "popular" in everyone.stats["scope"]["row_slugs"]
        assert DEFAULT_SLUG in one_person.stats["scope"]["row_slugs"]
        assert "popular" not in one_person.stats["scope"]["row_slugs"]


def test_an_assistant_run_that_names_everyone_still_covers_its_shared_rows(service: RunService) -> None:
    """It names every person, and builds the shared rows it was allowed to."""
    with service._sessions() as session:
        session.add(Collection(slug="popular", name="Popular", build="shared", sort_order=9))
        session.commit()
        run = service.queue_run_in_session(
            session, trigger="assistant", dry_run=True, user_ids=[1], assistant_contract={"intent": {}}
        )

        assert "popular" in run.stats["scope"]["row_slugs"]


class _Locked:
    """`_mark_run_error` that meets a locked database `failures` times before it writes."""

    def __init__(self, service: RunService, failures: int) -> None:
        self.real = service._mark_run_error
        self.failures = failures
        self.calls = 0

    def __call__(self, run_id: int, stats: dict) -> None:
        self.calls += 1
        if self.calls <= self.failures:
            raise OperationalError("UPDATE runs", {}, Exception("database is locked"))
        self.real(run_id, stats)


@pytest.mark.parametrize(("failures", "stored"), [(1, "error"), (99, "running")])
def test_a_failed_run_is_announced_even_when_recording_it_meets_a_locked_database(
    service: RunService, monkeypatch: pytest.MonkeyPatch, failures: int, stored: str
) -> None:
    locked = _Locked(service, failures)
    monkeypatch.setattr(service, "_mark_run_error", locked)
    monkeypatch.setattr(run_service_mod, "_ERROR_WRITE_WAITS_S", (0.0, 0.0))

    def build_context(**_kwargs):
        raise RuntimeError("Plex is away")

    monkeypatch.setattr(service, "build_context", build_context)
    with service._sessions() as session:
        store = SettingsStore(session, service._secrets)
        store.set("notify.webhook.enabled", True)
        store.set("notify.webhook.url", "https://hooks.example.test/T0/B0")

    async def scenario() -> int:
        run_id = await service.start_run(trigger="manual", dry_run=False)
        await asyncio.gather(*service._tasks)
        return run_id

    run_id = asyncio.run(scenario())

    finished = [data for event, data in service._bus.published if event == "run.finished"]
    assert [(data["run_id"], data["status"]) for data in finished] == [(run_id, "error")]
    assert locked.calls == min(failures + 1, 3)
    with service._sessions() as session:
        run = session.get(Run, run_id)
        assert run.status == stored
        alerts = session.query(Job).filter(Job.kind == "notify.send").all()
        assert [alert.payload["item"]["event"] for alert in alerts] == ["run.failed"]


def test_the_sweep_closes_a_run_left_running_by_a_failure_that_could_not_be_saved(service: RunService) -> None:
    abandoned = _queued_run(service)
    executing = _queued_run(service)
    waiting = _queued_run(service)
    service._mark_started(abandoned)
    service._mark_started(executing)
    service._cancels[executing] = threading.Event()

    assert service.close_unrecorded_runs() == [abandoned]

    with service._sessions() as session:
        closed = session.get(Run, abandoned)
        assert (closed.status, closed.finished_at is not None) == ("error", True)
        assert closed.stats["error"]
        assert session.get(Run, executing).status == "running"
        # A queued assistant run belongs to its durable job, which holds no cancel flag here.
        assert session.get(Run, waiting).status == "queued"
    assert ("run.finished", abandoned) in [(event, data["run_id"]) for event, data in service._bus.published]


def test_the_sweep_leaves_runs_alone_while_shutting_down(service: RunService) -> None:
    """A run cut short by shutdown stays "running" on purpose, so the next boot resumes it."""
    run_id = _queued_run(service)
    service._mark_started(run_id)
    service.request_stop()

    assert service.close_unrecorded_runs() == []


def _request_for(service: RunService):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(run_service=service)))


def test_starting_and_cancelling_a_run_commit_off_the_event_loop(service: RunService) -> None:
    """A commit waits out SQLite's busy timeout when another writer holds the database."""
    on_the_loop: list[bool] = []
    engine = service._sessions.kw["bind"]

    def note(_conn) -> None:
        on_the_loop.append(threading.current_thread() is threading.main_thread())

    async def scenario() -> None:
        async with service._lock:  # holds the run back, so only the two requests write
            sa_event.listen(engine, "commit", note)
            try:
                started = await runs_api.trigger_run(runs_api.RunRequest(), _request_for(service))
                await runs_api.cancel_run(started["run_id"], _request_for(service))
            finally:
                sa_event.remove(engine, "commit", note)
            service.request_stop()
        await service.shutdown()

    asyncio.run(scenario())

    assert on_the_loop == [False, False]
    assert [name for name, _data in service._bus.published] == ["run.finished"]


@pytest.mark.parametrize("trigger", ["manual", "assistant"])
def test_a_run_whose_row_is_already_cancelled_never_starts(service: RunService, trigger: str) -> None:
    """A cancel writes from a worker thread, so it can land before the run's cancel flag is armed."""
    run_id = _queued_run(service)
    with service._sessions() as session:
        run = session.get(Run, run_id)
        run.status, run.trigger = "aborted", trigger
        session.commit()
    service._cancels[run_id] = threading.Event()

    async def reach_the_lock() -> None:
        await service._run_locked(run_id, False, None, None, asyncio.get_running_loop())

    asyncio.run(reach_the_lock())

    with service._sessions() as session:
        assert session.get(Run, run_id).status == "aborted"
    assert service._bus.published == []
    assert not service.is_running()


def test_marking_a_run_as_running_cannot_undo_a_cancel(service: RunService) -> None:
    run_id = _queued_run(service)
    with service._sessions() as session:
        session.get(Run, run_id).status = "aborted"
        session.commit()

    assert service._mark_started(run_id) is False

    with service._sessions() as session:
        assert session.get(Run, run_id).status == "aborted"


def test_a_run_saved_while_the_app_began_closing_is_left_queued(
    service: RunService, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = service.queue_run_in_session

    def queue_then_close(session, **kwargs):
        run = queue(session, **kwargs)
        service._closing = True
        return run

    monkeypatch.setattr(service, "queue_run_in_session", queue_then_close)

    async def scenario() -> int:
        return await service.start_run(trigger="manual", dry_run=False)

    run_id = asyncio.run(scenario())

    assert not service._tasks
    assert not service.is_running()
    with service._sessions() as session:
        assert session.get(Run, run_id).status == "queued"


def test_a_cancel_while_the_run_saves_who_it_is_for_is_kept(service: RunService, monkeypatch) -> None:
    """The cancel writes from another thread. Without the write lock the run's own save, read before the cancel
    and written after it, dropped the mark, and a restart then resumed a run the owner had cancelled."""
    run_id = _queued_run(service)
    with service._sessions() as session:
        session.get(Run, run_id).status = "running"
        session.commit()
    service._cancels[run_id] = threading.Event()
    cancel = threading.Thread(target=service._record_cancel, args=(run_id, True))
    expected_users = run_service_mod._expected_users

    def cancelled_meanwhile(profiles):
        cancel.start()
        cancel.join(0.5)  # finishes here only when nothing holds the write lock
        return expected_users(profiles)

    def stop_here(**kwargs):
        raise RuntimeError("the save under test is done")

    monkeypatch.setattr(run_service_mod, "_expected_users", cancelled_meanwhile)
    monkeypatch.setattr(service, "build_context", stop_here)

    async def scenario() -> None:
        await service._build_and_deliver(
            run_id,
            assistant_run=False,
            dry_run=True,
            user_ids=None,
            collection_ids=None,
            loop=asyncio.get_running_loop(),
            log_sink=lambda line: None,
            cancel=None,
            report=None,
        )

    with pytest.raises(RuntimeError, match="the save under test is done"):
        asyncio.run(scenario())
    cancel.join(10)

    with service._sessions() as session:
        stats = session.get(Run, run_id).stats
    assert stats["cancel_requested"] is True
    assert [u["slug"] for u in stats["expected_users"]] == ["sarah"]
