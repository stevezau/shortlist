"""What Shortlist wants to tell the owner: update available, a failed run, paused runs, service errors.

A registry of small builder functions, each returning a notification dict (or nothing when its
condition isn't firing). Notifications reflect CURRENT state and are recomputed on every request, so
most clear themselves the moment the underlying condition resolves (a good run, an un-pause).

An alert cannot be dismissed only when it reports a fault that is still true now and hiding the alert
would hide the fault. Every dismissable id encodes its state (a version, a run id, the newest failed job, the newest
error), so dismissing acknowledges what has happened so far and the next occurrence surfaces again
rather than staying hidden behind the old dismissal.

Shape (rendered by the React bell, so the fields are plain text — no HTML, no sanitiser needed):
    {id, severity: info|warning|error, title, body, action_url, action_label, dismissable[, call_to_action]}
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from shortlist.engine.rows.placeholders import names_a_seed
from shortlist.engine.timestamps import as_utc
from shortlist.server.db.models import DEFAULT_SLUG, Collection, Event, Job, PickRow, Run, RunSharedRow, User
from shortlist.server.db.scopes import BUILT_FOR, FULL_RUN
from shortlist.server.run_measurements import (
    Measurement,
    newest_measurement,
    newest_run_with,
    privacy_findings,
    rows_seen,
)
from shortlist.server.schedule_defaults import SCHEDULE_FAILED_SCOPE, SCHEDULE_MISSED_SCOPE
from shortlist.server.services import job_catalog
from shortlist.server.services.audit import RESTRICTION_RESTORED_SCOPE, service_error_filters
from shortlist.server.services.library.index import READ_FAILED, last_problem
from shortlist.server.services.plans.plan import saved_plan
from shortlist.server.services.watching.stream import STREAM_DOWN_ALERT_MINUTES, STREAM_DOWN_SINCE_KEY
from shortlist.server.settings_store import PLAN_PROVIDER, SettingsStore
from shortlist.server.text import join_names
from shortlist.server.version_check import check_for_update

DISMISSED_KEY = "notifications.dismissed"  # list of dismissed notification ids (each id encodes its state)
DISMISSED_CAP = 100

# Ids that never change, so dismissing them is a one-time decision. The cap must never evict these:
# a later flood of per-run dismissals would otherwise bring them back. The second and third are the
# web app's owner-shelf alert and note (web/src/components/owner-note.tsx).
PERMANENT_DISMISSALS = frozenset({"star-on-github", "owner-sees-all-rows", "owner-sees-all-rows-note"})


def with_dismissal(dismissed: list[str], notification_id: str) -> list[str]:
    """The dismissed list with one more id, capped at the newest `DISMISSED_CAP`.

    Args:
        dismissed: The stored list, oldest first.
        notification_id: The id being dismissed.

    Returns:
        The new list. Permanent ids are always kept; the oldest per-event ids go first.
    """
    if notification_id in dismissed:
        return dismissed
    updated = [*dismissed, notification_id]
    permanent = [i for i in updated if i in PERMANENT_DISMISSALS]
    per_event = [i for i in updated if i not in PERMANENT_DISMISSALS]
    keep = set(per_event[max(0, len(per_event) - (DISMISSED_CAP - len(permanent))) :])
    return [i for i in updated if i in PERMANENT_DISMISSALS or i in keep]


STAR_URL = "https://github.com/stevezau/shortlist"
STAR_AFTER = timedelta(days=7)  # how long after the first real delivery the star ask appears


def _update_available(current_version: str) -> dict | None:
    update = check_for_update(current_version)
    if not update:
        return None
    return update_alert(current_version, update["latest"], update["url"])


def update_alert(current_version: str, latest: str, url: str) -> dict:
    """A newer release exists. Shared by the bell and the webhook's `update.available`.

    Args:
        current_version: The running version.
        latest: The newest published version.
        url: The release page.

    Returns:
        A notification dict.
    """
    return {
        "id": f"update-{latest}",
        "severity": "info",
        "title": "Update available",
        "body": f"v{current_version} → v{latest}",
        "action_url": url,
        "action_label": "View release",
        "dismissable": True,
    }


def _runs_paused(store: SettingsStore) -> dict | None:
    if not store.get("paused_all"):
        return None
    return {
        "id": "runs-paused",
        "severity": "warning",
        "title": "Runs are paused",
        "body": "Scheduled and manual runs are paused, so no rows are being rebuilt. Resume in Settings → System.",
        "action_url": "/settings#pause-all",
        "action_label": "Settings",
        "dismissable": False,
    }


def _spell_duration(minutes: float) -> str:
    """A duration in plain words: "50 minutes", "an hour", "3 days".

    The unit is chosen from the ROUNDED value, not the raw one. Choosing it from the raw value and
    then rounding independently produced "1 hours" for anything from 60 to 89 minutes, and "60
    minutes" at 59.6 — the two halves disagreeing about which unit they were in.
    """
    mins = round(minutes)
    if mins < 60:
        return f"{mins} minutes"
    hours = round(mins / 60)
    if hours < 24:
        return "an hour" if hours == 1 else f"{hours} hours"
    days = round(hours / 24)
    return "a day" if days == 1 else f"{days} days"


def _playback_listener_down(store: SettingsStore) -> dict | None:
    """The playback listener has been unable to connect for a long time.

    Worth telling the owner because the failure is SILENT in a way the other sources are not. The
    nightly play-log sweep still runs and still credits completed watches, so the dashboard keeps
    showing plausible numbers — what stops is the partial-watch signal, which only the live socket can
    see (Plex records no progress for an unfinished title). "Nobody abandoned anything this week"
    looks exactly like a healthy week.

    Not dismissable, for the same reason "runs are paused" is not: a silenced alert would leave the
    owner believing a feature is running that isn't. It clears itself the moment the socket connects.
    """
    down_since = store.get(STREAM_DOWN_SINCE_KEY)
    if not down_since:
        return None
    try:
        started = as_utc(datetime.fromisoformat(str(down_since)))
    except ValueError:
        return None
    minutes = (datetime.now(UTC) - started).total_seconds() / 60
    if minutes < STREAM_DOWN_ALERT_MINUTES:
        return None
    return {
        # A CONSTANT id, like `_runs_paused`. An earlier version encoded the outage's start hour so a
        # new outage would "re-surface" — but `build_notifications` only consults the dismissed list
        # for dismissable alerts, and this one is not, so the id was never compared against anything
        # and the hour did nothing at all. The docs asserted the mechanism as fact; both are fixed.
        "id": "playback-listener-down",
        "severity": "warning",
        "title": "Playback tracking is offline",
        "body": (
            f"Shortlist has not been able to watch playback for {_spell_duration(minutes)}. Finished "
            "titles still count. Partial watches are not recorded until it reconnects. "
            "Check that Plex is reachable."
        ),
        "action_url": "/activity?tab=log",
        "action_label": "Logs",
        "dismissable": False,
    }


def _plan_signed_out(session: Session, secrets) -> dict | None:
    """The plan in use ended its sign-in. Not dismissable: every AI feature stays stopped until it is dealt with, and
    it clears itself on signing in again or choosing another AI."""
    store = SettingsStore(session, secrets)
    if store.get("curator.provider") != PLAN_PROVIDER:
        return None
    plan = saved_plan(store)
    if plan is None or plan.connected:
        return None
    return {
        "id": "plan-signed-out",
        "severity": "error",
        "title": f"{plan.title} signed you out, so AI features have stopped.",
        "body": "Sign in again under Settings, Connections.",
        "action_url": "/settings#connection-llm",
        "action_label": "Sign in again",
        "dismissable": False,
    }


def _secrets_we_cannot_read(store: SettingsStore) -> dict | None:
    """Credentials encrypted with a key this instance no longer holds — a lost `/config/secret.key`.

    Not dismissable, for the same reason "runs are paused" is not: every one of these is a credential
    the app cannot use and cannot recover, so silencing the alert leaves an owner believing a server
    is working that quietly is not. It clears itself the moment each key is re-entered.
    """
    lost = store.undecryptable_secrets()
    if not lost:
        return None
    return {
        "id": "secrets-we-cannot-read",
        "severity": "error",
        "title": "Some saved credentials can no longer be read",
        "body": (
            f"{len(lost)} saved credential(s) were encrypted with a different /config/secret.key than "
            f"the one here now, so Shortlist cannot read them: {', '.join(lost)}. secret.key was lost "
            "or /config was not mounted. Restore the original secret.key from a backup, or re-enter "
            "each credential in Settings. Nothing has been overwritten, so restoring the old key still works."
        ),
        "action_url": "/settings",
        "action_label": "Settings",
        "dismissable": False,
    }


def run_failed_alert(run: Run) -> dict:
    """The alert for a run that failed outright — one wording, two destinations.

    Public because `services/notify.py` sends this same dict to the owner's webhook. Keeping one
    definition is the point: a second wording written for the external channel is how a webhook
    message and the bell start describing the same failure differently.

    Args:
        run: The failed run. Only its `id` is read.

    Returns:
        A notification dict in the registry's usual shape. It names no account, which is what makes it
        safe to send off the server (see `notify.py`).
    """
    # A whole-run failure is usually a service being down (Plex/plex.tv unreachable, PMS too old).
    return {
        "id": f"run-failed-{run.id}",
        "severity": "error",
        "title": "The last run failed",
        "body": "The most recent run ended in an error.",
        "action_url": f"/runs/{run.id}",
        "action_label": "See the run",
        "dismissable": True,  # id is per-run, so a NEW failed run re-surfaces
    }


def run_outcome(status: str, stats: dict | None) -> Literal["ok", "partial", "failed"]:
    """What a finished run amounted to, for the bell and the webhook alike.

    A run is stored as `error` when anybody failed, so the status alone cannot tell "one person failed" from
    "the run failed". It failed outright when it recorded an error of its own, or when nobody succeeded.

    Args:
        status: The run's finished status, `ok` or `error`.
        stats: `Run.stats`.
    """
    stats = stats or {}
    failed = stats.get("users_error", 0) + stats.get("shared_error", 0)
    succeeded = stats.get("users_ok", 0) + stats.get("shared_ok", 0)
    if status == "error" and (stats.get("error") or not succeeded or not failed):
        return "failed"
    return "partial" if failed else "ok"


def failed_summary(stats: dict | None) -> str:
    """Who and what failed in a run, e.g. "2 people and 1 shared row failed"; "" when nothing did.

    Args:
        stats: `Run.stats`. A run stored before shared rows were counted apart has no `shared_error`.
    """
    stats = stats or {}
    people, rows = stats.get("users_error", 0), stats.get("shared_error", 0)
    parts = []
    if people:
        parts.append(f"{people} {'person' if people == 1 else 'people'}")
    if rows:
        parts.append(f"{rows} shared {'row' if rows == 1 else 'rows'}")
    return f"{' and '.join(parts)} failed" if parts else ""


def run_partial_alert(run: Run) -> dict:
    """The alert for a run that finished with something failing. Shared by the bell and the webhook.

    Args:
        run: The run. Its `id` and the failure counts in `stats` are read.

    Returns:
        A notification dict that names no account.
    """
    return {
        "id": f"run-partial-{run.id}",
        "severity": "warning",
        "title": f"{failed_summary(run.stats)} in the last run",
        "body": "Not everything rebuilt in the most recent run. The rest finished fine.",
        "action_url": f"/runs/{run.id}",
        "action_label": "See the run",
        "dismissable": True,
    }


def run_started_alert(run: Run) -> dict:
    """A run began. Webhook only (`run.started`); the app shows a live run on its own.

    Args:
        run: The run. Only its `id` is read.

    Returns:
        A notification dict that names no account.
    """
    return {
        "id": f"run-started-{run.id}",
        "severity": "info",
        "title": "A run started",
        "body": "Shortlist is rebuilding rows.",
        "action_url": f"/runs/{run.id}",
        "action_label": "See the run",
        "dismissable": True,
    }


def run_finished_alert(run: Run) -> dict:
    """A run finished with nobody failing. Webhook only (`run.finished`).

    Args:
        run: The run. Its `id` and the `users_ok`/`titles_added` counters are read.

    Returns:
        A notification dict that names no account.
    """
    stats = run.stats or {}
    people, titles = int(stats.get("users_ok") or 0), int(stats.get("titles_added") or 0)
    return {
        "id": f"run-finished-{run.id}",
        "severity": "info",
        "title": "The last run finished",
        "body": (
            f"Rebuilt rows for {people} {'person' if people == 1 else 'people'} and added "
            f"{titles} {'title' if titles == 1 else 'titles'}."
        ),
        "action_url": f"/runs/{run.id}",
        "action_label": "See the run",
        "dismissable": True,
    }


def run_stopped_alert(run: Run) -> dict:
    """A run ended before it finished: stopped by the owner, or cut short by a restart (`run.stopped`).

    Args:
        run: The run. Only its `id` is read.

    Returns:
        A notification dict that names no account.
    """
    return {
        "id": f"run-stopped-{run.id}",
        "severity": "warning",
        "title": "A run stopped before it finished",
        "body": "It was stopped, or Shortlist restarted part-way through.",
        "action_url": f"/runs/{run.id}",
        "action_label": "See the run",
        "dismissable": True,
    }


def job_alert(event: str, job_id: int, label: str) -> dict:
    """A background job started, finished, or ran out of retries (`job.*`). Webhook only.

    Names the job by its catalogue label and nothing else: a job's `detail` and `error` can name a
    person ("Put 2 row(s) back for sarah"), so neither is ever part of this.

    Args:
        event: `job.started`, `job.finished` or `job.failed`.
        job_id: The job.
        label: The job kind's label from the jobs catalogue.

    Returns:
        A notification dict that names no account.
    """
    verb, severity, body = {
        "job.started": ("started", "info", "Shortlist is working on it."),
        "job.finished": ("finished", "info", "It completed."),
        "job.failed": ("failed", "error", "It ran out of retries. Open Jobs to see why it failed."),
    }[event]
    return {
        "id": f"{event.replace('.', '-')}-{job_id}",
        "severity": severity,
        "title": f"Job {verb}: {label}",
        "body": body,
        "action_url": "/activity?tab=jobs",
        "action_label": "Open Jobs",
        "dismissable": True,
    }


def _unrun_job_alert(job_key: str, label: str, scheduled_for: str, *, kind: str, title: str, outcome: str) -> dict:
    what = _missed_job_in_words({"name": label, "scheduled_for": scheduled_for})
    return {
        "id": f"{kind}-{re.sub(r'[^A-Za-z0-9]+', '-', f'{job_key}-{scheduled_for}')}",
        "severity": "warning",
        "title": f"{title}: {label}",
        "body": f"{what} {outcome}",
        "action_url": "/activity?tab=jobs",
        "action_label": "Open Jobs",
        "dismissable": True,
    }


def job_skipped_alert(job_key: str, label: str, scheduled_for: str) -> dict:
    """A scheduled job was skipped for starting too late (`job.skipped`). Webhook only.

    Names the job by its catalogue label and when it was due, worded as the bell words it.

    Args:
        job_key: The scheduler's id for the job.
        label: What to call the job.
        scheduled_for: When it was due, ISO 8601.

    Returns:
        A notification dict that names no account.
    """
    return _unrun_job_alert(
        job_key,
        label,
        scheduled_for,
        kind="job-skipped",
        title="Scheduled job skipped",
        outcome="started too late, so it was skipped. Open Jobs to run it now.",
    )


def job_start_failed_alert(job_key: str, label: str, scheduled_for: str) -> dict:
    """A scheduled run or job could not be started at all (`job.skipped`). Webhook only.

    Args:
        job_key: The scheduler's id for the job.
        label: What to call the job.
        scheduled_for: When it was due, ISO 8601.

    Returns:
        A notification dict that names no account.
    """
    return _unrun_job_alert(
        job_key,
        label,
        scheduled_for,
        kind="job-start-failed",
        title="Scheduled job didn't start",
        outcome="could not be started. Open the log to see why.",
    )


def _source(measurement: Measurement) -> str:
    """The tail of a privacy card's id: which run or privacy sync its reading came from."""
    return str(measurement.run_id) if measurement.run_id is not None else f"job-{measurement.job_id}"


