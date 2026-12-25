"""shortlist/server/notifications.py: what fires, under which condition, and not otherwise."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from shortlist.server import notifications as notif
from shortlist.server.api.notifications import NotificationOut
from shortlist.server.db.models import Collection, Event, Job, PickRow, Run, RunSharedRow, User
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
    """`_update_available` hits GitHub through `check_for_update` — never let a test reach it."""
    monkeypatch.setattr(notif, "check_for_update", lambda _v: None)


class TestUpdateAvailable:
    def test_fires_when_a_newer_release_exists(self, session, monkeypatch):
        monkeypatch.setattr(notif, "check_for_update", lambda v: {"latest": "9.9.9", "url": "https://x/9.9.9"})

        result = notif._update_available("1.0.0")

        assert result == {
            "id": "update-9.9.9",
            "severity": "info",
            "title": "Update available",
            "body": "v1.0.0 → v9.9.9",
            "action_url": "https://x/9.9.9",
            "action_label": "View release",
            "dismissable": True,
        }

    def test_does_not_fire_when_already_up_to_date(self, session):
        assert notif._update_available("1.0.0") is None


class TestRunsPaused:
    def test_fires_when_paused_all_is_set(self, session):
        SettingsStore(session).set("paused_all", True)

        result = notif._runs_paused(SettingsStore(session))

        assert result["id"] == "runs-paused"
        assert result["severity"] == "warning"
        assert result["dismissable"] is False

    def test_does_not_fire_when_runs_are_not_paused(self, session):
        assert notif._runs_paused(SettingsStore(session)) is None


class TestLastRunProblem:
    def test_a_failed_run_is_reported_as_an_error(self, session):
        run = Run(trigger="manual", status="error")
        session.add(run)
        session.commit()

        result = notif._last_run_problem(session)

        assert result["id"] == f"run-failed-{run.id}"
        assert result["severity"] == "error"
        assert result["action_url"] == f"/runs/{run.id}"

    def test_a_clean_run_reports_nothing(self, session):
        session.add(Run(trigger="manual", status="ok", stats={"users_ok": 3, "users_error": 0}))
        session.commit()

        assert notif._last_run_problem(session) is None

    def test_a_partial_run_is_a_warning_pluralized_by_how_many_failed(self, session):
        session.add(Run(trigger="manual", status="ok", stats={"users_ok": 1, "users_error": 1}))
        session.commit()
        singular = notif._last_run_problem(session)
        assert singular["severity"] == "warning"
        assert "1 person failed" in singular["title"]

        session.add(Run(trigger="manual", status="ok", stats={"users_ok": 1, "users_error": 2}))
        session.commit()
        plural = notif._last_run_problem(session)
        assert "2 people failed" in plural["title"]

    def test_a_failed_shared_row_is_named_as_a_row_and_not_as_a_person(self, session):
        stats = {"users_ok": 3, "users_error": 0, "shared_error": 1}
        session.add(Run(trigger="manual", status="error", stats=stats))
        session.commit()

        alert = notif._last_run_problem(session)

        assert alert["title"] == "1 shared row failed in the last run"

    def test_a_run_where_only_a_shared_row_succeeded_did_not_fail_outright(self):
        assert notif.run_outcome("error", {"users_error": 1, "shared_ok": 1}) == "partial"
        assert notif.run_outcome("error", {"shared_error": 1}) == "failed"

    def test_no_completed_runs_at_all_reports_nothing(self, session):
        assert notif._last_run_problem(session) is None

    def test_a_run_still_in_progress_is_ignored_in_favour_of_the_last_completed_one(self, session):
        session.add(Run(trigger="manual", status="ok", stats={"users_ok": 1, "users_error": 0}))
        session.commit()
        session.add(Run(trigger="manual", status="running"))
        session.commit()

        assert notif._last_run_problem(session) is None


class TestRecentServiceErrors:
    def test_fires_on_a_recent_non_run_error(self, session):
        session.add(Event(scope="requests.send", level="error", ts=datetime.now(UTC)))
        session.commit()

        result = notif._recent_service_errors(session)

        assert result["id"].startswith("recent-errors-")
        assert "1 error" in result["title"]

    def test_the_id_moves_with_the_newest_error_so_a_dismissal_cannot_hide_the_next_one(self, session):
        """The whole point of making this dismissable.

        A stable id would mean dismissing this morning's errors hides this afternoon's too — the
        badge goes quiet while things are still going wrong, which is worse than the undismissable
        version it replaced. Keyed to the newest event id, not to the day and not to the COUNT: the
        count falls as old events age out of the 24h window, which would re-surface an alert that
        nothing new had happened to.
        """
        session.add(Event(scope="requests.send", level="error", ts=datetime.now(UTC)))
        session.commit()
        first = notif._recent_service_errors(session)

        session.add(Event(scope="arr.send", level="error", ts=datetime.now(UTC)))
        session.commit()
        second = notif._recent_service_errors(session)

        assert first["dismissable"] is True
        assert second["id"] != first["id"], "a new error must not stay hidden behind an old dismissal"
        assert "2 errors" in second["title"]

    def test_excludes_run_scoped_errors_already_covered_by_last_run_problem(self, session):
        session.add(Event(scope="run.user", level="error", ts=datetime.now(UTC)))
        session.commit()

        assert notif._recent_service_errors(session) is None

    def test_excludes_events_below_error_level(self, session):
        session.add(Event(scope="requests.send", level="warning", ts=datetime.now(UTC)))
        session.commit()

        assert notif._recent_service_errors(session) is None

    def test_excludes_errors_older_than_a_day(self, session):
        session.add(Event(scope="requests.send", level="error", ts=datetime.now(UTC) - timedelta(days=2)))
        session.commit()

        assert notif._recent_service_errors(session) is None


class TestMdblistUnavailable:
    def test_a_recent_outage_is_named(self, session):
        session.add(Event(scope="requests.ratings_unavailable", level="warning", ts=datetime.now(UTC)))
        session.commit()

        result = notif._mdblist_unavailable(session)

        assert result["title"] == "MDBList couldn't be reached"

    def test_a_run_that_could_not_reach_mdblist_says_nothing_about_the_rating_floor(self):
        event = Event(scope="requests.none_qualified", message={"ratings_unavailable": True})

        assert notif._is_evidence_of_nothing_requested(event) is False


class TestMdblistQuota:
    def test_fires_on_a_recent_rate_limited_event(self, session):
        event = Event(scope="requests.rate_limited", level="warning", ts=datetime.now(UTC))
        session.add(event)
        session.commit()

        result = notif._mdblist_quota(session)

        assert result["id"] == f"mdblist-quota-{event.ts.date().isoformat()}"
        assert result["severity"] == "warning"

    def test_does_not_fire_with_no_recent_rate_limit_event(self, session):
        assert notif._mdblist_quota(session) is None

    def test_does_not_fire_for_an_event_older_than_a_day(self, session):
        session.add(Event(scope="requests.rate_limited", level="warning", ts=datetime.now(UTC) - timedelta(days=2)))
        session.commit()

        assert notif._mdblist_quota(session) is None


class TestRequestsFoundNothing:
    """A run that sends nothing AND queues nothing looked exactly like a run with nothing to do:
    "0 requested" on a green run, no inbox rows, no event. Production sat that way for five days."""

    @staticmethod
    def _event(**message):
        return Event(scope="requests.none_qualified", level="warning", ts=datetime.now(UTC), message=message)

    def test_names_the_floors_when_nothing_cleared_them(self, session):
        """The most actionable shape there is, and the one keying on `pool_size` used to skip: 702
        titles wanted, none past the base floors. That is what a real server was doing."""
        session.add_all([self._event(wanted=702, pool_size=0, examined=0, exhausted_pool=False) for _ in range(2)])
        session.commit()

        body = notif._requests_found_nothing(session)["body"]

        assert "702 titles" in body
        assert "minimum number of people or your release-year range" in body

    def test_blames_the_language_setting_when_it_ruled_everything_out(self, session):
        """Since the language mode became a base floor, a pool can be empty purely because "only
        these languages" removed everything — and telling that owner to loosen their demand or
        release-year settings is advice they can follow forever without any effect. This codebase
        has already had to fix that exact mis-attribution once ("name the limit that ACTUALLY
        bound"), which is why it is pinned here rather than left to review."""
        session.add_all(
            [
                self._event(wanted=40, pool_size=0, examined=0, exhausted_pool=False, dropped_by_language=40)
                for _ in range(2)
            ]
        )
        session.commit()

        body = notif._requests_found_nothing(session)["body"]

        assert "Language setting ruled out every one of them" in body
        assert "Prefer these" in body, "the fix has to be named, not just the cause"
        assert "minimum number of people" not in body, "must not send them after the wrong setting"

    def test_names_both_causes_when_the_language_setting_took_only_some(self, session):
        session.add_all(
            [
                self._event(wanted=40, pool_size=0, examined=0, exhausted_pool=False, dropped_by_language=12)
                for _ in range(2)
            ]
        )
        session.commit()

        body = notif._requests_found_nothing(session)["body"]

        assert "ruled out 12 of them" in body
        assert "minimum number of people or your release-year range" in body

    def test_keeps_the_old_wording_when_language_ruled_out_nothing(self, session):
        """The overwhelmingly common case — the mode is "any" — must read exactly as it did."""
        session.add_all(
            [
                self._event(wanted=702, pool_size=0, examined=0, exhausted_pool=False, dropped_by_language=0)
                for _ in range(2)
            ]
        )
        session.commit()

        body = notif._requests_found_nothing(session)["body"]

        assert "minimum number of people or your release-year range" in body
        assert "Language" not in body

    def test_stays_silent_when_nothing_was_missing_at_all(self, session):
        """`wanted == 0` is not a problem to report — the library simply had everything."""
        session.add_all([self._event(wanted=0, pool_size=0, examined=0) for _ in range(3)])
        session.commit()

        assert notif._requests_found_nothing(session) is None

    def test_does_not_fire_for_a_single_quiet_night(self, session):
        """One run finding nothing is ordinary — nagging about it would train the owner to ignore it."""
        session.add(self._event(wanted=900, pool_size=400, examined=100, exhausted_pool=False))
        session.commit()

        assert notif._requests_found_nothing(session) is None

    def test_tells_the_owner_to_look_further_when_the_gate_ran_out(self, session):
        session.add_all([self._event(wanted=900, pool_size=400, examined=100, exhausted_pool=False) for _ in range(2)])
        session.commit()

        result = notif._requests_found_nothing(session)

        assert result["severity"] == "warning"
        assert "100 of 400 checks" in result["body"]
        # Not "of the 400 titles people wanted": `pool_size` is a sum of per-row checks, so on a
        # multi-row run it double-counts a title two rows share, while the `wanted` on the same
        # card is distinct. Calling both "titles wanted" made them contradict each other in print
        # (release review 2026-08-18).
        assert "titles people wanted" not in result["body"]
        assert "looks further" in result["body"], "the actionable half: the gate never saw the rest"

    def test_blames_the_floor_when_the_whole_pool_was_rated(self, session):
        """The other shape of the same zero — everything WAS rated and none of it was good enough.
        Telling this owner to raise max_per_run would be advice that cannot possibly work."""
        session.add_all([self._event(wanted=90, pool_size=40, examined=40, exhausted_pool=True) for _ in range(2)])
        session.commit()

        body = notif._requests_found_nothing(session)["body"]

        assert "40 checks" in body
        assert "titles people wanted" not in body
        assert "looks further" not in body

    def test_does_not_fire_for_events_older_than_the_window(self, session):
        events = [self._event(wanted=702, pool_size=0, examined=0, exhausted_pool=False) for _ in range(3)]
        for event in events:
            event.ts = datetime.now(UTC) - timedelta(days=5)
        session.add_all(events)
        session.commit()

        assert notif._requests_found_nothing(session) is None

        for event in events:  # the same events, recent: age was the only thing keeping it quiet
            event.ts = datetime.now(UTC)
        session.commit()
        assert notif._requests_found_nothing(session) is not None

    def test_ignores_a_run_that_covered_fewer_people_than_its_own_demand_floor(self, session):
        """The false positive this alert actually produced. `min_demand=2` counts DISTINCT wanters,
        so a one-user manual run cannot fill the pool whatever the settings are — and the maintainer
        was told six times to loosen floors that were never the reason, while the nightly 46-user run
        was requesting normally (2026-09-03)."""
        session.add_all(
            [
                self._event(wanted=650, pool_size=0, examined=0, users=1, demand_floor=2, demand_unreachable=True)
                for _ in range(6)
            ]
        )
        session.commit()

        assert notif._requests_found_nothing(session) is None

    def test_ignores_dry_runs(self, session):
        """A dry run asked for nothing by definition, so it is no evidence that there was nothing to
        ask for. Three of six real false positives were dry runs."""
        session.add_all([self._event(wanted=650, pool_size=0, examined=0, dry_run=True) for _ in range(3)])
        session.commit()

        assert notif._requests_found_nothing(session) is None

    def test_still_fires_when_real_runs_hide_behind_a_burst_of_skipped_ones(self, session):
        """The reason the fetch is widened before filtering. An afternoon of test runs is a burst of
        events that say nothing, and the two real ones sit UNDER them — filtering a page of 5 would
        have dropped exactly the evidence the alert exists for."""
        now = datetime.now(UTC)
        for i in range(20):
            event = self._event(wanted=650, pool_size=0, examined=0, users=1, demand_floor=2, demand_unreachable=True)
            event.ts = now - timedelta(minutes=i)
            session.add(event)
        for i in range(2):
            real = self._event(wanted=11424, pool_size=0, examined=0, users=46, demand_floor=2)
            real.ts = now - timedelta(hours=24 + i)
            session.add(real)
        session.commit()

        result = notif._requests_found_nothing(session)

        assert result is not None
        assert "The last 2 runs" in result["body"], "only the real runs may be counted"
        assert "11424 titles" in result["body"]

    def test_counts_an_event_from_before_the_new_fields_existed(self, session):
        """An event written by an older build carries neither `users` nor `demand_unreachable`. The
        safe default for an alert whose job is to break a five-day silence is to still speak."""
        session.add_all([self._event(wanted=702, pool_size=0, examined=0) for _ in range(2)])
        session.commit()

        assert notif._requests_found_nothing(session) is not None


class TestFailedJobs:
    def test_fires_when_a_job_exhausts_its_retries(self, session):
        job = Job(kind="user.cleanup", status="failed")
        session.add(job)
        session.commit()

        result = notif._failed_jobs(session)

        assert result["id"] == f"failed-jobs-{job.id}"
        assert result["severity"] == "error"
        assert "user.cleanup" in result["body"]

    def test_does_not_fire_when_no_job_has_failed(self, session):
        session.add(Job(kind="user.cleanup", status="done"))
        session.commit()

        assert notif._failed_jobs(session) is None

    def test_the_id_tracks_the_newest_failure_so_a_new_one_resurfaces_after_dismissal(self, session):
        session.add(Job(kind="user.cleanup", status="failed"))
        session.commit()
        second = Job(kind="row.reconcile", status="failed")
        session.add(second)
        session.commit()

        result = notif._failed_jobs(session)

        assert result["id"] == f"failed-jobs-{second.id}"
        assert result["title"] == "2 background jobs failed"


class TestAPrivacySyncFailureAFollowingPassRepaired:
    """A privacy sync is a full pass that starts from scratch, so the next clean one IS the retry. Every 30
    minutes, a short plex.tv outage otherwise leaves a failure card that nothing can clear."""

    def test_a_failure_followed_by_a_successful_pass_is_not_reported(self, session):
        now = datetime.now(UTC)
        session.add(Job(kind="privacy.sync", status="failed", finished_at=now - timedelta(minutes=30)))
        session.commit()
        session.add(Job(kind="privacy.sync", status="done", finished_at=now))
        session.commit()

        assert notif._failed_jobs(session) is None

    def test_a_failure_after_the_last_success_still_is(self, session):
        now = datetime.now(UTC)
        session.add(Job(kind="privacy.sync", status="done", finished_at=now - timedelta(minutes=30)))
        session.commit()
        failed = Job(kind="privacy.sync", status="failed", finished_at=now)
        session.add(failed)
        session.commit()

        assert notif._failed_jobs(session)["id"] == f"failed-jobs-{failed.id}"

    def test_a_failure_that_finished_after_the_last_success_still_is_even_if_queued_first(self, session):
        """Ids follow queue order, not finish order: a pass retrying through an outage can fail after a later
        one already succeeded."""
        now = datetime.now(UTC)
        failed = Job(kind="privacy.sync", status="failed", finished_at=now)
        session.add(failed)
        session.commit()
        session.add(Job(kind="privacy.sync", status="done", finished_at=now - timedelta(minutes=4)))
        session.commit()

        assert notif._failed_jobs(session)["id"] == f"failed-jobs-{failed.id}"

    def test_other_kinds_are_not_cleared_by_their_own_later_success(self, session):
        """A user cleanup is per person: a later success for someone else repairs nothing."""
        now = datetime.now(UTC)
        session.add(Job(kind="user.cleanup", status="failed", finished_at=now - timedelta(minutes=30)))
        session.commit()
        session.add(Job(kind="user.cleanup", status="done", finished_at=now))
        session.commit()

        assert notif._failed_jobs(session) is not None


class TestOwnerSeesAllRows:
    """The condition is a four-way AND, and every leg has to be able to switch it off on its own —
    otherwise the owner gets nagged about a shelf they haven't got. The `build == "shared"` leg is
    the subtle one: a shared row is ONE collection everybody sees on purpose, not a per-person row
    stacked N times, so it must never fire this."""

    @staticmethod
    def _setup(
        session,
        *,
        owner_enabled=True,
        owner=True,
        others=2,
        others_enabled=True,
        build="per_person",
        placement_friends="both",
        row=True,
        row_enabled=True,
    ):
        # The initial migration seeds a default "Picked for You" row, which is per_person and on both
        # surfaces — i.e. it satisfies the condition on its own. Clear it so each case controls the
        # one variable it is about.
        session.query(Collection).delete()
        if owner:
            session.add(
                User(plex_account_id=1, username="owner", slug="owner", user_type="owner", enabled=owner_enabled)
            )
        for i in range(others):
            session.add(
                User(plex_account_id=10 + i, username=f"u{i}", slug=f"u{i}", user_type="shared", enabled=others_enabled)
            )
        if row:
            session.add(
                Collection(
                    slug="picked",
                    name="Picked for You",
                    build=build,
                    enabled=row_enabled,
                    placement_friends=placement_friends,
                )
            )
        session.commit()

    def test_fires_when_per_person_rows_are_on_the_friends_recommended_shelf(self, session):
        self._setup(session)

        result = notif._owner_sees_all_rows(session)

        assert result is not None
        assert result["id"] == "owner-sees-all-rows"
        assert result["action_url"] == "/watching-account"
        assert result["dismissable"] is True
        # No number in the copy: the true count is rows x resolved audience, which neither
        # `others` nor `others + 1` gets right once a row is audience="subset" or muted per-user.
        assert "everyone's row" in result["body"]

    def test_fires_even_when_the_owner_has_no_row_of_their_own(self, session):
        """Turning your OWN row off does not stop you seeing everyone else's — you own the server, so
        nothing hides them. Gating on `enabled` silenced this for the person most likely to be
        surprised by it."""
        self._setup(session, owner_enabled=False)

        assert notif._owner_sees_all_rows(session) is not None

    @pytest.mark.parametrize(
        "setup",
        [
            pytest.param({"others": 0}, id="the owner is the only person"),
            pytest.param({"others_enabled": False}, id="everyone else is switched off"),
            pytest.param({"owner": False}, id="there is no owner account"),
            pytest.param({"row": False}, id="there is no row"),
            pytest.param({"row_enabled": False}, id="the row is switched off"),
            # Home screens are already split by audience: this is only about the library shelf.
            pytest.param({"placement_friends": "home"}, id="home only"),
            pytest.param({"placement_friends": "off"}, id="placed nowhere"),
            # One collection everyone sees on purpose, not a per-person row stacked on the shelf.
            pytest.param({"build": "shared"}, id="shared row"),
        ],
    )
    def test_silent_when_any_one_condition_is_missing(self, session, setup):
        self._setup(session, **setup)

        assert notif._owner_sees_all_rows(session) is None

    @pytest.mark.parametrize("placement", ["both", "library"])
    def test_fires_for_either_placement_that_reaches_the_library_shelf(self, session, placement):
        self._setup(session, placement_friends=placement)

        assert notif._owner_sees_all_rows(session) is not None


class TestSecretsWeCannotRead:
    """A lost /config/secret.key leaves credentials that cannot be decrypted OR recovered. Before the
    fix, boot silently re-encrypted them with the new key and destroyed the originals; now they are
    left untouched and the owner is told which ones."""

    def _store_with_a_lost_key(self, session, tmp_path: Path):
        from shortlist.server.services.secrets import SecretBox

        box = SecretBox(tmp_path)
        store = SettingsStore(session, box)
        store.set("plex.token", "real-plex-token")
        (tmp_path / "secret.key").unlink()
        return SettingsStore(session, SecretBox(tmp_path))

    def test_does_not_fire_when_every_secret_decrypts(self, session, tmp_path: Path):
        from shortlist.server.services.secrets import SecretBox

        store = SettingsStore(session, SecretBox(tmp_path))
        store.set("plex.token", "real-plex-token")

        assert notif._secrets_we_cannot_read(store) is None

    def test_does_not_fire_when_nothing_is_stored(self, session, tmp_path: Path):
        from shortlist.server.services.secrets import SecretBox

        assert notif._secrets_we_cannot_read(SettingsStore(session, SecretBox(tmp_path))) is None

    def test_fires_and_names_the_unreadable_keys(self, session, tmp_path: Path):
        result = notif._secrets_we_cannot_read(self._store_with_a_lost_key(session, tmp_path))

        assert result is not None
        assert result["id"] == "secrets-we-cannot-read"
        assert result["severity"] == "error"
        assert "plex.token" in result["body"], "the owner cannot act without knowing WHICH credential"

    def test_it_cannot_be_dismissed(self, session, tmp_path: Path):
        """Same reason "runs are paused" cannot be: hiding it leaves an owner believing a server works
        that does not, and the condition is still true right now."""
        result = notif._secrets_we_cannot_read(self._store_with_a_lost_key(session, tmp_path))

        assert result["dismissable"] is False

    def test_the_copy_says_nothing_was_overwritten(self, session, tmp_path: Path):
        """The recovery path depends on this being true and the owner believing it: restoring the old
        secret.key still works, because the ciphertext was left byte-for-byte alone."""
        result = notif._secrets_we_cannot_read(self._store_with_a_lost_key(session, tmp_path))

        assert "Nothing has been overwritten" in result["body"]


class TestBuildNotifications:
    def test_nothing_fires_on_a_clean_install(self, session):
        assert notif.build_notifications(session, SettingsStore(session), "1.0.0") == []

    def test_orders_error_before_warning_before_info(self, session, monkeypatch):
        monkeypatch.setattr(notif, "check_for_update", lambda v: {"latest": "9.9.9", "url": "https://x"})
        store = SettingsStore(session)
        store.set("paused_all", True)
        session.add(Run(trigger="manual", status="error"))
        session.commit()

        items = notif.build_notifications(session, store, "1.0.0")

        order = {"error": 0, "warning": 1, "info": 2}
        severities = [n["severity"] for n in items]
        assert severities == sorted(severities, key=order.get)
        assert severities[0] == "error"
        assert severities[-1] == "info"

    def test_dismissing_the_update_note_hides_it_but_a_newer_release_resurfaces(self, session, monkeypatch):
        store = SettingsStore(session)
        monkeypatch.setattr(notif, "check_for_update", lambda v: {"latest": "9.9.9", "url": "https://x"})
        store.set(notif.DISMISSED_KEY, ["update-9.9.9"])

        items = notif.build_notifications(session, store, "1.0.0")
        assert not any(n["id"] == "update-9.9.9" for n in items)

        monkeypatch.setattr(notif, "check_for_update", lambda v: {"latest": "9.9.10", "url": "https://x"})
        items = notif.build_notifications(session, store, "1.0.0")
        assert any(n["id"] == "update-9.9.10" for n in items)  # new version, new id -> not dismissed

    def test_a_non_dismissable_notification_survives_being_in_the_dismissed_list(self, session):
        """ "All runs are paused" is `dismissable: False`, and silencing it for good would leave the
        owner believing rows build nightly on a server that has stopped. The flag is enforced on
        READ, so an id that reached the dismissed list by any route still surfaces."""
        store = SettingsStore(session)
        store.set("paused_all", True)
        assert any(n["id"] == "runs-paused" for n in notif.build_notifications(session, store, "1.0.0"))

        store.set(notif.DISMISSED_KEY, ["runs-paused"])

        assert any(n["id"] == "runs-paused" for n in notif.build_notifications(session, store, "1.0.0"))


class TestSourcesFailed:
    @staticmethod
    def _run(session, run_id: int, stats: dict, *, minutes_ago: int) -> None:
        finished = datetime.now(UTC) - timedelta(minutes=minutes_ago)
        session.add(
            Run(id=run_id, status="ok", trigger="manual", started_at=finished, finished_at=finished, stats=stats)
        )
        session.commit()

    def test_names_each_failed_source_and_how_many_people_it_failed_for(self, session):
        self._run(session, 1, {"failed_sources": {"trakt": 1, "llm_web": 12}}, minutes_ago=5)

        alert = notif._sources_failed(session)

        assert alert["id"] == "sources-failed-1"
        assert alert["severity"] == "warning"
        assert "• AI web search: 12 people\n• Trakt: 1 person" in alert["body"]
        assert alert["action_url"] == "/runs/1"

    def test_a_later_run_that_searched_with_no_failure_clears_it(self, session):
        self._run(session, 1, {"failed_sources": {"llm_web": 3}}, minutes_ago=60)
        self._run(session, 2, {"failed_sources": {}}, minutes_ago=5)

        assert notif._sources_failed(session) is None

    def test_a_run_that_searched_for_nobody_leaves_it_standing(self, session):
        self._run(session, 1, {"failed_sources": {"llm_web": 3}}, minutes_ago=60)
        self._run(session, 2, {"users_ok": 0}, minutes_ago=5)

        assert notif._sources_failed(session)["id"] == "sources-failed-1"


class TestRowsWeCannotHide:
    """Plex refuses a hide-list for a managed account with a parental profile. Shortlist skipped those
    accounts assuming they see nothing — true of `little_kid`, false of `older_kid` (measured on a real
    server). When one CAN see other people's rows, nothing in Shortlist can hide them, so the only
    honest response is to say so and name the two things the owner can actually do."""

    @staticmethod
    def _run(session, stats: dict) -> None:
        session.add(
            Run(
                id=1,
                status="ok",
                trigger="manual",
                started_at=datetime.now(UTC) - timedelta(minutes=5),
                finished_at=datetime.now(UTC),
                stats=stats,
            )
        )
        session.commit()

    def test_names_the_person_and_what_they_can_see(self, session):
        """The owner should not have to decode anything. Who, how many, and what to do — in that
        order, in one paragraph, because the bell renders `body` as a single unformatted <p>."""
        self._run(session, {"unhideable_rows": {"kid": [21, 22, 23]}})

        alert = notif._rows_we_cannot_hide(session)

        assert alert is not None
        assert alert["severity"] == "error"
        assert alert["title"] == "kid can see other people's rows"
        assert "kid can see 3 rows that belong to other people" in alert["body"]
        assert alert["action_url"] == "/users"
        assert alert["action_label"]

    def test_names_the_one_remedy_that_actually_works(self, session):
        """The fix is not Shortlist's to make, so the alert is only useful if it says what the OWNER
        does — in plain words, and only where it is TRUE."""
        self._run(session, {"unhideable_rows": {"kid": [21]}})

        body = notif._rows_we_cannot_hide(session)["body"]

        assert "Restriction Profile" in body and "Plex" in body

    def test_never_suggests_disabling_the_account_which_does_not_help(self, session):
        """It reads like the in-app fix, and it is not one. Disabling removes THEIR row; the exposure
        is their view of EVERYONE ELSE'S rows, and hiding those needs the share filter Plex is refusing
        — `sync_user_restrictions` returns before it even builds one for a profiled account. Suggesting
        it in a non-dismissable privacy alert would send the owner to do something that changes
        nothing, and the same alert would fire again the next night."""
        self._run(session, {"unhideable_rows": {"kid": [21]}})

        body = notif._rows_we_cannot_hide(session)["body"].lower()

        assert "turn kid off" not in body
        assert "disabl" not in body

    def test_counts_a_single_row_in_the_singular(self, session):
        self._run(session, {"unhideable_rows": {"kid": [21]}})

        assert "can see 1 row that belongs" in notif._rows_we_cannot_hide(session)["body"]

    def test_leads_with_the_count_of_people_when_more_than_one_is_affected(self, session):
        """Two names in a title reads as a list to scan; a count reads as a number to act on."""
        self._run(session, {"unhideable_rows": {"kid": [21], "teen": [22]}})

        alert = notif._rows_we_cannot_hide(session)

        assert alert["title"] == "2 accounts can see other people's rows"
        assert "kid and teen" in alert["body"]

    def test_says_plainly_that_shortlist_cannot_fix_it(self, session):
        """Without this the owner's first move is to look for a Shortlist setting that would fix it.
        There isn't one — Plex refuses the write — and the alert has to say so, not imply it."""
        self._run(session, {"unhideable_rows": {"kid": [21]}})

        assert "can't be fixed from here" in notif._rows_we_cannot_hide(session)["body"]

    def test_cannot_be_dismissed_while_it_is_true(self, session):
        """A live privacy exposure is not a preference. Dismissing it would leave someone believing
        rows are private when they are not."""
        self._run(session, {"unhideable_rows": {"Kid": [21]}})
        assert notif._rows_we_cannot_hide(session)["dismissable"] is False

    def test_a_later_run_that_never_measured_does_not_clear_a_real_finding(self, session):
        """A run that failed early, was aborted, or never reached the privacy phase records no
        measurement at all. Reading that as "nobody is exposed" would silence a live privacy alert
        while the exposure is untouched — the exact silence this check exists to end.

        Run 2's stats come from the REAL `_finalize_run`, not a hand-built dict. Written by hand as
        `{"error": ...}` this test passed for a shape production could not emit: `_finalize_run` used
        to write `unhideable_rows` unconditionally, so a failed run really did publish an empty
        finding and clear the alert, and this test never saw it.
        """
        from shortlist.engine.models import RunReport
        from shortlist.server.services.run_persistence import _finalize_run

        self._run(session, {"unhideable_rows": {"Kid": [21]}})
        died_early = RunReport(started_at=datetime.now(UTC))  # never reached the privacy phase
        died_early.error = "plex unreachable"
        run2 = Run(
            id=2,
            status="error",
            trigger="manual",
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC) + timedelta(minutes=1),
        )
        session.add(run2)
        _finalize_run(run2, died_early, None, ok=0, errors=1)
        session.commit()

        assert "unhideable_rows" not in (run2.stats or {}), "a run that never measured must not publish a finding"
        alert = notif._rows_we_cannot_hide(session)

        assert alert is not None and "Kid" in alert["body"]

    def test_a_run_that_did_measure_and_found_nothing_does_clear_the_finding(self, session):
        """The other half: once a real measurement comes back clean, the alert must go away."""
        from shortlist.engine.models import RunReport
        from shortlist.server.services.run_persistence import _finalize_run

        self._run(session, {"unhideable_rows": {"Kid": [21]}})
        measured = RunReport(started_at=datetime.now(UTC))
        measured.unhideable_measured = True  # reached the privacy phase, nobody exposed
        run2 = Run(
            id=2,
            status="ok",
            trigger="manual",
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC) + timedelta(minutes=1),
        )
        session.add(run2)
        _finalize_run(run2, measured, None, ok=1, errors=0)
        session.commit()

        assert (run2.stats or {}).get("unhideable_rows") == {}
        assert notif._rows_we_cannot_hide(session) is None

    def test_silent_when_the_run_found_nothing(self, session):
        self._run(session, {"unhideable_rows": {}})
        assert notif._rows_we_cannot_hide(session) is None

    def test_silent_on_a_run_recorded_before_the_check_existed(self, session):
        self._run(session, {"users_ok": 3})
        assert notif._rows_we_cannot_hide(session) is None

    def test_silent_with_no_finished_run_at_all(self, session):
        assert notif._rows_we_cannot_hide(session) is None


