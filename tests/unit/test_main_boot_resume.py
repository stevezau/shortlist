"""Boot after a crash: the owed privacy pass finishes before the resume run takes the server, and
importing `main` builds no app of its own."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from shortlist.server.db.models import Collection, Run, Server, User
from shortlist.server.services import jobs
from shortlist.server.services.run_service import RunService
from tests.shared_app import app_for

pytestmark = pytest.mark.integration


def _interrupted_scheduled_run(client: TestClient) -> None:
    with client.app.state.sessions() as session:
        session.add(Server(machine_id="m1", name="Server", url="http://plex", token_enc="x", owner_account_id=1))
        session.add(User(plex_account_id=2, username="robin", slug="robin", enabled=True))
        session.add(Collection(slug="night", name="Night", enabled=True))
        session.add(
            Run(
                status="running",
                trigger="schedule",
                started_at=datetime.now(UTC) - timedelta(hours=1),
                stats={"expected_users": [{"slug": "robin"}], "expected_rows": [{"slug": "night"}]},
            )
        )
        session.commit()


@pytest.fixture
def recorded(monkeypatch) -> tuple[list[str], threading.Event]:
    """What happened at boot, in order, and an event set once the resume run is asked for."""
    order: list[str] = []
    resumed = threading.Event()

    async def start_run(self, **kwargs):
        order.append(f"run:{kwargs['trigger']}")
        resumed.set()
        return 0

    monkeypatch.setattr(RunService, "start_run", start_run)
    return order, resumed


def _restart(tmp_path: Path, resumed: threading.Event, while_up: Callable[[], None] = lambda: None) -> None:
    with TestClient(app_for(tmp_path)) as client:
        _interrupted_scheduled_run(client)
    with TestClient(app_for(tmp_path)):
        while_up()
        assert resumed.wait(10), "the resume run was never started"


class TestTheOwedPrivacyPassRunsBeforeTheResumeRun:
    def test_the_pass_finishes_first_and_boot_does_not_wait_for_it(self, tmp_path: Path, recorded, monkeypatch):
        order, resumed = recorded
        release = threading.Event()

        def privacy_sync(state, payload):
            release.wait(10)
            order.append("privacy.sync")
            return {}

        monkeypatch.setitem(jobs._HANDLERS, "privacy.sync", privacy_sync)

        def boot_is_done_while_the_pass_is_still_going() -> None:
            assert order == []
            release.set()

        _restart(tmp_path, resumed, boot_is_done_while_the_pass_is_still_going)

        assert order == ["privacy.sync", "run:resume"]

    def test_a_failed_pass_stays_queued_and_the_run_is_still_resumed(self, tmp_path: Path, recorded, monkeypatch):
        order, resumed = recorded

        def privacy_sync(state, payload):
            order.append("privacy.sync")
            raise RuntimeError("Plex is unreachable")

        monkeypatch.setitem(jobs._HANDLERS, "privacy.sync", privacy_sync)

        _restart(tmp_path, resumed)

        assert order == ["privacy.sync", "run:resume"]
        with TestClient(app_for(tmp_path)) as client:
            with client.app.state.sessions() as session:
                job = session.query(jobs.Job).filter(jobs.Job.kind == "privacy.sync").one()
                assert (job.status, job.attempts) == ("queued", 1)


class TestImportingMainBuildsNoApp:
    def test_the_app_is_built_only_when_asked_for(self, tmp_path: Path):
        script = (
            "import logging, shortlist.server.main as m\n"
            "count = lambda: len(logging.getLogger('uvicorn.access').filters)\n"
            "before = count()\n"
            "first = m.app\n"
            "print(before, count(), first is m.app)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "SHORTLIST_CONFIG": str(tmp_path / "config")},
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )

        assert result.stdout.split() == ["0", "2", "True"]