def exposed_accounts(session: Session) -> set[int | str]:
    """Every account the newest measurement says can see rows that aren't theirs.

    The union of the three privacy findings, each read from the newest run or privacy sync that measured
    it, exactly as `_rows_we_cannot_hide`, `_filters_not_enforced` and `_filters_plex_cannot_read` read
    them. For counting only: the names never leave the server.

    Args:
        session: A database session.

    Returns:
        One entry per account, possibly none: its Plex account id, or its name on a run recorded without one.
    """
    accounts: set[int | str] = set()
    for key in ("unhideable_rows", "filters_not_enforced", "unreadable_filters"):
        newest = newest_measurement(session, key)
        if newest is not None:
            found = privacy_findings((newest.stats or {}).get(key))
            accounts.update(f.username if f.account_id is None else f.account_id for f in found)
    return accounts


def privacy_exposure_alert(accounts: int) -> dict:
    """Accounts can see rows that aren't theirs (`privacy.exposure`). A count, never names.

    Args:
        accounts: How many accounts are exposed.

    Returns:
        A notification dict that names no account.
    """
    return {
        "id": "privacy-exposure",
        "severity": "error",
        "title": f"{accounts} {'account' if accounts == 1 else 'accounts'} can see rows that aren't theirs",
        "body": "Open Shortlist to see who, and what to do about it.",
        "action_url": "/privacy",
        "action_label": "Open Privacy",
        "dismissable": False,
    }


