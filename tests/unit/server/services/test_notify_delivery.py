"""The one external pipe: a whole-run failure reaching the owner's webhook.

Shortlist decides what is worth saying in `notifications.py` and always has. What it had no way to do
was SAY it anywhere but an in-app bell, on a tool that runs unattended at 3am. These tests cover the
pipe out of that registry — not a second opinion about what matters.

Two things here are load-bearing rather than incidental, and both have a test that fails loudly if
someone unpicks them:

* **The URL is a credential.** A Discord/Slack webhook URL is a bearer token in a URL, and
  `http_retry.redact` does not strip one — measured, not assumed
  (`test_redact_alone_does_not_strip_a_webhook_url`). Every string derived from a send failure goes
  through `notify.scrub` first, or the owner's token lands in `Job.error`, the job list and the
  support bundle (plex-safety rule 9).
* **The test button is not a separate implementation.** It hands its item to the same `deliver()` the
  3am failure reaches. `tests/integration/api/test_api_settings.py` drives the button's endpoint and checks
  what it sends.

No test may touch the network: `respx` intercepts every httpx call, exactly as `test_arr.py` does.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
import respx

from shortlist.engine.clients.http_retry import redact
from shortlist.server import notifications
from shortlist.server.db.models import Job, Run
from shortlist.server.services import job_catalog, jobs, notify
from shortlist.server.settings_store import SECRET_KEYS, SettingsStore
from tests.unit.server.services.notify_support import WEBHOOK, configure


def drain(state) -> int:
    return asyncio.run(jobs.run_pending(state))


def job_row(sessions, job_id: int) -> Job:
    with sessions() as session:
        return session.get(Job, job_id)


def notify_jobs(sessions) -> list[Job]:
    with sessions() as session:
        return session.query(Job).filter(Job.kind == "notify.send").order_by(Job.id).all()


class TestSecretsNeverEscape:
    """Rule 9, for the one credential this feature introduces."""

    def test_the_webhook_url_is_a_secret_key(self):
        # Not a nicety: `SECRET_KEYS` is what encrypts it at rest AND what makes `all_public()`
        # return `•••••` instead of the token. Storing it as an ordinary setting would publish it to
        # every Settings page load.
        assert "notify.webhook.url" in SECRET_KEYS

    def test_redact_alone_does_not_strip_a_webhook_url(self):
        """The premise behind `notify.scrub`, pinned so it cannot quietly stop being true.

        `redact` strips bearer headers, `user:pass@host`, labelled `token`/`apikey` pairs and known
        provider key shapes. A webhook URL is none of those, so it survives untouched — and httpx puts
        the full request URL into the message of a `ConnectError` or an `HTTPStatusError`.
        """
        leaked = redact(f"ConnectError: All connection attempts failed for {WEBHOOK}")
        assert WEBHOOK in leaked, "if redact() ever learns this shape, notify.scrub can be simplified"

    def test_scrub_removes_the_url_path_and_keeps_the_host(self):
        cleaned = notify.scrub(f"ConnectError: All connection attempts failed for {WEBHOOK}")
        assert WEBHOOK not in cleaned
        assert "AbCdEf" not in cleaned and "123456789012345678" not in cleaned
        # The host survives on purpose: it says WHICH service refused, and the owner configured it.
        assert "https://discord.com/" in cleaned

    def test_scrub_removes_a_token_carried_in_the_query_string(self):
        """Not every webhook puts its token in the path.

        Discord and Slack do, which is what makes it easy to write a pattern anchored on `/` and
        believe it covers the case. A generic endpoint — a home-automation box, an n8n node — is just
        as likely to want `?token=…`, and that URL is every bit as much a bearer credential.
        """
        query_style = "https://hooks.example.com?token=s3cr3t-value"
        cleaned = notify.scrub(f"ConnectError: failed to connect to {query_style}")
        assert "s3cr3t-value" not in cleaned and "token=" not in cleaned
        assert "hooks.example.com" in cleaned

    def test_scrub_still_applies_every_other_credential_shape(self):
        # `scrub` must be a superset of `redact`, not a replacement for it.
        assert "REDACTED" in notify.scrub("Authorization: Bearer abcdefghijklmnop")
        assert notify.scrub("https://user:hunter2@example.com/hook").count("hunter2") == 0

    def test_a_failed_send_puts_no_url_in_the_job_error(self, seeded_sessions, secrets, state):
        configure(seeded_sessions, secrets)
        with respx.mock:
            respx.post(WEBHOOK).mock(side_effect=httpx.ConnectError(f"failed to connect to {WEBHOOK}"))
            job_id = notify.enqueue_run_outcome(seeded_sessions, _failed_run(seeded_sessions))
            drain(state)
        job = job_row(seeded_sessions, job_id)
        assert job.error, "a send that could not connect must record why"
        assert WEBHOOK not in job.error and "AbCdEf" not in job.error

    def test_a_rejected_send_puts_no_url_in_the_job_error(self, seeded_sessions, secrets, state):
        # The other half of the matrix: the request LANDED and was refused. httpx renders the full
        # URL in `HTTPStatusError` too, via the response it carries.
        configure(seeded_sessions, secrets)
        with respx.mock:
            respx.post(WEBHOOK).mock(return_value=httpx.Response(401, text="invalid webhook token"))
            job_id = notify.enqueue_run_outcome(seeded_sessions, _failed_run(seeded_sessions))
            drain(state)
        job = job_row(seeded_sessions, job_id)
        assert job.error and WEBHOOK not in job.error and "AbCdEf" not in job.error
        assert "401" in job.error, "the owner still has to be told what the webhook said"


class TestWebhookBody:
    """The wire format. Asserted field by field, because a receiver's routing rule depends on it."""

    def test_the_body_is_exactly_this(self):
        item = {
            "id": "run-failed-12",
            "severity": "error",
            "title": "The last run failed",
            "body": "The most recent run ended in an error — open it to see what went wrong.",
            "action_url": "/runs/12",
        }
        body = notify.webhook_body(item, now=datetime(2026, 9, 5, 3, 31, tzinfo=UTC))
        assert body == {
            "source": "shortlist",
            "version": 1,
            "id": "run-failed-12",
            "severity": "error",
            "title": "The last run failed",
            "message": "The most recent run ended in an error — open it to see what went wrong.",
            "event": "",
            "path": "/runs/12",
            "sent_at": "2026-09-05T03:31:00+00:00",
            "content": "The last run failed\nThe most recent run ended in an error — open it to see what went wrong.",
            "text": "The last run failed\nThe most recent run ended in an error — open it to see what went wrong.",
        }

    @pytest.mark.parametrize("field", ["content", "text"])
    def test_a_discord_or_slack_address_gets_the_field_it_requires(self, field):
        """Discord refuses a body with no `content`, Slack one with no `text` (both documented).

        The Settings card offers a Discord address as its example, so without these every test send and
        every 3am alert to the most common receiver would be refused with a 400.
        """
        for item in (notify.sample_item(), notifications.run_failed_alert(SimpleNamespace(id=12))):
            line = notify.webhook_body(item)[field]
            assert line == f"{item['title']}\n{item['body']}"
            assert len(line) <= 2000, "Discord refuses content over 2000 characters"

    def test_the_body_is_json_serialisable_as_sent(self):
        # httpx would raise at send time otherwise, on a code path that only runs at 3am.
        body = notify.webhook_body(notify.sample_item())
        assert json.loads(json.dumps(body)) == body

    def test_the_test_item_says_it_is_a_test(self):
        item = notify.sample_item()
        assert item["id"] == "notify-test"
        assert "test" in item["title"].lower()
        # Severity `info`: a receiver routing errors to a pager must not be paged by a button press.
        assert item["severity"] == "info"