class TestShelfContention:
    """Another tool reordering the Recommended shelf — the case a single pass cannot see.

    Each ordering pass on a large production server moved its rows, re-read the shelf, confirmed the new order and
    reported success. It was right every time; agregarr moved them back ten minutes later. So the
    signal is not "did our write land" (it did) but "did it STAY", and only repetition answers that.
    """

    @staticmethod
    def _ordered(
        session,
        library: str,
        moved: list[str],
        *,
        when=None,
        dry_run: bool = False,
        verified: bool = True,
    ) -> None:
        session.add(
            Event(
                scope="shelf.order",
                level="info",
                ts=when or datetime.now(UTC),
                message={"library": library, "moved": moved, "verified": verified, "dry_run": dry_run},
            )
        )

    def test_a_pass_that_never_landed_is_not_contention(self, session):
        """`verified: False` means the shelf did NOT end up as we asked — so we never put the row back.

        Measured on a real server (2026-09-08): 50 records in a day, every one of them
        `verified: False`, and the bell said "Shortlist has had to put the same row back 50 times ...
        so something else is moving it" and named Kometa and Agregarr. Nothing had moved it. Plex was
        answering 200 to every move and applying none, and 50 failures were being read as 50
        successes somebody else undid.

        Contention is "our write landed and did not STAY". A write that never landed is a different
        fault with a different remedy: it is recorded as a warning event, and is not contention.
        """
        for _ in range(5):
            self._ordered(session, "Movies", ["Picked for You"], verified=False)
        session.commit()

        assert notif._shelf_contention(session) is None

    def test_failed_passes_cannot_top_up_a_real_fight(self, session):
        """The mixed shelf: two genuine re-placements and three that never landed.

        Two is under the threshold, and the three failures must not carry it over — otherwise a shelf
        Plex is refusing reads as a shelf another tool is contesting, which is the exact
        misattribution this whole change exists to remove.
        """
        for _ in range(2):
            self._ordered(session, "Movies", ["Picked for You"])
        for _ in range(3):
            self._ordered(session, "Movies", ["Picked for You"], verified=False)
        session.commit()

        assert notif._shelf_contention(session) is None

    def test_fires_when_the_same_row_keeps_being_put_back(self, session):
        for _ in range(3):
            self._ordered(session, "Movies", ["Picked for You"])
        session.commit()

        result = notif._shelf_contention(session)

        assert result["severity"] == "warning"
        assert "Movies" in result["title"]
        assert "3 times" in result["body"]
        # Names suspects, never asserts one — Plex does not report who moved a hub.
        assert "Kometa" in result["body"] and "Agregarr" in result["body"]
        assert result["action_url"] == "/settings#placement"

    def test_two_people_sharing_one_seed_title_is_not_contention(self, session):
        """Measured on a real server, where this fires for real.

        A `{top_seed}` row renders the SAME title for everyone who watched that title, so two people
        who both watched "Colin from Accounts" each get a collection called "Because you watched Colin
        from Accounts". One ordering pass moves both, and counting occurrences records TWO moves of
        one row — so two ordinary passes cross a threshold meant for three genuine re-moves, and the
        alert accuses Kometa or Agregarr of something nothing did.

        A pass counts once per row. That is what the code's own comment has always claimed.
        """
        for _ in range(2):  # two passes, well under the threshold
            self._ordered(
                session,
                "Movies",
                ["Because you watched Colin from Accounts", "Because you watched Colin from Accounts"],
            )
        session.commit()

        assert notif._shelf_contention(session) is None

    def test_a_row_genuinely_moved_three_times_still_fires(self, session):
        """The other side of the same change: deduping within a pass must not blunt the real signal."""
        for _ in range(3):
            self._ordered(session, "Movies", ["Picked for You", "Picked for You"])
        session.commit()

        result = notif._shelf_contention(session)

        assert result is not None and "3 times" in result["body"]

    def test_a_flood_of_unplaceable_records_cannot_crowd_out_the_contention_evidence(self, session):
        """The entire reason issue #106's "could not place" record got its own scope.

        This query reads a BOUNDED window of the most recent shelf events. One stale anchor writes a
        record on every pass, and `privacy.sync` fires on every who-sees-what change (31 in one day on
        a large production server), so sharing `shelf.order` would let a setting nobody has fixed push the
        repeated MOVES out of the window — and contention would stop being detected on a genuinely contested shelf.
        """
        old = datetime.now(UTC) - timedelta(hours=1)
        for _ in range(3):
            self._ordered(session, "Movies", ["Picked for You"], when=old)
        for _ in range(600):  # newer, and far past the query's limit
            session.add(
                Event(
                    scope="shelf.unplaced",
                    level="warning",
                    ts=datetime.now(UTC),
                    message={"library": "Movies", "moved": [], "reason": "anchor not found"},
                )
            )
        session.commit()

        result = notif._shelf_contention(session)

        assert result is not None and "3 times" in result["body"]

    def test_points_agregarr_users_at_the_maintained_fork(self, session):
        """Shortlist no longer connects to agregarr, so this notification is where an owner is told
        that the widely-run version re-promotes rows onto their OWN Home — a privacy problem, not
        just an ordering one.

        Asserting the fork's address specifically: "there is a fork" is not actionable, and the whole
        point of the paragraph is that the owner can go and swap the image.
        """
        for _ in range(3):
            self._ordered(session, "Movies", ["Picked for You"])
        session.commit()

        body = notif._shelf_contention(session)["body"]

        # The repo and the IMAGE are separate facts and a reader needs both — asserting the repo
        # alone would pass with the "(Docker: …)" clause deleted, since one is a substring of the
        # other. The closing paren is what pins the image name.
        assert "github.com/bitr8/agregarr-dev" in body
        assert "Docker: bitr8/agregarr)" in body
        assert "owner" in body.lower()
        # It fixes the visibility bug, NOT the reordering this notification is about. Promising
        # otherwise would send someone to swap images expecting a settled shelf.
        assert "still reorders" in body
        # And it must not overstate the exposure: converge clears promotedToOwnHome on every run
        # (pipeline.py `converge_phase`), so this is a window between runs, not a permanent leak.
        assert "clears them on every run" in body
        # No hardcoded date about someone else's release cadence — it rots on every server running
        # the image the day they cut a release.
        assert "2026" not in body

    def test_a_row_placed_once_is_not_a_fight(self, session):
        """A new user's row is positioned for the first time. That is the system working."""
        self._ordered(session, "Movies", ["Picked for You", "Another Row"])
        session.commit()

        assert notif._shelf_contention(session) is None

    def test_two_passes_are_not_enough(self, session):
        """A rename re-titles a row and it gets placed again — benign, and must stay silent."""
        for _ in range(2):
            self._ordered(session, "Movies", ["Picked for You"])
        session.commit()

        assert notif._shelf_contention(session) is None

    def test_different_rows_moving_once_each_is_not_a_fight(self, session):
        """A rollout places many rows, each exactly once. Counting EVENTS would misfire here."""
        for i in range(6):
            self._ordered(session, "Movies", [f"Row {i}"])
        session.commit()

        assert notif._shelf_contention(session) is None

    def test_a_settled_shelf_says_nothing(self, session):
        assert notif._shelf_contention(session) is None

    def test_previews_are_not_evidence(self, session):
        """A dry run moved nothing, so it cannot prove anyone is fighting us."""
        for _ in range(5):
            self._ordered(session, "Movies", ["Picked for You"], dry_run=True)
        session.commit()

        assert notif._shelf_contention(session) is None

    def test_old_events_fall_out_of_the_window(self, session):
        stale = datetime.now(UTC) - timedelta(days=2)
        for _ in range(5):
            self._ordered(session, "Movies", ["Picked for You"], when=stale)
        session.commit()

        assert notif._shelf_contention(session) is None

    def test_both_libraries_are_named(self, session):
        for _ in range(3):
            self._ordered(session, "Movies", ["Picked for You"])
            self._ordered(session, "TV Shows", ["Picked for You"])
        session.commit()

        result = notif._shelf_contention(session)

        assert "Movies and TV Shows" in result["title"]

    def test_the_run_scoped_event_counts_too(self, session):
        """A full run audits under `run.hub_order`; the jobs use `shelf.order`. Both are the same fact,
        and a fight split across the two must not read as two innocent halves."""
        self._ordered(session, "Movies", ["Picked for You"])
        for _ in range(2):
            session.add(
                Event(
                    scope="run.hub_order",
                    level="info",
                    ts=datetime.now(UTC),
                    # Explicit `verified`, because the production writers always set it
                    # (`run_persistence.audit_hub_orderings`) and only a landed move is
                    # evidence of contention. This test is about the two SCOPES being one fact.
                    message={"library": "Movies", "moved": ["Picked for You"], "verified": True},
                )
            )
        session.commit()

        assert notif._shelf_contention(session) is not None

    def test_it_is_dismissable_per_day(self, session):
        """Dismissing hides today's; a fight still running tomorrow says so again."""
        for _ in range(3):
            self._ordered(session, "Movies", ["Picked for You"])
        session.commit()

        result = notif._shelf_contention(session)

        assert result["dismissable"] is True
        assert result["id"] == f"shelf-contention-{datetime.now(UTC).date().isoformat()}"

    def test_it_is_wired_into_the_bell(self, session):
        """Registered in `build_notifications`, not merely defined.

        A detector nobody calls is the same silent nothing as the ordering bug it exists to report,
        and every other test here calls `_shelf_contention` directly and would never notice.
        """
        for _ in range(3):
            self._ordered(session, "Movies", ["Picked for You"])
        session.commit()

        items = notif.build_notifications(session, SettingsStore(session), "1.0.0")

        assert any(n["id"].startswith("shelf-contention-") for n in items)