def people_joined_alert(on: int, off: int, newest_id: int) -> dict:
    """People were saved for the first time (`person.joined`). Counts, never names.

    Args:
        on: How many of them are switched on.
        off: How many of them are switched off.
        newest_id: The highest user id counted, which makes each message's id its own.

    Returns:
        A notification dict that names no account.
    """
    total = on + off
    if not off:
        body = "They're on. Their rows build at the next run."
    elif not on:
        body = "They're off. Open Users to turn them on."
    else:
        are_on, are_off = f"{on} {'is' if on == 1 else 'are'} on", f"{off} {'is' if off == 1 else 'are'} off"
        body = f"{are_on} and {are_off}. Open Users to turn them on."
    return {
        "id": f"people-joined-{newest_id}",
        "severity": "info",
        "title": f"{total} {'person' if total == 1 else 'people'} joined your Plex server",
        "body": body,
        "action_url": "/users",
        "action_label": "Open Users",
        "dismissable": True,
    }


def requests_waiting_alert(waiting: int, new: int) -> dict:
    """Titles are waiting for the owner's approval (`requests.waiting`).

    Args:
        waiting: How many wait now.
        new: How many more than the last time this was sent.

    Returns:
        A notification dict that names no account.
    """
    return {
        "id": f"requests-waiting-{waiting}",
        "severity": "info",
        "title": f"{waiting} {'title' if waiting == 1 else 'titles'} waiting for your approval",
        "body": f"{new} new since the last message. Open Requests to send or reject them.",
        "action_url": "/requests",
        "action_label": "Open Requests",
        "dismissable": True,
    }


def _covers(later: dict | None, problem: dict | None, people: set[str], rows: set[str]) -> bool:
    """Whether a run with scope ``later`` rebuilt everything a run with scope ``problem`` set out to build.

    A run recorded before scopes were stored counts as covering everything. People and rows switched off
    since the problem are not waited for.
    """
    if later is None:
        return True
    needed_people = people if problem is None else people & set(problem["user_slugs"])
    needed_rows = rows if problem is None else rows & set(problem["row_slugs"])
    return needed_people <= set(later["user_slugs"]) and needed_rows <= set(later["row_slugs"])


def unresolved_run_problem(session: Session) -> Run | None:
    """The newest real run that failed, for everyone or for some, and has not been made good since.

    A later real run makes it good when it finished clean and covered the same people and rows. Dry runs
    count for neither side.

    Args:
        session: A database session.

    Returns:
        The run, or None when every failure has been made good.
    """
    real = (Run.dry_run.is_(False), Run.status.in_(("ok", "error")), FULL_RUN)
    failed = func.coalesce(func.json_extract(Run.stats, "$.users_error"), 0) + func.coalesce(
        func.json_extract(Run.stats, "$.shared_error"), 0
    )
    problems = session.query(Run).filter(*real, or_(Run.status == "error", failed > 0)).order_by(Run.id.desc()).all()
    if not problems:
        return None
    clean = (
        session.query(Run.id, Run.stats).filter(*real, Run.status == "ok", failed == 0, Run.id > problems[-1].id).all()
    )
    people = {slug for (slug,) in session.query(User.slug).filter(*BUILT_FOR)}
    rows = {slug for (slug,) in session.query(Collection.slug).filter(Collection.enabled.is_(True))}
    for problem in problems:
        scope = (problem.stats or {}).get("scope")
        if not any(
            run_id > problem.id and _covers((stats or {}).get("scope"), scope, people, rows) for run_id, stats in clean
        ):
            return problem
    return None


def run_problem_alert(run: Run) -> dict:
    """The alert for a run with failures: the whole run, or some of its people and rows.

    Args:
        run: A run from `unresolved_run_problem`.

    Returns:
        A notification dict that names no account.
    """
    return run_failed_alert(run) if run_outcome(run.status, run.stats) == "failed" else run_partial_alert(run)


def _last_run_problem(session: Session) -> dict | None:
    problem = unresolved_run_problem(session)
    if problem is None:
        return None
    failed = run_outcome(problem.status, problem.stats) == "failed"
    alert = run_problem_alert(problem)
    later = (
        session.query(Run.id).filter(Run.id > problem.id, Run.dry_run.is_(False), Run.status == "ok", FULL_RUN).first()
    )
    if later is None:
        return alert
    # Runs since then did not cover the same people and rows, so this one is no longer "the last run".
    if failed:
        alert["title"] = "A run failed"
        alert["body"] = "It ended in an error, and no run since has rebuilt everything it covered."
    else:
        alert["title"] = alert["title"].replace("in the last run", "in a run")
        alert["body"] = "Not everything rebuilt, and no run since has rebuilt everything that run covered."
    return alert


def _usable_fallback(row) -> bool:
    """A fallback name that can actually produce a title — non-blank, and not itself needing a seed."""
    value = (row.fallback_name or "").strip()
    return bool(value) and not names_a_seed(value)


def _row_display_name(name: str) -> str:
    """A row's configured name with its ``{placeholder}`` segments removed.

    The SPA's ``rowDisplayName`` (``web/src/lib/runs/run-rows.ts``), on this side of the wire and for the
    same reason: a row is stored as a TEMPLATE, so an alert that quotes the name verbatim reads
    "Because you watched {top_seed} won't be built for…" — braces and all, in a sentence otherwise
    written for a person. Rendering the template instead is no good either; the whole point of this
    alert is that there is nobody to render it for.

    Args:
        name: The row's configured name or name template.

    Returns:
        The name with every ``{...}`` segment dropped, and the whitespace or closing colon it left. Empty
        when the name is nothing but placeholders, which callers must have a fallback for.
    """
    return re.sub(r"\s+", " ", re.sub(r"\{[^}]*\}", " ", name)).strip().removesuffix(":").rstrip()