class TestDeliver:
    """The single sender both callers reach."""

    def test_it_posts_the_body_to_the_configured_url(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets)
        with respx.mock:
            route = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))
            with seeded_sessions() as session:
                notify.deliver(SettingsStore(session, secrets), notify.sample_item())
        assert route.called
        sent = json.loads(route.calls.last.request.content)
        assert sent["source"] == "shortlist" and sent["version"] == 1
        assert sent["id"] == "notify-test"
        assert route.calls.last.request.headers["content-type"] == "application/json"

    def test_it_refuses_when_the_webhook_is_switched_off(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, enabled=False)
        with seeded_sessions() as session, pytest.raises(notify.NotifyNotConfigured):
            notify.deliver(SettingsStore(session, secrets), notify.sample_item())

    def test_it_refuses_when_the_url_is_blank(self, seeded_sessions, secrets):
        configure(seeded_sessions, secrets, url="")
        with seeded_sessions() as session, pytest.raises(notify.NotifyNotConfigured) as caught:
            notify.deliver(SettingsStore(session, secrets), notify.sample_item())
        # The error says what to DO, per the house voice — an operator reads this on the test button.
        assert "address" in str(caught.value).lower()

    def test_it_makes_exactly_one_http_call_per_attempt(self, seeded_sessions, secrets):
        """Retry belongs to the job queue, not to the client.

        Layering `http_retry`'s three attempts under the queue's five would turn a five-attempt policy
        into fifteen requests at a webhook that is already unhappy.
        """
        configure(seeded_sessions, secrets)
        with respx.mock:
            route = respx.post(WEBHOOK).mock(return_value=httpx.Response(500))
            with seeded_sessions() as session, pytest.raises(notify.NotifyFailed):
                notify.deliver(SettingsStore(session, secrets), notify.sample_item())
        assert route.call_count == 1