class TestRowsWithNoNameForNewcomers:
    """The alert that keeps issue #84's fix from being a silent behaviour change."""

    def _row(self, session, slug, name, fallback=None):
        from shortlist.server.db.models import Collection

        session.add(
            Collection(
                slug=slug,
                name=name,
                name_template="",
                build="per_person",
                audience="everyone",
                enabled=True,
                schedule="",
                size=10,
                media="both",
                sort_order=0,
                fallback_name=fallback,
            )
        )
        session.commit()

    def test_it_fires_for_a_row_that_cannot_name_a_newcomer(self, session):
        """Without this the rows just stop updating — which to someone upgrading looks exactly like
        the bug being fixed, and sends them to file a second issue."""
        from shortlist.server.settings_store import SettingsStore

        self._row(session, "because", "Car vous avez regardé {top_seed}")

        got = notif._rows_with_no_name_for_newcomers(session, SettingsStore(session))

        assert got is not None
        assert "nothing watched yet" in got["title"]
        assert got["dismissable"] is True
        # Says what to DO, and what happens if they do nothing.
        assert "Name for new people" in got["body"]
        assert "Without it" in got["body"]

    def test_the_title_names_the_row_without_its_placeholder_braces(self, session):
        """Every row this alert can fire for has `{top_seed}` in its name by definition, so quoting
        the name verbatim guaranteed a title with literal braces in it — "Because you watched
        {top_seed} won't be built for…", in a sentence written for a person (audit, Sep 2026)."""
        from shortlist.server.settings_store import SettingsStore

        self._row(session, "because", "Because you watched {top_seed}")

        got = notif._rows_with_no_name_for_newcomers(session, SettingsStore(session))

        assert got is not None
        assert "{" not in got["title"] and "}" not in got["title"]
        assert "“Because you watched”" in got["title"]

    def test_a_row_named_only_after_the_placeholder_still_gets_a_readable_title(self, session):
        """Stripping leaves nothing at all here, and "“” won't be built" is worse than the braces."""
        from shortlist.server.settings_store import SettingsStore

        self._row(session, "seedonly", "{top_seed}")

        got = notif._rows_with_no_name_for_newcomers(session, SettingsStore(session))

        assert got is not None
        assert got["title"].startswith("A row won")

    def test_it_goes_quiet_once_the_row_has_a_name(self, session):
        from shortlist.server.settings_store import SettingsStore

        self._row(session, "because", "Car vous avez regardé {top_seed}", fallback="Pour vous")

        assert notif._rows_with_no_name_for_newcomers(session, SettingsStore(session)) is None

    def test_a_fallback_that_also_needs_a_seed_does_not_silence_it(self, session):
        """For databases that already hold one — the API refuses new ones. A fallback containing
        `{top_seed}` can never render, so treating it as "named" would leave the row unbuilt with the
        alert switched off, which is worse than never having alerted at all."""
        from shortlist.server.settings_store import SettingsStore

        self._row(session, "because", "Car vous avez regardé {top_seed}", fallback="Parce que {top_seed}")

        assert notif._rows_with_no_name_for_newcomers(session, SettingsStore(session)) is not None

    def test_a_row_whose_name_never_needs_a_watch_is_not_mentioned(self, session):
        from shortlist.server.settings_store import SettingsStore

        self._row(session, "static", "✨ {library_name} Picked for You")

        assert notif._rows_with_no_name_for_newcomers(session, SettingsStore(session)) is None

    def test_the_id_moves_when_another_row_joins_so_a_dismissal_cannot_hide_it(self, session):
        from shortlist.server.settings_store import SettingsStore

        self._row(session, "because", "Car vous avez regardé {top_seed}")
        first = notif._rows_with_no_name_for_newcomers(session, SettingsStore(session))
        self._row(session, "more", "More like {top_seed}")
        second = notif._rows_with_no_name_for_newcomers(session, SettingsStore(session))

        assert second["id"] != first["id"], "a newly affected row must not stay hidden behind an old dismissal"