def _rows_with_no_name_for_newcomers(session: Session, store: SettingsStore) -> dict | None:
    """A row named after a watch, with no name for the people who haven't got one.

    Since issue #84 Shortlist will not invent a title, so such a row is simply not built for anyone
    below the history threshold. That is the right behaviour and the wrong silence: the rows just stop
    updating, which to an operator upgrading into this looks exactly like the bug it fixes. This is
    the difference between "we stopped guessing" and "we stopped guessing AND told you".

    Dismissable, and the id encodes the affected rows, so naming one — or adding another — surfaces it
    again rather than staying hidden behind an old dismissal.
    """

    rows = [
        row
        for row in session.query(Collection).filter(Collection.enabled.is_(True), Collection.build == "per_person")
        # A fallback that itself needs a seed can never render, so it is no fallback — the API refuses
        # new ones, and this keeps the alert firing on databases that already hold one.
        if names_a_seed((row.name_template or row.name) or "") and not _usable_fallback(row)
    ]
    # The DEFAULT row takes its title from the global setting, never its own column.
    global_name = store.get("row.name_template") or ""
    display: dict[str, str] = {row.slug: (row.name_template or row.name) for row in rows}
    if names_a_seed(global_name):
        for row in session.query(Collection).filter(Collection.enabled.is_(True), Collection.slug == DEFAULT_SLUG):
            if _usable_fallback(row):
                continue
            # NOT gated on its `name_template` being empty. A stale value in that column is a real
            # state on any database written before the API guarded it, and the ENGINE ignores it —
            # `context_builder` forces the default row's template to "" so the global setting wins.
            # Gating on it silenced this alert on exactly the upgraded servers it exists for.
            if row.slug not in display:
                rows.append(row)
            # Named by the GLOBAL template, never its own column: the default row's `name` is the
            # stale "✨ Picked for You" from migration 0001, which is both a title the operator will
            # not find on their Rows page and the hardcoded string this whole issue is about.
            display[row.slug] = global_name
    if not rows:
        return None
    names = sorted(set(display.values()))
    # Stripped, never raw. Every row here has `{top_seed}` in its name BY DEFINITION — that is the
    # condition being reported — so quoting the name verbatim guaranteed a brace-laden title:
    # "Because you watched {top_seed} won't be built for…". Stripping can leave nothing at all (a
    # row named only after the placeholder), which is what the last fallback is for.
    if len(names) == 1:
        stripped = _row_display_name(names[0])
        shown = f"“{stripped}”" if stripped else "A row"
    else:
        shown = f"{len(names)} rows"
    if len(names) == 1:
        body = (
            "This row\u2019s name uses a title the person watched, which people with no watch history "
            "don\u2019t have, so they get no copy of it. Open the row and set "
            "\u201cName for new people\u201d to give them one. Without it, they get "
            "the row once they\u2019ve watched enough."
        )
    else:
        listed = "".join(f"\u2022 {_row_display_name(name) or 'A row'}\n" for name in names)
        body = (
            "These rows use a title the person watched in their name. People with no watch history don\u2019t "
            f"have one, so they get no copy of them:\n\n{listed}\nOpen each row and set \u201cName for new "
            "people\u201d to give them one. Without it, they get the row once they\u2019ve watched enough."
        )
    return {
        "id": "rows-unnamed-" + ",".join(sorted({row.slug for row in rows})),
        "severity": "info",
        "title": f"{shown} won\u2019t be built for people with nothing watched yet",
        "body": body,
        "action_url": "/rows",
        "action_label": "Open Rows",
        "dismissable": True,
    }


def _error_in_words(session: Session, event: Event) -> str | None:
    """One sentence for the kinds of error no other alert describes, or None for any other."""
    message = event.message if isinstance(event.message, dict) else {}
    if event.scope == "requests.failed":
        return "The request pass failed, so nothing was sent to your download apps."
    if event.scope == "backup.restore_failed":
        return "Restoring a backup failed, so the previous database is still in use."
    if event.scope == "user.departed.refused":
        declined = "switch anyone off" if message.get("half") == "disable" else "mark anyone as gone"
        return (
            f"plex.tv listed far fewer accounts than usual, so Shortlist did not {declined}. "
            "Remove anyone who has really left on the Users page."
        )
    if event.scope not in ("theme.rotate", "theme.topped_up"):
        return None
    row = session.get(Collection, message.get("collection_id") or 0)
    shown = _row_display_name(row.name_template or row.name) if row else ""
    where = f" for the row \u201c{shown}\u201d" if shown else ""
    if event.scope == "theme.topped_up":
        return f"Adding titles to a theme failed{where}."
    person = session.get(User, message.get("user_id") or 0)
    who = f" ({person.display_name})" if person else ""
    return f"A theme change failed{where}{who}."


def _recent_service_errors(session: Session) -> dict | None:
    """A count of service-level error events in the last day that no other alert covers, e.g. a plex.tv
    write that 429'd repeatedly, or a request send that errored.

    Dismissable, and the id encodes the NEWEST error, so dismissing acknowledges everything up to
    that point and the next error re-surfaces it.

    It used to be neither: a stable id and `dismissable: False`, which left the bell showing a badge
    for a full day over errors that had already happened, with nothing the owner could do but wait
    for them to age out. That is what dismissing is FOR: a count of what already happened is not a
    fault that hiding it would hide (the rule in the module docstring).

    Keyed to the newest event id rather than to the day: a second error the same afternoon must not
    stay hidden behind the morning's dismissal, and the COUNT is unusable as a key because it falls
    as old events age out of the window, which would re-surface an alert nothing new had happened to.
    """
    since = datetime.now(UTC) - timedelta(days=1)
    recent = session.query(Event).filter(Event.ts >= since, *service_error_filters(session))
    count = recent.count()
    if not count:
        return None
    newest = recent.order_by(Event.id.desc()).first()
    if newest is None:
        # `count` and this are two separate queries, so the nightly retention prune landing between
        # them gives a non-zero count with nothing behind it — and `recent-errors-0` would be a STABLE
        # dismissable id, the one combination the state-encoded id exists to avoid. Dismissing it once
        # would silence the alert for good.
        return None
    words = _error_in_words(session, newest)
    return {
        "id": f"recent-errors-{newest.id}",
        "severity": "warning",
        "title": f"{count} error{'s' if count != 1 else ''} in the last day",
        "body": f"The newest: {words} Open Errors to see them." if words else "Open Errors to see them.",
        "action_url": "/activity?tab=errors",
        "action_label": "See the errors",
        "dismissable": True,
    }


def _mdblist_quota(session: Session) -> dict | None:
    """MDBList hit its daily request cap in a recent run, so some ratings fell back to TMDB. The id
    encodes the day so a fresh hit re-surfaces after dismissal, but the same day's stays dismissed."""
    since = datetime.now(UTC) - timedelta(days=1)
    event = (
        session.query(Event)
        .filter(Event.scope == "requests.rate_limited", Event.ts >= since)
        .order_by(Event.ts.desc())
        .first()
    )
    if event is None:
        return None
    return {
        "id": f"mdblist-quota-{event.ts.date().isoformat()}",
        "severity": "warning",
        "title": "MDBList daily limit reached",
        "body": (
            "A recent run used up your MDBList request quota, so some titles were rated from TMDB "
            "instead of your chosen source. The quota resets daily. A higher MDBList plan raises it."
        ),
        "action_url": "/settings#requests",
        "action_label": "Requests settings",
        "dismissable": True,
    }


def _mdblist_unavailable(session: Session) -> dict | None:
    """MDBList stopped answering in a recent run, so titles it had not already rated were not requested. The id
    encodes the day, like :func:`_mdblist_quota`'s."""
    since = datetime.now(UTC) - timedelta(days=1)
    event = (
        session.query(Event)
        .filter(Event.scope == "requests.ratings_unavailable", Event.ts >= since)
        .order_by(Event.ts.desc())
        .first()
    )
    if event is None:
        return None
    return {
        "id": f"mdblist-unavailable-{event.ts.date().isoformat()}",
        "severity": "warning",
        "title": "MDBList couldn't be reached",
        "body": (
            "A recent run couldn't reach MDBList, so titles it hadn't already rated were not requested. "
            "None were rated from TMDB instead. The next run tries again."
        ),
        "action_url": "/settings#requests",
        "action_label": "Requests settings",
        "dismissable": True,
    }


def _titles_not_compared(session: Session, store: SettingsStore) -> dict | None:
    """Titles can't be compared, so runs go on without Similar titles in your library. The runs themselves stay OK."""
    if not store.get("library.similarity"):
        return None
    problem = last_problem(session)
    if problem is None or problem == READ_FAILED:  # a failed job has its own notification
        return None
    return {
        "id": "library-not-compared",
        "severity": "warning",
        "title": "Titles can't be compared",
        "body": f"{problem} Until then, Similar titles in your library adds nothing to rows.",
        "action_url": "/settings#sources",
        "action_label": "Where picks come from",
        "dismissable": True,
    }


def _is_evidence_of_nothing_requested(event: Event) -> bool:
    """Whether one ``requests.none_qualified`` event says anything about the owner's SETTINGS.

    See :func:`_requests_found_nothing` for why a dry run and a demand-unreachable run don't. An
    event predating those fields counts as evidence — the old behaviour, which is the safe default
    for an alert whose whole job is to break a five-day silence.
    """
    data = event.message if isinstance(event.message, dict) else {}
    return not any(data.get(key) for key in ("dry_run", "demand_unreachable", "ratings_unavailable"))


