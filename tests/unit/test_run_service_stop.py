"""What shutdown does to running and queued runs, and when a run reads what it works from."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import shortlist.server.services.run_service as run_service_mod
from shortlist.engine.models import EngineConfig, RunReport, UserRunReport
from shortlist.server.db.models import Collection, Run, RunUser, User
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services import jobs
from shortlist.server.services.run_service import RunService, missed_by_restart
from shortlist.server.services.secrets import SecretBox
from shortlist.server.services.sse import EventBus
from tests.db_helpers import disposing_engine


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RunService]:
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        sessions = make_session_factory(engine)
        with sessions() as session:
            session.add(User(plex_account_id=1, username="sarah", slug="sarah", enabled=True))
            session.add(User(plex_account_id=2, username="mike", slug="mike", enabled=True))
            session.commit()
        service = RunService(sessions, EventBus(), SecretBox(tmp_path))
        monkeypatch.setattr(
            service, "build_context", lambda **kwargs: SimpleNamespace(config=EngineConfig(), poster_artist=None)
        )
        monkeypatch.setattr(service._watch, "prefill_history", lambda *args: None)
        yield service


def _stopped_after_sarah(service: RunService):
    """An engine run that shutdown reaches once the first person is done."""

    def engine_run(ctx, profiles, **_) -> RunReport:
        sarah, mike = sorted(profiles, key=lambda p: p.plex_account_id)
        done = UserRunReport(username=sarah.username, slug=sarah.slug, status="ok")
        ctx.on_user_done(sarah, done)
        service.request_stop()
        assert ctx.cancelled(), "the engine was not asked to stop"
        missed = UserRunReport(username=mike.username, slug=mike.slug, status="skipped")
        now = datetime.now(UTC)
        return RunReport(started_at=now, finished_at=now, users=[done, missed])

    return engine_run


async def _run_to_the_end(service: RunService, trigger: str) -> int:
    run_id = await service.start_run(trigger=trigger, dry_run=False)
    await asyncio.wait_for(asyncio.gather(*service._tasks), timeout=30)
    return run_id


def test_a_scheduled_run_stopped_by_shutdown_is_left_for_the_next_boot_to_finish(service, monkeypatch):
    with service._sessions() as session:
        row_id = session.query(Collection.id).filter(Collection.enabled).limit(1).scalar()
    monkeypatch.setattr(run_service_mod, "engine_run", _stopped_after_sarah(service))
    monkeypatch.setattr(service, "_expected_row", lambda *args: {"slug": "picked"})

    run_id = asyncio.run(_run_to_the_end(service, "schedule"))

    with service._sessions() as session:
        run = session.get(Run, run_id)
        mike = session.query(User).filter_by(slug="mike").one()
        assert (run.status, run.finished_at) == ("running", None)
        assert [r.user_id for r in session.query(RunUser).filter_by(run_id=run_id)] != [mike.id]
        assert missed_by_restart(session, run, datetime.now(UTC)) == ([mike.id], [row_id])


def test_a_hand_started_run_stopped_by_shutdown_is_saved_as_aborted(service, monkeypatch):
    monkeypatch.setattr(run_service_mod, "engine_run", _stopped_after_sarah(service))

    run_id = asyncio.run(_run_to_the_end(service, "manual"))

    with service._sessions() as session:
        assert session.get(Run, run_id).status == "aborted"


def test_a_queued_run_does_not_start_once_shutdown_has_begun(service, monkeypatch):
    monkeypatch.setattr(run_service_mod, "engine_run", lambda ctx, profiles, **_: pytest.fail("a queued run started"))

    async def scenario() -> int:
        async with service._lock:  # another run is ahead of it
            run_id = await service.start_run(trigger="schedule", dry_run=False)
            await asyncio.sleep(0)
            service.request_stop()
        await asyncio.wait_for(service.shutdown(), timeout=30)
        return run_id

    run_id = asyncio.run(scenario())

    with service._sessions() as session:
        assert session.get(Run, run_id).status == "queued"
    assert not service.is_running()


def test_a_run_reads_its_people_and_context_while_it_holds_the_writer_lock(service, monkeypatch):
    held, locks = [], []

    def build_context(**kwargs):
        held.append(locks[0].locked())
        return SimpleNamespace(config=EngineConfig(), poster_artist=None)

    def engine_run(ctx, profiles, **_) -> RunReport:
        now = datetime.now(UTC)
        return RunReport(started_at=now, finished_at=now, users=[])

    enabled_profiles = service.enabled_profiles

    def profiles_read(session, user_ids=None):
        held.append(locks[0].locked())
        return enabled_profiles(session, user_ids)

    monkeypatch.setattr(service, "build_context", build_context)
    monkeypatch.setattr(run_service_mod, "engine_run", engine_run)

    async def scenario() -> None:
        locks.append(jobs.plex_writer_lock())  # looked up on the loop; the context is built off it
        run_id = await service.start_run(trigger="manual", dry_run=True)
        monkeypatch.setattr(service, "enabled_profiles", profiles_read)  # after the queue-time read
        await asyncio.wait_for(asyncio.gather(*service._tasks), timeout=30)
        with service._sessions() as session:
            assert session.get(Run, run_id).status == "ok"

    asyncio.run(scenario())

    assert held == [True, True]
