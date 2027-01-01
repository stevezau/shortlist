"""A scheduled run that failed while Plex was away is started again once Plex is back."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import requests
from plexapi.exceptions import BadRequest, Unauthorized

from shortlist.server.db.models import Job, Run
from shortlist.server.services.runs import catch_up
from shortlist.server.services.setup.plex_reachability import PlexUnreachable
from shortlist.server.settings_store import SettingsStore

NOW = datetime(2027, 1, 1, 19, 30, tzinfo=UTC)
ROWS = [1, 2, 47]


@pytest.fixture
def sessions(threaded_sessions):
    return threaded_sessions


def ran(sessions, *, hours_ago=2.5, status="error", trigger="schedule", rows=ROWS, people=None, dry_run=False):
    """A run as `RunService.queue_run_in_session` records one."""
    requested = {"user_ids": people, "collection_ids": rows, "dry_run": dry_run}
    with sessions() as session:
        session.add(
            Run(
                trigger=trigger,
                status=status,
                dry_run=dry_run,
                started_at=NOW - timedelta(hours=hours_ago),
                stats={"requested": requested},
            )
        )
        session.commit()


def owed(sessions, now=NOW):
    with sessions() as session:
        return catch_up.owed(session, now)


class TestWhatIsOwed:
    def test_a_failed_scheduled_run_is_owed_its_rows(self, sessions):
        ran(sessions)

        assert owed(sessions) == ROWS

    @pytest.mark.parametrize("run", [{"status": "ok"}, {"trigger": "manual"}, {"dry_run": True}, {"hours_ago": 8.1}])
    def test_any_other_run_is_not(self, sessions, run):
        ran(sessions, **run)

        assert owed(sessions) is None

    @pytest.mark.parametrize("status", ["ok", "running", "queued", "aborted"])
    @pytest.mark.parametrize("rows", [None, ROWS, [*ROWS, 3]])
    def test_a_later_run_of_those_rows_settles_it(self, sessions, status, rows):
        ran(sessions)
        ran(sessions, hours_ago=1, trigger="manual", status=status, rows=rows)

        assert owed(sessions) is None

    @pytest.mark.parametrize(
        "later", [{"rows": [1]}, {"rows": ROWS, "people": [5]}, {"rows": None, "trigger": "watch"}]
    )
    def test_a_later_run_of_less_does_not(self, sessions, later):
        ran(sessions)
        ran(sessions, hours_ago=1, status="ok", **({"trigger": "manual"} | later))

        assert owed(sessions) == ROWS

    def test_it_is_started_again_twice_at_most(self, sessions):
        ran(sessions, hours_ago=3)
        ran(sessions, hours_ago=2)
        assert owed(sessions) == ROWS

        ran(sessions, hours_ago=1)

        assert owed(sessions) is None

    def test_rows_on_another_schedule_are_settled_on_their_own(self, sessions):
        ran(sessions, hours_ago=3, rows=[8])
        ran(sessions, hours_ago=2, status="ok")

        assert owed(sessions) == [8]

    @pytest.mark.parametrize("kind", ["trailers.choose", "trailers.prepare"])
    def test_it_waits_for_the_titles_to_ask_for(self, sessions, kind):
        ran(sessions)
        with sessions() as session:
            session.add(Job(kind=kind, payload={}, status="queued"))
            session.commit()
        assert owed(sessions) is None

        with sessions() as session:
            session.query(Job).one().status = "failed"
            session.commit()

        assert owed(sessions) == ROWS

    def test_a_paused_server_is_owed_nothing(self, sessions):
        ran(sessions)
        with sessions() as session:
            SettingsStore(session).set("paused_all", True)

        assert owed(sessions) is None


DOWN = [
    BadRequest("(503) service_unavailable; http://plex:32400/ <html></html>"),
    PlexUnreachable("no answer"),
    requests.exceptions.ReadTimeout(),
]


class TestPlexAnswers:
    @pytest.mark.parametrize("error", DOWN, ids=lambda e: type(e).__name__)
    def test_not_while_it_is_down_or_its_library_cannot_be_read(self, error):
        connecting = SimpleNamespace(run_service=SimpleNamespace(build_plex_reader=MagicMock(side_effect=error)))
        stuck = SimpleNamespace(sections=MagicMock(side_effect=error))
        reading = SimpleNamespace(run_service=SimpleNamespace(build_plex_reader=lambda: stuck))

        assert not catch_up.plex_answers(connecting)
        assert not catch_up.plex_answers(reading)

    def test_waiting_ends_when_it_answers_is_not_set_up_or_refuses_us(self):
        up = SimpleNamespace(sections=lambda: [])
        refuses = MagicMock(side_effect=Unauthorized("(401) unauthorized; http://plex:32400/"))

        for reader in (lambda: up, lambda: None, refuses):
            assert catch_up.plex_answers(SimpleNamespace(run_service=SimpleNamespace(build_plex_reader=reader)))


class TestTick:
    def _app(self, sessions, *, running=False, error=None):
        reader = MagicMock(side_effect=error, return_value=SimpleNamespace(sections=lambda: []))
        service = SimpleNamespace(is_running=lambda: running, build_plex_reader=reader, start_run=AsyncMock())
        return SimpleNamespace(state=SimpleNamespace(sessions=sessions, run_service=service))

    def _failed_just_now(self, sessions):
        ran(sessions, hours_ago=(NOW - datetime.now(UTC)).total_seconds() / 3600 + 1)

    def test_it_starts_the_same_run_once_plex_is_back(self, sessions):
        self._failed_just_now(sessions)
        down, up = self._app(sessions, error=DOWN[0]), self._app(sessions)

        asyncio.run(catch_up.tick(down))
        asyncio.run(catch_up.tick(up))

        down.state.run_service.start_run.assert_not_awaited()
        up.state.run_service.start_run.assert_awaited_once_with(trigger="schedule", dry_run=False, collection_ids=ROWS)

    def test_plex_is_not_even_asked_when_nothing_is_owed_or_a_run_is_going(self, sessions):
        nothing = self._app(sessions)
        asyncio.run(catch_up.tick(nothing))
        self._failed_just_now(sessions)
        busy = self._app(sessions, running=True)
        asyncio.run(catch_up.tick(busy))

        for app in (nothing, busy):
            app.state.run_service.build_plex_reader.assert_not_called()
            app.state.run_service.start_run.assert_not_awaited()