def _nothing_requested_streak(session: Session) -> list[Event]:
    """The newest unbroken streak of runs that wanted titles and requested none, newest first.

    A later pass that cleared titles through the owner's settings (`run.requests` with `considered`)
    ends the streak. A dry run, and a run too small to reach the demand floor, neither add to it nor
    end it.
    """
    since = datetime.now(UTC) - timedelta(days=3)
    events = (
        session.query(Event)
        .filter(Event.scope.in_(("requests.none_qualified", "run.requests")), Event.ts >= since)
        .order_by(Event.ts.desc(), Event.id.desc())
    )
    streak: list[Event] = []
    for event in events:
        if event.scope == "requests.none_qualified":
            if _is_evidence_of_nothing_requested(event):
                streak.append(event)
            continue
        data = event.message if isinstance(event.message, dict) else {}
        if not data.get("dry_run") and data.get("considered"):
            break
    return streak


def _requests_found_nothing(session: Session) -> dict | None:
    """Recent runs wanted titles but the rating gate passed none of them, so nothing reached
    Sonarr/Radarr and nothing reached the inbox either.

    This is the one request outcome with no trace anywhere the owner looks: a run that sends nothing
    and queues nothing shows "0 requested" on a green run, which is also what a run with nothing to
    do shows. It went unnoticed for five days in production. Fires only after TWO runs, so a single
    quiet night — genuinely common — never nags.

    A run that could not reach MDBList is not evidence either: it has its own alert.

    Two shapes of that zero are NOT evidence, because both fired this alert on a real server while
    the nightly run was requesting normally (2026-09-03: six events, every one of them from a
    one-user manual run):

    * a **dry run** asked for nothing by definition, so it can't be short of things to ask for;
    * a run covering fewer people than its own ``min_demand`` (``demand_unreachable``) could not have
      filled the pool whatever the settings were — telling that owner to loosen their floors is
      advice they can follow forever without effect. Same mis-attribution the language branch below
      exists to prevent, one level up.

    The counts in the body are the latest run's own, never a total of the streak.
    """
    events = _nothing_requested_streak(session)[:5]
    if len(events) < 2:
        return None
    latest = events[0]
    data = latest.message if isinstance(latest.message, dict) else {}
    wanted, pool = data.get("wanted", 0), data.get("pool_size", 0)
    examined = data.get("examined", 0)
    opening = f"The last {len(events)} runs requested nothing. The latest"
    # Two different problems wearing the same "0 requested". Only one is about the rating floor.
    if not wanted and not pool:
        # Nothing missing, or an event written before `wanted` was recorded. Either way there is no
        # honest sentence to write — "found 0 titles you don't have" reads as a fault and isn't one.
        return None
    if not pool:
        # Name the limit that ACTUALLY bound. Since the language mode became a base floor, a pool can
        # be empty purely because "only these languages" removed everything — and telling that owner
        # to loosen their demand or year settings is advice they can follow forever without effect.
        dropped_by_language = data.get("dropped_by_language", 0)
        if dropped_by_language and dropped_by_language >= wanted:
            body = (
                f"{opening} found {wanted} titles people wanted that you don't have, and "
                "your Language setting ruled out every one of them. Allow another language, or switch "
                "to 'Prefer these' so the rest wait on the Requests page instead."
            )
        elif dropped_by_language:
            body = (
                f"{opening} found {wanted} titles people wanted that you don't have. "
                f"Your Language setting ruled out {dropped_by_language} of them, and the rest didn't clear "
                "your minimum number of people or your release-year range."
            )
        else:
            body = (
                f"{opening} found {wanted} titles people wanted that you don't have, and "
                "none of them cleared your minimum number of people or your release-year range. Loosen "
                "either to let some through."
            )
    elif data.get("exhausted_pool"):
        body = (
            f"{opening} rated every title it checked ({pool} checks across the rows), "
            "and none cleared your minimum rating. Lower it, or widen the year range, to let some "
            "through."
        )
    else:
        body = (
            f"{opening} got through {examined} of {pool} checks before running out of "
            "rating lookups, and none of those cleared your minimum rating. "
            "Raise Most in one run under Which titles so each run looks further, or lower the minimum."
        )
    return {
        "id": f"requests-none-qualified-{latest.ts.date().isoformat()}",
        "severity": "warning",
        "title": "Nothing is being requested",
        "body": body,
        "action_url": "/settings#request-titles",
        "action_label": "Requests settings",
        "dismissable": True,
    }


def _owner_sees_all_rows(session: Session) -> dict | None:
    """The owner has per-person rows on a library's Recommended shelf, so their own shelf shows
    everyone's row — Plex hides rows through each person's SHARE, and the owner has no share.

    This is the single most-asked support question, and the copy explaining it already exists in
    three places (the row editor's placement grid, the Users page's owner note, the wizard). All
    three are passive: the owner reads them while setting up, then meets the actual problem days
    later in Plex. This fires when the condition becomes TRUE, which is the moment it can be acted
    on, and points at the guide that offers a way out rather than restating the limitation.

    Dismissable, because "I don't mind seeing them" is a legitimate answer — one person's, in fact.
    The id is stable (not state-encoded) so dismissing it means dismissing it for good.
    """

    # NOT gated on the owner being enabled. An owner who turned their OWN row off still sees every
    # friend's row on the library shelf — they own the server, so nothing hides them — and gating on
    # `enabled` silenced the notification for exactly the person most likely to be surprised by it.
    owner = session.query(User).filter(User.user_type == "owner").first()
    if owner is None:
        return None
    others = session.query(func.count(User.id)).filter(User.user_type != "owner", *BUILT_FOR).scalar() or 0
    if others < 1:
        return None
    # Only a per_person row stacks one collection per person onto the shelf. A shared row is ONE
    # collection everybody sees on purpose, so it is not this problem.
    on_shelf = (
        session.query(func.count(Collection.id))
        .filter(
            Collection.enabled.is_(True),
            Collection.build == "per_person",
            Collection.placement_friends.in_(("both", "library")),
        )
        .scalar()
        or 0
    )
    if not on_shelf:
        return None
    return {
        "id": "owner-sees-all-rows",
        "severity": "info",
        "title": "You see everyone's rows in your libraries",
        # Deliberately NO number. The true count is rows-on-the-shelf x their resolved audience, and
        # audience="subset" plus per-user `CollectionUserOverride` mutes make that neither `others`
        # nor `others + 1`. A confident wrong number in a notification is worse than no number: the
        # page it links to counts properly from the roster it has loaded.
        "body": (
            "You own this server, so the Recommended shelf inside each library shows you everyone's "
            "rows. Plex hides rows through each person's share, and you don't have one. "
            "The options are on the next page."
        ),
        "action_url": "/watching-account",
        "action_label": "See the options",
        "dismissable": True,
    }


def _star_on_github(session: Session, dismissed: set[str] | None = None) -> dict | None:
    """A one-time ask for a GitHub star, once Shortlist has delivered rows for a week.

    The clock is the earliest real delivery: the first pick of a non-dry run, or the first delivered shared
    row. Dry runs write nothing to Plex, so they never start it. The id is fixed, so a dismissal is permanent,
    and a dismissed ask skips both queries.
    """
    if dismissed and "star-on-github" in dismissed:
        return None
    # A pick outlives its run (retention and "Clear run history" set `run_id` to NULL), so the join is
    # outer: a detached pick is a real delivery. Ordered rather than min(), so the index walk stops at
    # the first one.
    first_pick = (
        session.query(PickRow.created_at)
        .outerjoin(Run, PickRow.run_id == Run.id)
        .filter(Run.dry_run.is_not(True))
        .order_by(PickRow.created_at)
        .limit(1)
    ).scalar()
    first_shared = (
        session.query(func.min(RunSharedRow.delivered_at))
        .join(Run, RunSharedRow.run_id == Run.id)
        .filter(Run.dry_run.is_(False))
    ).scalar()
    delivered = [moment for moment in (first_pick, first_shared) if moment is not None]
    if not delivered or datetime.now(UTC) - min(delivered) < STAR_AFTER:
        return None
    return {
        "id": "star-on-github",
        "severity": "info",
        "title": "Like Shortlist?",
        "body": (
            "We'd appreciate a star on GitHub, as it helps other Plex owners find Shortlist. You won't see this again."
        ),
        "action_url": STAR_URL,
        "action_label": "Star on GitHub",
        "dismissable": True,
        "call_to_action": True,
    }


