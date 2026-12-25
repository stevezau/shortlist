"""APScheduler wiring — one job per distinct per-row cron; the runs table is the durable queue.

Every enabled row carries its own cron (``Collection.schedule``); rows that share a cron fire together
as one run scoped to just them. A row with no schedule never fires here. There is no global schedule —
the whole "when does this run" question is answered per row.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, tzinfo
from typing import Any

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_MISSED, JobExecutionEvent
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.base import BaseTrigger
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.cron import CronTrigger
from loguru import logger

from shortlist.server.db.models import Collection, Job, Run
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.schedule_defaults import DEFAULT_CRONS, SCHEDULE_FAILED_SCOPE, SCHEDULE_MISSED_SCOPE
from shortlist.server.settings_store import SettingsStore

_JOB_PREFIX = "row-schedule::"
# A fixed daily reconcile of every user's watch status, independent of any row's cron — so the
# effectiveness report stays fresh (hit rate, recent watches) even for rows that only run weekly, or
# users with no scheduled row. Read-only: fetches history and marks hits, never writes to Plex.
WATCH_SYNC_JOB_ID = "watch-sync"
USER_SYNC_JOB_ID = "user-sync"
BACKUP_JOB_ID = "db-backup"
PRIVACY_SYNC_JOB_ID = "privacy-sync"
REQUEST_LANDINGS_JOB_ID = "request-landings"
ROW_VISIBILITY_JOB_ID = "rows-visibility"
SYNC_CHECK_JOB_ID = "sync-check"
MAINTENANCE_PRUNE_JOB_ID = "maintenance-prune"
THEMES_ROTATE_JOB_ID = "themes-rotate"
JOBS_DRAIN_JOB_ID = "jobs.drain"
JOBS_SWEEP_JOB_ID = "jobs.sweep"

# The queue worker's own ticks and the early requests-row poll. A late one is caught by the next tick, so
# recording it would only bury the misses that matter.
_UNRECORDED_MISSES = frozenset({JOBS_DRAIN_JOB_ID, JOBS_SWEEP_JOB_ID, REQUEST_LANDINGS_JOB_ID})


#: Schedules the owner can switch off entirely. For these, a stored blank means OFF; for every other
#: key it means "inherit the built-in default".
_OFF_ABLE = {"sync.check_cron", "themes.rotate_cron"}


def effective_cron(app, key: str) -> str:
    """The cron this key ACTUALLY runs on — the stored value, or the built-in default it falls back
    to, or "" when the schedule is genuinely off. Resolved exactly as the scheduler resolves it, so
    the UI and the running triggers cannot disagree."""
    return _resolve_cron(app, key, DEFAULT_CRONS.get(key, ""), blank_means_off=key in _OFF_ABLE)


_WEEKDAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]


def _weekday_number(token: str) -> int:
    if token.lower() in _WEEKDAYS:
        return _WEEKDAYS.index(token.lower())
    if not token.isdigit() or int(token) > 7:
        raise ValueError(f"invalid day of week {token!r}")
    return int(token)


def crontab_trigger(expr: str, timezone: tzinfo | str | None = None) -> BaseTrigger:
    """A trigger for a standard five-field crontab, read the way cron reads it.

    Use this, never `CronTrigger.from_crontab`. APScheduler 3 departs from cron twice:

    - It counts weekdays from 0 = MONDAY where cron counts from 0 = Sunday (its own docstring admits
      it; only 4.x fixes it), so `0 4 * * 1,4` ran on Tuesday and Friday (issue #123). The day-of-week
      field is expanded here and handed over as day NAMES, which APScheduler reads correctly.
    - It requires the day of the month AND the weekday to match. Cron runs when EITHER does, if both
      are restricted, so `0 4 1 * 1` means every Monday and every 1st, not a 1st that is a Monday. A
      field starting with `*` is not a restriction (Vixie cron's DOM_STAR/DOW_STAR), so `*/2` still
      combines with AND.

    Raises:
        ValueError: the expression is not a valid five-field cron.
    """
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(f"Wrong number of fields; got {len(fields)}, expected 5")
    minute, hour, day, month, day_of_week = fields
    either = not day.startswith("*") and not day_of_week.startswith("*")
    if day_of_week != "*":
        days: set[int] = set()
        for part in day_of_week.split(","):
            span, _, step = part.partition("/")
            if "/" in part and (not step.isdigit() or int(step) < 1):
                raise ValueError(f"invalid step in day of week {part!r}")
            if span == "*":
                first, last = 0, 6
            elif "-" in span:
                low, high = span.split("-", 1)
                first, last = _weekday_number(low), _weekday_number(high)
                # `sun` is 0, so a named range ending on it (`sat-sun`, `mon-sun`) ends on 7, the second
                # Sunday. APScheduler's own names always allowed it, so schedules saved that way exist.
                if high.lower() == "sun" and first > 0:
                    last = 7
            else:
                first = _weekday_number(span)
                last = 6 if step else first
            if first > last:
                raise ValueError(f"invalid day-of-week range {part!r}")
            days.update(number % 7 for number in range(first, last + 1, int(step or 1)))  # 7 is Sunday too
        day_of_week = ",".join(_WEEKDAYS[number] for number in sorted(days))
    common = {"minute": minute, "hour": hour, "month": month, "timezone": timezone}
    if either:
        return OrTrigger(
            [CronTrigger(day=day, day_of_week="*", **common), CronTrigger(day="*", day_of_week=day_of_week, **common)]
        )
    return CronTrigger(day=day, day_of_week=day_of_week, **common)


def _job_id(cron: str) -> str:
    return f"{_JOB_PREFIX}{cron}"


def schedule_groups(app) -> dict[str, list[int]]:
    """cron -> ids of the enabled rows that run on it. Blank or invalid crons are skipped (never fire)."""
    groups: dict[str, list[int]] = defaultdict(list)
    with app.state.sessions() as session:
        for row in session.query(Collection).filter_by(enabled=True).all():
            cron = (row.schedule or "").strip()
            if not cron:
                continue
            try:
                crontab_trigger(cron)
            except ValueError:
                # A bad cron must never crash-loop the container; it just means that row won't fire.
                logger.error("row {!r} has an invalid cron {!r} — skipping its schedule", row.slug, cron)
                continue
            groups[cron].append(row.id)
    return dict(groups)


def _local_now() -> datetime:
    """Now in the server's local time zone (the zone APScheduler evaluates crontabs in)."""
    return datetime.now().astimezone()


def _run_already_waiting(app, collection_ids: list[int]) -> int | None:
    """The id of a queued scheduled run for exactly these rows, or None.

    Without this a cron shorter than its run queues one more identical run per fire, for as long as the server
    is up, and every queued run blocks the writer jobs. A run that has started does not count, so one run
    always waits and a late fire still leads to a run.
    """
    with app.state.sessions() as session:
        rows = session.query(Collection.slug).filter(Collection.id.in_(collection_ids), Collection.enabled.is_(True))
        wanted = {slug for (slug,) in rows}
        queued = session.query(Run).filter(
            Run.status == "queued", Run.trigger == "schedule", Run.dry_run.is_(force_dry_run())
        )
        for run in queued:
            scope = (run.stats or {}).get("scope") or {}
            # `is_running`: a queued record no task in this process owns would otherwise block the cron for good.
            if set(scope.get("row_slugs") or []) == wanted and app.state.run_service.is_running():
                return run.id
    return None


def _make_job(app, cron: str, collection_ids: list[int]):
    last_slot: datetime | None = None

    async def fire() -> None:
        nonlocal last_slot
        # On the autumn clock change the repeated hour makes a cron slot inside it come round twice: same
        # wall-clock minute, an hour apart. The second firing would queue a full duplicate run behind the first.
        # Accepted: this keys on the actual fire minute, so an hourly cron's legitimately repeated-hour fire
        # is dropped once a year too.
        slot = _local_now().replace(tzinfo=None, second=0, microsecond=0)
        if slot == last_slot:
            logger.info("scheduled run skipped: cron '{}' already fired for {} (repeated hour)", cron, slot)
            return
        last_slot = slot
        logger.info("scheduled run firing: cron '{}' for {} row(s)", cron, len(collection_ids))
        try:
            if (waiting := _run_already_waiting(app, collection_ids)) is not None:
                logger.info("scheduled run skipped: run {} for the same rows is still waiting to start", waiting)
                return
            await app.state.run_service.start_run(trigger="schedule", dry_run=False, collection_ids=collection_ids)
        except Exception:
            # Unguarded, this exception escapes into APScheduler and the run silently never happens —
            # the "why didn't 03:30 fire" case. Log with full context so it lands in the durable file.
            # start_run only inserts a Run row + spawns the background task here; the token-bearing Plex
            # I/O runs inside _execute (its own redaction), so this traceback never carries a secret.
            logger.exception("scheduled run failed to start (cron '{}', {} row(s))", cron, len(collection_ids))
            _record_start_failure(app, _job_id(cron), "Scheduled run")

    return fire


def _register(scheduler: AsyncIOScheduler, app, groups: dict[str, list[int]]) -> None:
    for cron, ids in groups.items():
        job_id = _job_id(cron)
        # Re-adding recomputes the next fire time from now. A rebuild that lands while the loop is stalled
        # would drop a job that is due but not yet dispatched, so carry a past-due time over (the id is the
        # cron, so the trigger is unchanged and only the row membership is new).
        existing = scheduler.get_job(job_id)
        carried = getattr(existing, "next_run_time", None)  # a pending job (scheduler not started) has none
        extra = {"next_run_time": carried} if carried is not None and carried <= datetime.now(carried.tzinfo) else {}
        # Owner decision 2026-10-02: a late row run still runs (`None` = no grace). A restart replays nothing
        # (in-memory job store, rebuilt at boot), but a paused host/VM or a forward clock jump wakes the live
        # process past due and starts one full run (coalesced) then. Accepted: leak-safe ordering still holds.
        scheduler.add_job(
            _make_job(app, cron, ids),
            crontab_trigger(cron),
            id=job_id,
            misfire_grace_time=None,
            replace_existing=True,
            **extra,
        )


async def _queue_and_drain(app, kind: str, payload: dict | None = None) -> None:
    """Put a scheduled task on the durable queue and run it now.

    APScheduler stays the TRIGGER; the `jobs` table is what makes the work survive. Before this, each
    of these was a bare coroutine whose only failure path was `logger.exception` — so the three tasks
    that keep a server correct between runs (roster reconcile, watch history, backups) failed
    invisibly, were never retried, and left nothing on the Jobs page to notice.
    """
    from shortlist.server.services import jobs

    try:
        jobs.enqueue(app.state.sessions, kind, payload or {})
    except Exception:
        logger.exception("could not queue {}", kind)
        entry = next(entry for entry in jobs.CATALOG if entry.kind == kind)
        _record_start_failure(app, entry.schedule_job_id or kind, entry.label)
        return
    await jobs.drain_now(app.state, f"scheduled {kind}")


def _resolve_cron(app, key: str, fallback: str, *, blank_means_off: bool = False) -> str:
    """A cron from settings, falling back to the built-in default.

    A bad expression must never crash-loop the container, so an invalid value is logged and the
    default used — the schedule keeps running rather than the app failing to boot.

    ``blank_means_off`` separates "never configured" from "deliberately cleared", which are the same
    thing for most jobs and must not be for a turn-off-able one: without it, the schedule editor's
    "Turn this schedule off" writes "" and the very next resolve falls straight back to the default,
    so the off switch silently does nothing. Only set it for schedules the UI offers to disable.
    """
    # `stored`, not `get`: that folds `DEFAULTS` in, so an unset key and a key the owner deliberately
    # cleared both come back as "" and the two become impossible to tell apart — which is the whole
    # distinction `blank_means_off` exists to make.
    with app.state.sessions() as session:
        custom = SettingsStore(session).stored(key)
    if custom and isinstance(custom, str) and custom.strip():
        try:
            crontab_trigger(custom.strip())
            return custom.strip()
        except ValueError:
            logger.warning("invalid {} {!r} — falling back to default", key, custom)
            # For an off-able schedule the fallback direction is OFF: a typo in an optional schedule must not
            # switch it on at the built-in time.
            return "" if blank_means_off else fallback
    # Stored, and empty: an explicit "off" rather than an absent setting.
    if blank_means_off and isinstance(custom, str):
        return ""
    return fallback


#: Builds the coroutine a fixed job runs. Called at each registration, so what it reads from settings is as fresh
#: as the trigger.
_TaskFactory = Callable[[Any], Callable[[], Awaitable[None]]]


def _queued(kind: str) -> _TaskFactory:
    """The task for a job that only has to put `kind` on the queue."""

    def build(app):
        async def fire() -> None:
            await _queue_and_drain(app, kind)

        return fire

    return build


def _backup_max_keep(app) -> int:
    """`backup.max_keep`, or the built-in limit when it is unset or out of range."""
    from shortlist.server.services.backup import DEFAULT_MAX_BACKUPS

    with app.state.sessions() as session:
        custom = SettingsStore(session).get("backup.max_keep")
    if custom and isinstance(custom, int) and 1 <= custom <= 100:
        return custom
    return DEFAULT_MAX_BACKUPS


def _backup_task(app):
    max_keep = _backup_max_keep(app)

    async def fire() -> None:
        await _queue_and_drain(app, "backup.take", {"label": "scheduled", "max_keep": max_keep})

    return fire


def _privacy_sync_task(app):
    async def fire() -> None:
        # Writer jobs wait out a run, so a long run would otherwise leave one pass queued per tick, all run
        # back to back afterwards. One still waiting will read the state it finds when it starts — and so
        # will one waiting to RETRY, which `_finish` puts back to `queued` with its `started_at` kept. Its
        # longest backoff (15 minutes) is shorter than a tick, so it never delays a pass by more than that.
        with app.state.sessions() as session:
            waiting = session.query(Job).filter(Job.kind == "privacy.sync", Job.status == "queued").first()
        if waiting is not None:
            logger.debug("privacy sync already queued (job {}) — not queuing another", waiting.id)
            return
        # `scheduled`: only a pass the timer started may count as quiet and stay out of Recent.
        await _queue_and_drain(app, "privacy.sync", {"scheduled": True})

    return fire


#: Every fixed job whose cron is a setting, and so what a rebuild must re-derive: (settings key, job id, task).
#: Whether a blank turns one off is `_OFF_ABLE`'s answer alone, through `effective_cron`. Each is queued, never
#: called directly, so a failure is retried and shows on the Jobs page instead of being one log line.
_SETTINGS_JOBS: tuple[tuple[str, str, _TaskFactory], ...] = (
    # Watch history drives every recommendation, so a silent failure here degrades picks server-wide while
    # everything still looks healthy.
    ("sync.watch_cron", WATCH_SYNC_JOB_ID, _queued("sync.history")),
    # The sync that notices a NEW account (and writes the filters that stop them seeing everyone's rows) and
    # notices someone leaving the share.
    ("sync.users_cron", USER_SYNC_JOB_ID, _queued("sync.users")),
    # The one job whose failure nobody notices until they need the backup.
    ("backup.cron", BACKUP_JOB_ID, _backup_task),
    # Re-merges every account's share filter. Nothing checks hiding after a write (the Privacy Check and write
    # gate were removed on 2026-07-16 at the owner's request), so leak-safe write ordering is the only guarantee
    # and this pass is the cheapest safety net against drift: it builds, delivers and promotes nothing, so it can
    # only make the server more private.
    # ONE EXCEPTION, and it is bounded: for an account the owner set `manage_sharing=0` ("leave their Plex sharing
    # alone"), it REMOVES our per-person excludes from that one account instead of merging into it
    # (`pipeline._leave_sharing_alone`). That widens what that account sees, by request. It stays handler-safe
    # because it creates and promotes nothing, and it touches nobody else's filter, so every other account still
    # excludes that person's row. Anything else that widens visibility needs its own argument; rule 1 does not
    # cover it.
    ("privacy.sync_cron", PRIVACY_SYNC_JOB_ID, _privacy_sync_task),
    # Applies each row's day schedule when the day turns over ("When it appears", issue #102). Rows build at
    # 03:30, so a run is far too late to be what shows and hides them: a Monday row would stay up until 03:30
    # Tuesday, and a row that rebuilds weekly for days. Free on a server where no row narrows its days and no
    # seasonal row has opened or closed a season in the last week: the handler answers that from one query and
    # returns before building a Plex client. Otherwise it costs a privacy sync (`engine_run` with no users) plus
    # one ~5ms hub visibility write per collection; it holds no state, so anything it cannot do is done by the
    # next night's pass.
    ("rows.visibility_cron", ROW_VISIBILITY_JOB_ID, _queued("rows.visibility")),
    # The drift check ships ON because drift is the failure nobody notices. It can be switched off because it
    # WRITES corrections to Plex: an owner who wants to review drift before it is repaired must be able to say
    # so. Deletion is separately gated behind `confirmed`, so the unattended pass corrects without removing
    # anything.
    ("sync.check_cron", SYNC_CHECK_JOB_ID, _queued("sync.check")),
    # A FLOOR under the prune each run persist already queues: a server whose rows all have blank crons, or one
    # paused with `paused_all`, would otherwise never prune, and `runs`, `events` and expired cache rows would
    # grow without bound in the file the backup copies whole. Local database housekeeping only.
    ("maintenance.prune_cron", MAINTENANCE_PRUNE_JOB_ID, _queued("maintenance.prune")),
    # Gives explore rows' people their next theme (#138). Database only.
    ("themes.rotate_cron", THEMES_ROTATE_JOB_ID, _queued("themes.rotate")),
)


def _register_settings_driven_jobs(scheduler: AsyncIOScheduler, app) -> None:
    """Add, move or remove each job in `_SETTINGS_JOBS` to match its setting.

    The jobs worker and the request-landings poll are not here: their cadence is not a setting, and a
    rebuild must not re-add them.
    """
    for key, job_id, build_task in _SETTINGS_JOBS:
        cron = effective_cron(app, key)
        if cron:
            scheduler.add_job(build_task(app), crontab_trigger(cron), id=job_id, name=job_id, replace_existing=True)
        elif scheduler.get_job(job_id):
            scheduler.remove_job(job_id)  # left from before the owner cleared the box


def _register_request_landings(scheduler: AsyncIOScheduler, app) -> None:
    """Poll Overseerr for requests that just landed and start a requests-row run for them (#191).

    Every 5 minutes, fixed: it follows no setting (the per-row switch is the only control), so it is registered
    once in `build_scheduler` and a rebuild leaves it alone. The poll only reads; `tick` decides whether a run
    is owed. A failed tick is logged and not retried, because the next tick is the retry. `max_instances=1`
    keeps a slow tick from overlapping the next.
    """

    async def fire() -> None:
        # Imported here: `request_landings` imports this module for `crontab_trigger`.
        from shortlist.server.services import request_landings

        try:
            await request_landings.tick(app)
        except Exception:
            logger.exception("request-landings poll failed; the next tick will try again")

    scheduler.add_job(
        fire, crontab_trigger("*/5 * * * *"), id=REQUEST_LANDINGS_JOB_ID, replace_existing=True, max_instances=1
    )


def _register_jobs_worker(scheduler: AsyncIOScheduler, app) -> None:
    """Drain the durable job queue on a short interval, and sweep abandoned jobs on a long one.

    APScheduler is the TRIGGER only — durability lives in the `jobs` table, exactly as it already
    does for `runs`. That is why no second process or broker is needed: the worker is a coroutine on
    this loop, and anything it was mid-way through when the process died is requeued by the sweep.

    `max_instances=1` matters: without it a slow drain would overlap itself and two workers would
    race for the same job.
    """
    from shortlist.server.services import jobs

    async def drain():
        try:
            await jobs.run_pending(app.state)
        except Exception:
            logger.exception("job worker tick failed")  # never let a bad tick kill the scheduler

    async def sweep():
        try:
            jobs.recover_stale(app.state.sessions)
        except Exception:
            logger.exception("job sweep failed")

    # 60s, not 10s: every path that queues a job also drains it inline, so this tick only catches
    # work queued while something else held the lock, or retries after a backoff. Ten seconds bought
    # nothing and cost a pair of scheduler log lines every ten seconds, all day.
    scheduler.add_job(drain, "interval", seconds=60, id=JOBS_DRAIN_JOB_ID, max_instances=1, replace_existing=True)
    scheduler.add_job(sweep, "interval", minutes=5, id=JOBS_SWEEP_JOB_ID, max_instances=1, replace_existing=True)


def _job_label(job_id: str) -> str | None:
    """The Jobs page's name for a scheduler id, or None for a timer it does not list."""
    from shortlist.server.services.jobs import CATALOG

    return next((entry.label for entry in CATALOG if entry.schedule_job_id == job_id), None)


def _write_off_loop(write: Callable[..., None], *args: object) -> None:
    """Call a blocking audit writer without stalling the event loop, when one is running.

    A missed or failed start often means the loop is congested or the database is locked; a commit waiting
    out another writer's lock on the loop would stall it for up to the busy timeout. The writer logs its own
    failure, so the future is never left holding an unretrieved exception.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        write(*args)  # no loop to stall (a synchronous dispatch)
        return
    loop.run_in_executor(None, write, *args)


def _write_start_failure(app, fields: dict[str, object]) -> None:
    try:
        from shortlist.server.services.audit import write_audit

        # Warning, not error: the bell has its own item for this, and would count an error twice.
        write_audit(app.state, SCHEDULE_FAILED_SCOPE, "warning", **fields)
    except Exception:
        logger.exception("could not record that scheduled job {} failed to start", fields["job"])


def _record_start_failure(app, job_id: str, name: str | None) -> None:
    """Record that a timer fired and its run or job could not be started, the way a miss is recorded."""
    if getattr(app.state, "shutting_down", False):
        return  # refusing new work at shutdown is not a fault
    fields: dict[str, object] = {"job": job_id, "scheduled_for": datetime.now(UTC).isoformat()}
    if name:
        fields["name"] = name
    _write_off_loop(_write_start_failure, app, fields)


def _record_errored_runs(app):
    """A listener for a timer whose own code raised before it could put its work on the queue."""

    def listener(event: JobExecutionEvent) -> None:
        if event.job_id not in _UNRECORDED_MISSES:
            _record_start_failure(app, event.job_id, _job_label(event.job_id))

    return listener


def _record_missed_runs(app):
    """A listener that writes one audit event for each scheduled job APScheduler skipped as too late.

    APScheduler drops a job that starts more than `misfire_grace_time` late and says so only in a log
    line — the whole 2026-09-29 nightly row run went that way, and the owner learned of it from a log
    audit. It calls this on the event-loop thread, so the audit commit runs on the default executor. It
    swallows anything the listener raises, but the guards here are ours so the reason lands in our log.
    """

    def write(job_id: str, fields: dict[str, object]) -> None:
        try:
            from shortlist.server.services.audit import write_audit

            # Warning, not error: `_recent_service_errors` counts error events, which would alert twice.
            write_audit(app.state, SCHEDULE_MISSED_SCOPE, "warning", **fields)
        except Exception:
            logger.exception("could not record that scheduled job {} was skipped", job_id)

        try:
            from shortlist.server.services.notify import enqueue_job_skipped

            enqueue_job_skipped(
                app.state.sessions, job_id, str(fields.get("name") or job_id), str(fields["scheduled_for"])
            )
        except Exception:
            logger.exception("could not queue the webhook alert for skipped scheduled job {}", job_id)

    def listener(event: JobExecutionEvent) -> None:
        if event.job_id in _UNRECORDED_MISSES:
            return
        try:
            due = event.scheduled_run_time
            fields: dict[str, object] = {"job": event.job_id}
            name = _job_label(event.job_id)
            if name:
                fields["name"] = name
            fields["scheduled_for"] = due.astimezone(UTC).isoformat()
            # Measured at dispatch, moments after APScheduler's own lateness check: a skipped job never ran.
            fields["late_by_s"] = round((datetime.now(UTC) - due).total_seconds())
            _write_off_loop(write, event.job_id, fields)
        except Exception:
            logger.exception("could not record that scheduled job {} was skipped", event.job_id)

    return listener


def _describe_schedule(scheduler: AsyncIOScheduler, row_groups: int) -> str:
    """What is scheduled, read off the scheduler so the log cannot drift from it."""
    fixed = sorted(job.id for job in scheduler.get_jobs() if not job.id.startswith(_JOB_PREFIX))
    return f"{row_groups} row cron group(s) + {' + '.join(fixed)}"


def build_scheduler(app) -> AsyncIOScheduler:
    # The one-second default skips nightly runs after even a brief event-loop delay.
    scheduler = AsyncIOScheduler(job_defaults={"misfire_grace_time": 30})
    # Here and never in `rebuild_schedule`: a rebuild re-adds jobs to this same scheduler, whose listeners
    # persist, so registering there would record every miss once per rebuild.
    scheduler.add_listener(_record_missed_runs(app), EVENT_JOB_MISSED)
    scheduler.add_listener(_record_errored_runs(app), EVENT_JOB_ERROR)
    groups = schedule_groups(app)
    _register(scheduler, app, groups)
    _register_settings_driven_jobs(scheduler, app)
    _register_jobs_worker(scheduler, app)
    _register_request_landings(scheduler, app)
    logger.info("scheduled {}", _describe_schedule(scheduler, len(groups)))
    return scheduler


def rebuild_schedule(app) -> None:
    """Re-derive every scheduled job from the DB. Call after any row's schedule or sync cron
    changes so the live scheduler matches the settings exactly."""
    scheduler = getattr(app.state, "scheduler", None)
    if scheduler is None:  # a test app started without background services
        return
    groups = schedule_groups(app)
    wanted = {_job_id(cron) for cron in groups}
    for job in scheduler.get_jobs():
        if job.id.startswith(_JOB_PREFIX) and job.id not in wanted:
            job.remove()  # a cron that no longer has any row
    _register(scheduler, app, groups)
    _register_settings_driven_jobs(scheduler, app)
    logger.info("rebuilt schedule: {}", _describe_schedule(scheduler, len(groups)))