class TestTheEnforcementAlertCanClearItself:
    """Architecture review, 2026-08-18. `filters_not_enforced` was written to run stats only when
    NON-EMPTY, while the notification reads the newest run carrying the key — so one
    bad night pinned an error-severity, undismissable card through 49 clean runs afterwards. The
    sibling check (`unhideable_rows`) already solved this by writing on every MEASURED run."""

    @staticmethod
    def _run(session, exposed, *, finished):
        run = Run(trigger="schedule", status="ok", finished_at=finished, stats={"filters_not_enforced": exposed})
        session.add(run)
        session.commit()
        return run

    def test_a_clean_run_after_a_bad_one_clears_the_alert(self, session):
        self._run(session, {"sarah": [1, 2]}, finished=datetime.now(UTC) - timedelta(hours=2))
        assert notif._filters_not_enforced(session) is not None  # the bad night fires

        self._run(session, {}, finished=datetime.now(UTC))  # a measured, clean run

        assert notif._filters_not_enforced(session) is None, "a fixed server must be able to clear it"

    def test_a_run_that_never_measured_does_not_clear_it(self, session):
        """Absent is not clean. A run that died before the spot-check writes no key at all, and must
        not silence a real finding."""
        self._run(session, {"sarah": [1]}, finished=datetime.now(UTC) - timedelta(hours=2))
        session.add(Run(trigger="manual", status="error", finished_at=datetime.now(UTC), stats={}))
        session.commit()

        assert notif._filters_not_enforced(session) is not None

    def test_the_copy_says_the_check_is_a_sample(self, session):
        """It looks at one account per KIND, so naming one person reads as "one person's problem"
        when the fault is server-wide."""
        self._run(session, {"sarah": [1]}, finished=datetime.now(UTC))

        body = notif._filters_not_enforced(session)["body"]

        assert "one account of each kind" in body
        assert "every shared and managed account" in body