def unrepaired_failed_jobs(session: Session) -> list[Job]:
    """Jobs that ran out of retries and that no later success has made good, newest first.

    The bell and the Jobs tab both count with this, so they cannot disagree.
    """
    failed = session.query(Job).filter(Job.status == "failed").order_by(Job.id.desc()).all()
    # A failure a later successful run of the same whole-job kind has already repaired is not news. By FINISH
    # time, not id: ids follow queue order, and a pass retrying through an outage can fail after a later one
    # already succeeded.
    for kind in {e.kind for e in job_catalog.CATALOG if e.later_success_clears_failure}:
        last_success = session.query(func.max(Job.finished_at)).filter(Job.kind == kind, Job.status == "done").scalar()
        if last_success is not None:
            failed = [
                job
                for job in failed
                if not (job.kind == kind and job.finished_at is not None and job.finished_at < last_success)
            ]
    return failed


def failed_jobs_alert_id(failed: list[Job]) -> str:
    """The id of the bell's failed-jobs alert, from :func:`unrepaired_failed_jobs` (not empty).

    It names the failure that finished last (ties: the highest id), so a later one brings a dismissed alert
    back. Not the highest id: a job queued first can give up after one queued later. The Jobs page is sent this
    id, so dismissing there and in the bell are the same dismissal.
    """
    latest = max(failed, key=lambda job: (job.finished_at is not None, job.finished_at, job.id))
    return f"failed-jobs-{latest.id}"


def _failed_jobs(session: Session) -> dict | None:
    """Background jobs that ran out of retries.

    Without this the retry machinery is invisible exactly when it matters. A job only reaches
    `failed` after exhausting every attempt, and these are the destructive/privacy-relevant ones —
    removing a disabled user's rows, hiding a paused user's, writing share filters. A silent failure
    there means Plex is left in a state the operator believes was corrected.
    """

    failed = unrepaired_failed_jobs(session)
    if not failed:
        return None
    kinds = sorted({job.kind for job in failed})
    # The body must not claim "Plex may not reflect this" or "run it again" for every failure. For
    # `watch.reconcile` — the live credit pass — both are false: it never touches Plex, and it is not
    # in the manual allow-list, so "run it again" points at a button that returns 422. The same holds
    # for `backup.take` and `maintenance.prune`.

    entries = [job_catalog.BY_KIND[k] for k in kinds if k in job_catalog.BY_KIND]
    labels = sorted({job_catalog.label_of(k) for k in kinds})
    touched_plex = any(entry.writes_plex for entry in entries)
    rerunnable = any(entry.manual for entry in entries)
    consequence = " Plex may not reflect what you asked for." if touched_plex else " Nothing on Plex changed."
    remedy = " Open Jobs to see the error and run it again." if rerunnable else " Open Jobs to see the error."
    return {
        "id": failed_jobs_alert_id(failed),
        "severity": "error",
        "title": f"{len(failed)} background job{'s' if len(failed) != 1 else ''} failed",
        "body": (f"Shortlist gave up on {join_names(labels)} after retrying.{consequence}{remedy}"),
        "action_url": "/activity?tab=jobs",
        "action_label": "See jobs",
        "dismissable": True,
    }


def _rows_we_cannot_hide(session: Session) -> dict | None:
    """An account exists that Plex refuses a hide-list for, and it can see other people's rows.

    Plex declines label restrictions on a managed account while a parental Restriction Profile is set.
    Shortlist skipped those accounts on the assumption that they see no collections anyway — true of
    `little_kid`, false of `older_kid` (measured on a real server, 2026-08-11). So for those accounts
    nothing hid other people's rows and nothing said so.

    Nothing in Shortlist can fix it: changing someone's parental profile is not ours to do, and there
    is no other way to hide one collection from one account. The owner has exactly ONE remedy —
    clearing the Restriction Profile — and this says so. Disabling the account is deliberately NOT
    offered: it removes that person's own row, while the exposure is their view of everyone else's,
    which needs the very filter Plex is refusing. NOT dismissable while it is true — it is a live
    privacy exposure, not a preference.
    """
    # The latest run or privacy sync that actually RECORDED a measurement — not merely the latest. A run
    # that failed early, was aborted, or never reached the privacy phase carries no `unhideable_rows`
    # key at all; treating that as "{}" would let one bad run clear a real finding from the alert while
    # the exposure is untouched. That silence is the thing this whole check exists to end.
    newest = newest_measurement(session, "unhideable_rows")
    exposed = privacy_findings(newest.stats.get("unhideable_rows")) if newest else []
    if not exposed:
        return None

    # One paragraph, no markup: the bell renders `body` as a single unformatted <p>. So the order has
    # to carry the meaning — who, how much, why nobody here can fix it, what the owner does instead.
    names = [f.username for f in exposed]
    if len(names) == 1:
        who = names[0]
        count = rows_seen(session, exposed[0].found)
        title = f"{who} can see other people's rows"
        lead = f"{who} can see {count} {'row that belongs' if count == 1 else 'rows that belong'} to other people."
        fix = who
    else:
        who = join_names(names)
        title = f"{len(names)} accounts can see other people's rows"
        lead = f"{who} can see rows that belong to other people."
        fix = "those accounts"
    return {
        "id": f"unhideable-rows-{_source(newest)}",
        "severity": "error",
        "title": title,
        "body": (
            f"{lead} Plex won't let Shortlist hide anything from an account with a parental profile "
            f"set, so this can't be fixed from here. Clear the Restriction Profile for {fix} in Plex "
            "(Settings → Users & Sharing) and the share filter applies again."
        ),
        "action_url": "/users",
        "action_label": "Open Users",
        "dismissable": False,
    }


#: How many times one row must be put back, inside `_CONTENTION_WINDOW`, before we call it a fight.
#: A settled shelf re-orders NOTHING — an ordering pass returns "already in place" and writes no event
#: at all — so any repeat is already abnormal. Three clears the legitimate ways a row moves more than
#: once in a day: placed when it is first delivered, then again when the owner changes where it sits.
#: A rename is not one of them — hubs are matched by ratingKey, so a renamed row stays where it is.
#: Nothing benign moves the same row three times in a day.
_CONTENTION_REPEATS = 3
_CONTENTION_WINDOW = timedelta(days=1)


def _slow_smart_collections(session: Session) -> dict | None:
    """Smart collections that slow every row change in a big TV library, from the newest run that measured.

    The id is built from the collections' keys, not the run, so a dismissal holds night after night and a
    different collection brings the card back.
    """
    run = newest_run_with(session, "slow_smart_collections")
    found = (run.stats or {}).get("slow_smart_collections") if run else None
    if not run or not found:
        return None
    keys = sorted(str(entry["rating_key"]) for entry in found)
    bullets = "\n".join(f"\u2022 {entry['title']} ({entry['section_title']})" for entry in found)
    return {
        "id": "slow-smart-collection-" + "-".join(keys),
        "severity": "warning",
        "title": "A smart collection is slowing your runs",
        "body": (
            "Each time Shortlist changes a row, Plex re-checks every smart collection in that library. "
            "These smart collections make that check scan every episode, which adds several seconds to each "
            "change and can stretch a run past an hour:\n\n"
            f"{bullets}\n\n"
            'In Plex, edit each one and change its rule "Episode Unwatched" to "Unwatched Episodes". It keeps the same '
            "shows. If Kometa made it, change `episode_unplayed: true` to `unplayed_episodes: true` in your "
            "Kometa config instead, or Kometa will put the old rule back."
        ),
        "action_url": f"/runs/{run.id}",
        "action_label": "See the run",
        "dismissable": True,
    }


