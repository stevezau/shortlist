"""Which events reach the owner's webhook, and the rules that keep each one from becoming noise or a leak.

The owner chooses the events (`notify.webhook.events`). The defaults keep what v1 did plus the privacy
alert, so an install that switched the webhook on before this gets nothing new it did not ask for. The
rules under each event are what make "every event" usable: dry runs are previews, routine jobs start and
finish every few minutes, the sender must never report on itself, and no message names a person.

No test touches the network: `respx` intercepts every httpx call.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from shortlist.engine.models import RunReport, UserRunReport
from shortlist.server.db.models import Job, RequestCandidate, Run, User, WatchlistTitle
from shortlist.server.services import job_catalog, jobs, notify
from shortlist.server.services.people.new_person import add_new_person
from shortlist.server.settings_store import PRIVATE_KEYS, SECRET_KEYS, SettingsStore
from tests.unit.server.services.notify_support import WEBHOOK, configure

ALL_EVENTS = list(notify.EVENTS)


def queued(sessions) -> list[dict]:
    """The items waiting to be sent, oldest first."""
    with sessions() as session:
        rows = session.query(Job).filter(Job.kind == "notify.send").order_by(Job.id).all()
        return [row.payload["item"] for row in rows]


def events_queued(sessions) -> list[str]:
    return [item["event"] for item in queued(sessions)]


def make_run(sessions, *, status: str = "ok", dry_run: bool = False, stats: dict | None = None) -> int:
    with sessions() as session:
        run = Run(
            trigger="schedule",
            status=status,
            dry_run=dry_run,
            began_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            stats=stats if stats is not None else {},
        )
        session.add(run)
        session.commit()
        return run.id


def make_job(sessions, kind: str, *, payload: dict | None = None, attempts: int = 1, max_attempts: int = 3) -> int:
    with sessions() as session:
        job = Job(kind=kind, payload=payload or {}, status="running", attempts=attempts, max_attempts=max_attempts)
        session.add(job)
        session.commit()
        return job.id


def seed_pending(sessions, n: int) -> None:
    """Replace the requests waiting for approval with `n` of them."""
    with sessions() as session:
        session.query(RequestCandidate).delete()
        for i in range(n):
            session.add(RequestCandidate(tmdb_id=i + 1, media_type="movie", title=f"T{i}", status="pending"))
        session.commit()


def assert_names_nobody(item: dict) -> None:
    """Searches the body that is POSTed, so a name in any field that leaves the server fails."""
    text = json.dumps(notify.webhook_body(item)).lower()
    assert "sarah" not in text and "mike" not in text, item


class TestChoosingEvents:
    def test_the_defaults_are_a_run_with_failures_and_the_privacy_alert(self, seeded_sessions, secrets):
        with seeded_sessions() as session:
            chosen = SettingsStore(session, secrets).get("notify.webhook.events")
            assert chosen == ["run.partial", "run.failed", "privacy.exposure"]

    def test_an_event_the_owner_did_not_choose_queues_nothing(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets)  # defaults: run.partial + run.failed + privacy.exposure
        notify.enqueue_run_outcome(seeded_sessions, make_run(seeded_sessions, status="ok"))
        assert queued(seeded_sessions) == []

    def test_a_chosen_event_is_queued_and_says_which_event_it_is(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["run.finished"])
        notify.enqueue_run_outcome(seeded_sessions, make_run(seeded_sessions, status="ok", stats={"users_ok": 3}))
        assert events_queued(seeded_sessions) == ["run.finished"]

    def test_nothing_is_queued_while_the_webhook_is_off_whatever_is_chosen(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=ALL_EVENTS, enabled=False)
        notify.enqueue_run_outcome(seeded_sessions, make_run(seeded_sessions, status="error"))
        notify.enqueue_job_event(seeded_sessions, make_job(seeded_sessions, "backup.take"), "job.started")
        assert queued(seeded_sessions) == []

    def test_the_webhook_body_carries_the_items_event(self):
        item = {"id": "x", "severity": "info", "title": "t", "body": "b", "action_url": "/", "event": "run.started"}
        assert notify.webhook_body(item)["event"] == "run.started"
        assert notify.webhook_body(notify.sample_item())["event"] == "test"


class TestRunEvents:
    @pytest.mark.parametrize(
        ("status", "stats", "event"),
        [
            ("ok", {"users_ok": 4, "users_error": 0}, "run.finished"),
            ("ok", {"users_ok": 3, "users_error": 1}, "run.partial"),
            ("error", {}, "run.failed"),
            ("aborted", {}, "run.stopped"),
        ],
    )
    def test_each_outcome_is_its_own_event(self, seeded_sessions, secrets, status, stats, event):
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        named = stats | {"unhideable_rows": {"sarah": [1]}, "filters_not_enforced": {"mike": [2]}}
        notify.enqueue_run_outcome(seeded_sessions, make_run(seeded_sessions, status=status, stats=named))
        assert events_queued(seeded_sessions) == [event]
        assert_names_nobody(queued(seeded_sessions)[0])

    @pytest.mark.parametrize(
        ("people", "run_error", "event", "bell_id"),
        [
            (["ok", "ok"], None, "run.finished", None),
            (["ok", "error"], None, "run.partial", "run-partial"),
            (["error", "error"], None, "run.failed", "run-failed"),
            (["ok", "error"], "the sweep could not run", "run.failed", "run-failed"),
        ],
        ids=["clean", "one person failed", "nobody succeeded", "the run itself failed"],
    )
    def test_a_saved_run_is_announced_for_what_happened_to_it(
        self, seeded_sessions, secrets, people, run_error, event, bell_id
    ):
        from shortlist.server import notifications
        from shortlist.server.services.runs.persistence import persist_report

        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        with seeded_sessions() as session:
            session.add_all(
                [User(plex_account_id=i, username=s, slug=s, enabled=True) for i, s in enumerate(("sarah", "mike"), 1)]
            )
            session.commit()
        run_id = make_run(seeded_sessions, status="running")
        users = [
            UserRunReport(username=s, slug=s, status=status)
            for s, status in zip(("sarah", "mike"), people, strict=True)
        ]
        persist_report(seeded_sessions, run_id, RunReport(started_at=datetime.now(UTC), users=users, error=run_error))

        notify.enqueue_run_outcome(seeded_sessions, run_id)

        assert events_queued(seeded_sessions) == [event]
        with seeded_sessions() as session:
            bell = notifications._last_run_problem(session)
        assert (bell and bell["id"]) == (bell_id and f"{bell_id}-{run_id}")

    def test_a_run_whose_failure_could_not_be_saved_is_still_announced_as_failed(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets)

        notify.enqueue_run_outcome(seeded_sessions, make_run(seeded_sessions, status="running"), status="error")

        assert events_queued(seeded_sessions) == ["run.failed"]

    def test_a_run_stopped_before_it_began_says_nothing(self, seeded_sessions, secrets):
        """Cancelled while queued, or queued when the server restarted: it never started."""
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        run_id = make_run(seeded_sessions, status="aborted")
        with seeded_sessions() as session:
            session.get(Run, run_id).began_at = None
            session.commit()
        notify.enqueue_run_outcome(seeded_sessions, run_id)
        assert queued(seeded_sessions) == []

    def test_a_run_that_started_is_announced(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["run.started"])
        run_id = make_run(seeded_sessions, status="running")
        notify.enqueue_run_started(seeded_sessions, run_id)
        [item] = queued(seeded_sessions)
        assert item["event"] == "run.started" and item["action_url"] == f"/runs/{run_id}"

    def test_a_dry_run_announces_nothing_at_all(self, seeded_sessions, secrets):
        """A dry run is a preview somebody is sitting and watching."""
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        notify.enqueue_run_started(seeded_sessions, make_run(seeded_sessions, status="running", dry_run=True))
        for status in ("ok", "error", "aborted"):
            notify.enqueue_run_outcome(seeded_sessions, make_run(seeded_sessions, status=status, dry_run=True))
        assert queued(seeded_sessions) == []

    def test_the_failure_keeps_the_bells_wording(self, seeded_sessions, secrets):
        from shortlist.server import notifications

        configure(seeded_sessions, secrets)
        run_id = make_run(seeded_sessions, status="error")
        notify.enqueue_run_outcome(seeded_sessions, run_id)
        with seeded_sessions() as session:
            expected = notifications.run_failed_alert(session.get(Run, run_id))
        assert queued(seeded_sessions) == [expected | {"event": "run.failed"}]

    def test_it_never_raises_into_the_run(self, seeded_sessions, secrets, monkeypatch):
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        monkeypatch.setattr(jobs, "enqueue", _raise)
        assert notify.enqueue_run_outcome(seeded_sessions, make_run(seeded_sessions, status="error")) is None
        assert notify.enqueue_run_started(seeded_sessions, make_run(seeded_sessions, status="running")) is None


class TestJobEvents:
    def test_a_job_that_starts_and_finishes_is_announced_by_its_label(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["job.started", "job.finished"])
        job_id = make_job(seeded_sessions, "backup.take")
        notify.enqueue_job_event(seeded_sessions, job_id, "job.started")
        notify.enqueue_job_event(seeded_sessions, job_id, "job.finished")
        items = queued(seeded_sessions)
        assert [i["event"] for i in items] == ["job.started", "job.finished"]
        assert all(job_catalog.BY_KIND["backup.take"].label in i["title"] for i in items)

    def test_a_skipped_scheduled_job_is_announced_by_its_label(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["job.skipped"])
        notify.enqueue_job_skipped(seeded_sessions, "watch.sync", "Watch history sync", "2026-10-02T03:30:00+00:00")
        [item] = queued(seeded_sessions)
        assert item["event"] == "job.skipped"
        assert "Watch history sync" in item["title"]
        assert "skipped" in item["title"].lower()

    def test_a_skipped_scheduled_job_queues_nothing_unless_chosen(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets)  # defaults
        assert notify.enqueue_job_skipped(seeded_sessions, "watch.sync", "Watch history sync", "2026-10-02") is None
        assert queued(seeded_sessions) == []

    def test_routine_jobs_do_not_announce_starting_or_finishing_but_do_announce_failing(self, seeded_sessions, secrets):
        """The privacy sync runs every 30 minutes and a playback credit runs per play."""
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        routine = job_catalog.routine_kinds()
        assert routine, "the catalogue marks some kinds routine"
        job_id = make_job(seeded_sessions, routine[0])
        notify.enqueue_job_event(seeded_sessions, job_id, "job.started")
        notify.enqueue_job_event(seeded_sessions, job_id, "job.finished")
        notify.enqueue_job_event(seeded_sessions, job_id, "job.failed")
        assert events_queued(seeded_sessions) == ["job.failed"]

    @pytest.mark.parametrize(
        ("payload", "result", "event", "sent"),
        [
            ({"scheduled": True}, None, "job.started", False),  # every 30 minutes: never news that it began
            ({}, None, "job.started", True),  # the owner pressed the button
            ({"scheduled": True}, {"quiet": True}, "job.finished", False),  # nothing changed
            ({"scheduled": True}, {"quiet": False}, "job.finished", True),  # it wrote or found something
            ({"scheduled": True}, None, "job.failed", True),
        ],
    )
    def test_the_privacy_sync_speaks_only_when_it_has_news(
        self, seeded_sessions, secrets, payload, result, event, sent
    ):
        """It runs every 30 minutes and is not a `routine` kind, so it needs the rule the Jobs page's
        Recent list already applies: a scheduled pass that changed nothing is quiet."""
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        job_id = make_job(seeded_sessions, "privacy.sync", payload=payload)
        if result is not None:
            with seeded_sessions() as session:
                session.get(Job, job_id).result = result
                session.commit()
        notify.enqueue_job_event(seeded_sessions, job_id, event)
        assert events_queued(seeded_sessions) == ([event] if sent else [])

    def test_a_retry_is_not_announced_as_starting_again(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["job.started"])
        notify.enqueue_job_event(seeded_sessions, make_job(seeded_sessions, "backup.take", attempts=2), "job.started")
        assert queued(seeded_sessions) == []

    def test_the_sender_never_reports_on_itself(self, seeded_sessions, secrets):
        """A webhook that is down would otherwise queue an alert about failing to send an alert, for ever."""
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        job_id = make_job(seeded_sessions, "notify.send", payload={"item": {}})
        for event in ("job.started", "job.finished", "job.failed"):
            notify.enqueue_job_event(seeded_sessions, job_id, event)
        assert queued(seeded_sessions) == [{}], "only the send job the test made; nothing queued about it"

    def test_a_dry_run_job_announces_nothing(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        job_id = make_job(seeded_sessions, "sync.check", payload={"dry_run": True})
        notify.enqueue_job_event(seeded_sessions, job_id, "job.started")
        notify.enqueue_job_event(seeded_sessions, job_id, "job.failed")
        assert queued(seeded_sessions) == []

    def test_the_message_carries_neither_the_jobs_detail_nor_its_error(self, seeded_sessions, secrets):
        """Both can name a person ("Put 2 row(s) back for sarah")."""
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        job_id = make_job(seeded_sessions, "user.restore", payload={"slug": "sarah"})
        with seeded_sessions() as session:
            job = session.get(Job, job_id)
            job.detail, job.error = "Put 2 row(s) back for sarah", "RuntimeError: sarah's filter"
            session.commit()
        notify.enqueue_job_event(seeded_sessions, job_id, "job.finished")
        notify.enqueue_job_event(seeded_sessions, job_id, "job.failed")
        assert events_queued(seeded_sessions) == ["job.finished", "job.failed"]
        for item in queued(seeded_sessions):
            assert_names_nobody(item)

    def test_a_failure_with_retries_left_is_not_announced_but_the_last_one_is(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["job.failed"])
        retrying = make_job(seeded_sessions, "backup.take", attempts=1, max_attempts=3)
        jobs._finish(seeded_sessions, retrying, error="boom")
        assert queued(seeded_sessions) == []
        last = make_job(seeded_sessions, "backup.take", attempts=3, max_attempts=3)
        jobs._finish(seeded_sessions, last, error="boom")
        assert events_queued(seeded_sessions) == ["job.failed"]

    def test_the_queue_announces_a_job_it_runs(self, seeded_sessions, secrets, state, monkeypatch):
        configure(seeded_sessions, secrets, events=["job.started", "job.finished"])
        monkeypatch.setitem(jobs._HANDLERS, "backup.take", lambda _state, _payload: {"detail": "ok"})
        jobs.enqueue(seeded_sessions, "backup.take", {})
        with respx.mock:
            route = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))
            asyncio.run(jobs.run_pending(state))
            # A drain runs what was queued when it started; the alerts it queued go out on the
            # worker's next tick (`scheduler.py`, every 60s).
            assert not route.called
            asyncio.run(jobs.run_pending(state))
        sent = [json.loads(call.request.content)["event"] for call in route.calls]
        assert sorted(sent) == ["job.finished", "job.started"]


class TestPrivacyExposure:
    def test_an_exposure_is_sent_as_a_count_with_no_names(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets)
        run_id = make_run(
            seeded_sessions, stats={"unhideable_rows": {"sarah": [1, 2]}, "filters_not_enforced": {"mike": [3]}}
        )
        notify.after_run(seeded_sessions, run_id, current_version="1.9.0")
        [item] = queued(seeded_sessions)
        assert item["event"] == "privacy.exposure"
        assert "2 accounts" in item["title"]
        assert_names_nobody(item)

    def test_an_unreadable_filter_counts_as_an_exposure(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets)
        notify.after_run(
            seeded_sessions, make_run(seeded_sessions, stats={"unreadable_filters": {"sarah": "label has &"}}), "1.9.0"
        )
        assert events_queued(seeded_sessions) == ["privacy.exposure"]

    def test_nothing_is_sent_when_the_newest_measurement_is_clean(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets)
        make_run(seeded_sessions, stats={"unhideable_rows": {"sarah": [1]}})
        notify.after_run(seeded_sessions, make_run(seeded_sessions, stats={"unhideable_rows": {}}), "1.9.0")
        assert queued(seeded_sessions) == []

    def test_a_standing_exposure_is_repeated_at_most_once_a_day(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets)
        exposed = {"unhideable_rows": {"sarah": [1]}}
        notify.after_run(seeded_sessions, make_run(seeded_sessions, stats=exposed), "1.9.0")
        notify.after_run(seeded_sessions, make_run(seeded_sessions, stats=exposed), "1.9.0")
        assert len(queued(seeded_sessions)) == 1
        with seeded_sessions() as session:
            SettingsStore(session, secrets).set(
                "notify.webhook.privacy_sent_at", (datetime.now(UTC) - timedelta(hours=25)).isoformat()
            )
        notify.after_run(seeded_sessions, make_run(seeded_sessions, stats=exposed), "1.9.0")
        assert len(queued(seeded_sessions)) == 2

    def test_a_new_exposure_after_a_clean_run_is_sent_at_once(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets)
        notify.after_run(seeded_sessions, make_run(seeded_sessions, stats={"unhideable_rows": {"sarah": [1]}}), "1.9.0")
        notify.after_run(seeded_sessions, make_run(seeded_sessions, stats={"unhideable_rows": {}}), "1.9.0")
        notify.after_run(seeded_sessions, make_run(seeded_sessions, stats={"unhideable_rows": {"mike": [2]}}), "1.9.0")
        assert events_queued(seeded_sessions) == ["privacy.exposure", "privacy.exposure"]


class TestRequestsWaiting:
    def test_it_is_sent_only_when_more_titles_wait_than_last_time(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["requests.waiting"])
        seed_pending(seeded_sessions, 3)
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")  # still 3: nothing new
        seed_pending(seeded_sessions, 1)
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")  # fewer: nothing, and the count follows
        seed_pending(seeded_sessions, 2)
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")
        items = queued(seeded_sessions)
        assert [i["event"] for i in items] == ["requests.waiting", "requests.waiting"]
        assert "3 titles" in items[0]["title"] and "2 titles" in items[1]["title"]
        assert items[1]["action_url"] == "/requests"

    def test_once_people_can_ask_only_what_they_asked_for_counts(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["requests.waiting"])
        seed_pending(seeded_sessions, 3)
        with seeded_sessions() as session:
            store = SettingsStore(session, secrets)
            store.set("requests.enabled", True)
            store.set("requests.watchlist_mode", "wait")
            person = User(plex_account_id=700, username="sarah", slug="sarah", enabled=True)
            session.add(person)
            session.flush()
            session.add(WatchlistTitle(user_id=person.id, tmdb_id=1, media="movie"))
            session.commit()

        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")

        [item] = queued(seeded_sessions)
        assert "1 title" in item["title"]


class TestUpdateAvailable:
    def test_each_newer_version_is_announced_once(self, seeded_sessions, secrets, monkeypatch):
        configure(seeded_sessions, secrets, events=["update.available"])
        latest = {"latest": "2.0.0", "url": "https://github.com/stevezau/shortlist/releases/tag/v2.0.0"}
        monkeypatch.setattr(notify, "check_for_update", lambda _current: latest)
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")
        latest = {"latest": "2.1.0", "url": "https://github.com/stevezau/shortlist/releases/tag/v2.1.0"}
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")
        bodies = [i["body"] for i in queued(seeded_sessions)]  # the bell's wording: "v1.9.0 → v2.0.0"
        assert len(bodies) == 2 and "2.0.0" in bodies[0] and "2.1.0" in bodies[1]

    def test_nothing_is_sent_when_the_server_is_up_to_date(self, seeded_sessions, secrets, monkeypatch):
        configure(seeded_sessions, secrets, events=["update.available"])
        monkeypatch.setattr(notify, "check_for_update", lambda _current: None)
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")
        assert queued(seeded_sessions) == []


class TestAfterRun:
    def test_a_dry_run_checks_nothing(self, seeded_sessions, secrets, monkeypatch):
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        monkeypatch.setattr(notify, "check_for_update", _raise)
        run_id = make_run(seeded_sessions, dry_run=True, stats={"unhideable_rows": {"sarah": [1]}})
        notify.after_run(seeded_sessions, run_id, "1.9.0")
        assert queued(seeded_sessions) == []

    def test_it_never_raises_into_the_run(self, seeded_sessions, secrets, monkeypatch):
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        reached: list[bool] = []

        def failing_check(*_args, **_kwargs):
            reached.append(True)
            raise RuntimeError("unavailable")

        monkeypatch.setattr(notify, "check_for_update", failing_check)
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")
        assert reached, "the update check was never reached, so nothing was proven"

    def test_one_failing_check_does_not_stop_the_later_ones(self, seeded_sessions, secrets, monkeypatch):
        configure(seeded_sessions, secrets, events=ALL_EVENTS)
        monkeypatch.setattr(notify.notifications, "exposed_accounts", _raise)  # the first check
        monkeypatch.setattr(notify, "check_for_update", lambda _current: {"latest": "2.0.0", "url": "https://x"})
        seed_pending(seeded_sessions, 1)

        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")

        assert sorted(events_queued(seeded_sessions)) == ["requests.waiting", "update.available"]


class TestAuthHeader:
    def test_the_header_goes_on_every_send_including_the_test(self, seeded_sessions, secrets):
        configure(
            seeded_sessions,
            secrets,
            **{"notify.webhook.auth_header_name": "X-Gotify-Key", "notify.webhook.auth_header_value": "s3cr3t-v4lue"},
        )
        with respx.mock:
            route = respx.post(WEBHOOK).mock(return_value=httpx.Response(200))
            with seeded_sessions() as session:
                notify.deliver(SettingsStore(session, secrets), notify.sample_item())
        assert route.calls.last.request.headers["X-Gotify-Key"] == "s3cr3t-v4lue"

    def test_the_default_header_name_is_authorization(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, **{"notify.webhook.auth_header_value": "Bearer abc123def456"})
        with respx.mock:
            route = respx.post(WEBHOOK).mock(return_value=httpx.Response(200))
            with seeded_sessions() as session:
                notify.deliver(SettingsStore(session, secrets), notify.sample_item())
        assert route.calls.last.request.headers["Authorization"] == "Bearer abc123def456"

    def test_a_blank_name_sends_no_header(self, seeded_sessions, secrets):
        """How the owner stops sending one without removing the webhook: the Connections card says so."""
        configure(
            seeded_sessions,
            secrets,
            **{"notify.webhook.auth_header_name": "", "notify.webhook.auth_header_value": "Bearer abc123def456"},
        )
        with respx.mock:
            route = respx.post(WEBHOOK).mock(return_value=httpx.Response(200))
            with seeded_sessions() as session:
                notify.deliver(SettingsStore(session, secrets), notify.sample_item())
        assert "authorization" not in route.calls.last.request.headers
        assert "bearer abc123def456" not in {v.lower() for v in route.calls.last.request.headers.values()}

    def test_no_value_sends_no_header(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets)
        with respx.mock:
            route = respx.post(WEBHOOK).mock(return_value=httpx.Response(200))
            with seeded_sessions() as session:
                notify.deliver(SettingsStore(session, secrets), notify.sample_item())
        assert "authorization" not in route.calls.last.request.headers

    def test_the_value_never_reaches_an_error_message(self, seeded_sessions, secrets):
        value = "zq7-private-header-value"
        configure(seeded_sessions, secrets, **{"notify.webhook.auth_header_value": value})
        with respx.mock:
            respx.post(WEBHOOK).mock(side_effect=httpx.ConnectError(f"refused while sending {value}"))
            with seeded_sessions() as session, pytest.raises(notify.NotifyFailed) as caught:
                notify.deliver(SettingsStore(session, secrets), notify.sample_item())
        assert value not in str(caught.value)

    def test_the_escaped_form_of_the_value_is_scrubbed_too(self):
        """h11 quotes a refused header value as bytes, so a tab arrives as a backslash and a `t`, which an
        exact match misses."""
        value = "s3cr3t\\KEY\t"
        message = f"LocalProtocolError: Illegal header value {value.encode()!r}"
        assert "s3cr3t" not in notify.scrub(message, value)

    def test_a_value_that_occurs_in_the_url_cannot_shield_the_webhook_token(self):
        message = "ConnectError: https://discord.com/api/webhooks/123/TOKxyzSECRETTAIL refused"
        assert "SECRETTAIL" not in notify.scrub(message, "https")

    def test_the_value_is_a_secret_and_the_senders_own_state_is_private(self):
        assert "notify.webhook.auth_header_value" in SECRET_KEYS
        assert {
            "notify.webhook.privacy_sent_at",
            "notify.webhook.requests_seen",
            "notify.webhook.people_joined",
            "notify.webhook.update_sent",
        } <= PRIVATE_KEYS


def _raise(*_args, **_kwargs):
    raise RuntimeError("unavailable")


def person_joins(sessions, name: str, *, enabled: bool = False) -> None:
    with sessions() as session:
        SettingsStore(session).set("users.auto_enable", enabled)
        account_id = 700 + session.query(User).count()
        add_new_person(session, plex_account_id=account_id, username=name, can_have_rows=True)
        session.commit()


class TestPersonJoined:
    def test_people_saved_before_the_upgrade_are_not_announced(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["person.joined"])
        with seeded_sessions() as session:
            session.add(User(plex_account_id=700, username="sarah", slug="sarah"))
            session.commit()
        notify.after_people_saved(seeded_sessions)
        assert queued(seeded_sessions) == []

    @pytest.mark.parametrize(
        ("enabled", "body"),
        [
            ((True, True), "They're on. Their rows build at the next run."),
            ((False, False), "They're off. Open Users to turn them on."),
            ((True, False), "1 is on and 1 is off. Open Users to turn them on."),
        ],
        ids=["all on", "all off", "mixed"],
    )
    def test_two_joiners_are_one_message_that_names_nobody(self, seeded_sessions, secrets, enabled, body):
        configure(seeded_sessions, secrets, events=["person.joined"])
        person_joins(seeded_sessions, "sarah-new", enabled=enabled[0])
        person_joins(seeded_sessions, "mike-new", enabled=enabled[1])
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")
        notify.after_run(seeded_sessions, make_run(seeded_sessions), "1.9.0")
        [item] = queued(seeded_sessions)
        assert (item["event"], item["title"], item["body"]) == (
            "person.joined",
            "2 people joined your Plex server",
            body,
        )
        assert item["action_url"] == "/users"
        assert_names_nobody(item)

    def test_each_message_has_its_own_id(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["person.joined"])
        for name in ("sarah-new", "mike-new"):
            person_joins(seeded_sessions, name)
            notify.after_people_saved(seeded_sessions)
        first, second = queued(seeded_sessions)
        assert first["title"] == second["title"] == "1 person joined your Plex server"
        assert first["id"] != second["id"]

    def test_ticking_the_event_later_does_not_announce_earlier_joiners(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, events=["run.failed"])
        person_joins(seeded_sessions, "sarah-new")
        notify.after_people_saved(seeded_sessions)
        configure(seeded_sessions, secrets, events=["person.joined"])
        notify.after_people_saved(seeded_sessions)
        assert queued(seeded_sessions) == []

    @pytest.mark.parametrize("kind", ["privacy.sync", "sync.users"])
    def test_a_finished_job_that_can_save_an_account_announces_it(self, seeded_sessions, secrets, kind):
        configure(seeded_sessions, secrets, events=["person.joined"])
        person_joins(seeded_sessions, "sarah-new")
        jobs._finish(seeded_sessions, make_job(seeded_sessions, kind), result={})
        assert events_queued(seeded_sessions) == ["person.joined"]