class TestFiltersPlexCannotRead:
    """#116 review: an account whose own label has a literal `&` cannot be hidden, and Plex fails its Home
    outright. Reported instead of blocking the server, so this card is the whole of the owner's warning."""

    @staticmethod
    def _run(session, unreadable, *, finished):
        run = Run(trigger="schedule", status="ok", finished_at=finished, stats={"unreadable_filters": unreadable})
        session.add(run)
        session.commit()
        return run

    def test_it_names_the_account_and_passes_on_what_to_rename(self, session):
        self._run(
            session, {"sarah": "their Plex restriction uses the label 'Kids & Family'"}, finished=datetime.now(UTC)
        )

        card = notif._filters_plex_cannot_read(session)

        assert card["severity"] == "error"
        assert card["dismissable"] is False, "a live exposure must not be silenced"
        assert "sarah" in card["body"] and "Kids & Family" in card["body"]

    def test_a_later_run_that_never_looked_does_not_clear_it(self, session):
        """Absent is not clean: a run that died before the privacy loop writes no key at all."""
        self._run(session, {"sarah": "x"}, finished=datetime.now(UTC) - timedelta(hours=2))
        session.add(Run(trigger="manual", status="error", finished_at=datetime.now(UTC), stats={}))
        session.commit()

        assert notif._filters_plex_cannot_read(session) is not None

    def test_a_later_run_that_looked_and_found_none_clears_it(self, session):
        self._run(session, {"sarah": "x"}, finished=datetime.now(UTC) - timedelta(hours=2))
        self._run(session, {}, finished=datetime.now(UTC))

        assert notif._filters_plex_cannot_read(session) is None