def _shelf_contention(session: Session) -> dict | None:
    """Something OUTSIDE Shortlist is reordering the Recommended shelf, and we keep undoing each other.

    This cannot be detected from a single ordering pass, which is why it went unnoticed for weeks on
    a real server: each pass moved its rows, re-read the shelf, confirmed the new order and
    reported success. It was right. Ten minutes later another tool moved them back. `verified` answers
    "did our write land", and the answer was yes every time — the question that matters is "did it
    STAY", and only the next pass can answer it.

    So the signal is repetition: the same row needing to be put back, over and over. A settled shelf
    produces no ordering events whatsoever, and a genuine one-off (a new user's row placed for the
    first time) moves each row exactly once. A row that moves three times in a day is being moved
    against us.

    Deliberately says "something else", never names a culprit as fact: Plex does not report who moved
    a hub, so the tools listed in the body are the likely suspects, not a finding.
    """
    since = datetime.now(UTC) - _CONTENTION_WINDOW
    events = (
        session.query(Event)
        .filter(Event.scope.in_(("shelf.order", "run.hub_order")), Event.ts >= since)
        .order_by(Event.ts.desc())
        .limit(500)
        .all()
    )
    # library -> {row title -> how many separate passes had to move it}
    per_library: dict[str, dict[str, int]] = {}
    for event in events:
        message = event.message if isinstance(event.message, dict) else {}
        if message.get("dry_run"):
            continue  # a preview moved nothing, so it is no evidence of anything
        if message.get("verified") is not True:
            # We asked, and the re-read said the shelf did NOT end up as asked — so the row was never
            # put back, and there is nothing here for another tool to have undone. Counting these was
            # reading our own failures as somebody else's interference: on a real server
            # (2026-09-08) all 50 records in the window were `verified: False`, Plex was answering 200
            # to every move and applying none, and the bell reported "Shortlist has had to put the same
            # row back 50 times ... so something else is moving it" and named Kometa and Agregarr.
            #
            # `is not True` rather than `is False`: a record with no verdict at all — an older row, a
            # shape from before this field existed — is not evidence either. An unverified move is written
            # as a warning, so it shows in the event log, not in the bell.
            continue
        library = message.get("library") or "a library"
        moved = message.get("moved")
        if not isinstance(moved, list):
            continue
        counts = per_library.setdefault(library, {})
        # ONE count per row per PASS, which is what this dict has always claimed to hold. Counting
        # every occurrence instead made the alert fire on servers where nothing was fighting us: a
        # `{top_seed}` row renders the SAME title for everyone who watched that title, so two people
        # who both watched one film give one pass two entries for "one row". Two ordinary passes then
        # crossed a threshold meant for three genuine re-moves, and the notification named Kometa and
        # Agregarr as the likely cause of something neither had done. Measured on a
        # real server: two rows over the line on three consecutive days, with no other tool involved.
        for title in set(moved):
            counts[title] = counts.get(title, 0) + 1

    contended = {library: max(counts.values()) for library, counts in per_library.items() if counts}
    contended = {lib: n for lib, n in contended.items() if n >= _CONTENTION_REPEATS}
    if not contended:
        return None

    names = sorted(contended)
    worst = max(contended.values())
    where = join_names(names)
    return {
        # Keyed to the day so dismissing it hides today's, and a fight still running tomorrow says so
        # again. Not keyed to the count, which changes every half hour and would re-surface constantly.
        "id": f"shelf-contention-{datetime.now(UTC).date().isoformat()}",
        "severity": "warning",
        "title": f"Something else is reordering your {where} shelf",
        "body": (
            f"Shortlist has had to put the same row back on the Recommended shelf {worst} times in the "
            f"last day in {where}. Another tool that manages Plex recommendations (Kometa, Agregarr) "
            "is probably moving it.\n\n"
            "Tell that tool to ignore the Plex label 'shortlist', which every row carries. In Agregarr "
            "it goes in Settings → General → 'Exclude from Ordering (Plex Label)'. Or turn off 'Let "
            "Shortlist order the Recommended shelf' here. Rows still build and stay private; only their "
            "position on the shelf is affected.\n\n"
            "If you use the original Agregarr, reordering a shelf with it can put other people's rows "
            "on the server owner's Home screen (yours), the one place no share filter covers. Shortlist "
            "clears them on every run, but they can show between runs. The maintained fork at "
            "github.com/bitr8/agregarr-dev (Docker: bitr8/agregarr) avoids that. It still reorders the "
            "shelf, so the label exclusion applies either way."
        ),
        "action_url": "/settings#placement",
        "action_label": "Shelf settings",
        "dismissable": True,
    }


def _filters_not_enforced(session: Session) -> dict | None:
    """Plex is showing an account rows that its share filter says to hide.

    A different fault from `_rows_we_cannot_hide`, and the difference is the whole point. There, Plex
    REFUSES the filter and the owner has a remedy (clear the restriction profile). Here the filter was
    accepted, stored, and read back — and Plex is serving the rows anyway. Nothing the owner does in
    Plex fixes that, so this alert asks for a bug report instead of an action, and says plainly that
    the rows are visible now rather than implying a setting is wrong.

    Reported on discussion #88: six Plex Home accounts, restriction profile None on every one of them,
    each seeing all six per-person rows. Nothing could see it — the read-back proves plex.tv STORED the
    filter, and the only look-through-their-eyes check was gated on the account having a profile.
    """
    newest = newest_measurement(session, "filters_not_enforced")
    exposed = privacy_findings(newest.stats.get("filters_not_enforced")) if newest else []
    if not exposed:
        return None
    who = join_names([f.username for f in exposed])
    from_run = newest.run_id is not None
    return {
        "id": f"filters-not-enforced-{_source(newest)}",
        "severity": "error",
        "title": "Plex is ignoring the share filter",
        "body": (
            f"{who} can see rows belonging to other people. Shortlist wrote the share filter to "
            "their Plex account and confirmed Plex saved it, and their Restriction Profile is None, "
            "so there is nothing to clear. Plex stores the filter and does not apply it. Those rows "
            "are visible to them now.\n\n"
            "Shortlist checks one account of each kind, so this likely affects every shared and managed "
            "account on your server. Open an issue with "
            f"{"this run's id" if from_run else 'a support bundle'} and what the Privacy page shows for them, "
            "including any restrictions you set on that account."
        ),
        "action_url": f"/runs/{newest.run_id}" if from_run else "/activity?tab=jobs",
        "action_label": "See the run" if from_run else "See the privacy sync",
        "dismissable": False,
    }


def _filters_plex_cannot_read(session: Session) -> dict | None:
    """An account whose share filter Plex itself cannot read, so no row can be hidden from it.

    A literal `&` inside one of the owner's labels ("Kids & Family") makes Plex answer that account's
    Home with HTTP 500 — measured 2026-09-13. Shortlist refuses to write its exclude into a filter
    nothing can verify, and by owner decision does not block everyone else's rows over it, so this card
    is the whole warning. Error, undismissable, and cleared by the next run that looked and found none.
    """
    newest = newest_measurement(session, "unreadable_filters")
    unreadable = privacy_findings(newest.stats.get("unreadable_filters")) if newest else []
    if not unreadable:
        return None
    lines = "\n".join(f"• {name}: {why}" for _, name, why in unreadable)
    return {
        "id": f"filters-unreadable-{_source(newest)}",
        "severity": "error",
        "title": "Shortlist can't hide rows from some accounts",
        "body": (
            "Shortlist can't hide other people's rows from these accounts in the libraries named, because "
            f"Plex can't read the restrictions set on them:\n\n{lines}\n\n"
            "Everyone else's rows are still hidden and still show on the Home screen. Rename the label in Plex "
            "(Settings → Manage Library Access → the person → Restrictions, and the label itself on your "
            "titles) and the next run fixes it."
        ),
        "action_url": "/privacy",
        "action_label": "Open Privacy",
        "dismissable": False,
    }


def _restrictions_restored(session: Session) -> dict | None:
    """A privacy pass moved our excludes out from behind a `|`, and an account's OWN Plex restriction applies again.

    Before #116 Shortlist joined its excludes to an account's existing restriction with `|`, which Plex
    reads as OR — so a rating exclude or an allow-list the owner set stopped applying, silently. The
    repair turns it back on, and the people on those accounts will find less on the server than they
    had yesterday. Said for a week, so the owner hears it from Shortlist before they hear it from a
    friend. Info, not a fault.

    Read from audit events rather than run stats: several jobs run the privacy pass without persisting
    a run, and whichever runs first after upgrading is the one that repairs.
    """
    since = datetime.now(UTC) - timedelta(days=7)
    events = (
        session.query(Event)
        .filter(Event.scope == RESTRICTION_RESTORED_SCOPE, Event.ts >= since)
        .order_by(Event.ts.desc())
        .limit(200)
        .all()
    )
    if not events:
        return None
    names = sorted({str((e.message or {}).get("username") or "") for e in events} - {""})
    if not names:
        return None
    who = join_names(names)
    return {
        "id": f"restrictions-restored-{events[0].id}",
        "severity": "info",
        "title": "Plex restrictions you set are working again",
        "body": (
            f"Shortlist fixed a bug that made Plex ignore a restriction you set on {who} (a content "
            "rating or label rule). The restriction applies again, so they may see less than before.\n\n"
            "If it is an allow-list, their own row only holds titles the list allows, so a narrow list "
            "gives a short row."
        ),
        "action_url": "/privacy",
        "action_label": "Open Privacy",
        "dismissable": True,
    }