class TestDeliveryThroughTheQueue:
    """End to end: a failed run, the queue, and the request that leaves the box."""

    def test_the_queued_job_is_read_only_and_never_manual(self):
        kind = job_catalog.BY_KIND["notify.send"]
        # A writer would take the exclusive Plex lock and queue behind every run — for an HTTP POST
        # that touches nothing on Plex.
        assert kind.writes_plex is False
        # `manual` puts a generic "run it" button on the Jobs page. This kind's payload IS the message,
        # so a button that fires it with no payload would send an empty alert.
        assert kind.manual is False

    def test_a_failed_run_sends_the_bell_s_alert_to_the_webhook(self, seeded_sessions, secrets, state):
        configure(seeded_sessions, secrets)
        run_id = _failed_run(seeded_sessions)
        with respx.mock:
            route = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))
            job_id = notify.enqueue_run_outcome(seeded_sessions, run_id)
            drain(state)
        assert route.called
        sent = json.loads(route.calls.last.request.content)
        assert sent["id"] == f"run-failed-{run_id}"
        assert sent["severity"] == "error"
        assert sent["title"] == "The last run failed"
        assert sent["path"] == f"/runs/{run_id}"
        assert job_row(seeded_sessions, job_id).status == "done"

    def test_switching_the_webhook_off_before_the_job_runs_skips_it_rather_than_failing(
        self, seeded_sessions, secrets, state
    ):
        """A job that fails dead-letters and raises the in-app "jobs have failed" alert. An owner who
        turned notifications off in the meantime has not had a failure — they have changed their mind.
        """
        configure(seeded_sessions, secrets)
        job_id = notify.enqueue_run_outcome(seeded_sessions, _failed_run(seeded_sessions))
        configure(seeded_sessions, secrets, enabled=False)
        with respx.mock:
            route = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))
            drain(state)
        assert not route.called
        job = job_row(seeded_sessions, job_id)
        assert job.status == "done" and "off" in job.detail.lower()

    def test_a_webhook_that_never_answers_dead_letters_instead_of_retrying_for_ever(
        self, seeded_sessions, secrets, state, monkeypatch
    ):
        """The loop that closes back to the channel that always works.

        Once the job lands `failed`, the EXISTING `_failed_jobs` builder raises it in the bell — the
        one destination that cannot be broken by the thing that is broken. Nothing new is needed for
        that; it falls out of using the queue instead of a second one.
        """
        # The schedule is asserted on its own below; here it is only in the way of the dead-letter.
        monkeypatch.setattr(jobs, "_backoff_for", lambda kind: (0,))
        configure(seeded_sessions, secrets)
        with respx.mock:
            route = respx.post(WEBHOOK).mock(return_value=httpx.Response(500))
            job_id = notify.enqueue_run_outcome(seeded_sessions, _failed_run(seeded_sessions))
            for _ in range(job_catalog.NOTIFY_ATTEMPTS + 1):
                drain(state)
        job = job_row(seeded_sessions, job_id)
        assert job.status == "failed"
        assert job.attempts == job_catalog.NOTIFY_ATTEMPTS == route.call_count
        # And the bell says so, without any help from this module.
        with seeded_sessions() as session:
            assert notifications._failed_jobs(session) is not None

    def test_the_send_backs_off_for_hours_not_minutes(self):
        """A webhook outage lasts hours, so the job has to outlive one.

        Asserted as the span the job ACTUALLY gets, not as `sum(NOTIFY_BACKOFF_S)`. Those are not the
        same number and the difference is a real bug this test used to be blind to: a job waits
        BETWEEN attempts, so N attempts only ever charge N-1 waits, and sizing the attempts at
        `len(schedule)` left the longest entry unreachable — 1.6 hours of retrying under a constant
        that reads as 4.6, with the wrong figure shipped in the Jobs page description.
        """
        schedule = jobs._backoff_for("notify.send")
        assert schedule == job_catalog.NOTIFY_BACKOFF_S
        charged = [schedule[min(n - 1, len(schedule) - 1)] for n in range(1, job_catalog.NOTIFY_ATTEMPTS)]
        assert sum(charged) >= 4 * 3600, f"only {sum(charged) / 3600:.1f}h of retries"
        assert schedule[-1] in charged, "the longest wait is never reached"
        # Every other kind keeps the shared default — this must not become a global change.
        assert jobs._backoff_for("sync.users") == jobs._BACKOFF_S