class TestRestrictionsRestoredNotice:
    """The #116 repair switches each affected account's OWN Plex restriction back on. The people on
    those accounts will see less than they did yesterday; the owner should hear why from Shortlist.

    Read from audit EVENTS, not run stats: `privacy.sync`, `user.restore` and the daily row-schedule job
    all run the privacy pass without persisting a run, and any of them can be the one that repairs."""

    @staticmethod
    def _restored(session, username, *, at):
        from shortlist.server.db.models import Event

        event = Event(
            scope="privacy.restriction_restored", level="info", ts=at, message={"account_id": 1, "username": username}
        )
        session.add(event)
        session.commit()
        return event

    def test_it_names_the_accounts_whose_restriction_came_back(self, session):
        self._restored(session, "sarah", at=datetime.now(UTC) - timedelta(hours=1))
        latest = self._restored(session, "mike", at=datetime.now(UTC))

        card = notif._restrictions_restored(session)

        assert card["severity"] == "info"
        assert card["dismissable"] is True
        assert str(latest.id) in card["id"], "a later repair must not hide behind an earlier dismissal"
        assert "mike and sarah" in card["body"]
        assert card["action_url"] == "/privacy"

    def test_the_copy_says_an_allow_listed_persons_row_can_be_short(self, session):
        """An allow-list still lets the person's own row through, but it only holds titles the list allows."""
        self._restored(session, "sarah", at=datetime.now(UTC))

        body = notif._restrictions_restored(session)["body"]

        assert "short row" in body

    def test_nothing_restored_shows_nothing(self, session):
        assert notif._restrictions_restored(session) is None

    def test_it_stops_showing_a_week_after_the_repair(self, session):
        self._restored(session, "sarah", at=datetime.now(UTC) - timedelta(days=8))

        assert notif._restrictions_restored(session) is None


