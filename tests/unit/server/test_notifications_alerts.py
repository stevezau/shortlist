"""shortlist/server/notifications.py: links, counts and clocks across the alerts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from shortlist.server import notifications as notif
from shortlist.server.db.models import DEFAULT_SLUG, Collection, Delivery, Event, Job, PickRow, Run, User
from shortlist.server.settings_store import SettingsStore


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(notif, "check_for_update", lambda _v: None)


class TestAlertLinks:
    def test_paused_runs_link_to_the_pause_switch(self, seeded_session):
        SettingsStore(seeded_session).set("paused_all", True)

        alert = notif._runs_paused(SettingsStore(seeded_session))

        assert alert["action_url"] == "/settings#pause-all"
        assert "Settings → System" in alert["body"]

    def test_offline_playback_tracking_links_to_the_log(self, seeded_session):
        down_since = datetime.now(UTC) - timedelta(days=1)
        SettingsStore(seeded_session).set(notif.STREAM_DOWN_SINCE_KEY, down_since.isoformat())

        assert notif._playback_listener_down(SettingsStore(seeded_session))["action_url"] == "/activity?tab=log"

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
    def test_the_job_failed_event_is_not_counted_again_as_a_service_error(self, seeded_session):
        seeded_session.add(Job(kind="user.cleanup", status="failed"))
        seeded_session.add(Event(scope="job.failed", level="error", ts=datetime.now(UTC)))
        seeded_session.commit()

        alerts = notif.build_notifications(seeded_session, SettingsStore(seeded_session), "1.0.0")

        assert [a["id"].rsplit("-", 1)[0] for a in alerts] == ["failed-jobs"]

    def test_other_service_errors_link_to_the_tab_that_lists_them(self, seeded_session):
        seeded_session.add(Event(scope="requests.send", level="error", ts=datetime.now(UTC)))
        seeded_session.commit()

        assert notif._recent_service_errors(seeded_session)["action_url"] == "/activity?tab=errors"


class TestNothingRequestedStreak:
    @staticmethod
    def _none_qualified(session, *, hours_ago: float, wanted: int = 50) -> None:
        ts = datetime.now(UTC) - timedelta(hours=hours_ago)
        session.add(Event(scope="requests.none_qualified", level="warning", ts=ts, message={"wanted": wanted}))

    @staticmethod
    def _requested(session, *, hours_ago: float, **message) -> None:
        ts = datetime.now(UTC) - timedelta(hours=hours_ago)
        session.add(Event(scope="run.requests", level="info", ts=ts, message={"considered": 3, **message}))

    def test_a_later_run_that_requested_titles_clears_it(self, seeded_session):
        self._none_qualified(seeded_session, hours_ago=30)
        self._none_qualified(seeded_session, hours_ago=20)
        self._requested(seeded_session, hours_ago=1)
        seeded_session.commit()

        assert notif._requests_found_nothing(seeded_session) is None

    def test_a_good_run_in_between_breaks_the_streak(self, seeded_session):
        self._none_qualified(seeded_session, hours_ago=30)
        self._requested(seeded_session, hours_ago=20)
        self._none_qualified(seeded_session, hours_ago=1)
        seeded_session.commit()

        assert notif._requests_found_nothing(seeded_session) is None

    @pytest.mark.parametrize("message", [{"dry_run": True}, {"considered": 0}])
    def test_a_pass_that_proves_nothing_does_not_break_it(self, seeded_session, message):
        self._none_qualified(seeded_session, hours_ago=30, wanted=10)
        self._requested(seeded_session, hours_ago=20, **message)
        self._none_qualified(seeded_session, hours_ago=1, wanted=70)
        seeded_session.commit()

        body = notif._requests_found_nothing(seeded_session)["body"]

        assert "The last 2 runs requested nothing. The latest found 70 titles" in body


class TestUnmeasuredRunsNeverClearAFinding:
    def test_a_finding_survives_any_number_of_runs_that_did_not_measure(self, seeded_session):
        start = datetime.now(UTC) - timedelta(days=80)
        seeded_session.add(
            Run(trigger="manual", status="ok", finished_at=start, stats={"unhideable_rows": {"avery": ["r"]}})
        )
        for day in range(1, 61):
            seeded_session.add(Run(trigger="manual", status="ok", finished_at=start + timedelta(days=day), stats={}))
        seeded_session.commit()

        assert notif.exposed_accounts(seeded_session) == {"avery"}


class TestStarClockOutlivesRunHistory:
    def test_a_pick_whose_run_was_cleared_still_counts(self, seeded_session):
        user = User(plex_account_id=5, username="avery", slug="avery", user_type="shared", enabled=True)
        seeded_session.add(user)
        seeded_session.flush()
        seeded_session.add(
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
        seeded_session.commit()

        assert notif._star_on_github(seeded_session)["id"] == "star-on-github"


class TestDefaultRowWithNoNameForNewcomers:
    """The default row is named by the global setting, never by its own column."""

    @staticmethod
    def _default_row(session, *, name_template: str = "", fallback: str | None = None) -> None:
        row = session.query(Collection).filter(Collection.slug == DEFAULT_SLUG).one()
        row.enabled, row.name_template, row.fallback_name = True, name_template, fallback
        SettingsStore(session).set("row.name_template", "Because you watched {top_seed}")
        session.commit()

    @pytest.mark.parametrize("name_template", ["", "A stale column value"])
    def test_it_fires_and_shows_the_global_name(self, seeded_session, name_template):
        self._default_row(seeded_session, name_template=name_template)

        alert = notif._rows_with_no_name_for_newcomers(seeded_session, SettingsStore(seeded_session))

        assert "“Because you watched”" in alert["title"]

    def test_it_is_silent_once_the_row_has_a_fallback_name(self, seeded_session):
        self._default_row(seeded_session, fallback="Popular right now")

        assert notif._rows_with_no_name_for_newcomers(seeded_session, SettingsStore(seeded_session)) is None


class TestThePrivacyPageIsCalledByItsName:
    def test_the_exposure_alert_names_the_privacy_page(self):
        assert notif.privacy_exposure_alert(1)["action_label"] == "Open Privacy"

    def test_the_ignored_filter_alert_names_the_privacy_page(self, seeded_session):
        seeded_session.add(
            Run(
                trigger="manual",
                status="ok",
                finished_at=datetime.now(UTC),
                stats={"filters_not_enforced": {"avery": ["r"]}, "unreadable_filters": {"avery": "a label with &"}},
            )
        )
        seeded_session.commit()

        assert "the Privacy page" in notif._filters_not_enforced(seeded_session)["body"]
        assert notif._filters_plex_cannot_read(seeded_session)["action_label"] == "Open Privacy"


class TestSeveralRowsWithNoNameForNewcomers:
    def test_the_body_names_every_row_to_open(self, seeded_session):
        seeded_session.add_all(
            [
                Collection(slug="because", name="Because you watched {top_seed}", enabled=True),
                Collection(slug="more", name="More like {top_seed}", enabled=True),
                Collection(slug="bare", name="{top_seed}", enabled=True),
            ]
        )
        seeded_session.commit()

        body = notif._rows_with_no_name_for_newcomers(seeded_session, SettingsStore(seeded_session))["body"]

        assert "• Because you watched\n" in body
        assert "• More like\n" in body
        assert "• A row\n" in body
        assert "{" not in body
        assert "This row" not in body
        assert "Name for new people" in body


class TestAFailedRunStaysUntilItsPeopleAndRowsAreRebuilt:
    @staticmethod
    def _run(session, *, status: str = "ok", users=("avery",), rows=("night",), dry_run=False, failed=0) -> Run:
        run = Run(
            trigger="schedule",
            status=status,
            dry_run=dry_run,
            stats={"users_error": failed, "scope": {"user_slugs": list(users), "row_slugs": list(rows)}},
        )
        session.add(run)
        session.commit()
        return run

    @pytest.fixture(autouse=True)
    def _people_and_rows(self, seeded_session):
        seeded_session.add_all(
            [User(plex_account_id=i, username=s, slug=s, enabled=True) for i, s in enumerate(("avery", "blair"), 1)]
        )
        seeded_session.add_all([Collection(slug=s, name=s, enabled=True) for s in ("night", "morning")])
        seeded_session.commit()

    @pytest.mark.parametrize(
        "later", [{"dry_run": True}, {"users": ("blair",)}, {"rows": ("morning",)}], ids=["dry", "person", "row"]
    )
    def test_a_later_run_that_did_not_cover_it_leaves_it(self, seeded_session, later):
        failed = self._run(seeded_session, status="error")
        self._run(seeded_session, **later)

        alert = notif._last_run_problem(seeded_session)

        assert alert["id"] == f"run-failed-{failed.id}"

    def test_it_no_longer_says_last_once_another_run_has_happened(self, seeded_session):
        self._run(seeded_session, failed=1)
        self._run(seeded_session, rows=("morning",))

        alert = notif._last_run_problem(seeded_session)

        assert "last run" not in alert["title"]
        assert "most recent" not in alert["body"]

    def test_a_later_clean_run_over_the_same_people_and_rows_clears_it(self, seeded_session):
        self._run(seeded_session, status="error")
        self._run(seeded_session, users=("avery", "blair"), rows=("night", "morning"))

        assert notif._last_run_problem(seeded_session) is None

    def test_a_person_switched_off_since_is_not_waited_for(self, seeded_session):
        self._run(seeded_session, status="error", users=("avery", "gone"))
        self._run(seeded_session)

        assert notif._last_run_problem(seeded_session) is None

    def test_an_older_failure_still_shows_once_a_newer_one_is_repaired(self, seeded_session):
        older = self._run(seeded_session, status="error")
        self._run(seeded_session, status="error", rows=("morning",))
        self._run(seeded_session, rows=("morning",))

        assert notif._last_run_problem(seeded_session)["id"] == f"run-failed-{older.id}"

    def test_a_clean_run_from_before_scopes_were_recorded_covers_everything(self, seeded_session):
        self._run(seeded_session, status="error")
        seeded_session.add(Run(trigger="manual", status="ok", stats={}))
        seeded_session.commit()

        assert notif._last_run_problem(seeded_session) is None

    def test_a_dry_run_that_fails_raises_nothing(self, seeded_session):
        self._run(seeded_session, status="error", dry_run=True)

        assert notif._last_run_problem(seeded_session) is None


class TestTheErrorCountSaysWhatTheNewestErrorWas:
    @staticmethod
    def _body(session, scope: str, message: dict) -> str:
        session.add(Event(scope=scope, level="error", ts=datetime.now(UTC), message=message))
        session.commit()
        return notif._recent_service_errors(session)["body"]

    @pytest.mark.parametrize(
        ("scope", "message", "expected"),
        [
            ("backup.restore_failed", {}, "Restoring a backup failed"),
            ("requests.failed", {"detail": "RuntimeError"}, "The request pass failed"),
            ("user.departed.refused", {"half": "mark"}, "did not mark anyone as gone"),
            ("user.departed.refused", {"half": "disable"}, "did not switch anyone off"),
        ],
    )
    def test_it_is_said_in_words(self, seeded_session, scope, message, expected):
        assert expected in self._body(seeded_session, scope, message)

    def test_a_theme_failure_names_the_row_and_the_person(self, seeded_session):
        row = Collection(slug="explore", name="Explore", enabled=True)
        person = User(plex_account_id=9, username="robin", slug="robin", enabled=True)
        seeded_session.add_all([row, person])
        seeded_session.commit()

        body = self._body(seeded_session, "theme.rotate", {"collection_id": row.id, "user_id": person.id})

        assert "A theme change failed for the row “Explore” (robin)." in body

    def test_a_theme_failure_calls_the_person_what_the_users_page_does(self, seeded_session):
        row = Collection(slug="explore", name="Explore", enabled=True)
        person = User(plex_account_id=9, username="robin", friendly_name="Robin B", slug="robin", enabled=True)
        seeded_session.add_all([row, person])
        seeded_session.commit()

        body = self._body(seeded_session, "theme.rotate", {"collection_id": row.id, "user_id": person.id})

        assert "(Robin B)" in body

    def test_an_error_with_no_sentence_still_points_at_the_list(self, seeded_session):
        assert self._body(seeded_session, "requests.send", {}) == "Open Errors to see them."


def test_the_bell_counts_a_persons_rows_once_across_libraries(seeded_session):
    for key, owner in ((21, "sarah"), (22, "sarah"), (23, "mike")):
        seeded_session.add(Delivery(collection_slug="picked", user_slug=owner, library_key=str(key), rating_key=key))
    exposed = {"11": {"username": "kid", "found": [21, 22, 23]}}
    seeded_session.add(
        Run(trigger="manual", status="ok", finished_at=datetime.now(UTC), stats={"unhideable_rows": exposed})
    )
    seeded_session.commit()

    alerts = notif.build_notifications(seeded_session, SettingsStore(seeded_session), "1.0.0")
    body = next(a["body"] for a in alerts if a["id"].startswith("unhideable-rows"))

    assert "kid can see 2 rows that belong to other people." in body


def test_two_exposed_accounts_sharing_a_name_count_as_two(seeded_session):
    exposed = {"11": {"username": "avery", "found": [1]}, "12": {"username": "avery", "found": [2]}}
    seeded_session.add(
        Run(trigger="manual", status="ok", finished_at=datetime.now(UTC), stats={"unhideable_rows": exposed})
    )
    seeded_session.commit()

    assert notif.exposed_accounts(seeded_session) == {11, 12}


class TestTitlesNotCompared:
    @staticmethod
    def _finished(session, status: str, result: dict, hour: int) -> None:
        at = datetime(2026, 5, 1, hour, tzinfo=UTC)
        session.add(Job(kind="library.index", status=status, result=result, payload={}, finished_at=at))
        session.commit()

    def test_a_missing_model_is_told_with_what_to_do(self, seeded_session):
        self._finished(seeded_session, "done", {"problem": "The model is missing. Pull the image."}, 4)

        found = notif._titles_not_compared(seeded_session, SettingsStore(seeded_session))

        assert "Pull the image." in found["body"]
        assert found["action_url"] == "/settings#sources"

    def test_it_clears_once_a_read_works(self, seeded_session):
        self._finished(seeded_session, "done", {"problem": "The model is missing."}, 4)
        self._finished(seeded_session, "done", {"problem": None}, 5)

        assert notif._titles_not_compared(seeded_session, SettingsStore(seeded_session)) is None

    def test_a_failed_job_is_left_to_its_own_notification(self, seeded_session):
        self._finished(seeded_session, "failed", {}, 4)

        assert notif._titles_not_compared(seeded_session, SettingsStore(seeded_session)) is None

    def test_nothing_is_said_when_the_owner_switched_it_off(self, seeded_session):
        self._finished(seeded_session, "done", {"problem": "The model is missing."}, 4)
        store = SettingsStore(seeded_session)
        store.set("library.similarity", False)

        assert notif._titles_not_compared(seeded_session, store) is None
