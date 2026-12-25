"""shortlist/server/notifications.py: links, counts and clocks across the alerts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from shortlist.server import notifications as notif
from shortlist.server.db.models import DEFAULT_SLUG, Collection, Event, Job, PickRow, Run, User
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import disposing_engine


@pytest.fixture
def session(tmp_path: Path):
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine, make_session_factory(engine)() as db:
        yield db


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(notif, "check_for_update", lambda _v: None)


class TestAlertLinks:
    def test_paused_runs_link_to_the_pause_switch(self, session):
        SettingsStore(session).set("paused_all", True)

        alert = notif._runs_paused(SettingsStore(session))

        assert alert["action_url"] == "/settings#pause-all"
        assert "Settings → System" in alert["body"]

    def test_offline_playback_tracking_links_to_the_log(self, session):
        down_since = datetime.now(UTC) - timedelta(days=1)
        SettingsStore(session).set(notif.STREAM_DOWN_SINCE_KEY, down_since.isoformat())

        assert notif._playback_listener_down(SettingsStore(session))["action_url"] == "/activity?tab=log"

    @pytest.mark.parametrize(
        ("alert", "url"),
        [
            (notif.job_alert("job.failed", 1, "Watch history sync"), "/activity?tab=jobs"),
            (
                notif.job_skipped_alert("watch.sync", "Watch history sync", "2026-10-02T03:30:00+00:00"),
                "/activity?tab=jobs",
            ),
            (notif.privacy_exposure_alert(2), "/privacy"),
        ],
    )
    def test_webhook_alerts_link_to_the_current_pages(self, alert, url):
        assert alert["action_url"] == url

    def test_a_skipped_job_says_when_it_was_due_in_local_words(self):
        due = datetime(2026, 10, 2, 3, 30, tzinfo=UTC)

        body = notif.job_skipped_alert("watch.sync", "Watch history sync", due.isoformat())["body"]

        local = due.astimezone()
        assert f'"Watch history sync" due at {local:%H:%M} on {local.day} {local:%B}' in body
        assert due.isoformat() not in body


class TestOneFailedJobIsOneAlert:
    def test_the_job_failed_event_is_not_counted_again_as_a_service_error(self, session):
        session.add(Job(kind="user.cleanup", status="failed"))
        session.add(Event(scope="job.failed", level="error", ts=datetime.now(UTC)))
        session.commit()

        alerts = notif.build_notifications(session, SettingsStore(session), "1.0.0")

        assert [a["id"].rsplit("-", 1)[0] for a in alerts] == ["failed-jobs"]

    def test_other_service_errors_link_to_the_log_that_shows_them(self, session):
        session.add(Event(scope="requests.send", level="error", ts=datetime.now(UTC)))
        session.commit()

        assert notif._recent_service_errors(session)["action_url"] == "/activity?tab=log"


class TestNothingRequestedStreak:
    @staticmethod
    def _none_qualified(session, *, hours_ago: float, wanted: int = 50) -> None:
        ts = datetime.now(UTC) - timedelta(hours=hours_ago)
        session.add(Event(scope="requests.none_qualified", level="warning", ts=ts, message={"wanted": wanted}))

    @staticmethod
    def _requested(session, *, hours_ago: float, **message) -> None:
        ts = datetime.now(UTC) - timedelta(hours=hours_ago)
        session.add(Event(scope="run.requests", level="info", ts=ts, message={"considered": 3, **message}))

    def test_a_later_run_that_requested_titles_clears_it(self, session):
        self._none_qualified(session, hours_ago=30)
        self._none_qualified(session, hours_ago=20)
        self._requested(session, hours_ago=1)
        session.commit()

        assert notif._requests_found_nothing(session) is None

    def test_a_good_run_in_between_breaks_the_streak(self, session):
        self._none_qualified(session, hours_ago=30)
        self._requested(session, hours_ago=20)
        self._none_qualified(session, hours_ago=1)
        session.commit()

        assert notif._requests_found_nothing(session) is None

    @pytest.mark.parametrize("message", [{"dry_run": True}, {"considered": 0}])
    def test_a_pass_that_proves_nothing_does_not_break_it(self, session, message):
        self._none_qualified(session, hours_ago=30, wanted=10)
        self._requested(session, hours_ago=20, **message)
        self._none_qualified(session, hours_ago=1, wanted=70)
        session.commit()

        body = notif._requests_found_nothing(session)["body"]

        assert "The last 2 runs requested nothing. The latest found 70 titles" in body


class TestUnmeasuredRunsNeverClearAFinding:
    def test_a_finding_survives_any_number_of_runs_that_did_not_measure(self, session):
        start = datetime.now(UTC) - timedelta(days=80)
        session.add(Run(trigger="manual", status="ok", finished_at=start, stats={"unhideable_rows": {"avery": ["r"]}}))
        for day in range(1, 61):
            session.add(Run(trigger="manual", status="ok", finished_at=start + timedelta(days=day), stats={}))
        session.commit()

        assert notif.exposed_accounts(session) == {"avery"}


class TestStarClockOutlivesRunHistory:
    def test_a_pick_whose_run_was_cleared_still_counts(self, session):
        user = User(plex_account_id=5, username="avery", slug="avery", user_type="shared", enabled=True)
        session.add(user)
        session.flush()
        session.add(
            PickRow(
                run_id=None,
                user_id=user.id,
                tmdb_id=1,
                media_type="movie",
                rating_key=1,
                rank=1,
                created_at=datetime.now(UTC) - timedelta(days=30),
            )
        )
        session.commit()

        assert notif._star_on_github(session)["id"] == "star-on-github"


class TestDefaultRowWithNoNameForNewcomers:
    """The default row is named by the global setting, never by its own column."""

    @staticmethod
    def _default_row(session, *, name_template: str = "", fallback: str | None = None) -> None:
        row = session.query(Collection).filter(Collection.slug == DEFAULT_SLUG).one()
        row.enabled, row.name_template, row.fallback_name = True, name_template, fallback
        SettingsStore(session).set("row.name_template", "Because you watched {top_seed}")
        session.commit()

    @pytest.mark.parametrize("name_template", ["", "A stale column value"])
    def test_it_fires_and_shows_the_global_name(self, session, name_template):
        self._default_row(session, name_template=name_template)

        alert = notif._rows_with_no_name_for_newcomers(session, SettingsStore(session))

        assert "“Because you watched”" in alert["title"]

    def test_it_is_silent_once_the_row_has_a_fallback_name(self, session):
        self._default_row(session, fallback="Popular right now")

        assert notif._rows_with_no_name_for_newcomers(session, SettingsStore(session)) is None