class TestScheduledJobMissed:
    """APScheduler skips a job that starts more than its grace late, and said so only in a log line —
    the whole 2026-09-29 nightly row run went that way and the owner found out from a log audit. Row runs
    now have no grace, so every miss here is a fixed timer's."""

    DUE = datetime(2026, 9, 29, 2, 0, tzinfo=UTC)

    @staticmethod
    def _missed(session, job: str, *, at: datetime, due: datetime = DUE, name: str | None = None) -> Event:
        message = {"job": job, "scheduled_for": due.isoformat(), "late_by_s": 45}
        if name:
            message["name"] = name
        event = Event(scope="schedule.missed", level="warning", ts=at, message=message)
        session.add(event)
        session.commit()
        return event

    @staticmethod
    def _local(moment: datetime) -> str:
        local = moment.astimezone()
        return f"{local:%H:%M} on {local.day} {local:%B}"

    def test_a_missed_timer_job_says_what_and_when_in_words(self, session):
        event = self._missed(session, "watch-sync", at=datetime.now(UTC), name="Sync watch history")

        card = notif._scheduled_jobs_missed(session)

        assert card["id"] == f"schedule-missed-{event.id}"
        assert card["severity"] == "warning"
        assert card["dismissable"] is True
        assert card["title"] == "A scheduled job didn't run"
        assert "Sync watch history" in card["body"]
        assert self._local(self.DUE) in card["body"]
        assert "busy" in card["body"]
        assert "next scheduled time" in card["body"]
        assert "watch-sync" not in card["body"], "never show the owner a raw job id"
        assert (card["action_url"], card["action_label"]) == ("/activity?tab=jobs", "Open Jobs")

    def test_several_missed_jobs_make_one_item_keyed_to_the_newest(self, session):
        self._missed(session, "watch-sync", at=datetime.now(UTC) - timedelta(hours=3), name="Sync watch history")
        newest = self._missed(session, "db-backup", at=datetime.now(UTC), name="Back up the database")

        card = notif._scheduled_jobs_missed(session)
        items = [n for n in notif.build_notifications(session, SettingsStore(session), "1.0.0") if "missed" in n["id"]]

        assert [n["id"] for n in items] == [f"schedule-missed-{newest.id}"]
        assert card["title"] == "2 scheduled jobs didn't run"
        assert "Sync watch history" in card["body"] and "Back up the database" in card["body"]

    def test_a_miss_older_than_a_day_shows_nothing(self, session):
        self._missed(session, "db-backup", at=datetime.now(UTC) - timedelta(hours=25), name="Back up the database")

        assert notif._scheduled_jobs_missed(session) is None

    def test_nothing_missed_shows_nothing(self, session):
        assert notif._scheduled_jobs_missed(session) is None

    def test_dismissing_it_hides_it_until_the_next_miss(self, session):
        first = self._missed(
            session, "db-backup", at=datetime.now(UTC) - timedelta(hours=1), name="Back up the database"
        )
        store = SettingsStore(session)
        store.set(notif.DISMISSED_KEY, [f"schedule-missed-{first.id}"])

        assert not [n for n in notif.build_notifications(session, store, "1.0.0") if "missed" in n["id"]]

        second = self._missed(session, "watch-sync", at=datetime.now(UTC), name="Sync watch history")

        assert [n["id"] for n in notif.build_notifications(session, store, "1.0.0")] == [f"schedule-missed-{second.id}"]

    def test_the_service_errors_item_does_not_also_fire_for_a_miss(self, session):
        """A miss is recorded at warning, so `_recent_service_errors` (error level, non-run scopes) stays quiet."""
        event = self._missed(session, "db-backup", at=datetime.now(UTC), name="Back up the database")

        items = notif.build_notifications(session, SettingsStore(session), "1.0.0")

        assert [n["id"] for n in items] == [f"schedule-missed-{event.id}"]


class TestSlowSmartCollections:
    """A smart collection whose rule makes every Plex collection change slow, read from the newest run that looked."""

    @staticmethod
    def _run(session, found, *, finished=None):
        stats = {} if found is None else {"slow_smart_collections": found}
        run = Run(trigger="schedule", status="ok", finished_at=finished or datetime.now(UTC), stats=stats)
        session.add(run)
        session.commit()
        return run

    @staticmethod
    def _entry(rating_key="577250", title="New Shows for You"):
        return {"section_key": "2", "section_title": "TV Shows", "rating_key": rating_key, "title": title}

    def test_no_card_without_a_measurement(self, session):
        self._run(session, None)

        assert notif._slow_smart_collections(session) is None

    def test_no_card_when_the_newest_measurement_is_empty(self, session):
        self._run(session, [self._entry()], finished=datetime.now(UTC) - timedelta(days=1))
        self._run(session, [])

        assert notif._slow_smart_collections(session) is None

    def test_card_names_each_slow_collection(self, session):
        run = self._run(session, [self._entry(), self._entry("9", "Another")])

        card = notif._slow_smart_collections(session)

        assert card["severity"] == "warning"
        assert card["dismissable"] is True
        assert card["action_url"] == f"/runs/{run.id}"
        assert "• New Shows for You (TV Shows)" in card["body"]
        assert "• Another (TV Shows)" in card["body"]
        assert '"Episode Unwatched" to "Unwatched Episodes"' in card["body"]
        assert "`episode_unplayed: true` to `unplayed_episodes: true`" in card["body"]

    def test_card_id_is_stable_across_runs(self, session):
        self._run(session, [self._entry()], finished=datetime.now(UTC) - timedelta(days=1))
        first = notif._slow_smart_collections(session)["id"]
        self._run(session, [self._entry()])

        assert notif._slow_smart_collections(session)["id"] == first

    def test_a_different_collection_gets_a_new_id(self, session):
        self._run(session, [self._entry()], finished=datetime.now(UTC) - timedelta(days=1))
        first = notif._slow_smart_collections(session)["id"]
        self._run(session, [self._entry("42", "Other")])

        assert notif._slow_smart_collections(session)["id"] != first