def _missed_job_in_words(message: dict) -> str:
    """'"Back up the database" due at 03:00 on 29 September' — the owner's clock, never a raw job id."""
    name = message.get("name")
    what = f'"{name}"' if name else "a scheduled job"
    try:
        local = datetime.fromisoformat(str(message.get("scheduled_for"))).astimezone()
    except ValueError:
        return what
    return f"{what} due at {local:%H:%M} on {local.day} {local:%B}"


def _scheduled_jobs_missed(session: Session) -> dict | None:
    """A scheduled job APScheduler skipped because it started more than its grace late.

    The scheduler drops such a job and moves on to its next time, so until this the only trace was a log
    line — the whole 2026-09-29 nightly row run went that way unnoticed. Row runs no longer have a grace
    (`scheduler._register`), so only the fixed timers land here. One item for every miss in the last day,
    keyed to the newest so a later miss re-surfaces after a dismissal.
    """
    since = datetime.now(UTC) - timedelta(days=1)
    events = (
        session.query(Event)
        .filter(Event.scope == SCHEDULE_MISSED_SCOPE, Event.ts >= since)
        .order_by(Event.id.desc())
        .limit(200)
        .all()
    )
    if not events:
        return None
    messages = [e.message or {} for e in events]
    missed = [_missed_job_in_words(m) for m in messages]
    shown = missed[:3] if len(missed) <= 3 else [*missed[:2], f"{len(missed) - 2} more"]
    listed = join_names(shown)
    if len(events) == 1:
        title = "A scheduled job didn't run"
        body = f"{listed[0].upper()}{listed[1:]} was skipped because Shortlist was busy. "
        body += "It will run again at its next scheduled time."
    else:
        title = f"{len(events)} scheduled jobs didn't run"
        body = f"Shortlist was busy when these were due, so they were skipped: {listed}. "
        body += "Each will run again at its next scheduled time."
    return {
        "id": f"schedule-missed-{events[0].id}",
        "severity": "warning",
        "title": title,
        "body": body,
        "action_url": "/activity?tab=jobs",
        "action_label": "Open Jobs",
        "dismissable": True,
    }


def _scheduled_jobs_failed(session: Session) -> dict | None:
    """A scheduled run or job that could not be started at all, so nothing else records it."""
    since = datetime.now(UTC) - timedelta(days=1)
    events = (
        session.query(Event)
        .filter(Event.scope == SCHEDULE_FAILED_SCOPE, Event.ts >= since)
        .order_by(Event.id.desc())
        .limit(200)
        .all()
    )
    if not events:
        return None
    failed = [_missed_job_in_words(e.message or {}) for e in events]
    shown = failed if len(failed) <= 3 else [*failed[:2], f"{len(failed) - 2} more"]
    listed = join_names(shown)
    if len(events) == 1:
        title = "A scheduled job didn't start"
        body = f"{listed[0].upper()}{listed[1:]} could not be started. "
        body += "It will be tried again at its next scheduled time. Open the log to see why."
    else:
        title = f"{len(events)} scheduled jobs didn't start"
        body = f"These could not be started: {listed}. "
        body += "Each will be tried again at its next scheduled time. Open the log to see why."
    return {
        "id": f"schedule-failed-{events[0].id}",
        "severity": "warning",
        "title": title,
        "body": body,
        "action_url": "/activity?tab=log",
        "action_label": "Open the log",
        "dismissable": True,
    }


#: A failed source in the words the Sources settings use.
SOURCE_NAMES = {
    "tmdb_similar": "Similar titles (TMDB)",
    "tmdb_discover": "Popular in their favourite genres (TMDB)",
    "trakt": "Related titles (Trakt)",
    "library_similar": "Similar titles in your library",
    "llm_web": "AI web search",
    "ai_similar": "AI names similar titles",
    "just_finished": "Just finished",
    "season": "The season's list",
    "theme": "The AI row's theme",
}


def _sources_failed(session: Session, signed_out: bool = False) -> dict | None:
    """A candidate source that failed in the last run that searched. The rows are built from the others, so
    nothing else says it: a revoked AI key would go unnoticed for as long as the other sources work.

    ``signed_out``: the plan's sign-in ended, which `_plan_signed_out` already says."""
    run = newest_run_with(session, "failed_sources")
    failed = ((run.stats or {}).get("failed_sources") or {}) if run else {}
    stopped = str((run.stats or {}).get("ai_stopped") or "") if run else ""
    if (
        stopped and not failed and not signed_out
    ):  # The searches themselves worked, so the rows were filled without the AI's choice.
        return {
            "id": f"ai-stopped-{run.id}",
            "severity": "warning",
            "title": "The AI stopped during the last run",
            "body": f"{stopped}\n\nThe rest of that run went on without AI.",
            "action_url": f"/runs/{run.id}",
            "action_label": "See the run",
            "dismissable": True,
        }
    if not failed:
        return None
    lines = "\n".join(
        f"• {SOURCE_NAMES.get(source, source)}: {people} {'person' if people == 1 else 'people'}"
        for source, people in sorted(failed.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    if stopped:
        lines += f"\n\n{stopped}"
    return {
        "id": f"sources-failed-{run.id}",
        "severity": "warning",
        "title": "A source failed in the last run",
        "body": (
            f"These sources failed, so rows were built without them or left as they were:\n\n{lines}\n\n"
            "Check the service's key and account in Settings. The run's log says what it answered."
        ),
        "action_url": f"/runs/{run.id}",
        "action_label": "See the run",
        "dismissable": True,
    }


def _candidates(
    session: Session, store: SettingsStore, current_version: str, dismissed: set[str], secrets=None
) -> list[dict | None]:
    """What every builder has to say, None for one that isn't firing."""
    signed_out = _plan_signed_out(session, secrets)
    return [
        _update_available(current_version),
        _runs_paused(store),
        _secrets_we_cannot_read(store),
        signed_out,
        _last_run_problem(session),
        _failed_jobs(session),
        _scheduled_jobs_missed(session),
        _scheduled_jobs_failed(session),
        _mdblist_quota(session),
        _mdblist_unavailable(session),
        _requests_found_nothing(session),
        _recent_service_errors(session),
        _sources_failed(session, signed_out is not None),
        _titles_not_compared(session, store),
        _rows_with_no_name_for_newcomers(session, store),
        _rows_we_cannot_hide(session),
        _filters_not_enforced(session),
        _filters_plex_cannot_read(session),
        _restrictions_restored(session),
        _owner_sees_all_rows(session),
        _shelf_contention(session),
        _slow_smart_collections(session),
        _playback_listener_down(store),
        _star_on_github(session, dismissed),
    ]


def build_notifications(session: Session, store: SettingsStore, current_version: str, *, secrets=None) -> list[dict]:
    """Every currently-firing notification the owner hasn't dismissed, most severe first. Dismissal is
    by id, and each dismissable id encodes its state (the run id, the version), so a NEW failure or a
    newer release surfaces again rather than staying hidden forever."""
    dismissed = set(store.get(DISMISSED_KEY) or [])
    candidates = _candidates(session, store, current_version, dismissed, secrets)
    order = {"error": 0, "warning": 1, "info": 2}
    # `dismissable` is enforced HERE, not just at the dismiss endpoint: a "runs are paused" alert that
    # could be silenced for good would leave the owner with a server they believe is building rows
    # nightly and isn't. Enforcing on read also re-surfaces one that some earlier call already wrote
    # into the dismissed list, which validating only on write would not.
    return sorted(
        (n for n in candidates if n and not (n["dismissable"] and n["id"] in dismissed)),
        key=lambda n: order.get(n["severity"], 3),
    )
