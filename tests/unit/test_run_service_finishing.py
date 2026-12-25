"""How a run ends."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from shortlist.server.db.models import User
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.run_service import RunService
from shortlist.server.services.secrets import SecretBox
from shortlist.server.services.sse import EventBus
from tests.db_helpers import disposing_engine


class _RecordingBus(EventBus):
    def __init__(self) -> None:
        super().__init__()
        self.published: list[tuple[str, dict]] = []

    def publish(self, event: str, data: dict) -> None:
        self.published.append((event, data))
        super().publish(event, data)


@pytest.fixture
def service(tmp_path: Path) -> Iterator[RunService]:
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        sessions = make_session_factory(engine)
        with sessions() as session:
            session.add(User(plex_account_id=555000100, username="sarah", slug="sarah", enabled=True))
            session.commit()
        yield RunService(sessions, _RecordingBus(), SecretBox(tmp_path))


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