class TestStarOnGithub:
    """The one-time ask for a GitHub star, a week after the first real delivery."""

    @staticmethod
    def _user(session) -> User:
        user = User(plex_account_id=5, username="avery", slug="avery", user_type="shared", enabled=True)
        session.add(user)
        session.flush()
        return user

    def _pick(self, session, *, days_ago: float, dry_run: bool = False) -> None:
        user = self._user(session)
        run = Run(trigger="manual", status="ok", dry_run=dry_run)
        session.add(run)
        session.flush()
        session.add(
            PickRow(
                run_id=run.id,
                user_id=user.id,
                tmdb_id=1,
                media_type="movie",
                rating_key=1,
                rank=1,
                created_at=datetime.now(UTC) - timedelta(days=days_ago),
            )
        )
        session.commit()

    def _shared(self, session, *, days_ago: float, dry_run: bool = False) -> None:
        run = Run(trigger="manual", status="ok", dry_run=dry_run)
        session.add(run)
        session.flush()
        session.add(
            RunSharedRow(
                run_id=run.id,
                collection_slug="movie-night",
                delivered_at=datetime.now(UTC) - timedelta(days=days_ago),
            )
        )
        session.commit()

    def test_not_shown_before_anything_was_delivered(self, session):
        assert notif._star_on_github(session) is None

    def test_not_shown_when_only_a_dry_run_has_picks(self, session):
        self._pick(session, days_ago=30, dry_run=True)

        assert notif._star_on_github(session) is None

    def test_not_shown_when_only_a_dry_run_delivered_shared_rows(self, session):
        self._shared(session, days_ago=30, dry_run=True)

        assert notif._star_on_github(session) is None

    def test_a_dismissed_star_runs_no_query(self, session, monkeypatch):
        self._pick(session, days_ago=8)

        def no_query(*args, **kwargs):
            raise AssertionError("a dismissed star must not query")

        monkeypatch.setattr(session, "query", no_query)

        assert notif._star_on_github(session, {"star-on-github"}) is None

    def test_not_shown_at_six_days(self, session):
        self._pick(session, days_ago=6)

        assert notif._star_on_github(session) is None

    def test_shown_at_seven_days_from_a_person_row(self, session):
        self._pick(session, days_ago=7.01)

        assert notif._star_on_github(session)["id"] == "star-on-github"

    def test_shown_at_seven_days_from_a_shared_row(self, session):
        self._shared(session, days_ago=7.01)

        assert notif._star_on_github(session)["id"] == "star-on-github"

    def test_a_shared_row_that_never_delivered_does_not_count(self, session):
        run = Run(trigger="manual", status="ok")
        session.add(run)
        session.flush()
        session.add(RunSharedRow(run_id=run.id, collection_slug="movie-night", delivered_at=None))
        session.commit()

        assert notif._star_on_github(session) is None

    def test_the_earlier_of_the_two_signals_wins(self, session):
        self._pick(session, days_ago=2)
        self._shared(session, days_ago=9)

        assert notif._star_on_github(session) is not None

    def test_payload_is_a_dismissable_call_to_action_to_the_repo(self, session):
        self._pick(session, days_ago=8)

        card = notif._star_on_github(session)

        assert card["title"] == "Like Shortlist?"
        assert card["action_url"] == "https://github.com/stevezau/shortlist"
        assert card["action_label"] == "Star on GitHub"
        assert card["severity"] == "info"
        assert card["dismissable"] is True
        assert card["call_to_action"] is True

    def test_a_dismissed_card_never_returns_however_much_time_passes(self, session):
        self._pick(session, days_ago=8)
        store = SettingsStore(session)
        store.set(notif.DISMISSED_KEY, ["star-on-github"])

        assert "star-on-github" not in {n["id"] for n in notif.build_notifications(session, store, "1.0.0")}

    def test_the_card_is_listed_by_build_notifications(self, session):
        self._pick(session, days_ago=8)

        listed = notif.build_notifications(session, SettingsStore(session), "1.0.0")

        assert "star-on-github" in {n["id"] for n in listed}


class TestEveryNotificationIsRenderable:
    """The dict a builder returns is served through `NotificationOut`, which requires the link fields: one
    builder leaving them out fails `GET /api/notifications` outright while its alert fires."""

    def _seed_every_alert(self, session, tmp_path: Path, monkeypatch) -> SettingsStore:
        from shortlist.server.services.secrets import SecretBox
        from shortlist.server.services.watch_stream import STREAM_DOWN_SINCE_KEY

        now = datetime.now(UTC)
        monkeypatch.setattr(notif, "check_for_update", lambda v: {"latest": "9.9.9", "url": "https://x"})
        SettingsStore(session, SecretBox(tmp_path)).set("plex.token", "made-up-token")
        (tmp_path / "secret.key").unlink()
        store = SettingsStore(session, SecretBox(tmp_path))
        store.set("paused_all", True)
        store.set(STREAM_DOWN_SINCE_KEY, (now - timedelta(days=1)).isoformat())

        session.add(User(plex_account_id=1, username="owner", slug="owner", user_type="owner", enabled=True))
        session.add(User(plex_account_id=2, username="mike", slug="mike", user_type="shared", enabled=True))
        # The initial migration seeds a per-person row on both shelves, for the owner-shelf alert.
        session.add(Collection(slug="because", name="Because you watched {top_seed}", build="per_person", enabled=True))
        TestStarOnGithub()._pick(session, days_ago=8)  # first: the failed run below has to be the newest
        run = Run(
            trigger="manual",
            status="error",
            started_at=now,
            finished_at=now,
            stats={
                "unhideable_rows": {"Kid": [21]},
                "filters_not_enforced": {"sarah": [22]},
                "unreadable_filters": {"avery": "a label with an ampersand"},
                "slow_smart_collections": [TestSlowSmartCollections._entry()],
                "failed_sources": {"trakt": 1},
            },
        )
        session.add(run)
        session.add(Job(kind="user.cleanup", status="failed"))
        session.add(Event(scope="requests.rate_limited", level="warning", ts=now))
        session.add(Event(scope="requests.ratings_unavailable", level="warning", ts=now))
        session.add(Event(scope=notif.SCHEDULE_FAILED_SCOPE, level="warning", ts=now, message={}))
        session.add(Event(scope="settings.save", level="error", ts=now))
        session.add_all(
            [
                TestRequestsFoundNothing._event(wanted=702, pool_size=0, examined=0, exhausted_pool=False)
                for _ in range(2)
            ]
        )
        for _ in range(3):
            TestShelfContention._ordered(session, "Movies", ["Picked for You"])
        TestRestrictionsRestoredNotice._restored(session, "sarah", at=now)
        TestScheduledJobMissed._missed(session, "db-backup", at=now, name="Back up the database")
        return store

    def test_every_alert_is_one_the_api_can_serve(self, session, tmp_path: Path, monkeypatch):
        store = self._seed_every_alert(session, tmp_path, monkeypatch)

        candidates = notif._candidates(session, store, "1.0.0", set())

        # A builder this seed does not reach is not checked, so seed every new one.
        assert all(candidates), [i for i, alert in enumerate(candidates) if alert is None]
        alerts = notif.build_notifications(session, store, "1.0.0")
        assert len(alerts) == len(candidates)
        for alert in alerts:
            assert set(alert) <= set(NotificationOut.model_fields), f"{alert['id']} carries keys nothing renders"
            NotificationOut.model_validate(alert)
            # Retired pages, which only the web app's redirects still serve.
            assert not alert["action_url"].startswith(("/jobs", "/logs", "/sharing")), alert["id"]
        assert [alert["id"] for alert in alerts if alert.get("call_to_action")] == ["star-on-github"]