def _failed_run(sessions, *, dry_run: bool = False) -> int:
    with sessions() as session:
        run = Run(trigger="schedule", status="error", dry_run=dry_run, finished_at=datetime.now(UTC), stats={})
        session.add(run)
        session.commit()
        return run.id


class TestAFailureSaysWhatToCheck:
    @pytest.mark.parametrize(
        ("outcome", "header", "message"),
        [
            (httpx.Response(404), "", "Your webhook answered 404. Check the address."),
            (httpx.Response(401), "Bearer abc", "Your webhook refused the request. Check the header name and value."),
            (httpx.Response(403), "", "Your webhook answered 403. Check the address."),
            (httpx.ConnectError("refused"), "", "Couldn't reach your webhook. Check the address."),
            (httpx.ReadTimeout("timed out"), "", "Your webhook didn't answer in time."),
        ],
    )
    def test_the_message_is_plain_words(self, seeded_sessions, secrets, outcome, header, message):
        configure(seeded_sessions, secrets, **{"notify.webhook.auth_header_value": header})
        kwargs = {"side_effect": outcome} if isinstance(outcome, Exception) else {"return_value": outcome}
        with respx.mock:
            respx.post(WEBHOOK).mock(**kwargs)
            with seeded_sessions() as session, pytest.raises(notify.NotifyFailed) as caught:
                notify.deliver(SettingsStore(session, secrets), notify.sample_item())
        assert str(caught.value) == message
