"""Durable background jobs — the queue for maintenance work that must not be lost.

A maintenance action (disable cleanup, row reconciles, share-filter writes) has to leave a record, be
retried, and show its failure: a user disabled during a Plex outage would otherwise keep their rows for
ever, because no later run revisits a disabled user.

**Why a table and not a library.** Celery/RQ/arq/dramatiq/procrastinate all need Redis or Postgres,
which is a deployment regression for a single-container self-hosted app. Huey is the only brokerless
contender and its own documentation says it "does not guarantee at-least-once delivery... does not do acknowledgement of
completed tasks" — a task popped when the process dies is LOST, which is the exact failure this
exists to prevent. It also needs a second OS process. Meanwhile ``scheduler.py`` already states the
pattern this extends: *"the runs table is the durable queue."*

Runs deliberately do NOT live here. A run is a long, user-facing operation with its own page, live
progress, per-user results and a cancel button; a job is a short mechanical fix-up. What they share
is that neither may write to Plex while the other is (see ``_plex_busy``).

Every handler MUST be idempotent: a job interrupted mid-flight is requeued and replayed on the next
boot, and there is no way to know how far it got.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import weakref
from collections.abc import Callable, Coroutine, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from loguru import logger
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.delivery import FREED_NAME_HELPER_KEY
from shortlist.engine.marker import row_marker
from shortlist.engine.models import LABEL_PREFIX
from shortlist.server.db.models import Job, WatchStateSnapshot, iso_utc
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services.audit import add_audit, audit_restored_restrictions, write_audit
from shortlist.server.services.plex_reachability import log_failure
from shortlist.server.services.task_drain import finish_tasks
from shortlist.server.settings_store import DetachedSettings, SettingsStore

if TYPE_CHECKING:
    from shortlist.engine.models import UserProfile
    from shortlist.server.services.run_persistence import WriteRecorder

# A job still marked `running` this long after it started is presumed dead — its process is gone.
# Generous on purpose: a real sync check on a large server legitimately takes minutes, and requeuing
# a job that is merely slow means running it twice.
STALE_AFTER = timedelta(minutes=30)

# Backoff between attempts, indexed by attempt number. A Plex/plex.tv outage is usually minutes, so
# the tail is deliberately long rather than hammering a server that is already unhappy.
_BACKOFF_S = (30, 300, 900)

# `notify.send` is the exception, because it reaches a THIRD PARTY. Plex is on the same LAN and comes
# back in minutes; Discord, Slack or a home-automation box can be unreachable for hours, and the
# shared schedule at the default 3 attempts gives up after 5.5 minutes — long before the channel is
# back, on the one job whose entire purpose is to reach somebody. This spans ~4.6 hours instead. When
# it finally does give up, the `failed` state raises the existing `_failed_jobs` alert in the bell, so
# the news is not lost — it falls back to the channel that cannot be broken by the thing that broke.
#
# The `+ 1` is not padding. A job waits between attempts, so N waits need N+1 attempts: `_finish`
# retires the job the moment `attempts == max_attempts`, and `_claim` charges wait `schedule[n-1]`
# before attempt n. Sized as `len(...)` the last and longest entry is never reached, which quietly
# made this 1.6 hours while every comment and the Jobs page description said 4.6.
NOTIFY_BACKOFF_S = (60, 300, 1800, 3600, 10800)
NOTIFY_ATTEMPTS = len(NOTIFY_BACKOFF_S) + 1

Handler = Callable[[object, dict], dict]  # (app.state, payload) -> result

_HANDLERS: dict[str, Handler] = {}


@dataclass(frozen=True)
class JobKind:
    """What a job kind IS, for the Jobs page — the catalogue an operator browses.

    Kept here rather than in the SPA so the labels, the descriptions and (critically) the `manual`
    allow-list have one definition. A kind the UI can name but the API refuses to run, or vice
    versa, is exactly the drift this avoids.
    """

    kind: str
    label: str
    description: str
    manual: bool  # may the UI trigger it from a button?
    # Does this kind WRITE to Plex or plex.tv? The load-bearing flag on this dataclass.
    #
    # Share-filter writes are read-modify-write MERGES (plex-safety rule 3): two of them running at
    # once both read the same "before" and the second silently drops the first's excludes — the bug
    # class the mutation audit in jobs-and-runs-design.md tracks. Writers therefore take an exclusive lock
    # that engine runs also hold; read-only kinds run concurrently up to `jobs.max_parallel_readonly`.
    #
    # Every kind must declare this deliberately. A test asserts the catalogue is exhaustive, so
    # adding a kind without thinking about it fails CI rather than silently defaulting to "safe".
    writes_plex: bool = True
    schedule_job_id: str | None = None  # APScheduler id, when this kind runs on a timer
    # The settings key holding this kind's cron, so the Schedule view can edit it without a
    # hard-coded map from kind to key. Blank when the kind has no schedule at all.
    schedule_setting: str = ""
    # Can the schedule be switched off (a blank cron means off, not "use the default")? Must agree with
    # `scheduler._OFF_ABLE`, which is what acts on it.
    schedule_optional: bool = False
    # Does the handler honour `{"dry_run": true}` and change nothing? `POST /api/system/jobs` refuses a dry
    # run of a kind without it, so only the manual kinds need to set it.
    supports_dry_run: bool = False
    trigger: str = ""  # what causes it, for the kinds no button can start
    # Runs as a step of `assistant.converge` and is no longer queued on its own, so the catalogue lists it only
    # while the history still holds jobs of it (they need its label, and a failed one its card).
    step_only: bool = False
    # Queued so often that a SUCCESSFUL one carries no news. Measured on a 46-user server: 165
    # `watch.reconcile` in 24 hours, 84% of every job queued — enough to own all five slots of the
    # header's "Recent" list permanently, so a privacy sync or a nightly run was never visible
    # there, and to pop a success toast every nine minutes for something nobody asked for.
    #
    # Suppresses nothing on its own: it only makes a kind eligible for `exclude_routine` on
    # `GET /jobs`, which the header's activity poll passes and the Jobs page does not. A FAILURE is
    # never routine and is never dropped — a reconcile that fails is the only thing that would say a
    # partial watch went uncredited.
    routine: bool = False
    # This kind's own retry schedule, when the shared `_BACKOFF_S` is wrong for it. Empty means the
    # shared one. Per-kind because how long to keep trying is a property of what is being called, not
    # of the queue: see `NOTIFY_BACKOFF_S`.
    backoff_s: tuple[int, ...] = ()
    # A kind whose every run redoes the whole job, so a later success means an earlier failure is repaired
    # and no longer worth an error card. Not true of per-target kinds (a cleanup for one person).
    later_success_clears_failure: bool = False


# Every registered kind, in the order the Jobs page shows them. `manual` is a deliberate allow-list,
# NOT `_HANDLERS.keys()`: `user.cleanup` takes a slug and DELETES that person's rows, so it must never
# be runnable from a generic button. A `manual` kind is a converge-to-desired-state pass that is safe to
# press at any time.
CATALOG: tuple[JobKind, ...] = (
    JobKind(
        kind="sync.users",
        label="Sync people from Plex",
        description=(
            "Asks plex.tv who has access to your server and updates Shortlist's list of people to "
            "match. Someone new is added, and the share filter that hides other people's rows from them "
            "is written immediately. Someone who no longer has access is switched off and their rows "
            "are taken off Plex. Display names are refreshed from Tautulli if you have it connected, "
            "and a row on Plex under somebody's old name is renamed to match."
            "\n\nRuns at 04:47 by default. If half the people you share with seem to vanish at once, "
            "nobody is switched off and the sync records why it stopped. That is almost always a bad "
            "reply from plex.tv."
        ),
        manual=True,
        # A WRITER, despite the name. The handler calls `rename_after_nickname` inline, which renames
        # Shortlist collections on the PMS when someone's display name has drifted. Marking it
        # read-only let that rename land in the middle of a run — and the run matches collections by
        # rendered TITLE, so a rename mid-converge can make a live collection look orphaned (converge
        # deletes orphans) or make delivery build a second collection beside the renamed one.
        writes_plex=True,
        schedule_job_id="user-sync",
        schedule_setting="sync.users_cron",
    ),
    JobKind(
        kind="sync.history",
        label="Sync watch history",
        description=(
            "Reads what each person has watched from your Plex server. Recommendations and the "
            "dashboard's numbers are built from it. Nothing on Plex changes and nobody's rows move."
            "\n\nRuns at 04:17 by default and reads every watched title each time, because reading "
            "only recent changes misses series you marked as watched by hand. If Plex returns only "
            "part of a library, Shortlist adds what it found and removes nothing. A title you un-mark in "
            "Plex is cleared on the next sync. A library you remove from the server is cleared later, weekly "
            "by default."
        ),
        manual=True,
        writes_plex=False,  # "Nothing on Plex changes", as the description says
        schedule_job_id="watch-sync",
        schedule_setting="sync.watch_cron",
        # Every pass reads everything again, so the next clean one is the retry of a failed one.
        later_success_clears_failure=True,
    ),
    JobKind(
        kind="sync.check",
        label="Check and fix rows on Plex",
        description=(
            "Checks every collection Shortlist has put on your Plex server and fixes the ones in the "
            "wrong place: someone else's row on your own Home screen, a paused person's row that never "
            "came down, or rows that drifted to the bottom of a library's Recommended shelf. Run "
            "shows what it would change without touching anything. Fix makes those changes."
            "\n\nFix can also delete a collection, which you cannot undo. A collection labelled for "
            "somebody Shortlist no longer knows about can't be hidden from anyone, so removing it is "
            "the only way to clear it from your Collections tab. The nightly pass takes such a "
            "collection off the shelves and reports it. Only Fix deletes it."
            "\n\nRows fall out of step when a run doesn't finish, when the container restarts "
            "mid-write, or when someone is paused or disabled while their row is live."
            "\n\nRuns nightly at 05:45 by default, after the rows build and the privacy sync. Because "
            "it writes corrections to Plex unattended, you can switch it off completely: open this "
            "job and choose Off under Frequency. Run still works."
        ),
        manual=True,
        supports_dry_run=True,
        schedule_job_id="sync-check",
        schedule_setting="sync.check_cron",
        schedule_optional=True,
    ),
    JobKind(
        kind="privacy.sync",
        label="Privacy sync",
        description=(
            "Updates the share filter on every Plex account you share with. The filter keeps other "
            "people's rows out of sight: each account is told to ignore the label Shortlist puts on "
            "everybody else's collections."
            "\n\nIt builds no rows and does not move rows on the Recommended shelf. It removes rows that Plex "
            "cannot hide, and takes rows off the Home screen that should not be there. For an account you told "
            "Shortlist to leave their sharing alone, it takes Shortlist's entries out of that account's filter."
            "\n\nRuns every 30 minutes by default. It reads the list of accounts from Plex each time, "
            "so someone you have just shared with stops seeing other people's rows within half an hour. "
            "A pass that changes nothing is not listed under Recent."
        ),
        manual=True,
        supports_dry_run=True,
        schedule_job_id="privacy-sync",
        schedule_setting="privacy.sync_cron",
        # A full pass from scratch, so the next clean one is the retry of a failed one. Every 30 minutes, a
        # short plex.tv outage would otherwise leave a failure card nothing can clear.
        later_success_clears_failure=True,
        trigger=(
            "Also runs when who should see what changes: someone is switched on or off, a row's "
            "audience changes, or a new account appears on your server."
        ),
    ),
    JobKind(
        kind="backup.take",
        label="Back up the database",
        description=(
            "Copies Shortlist's database (your rows, settings, people and history) to /config/backups, "
            "where you can restore it from below. The oldest copies are deleted once there are more "
            "than the number you keep (10 by default). Nothing on Plex is touched."
            "\n\nRuns at 03:00 by default."
        ),
        manual=True,
        writes_plex=False,  # local filesystem only
        schedule_job_id="db-backup",
        schedule_setting="backup.cron",
        # Each backup is a whole copy, so the next good one is the retry of a failed one.
        later_success_clears_failure=True,
    ),
    JobKind(
        kind="watch.reconcile",
        label="Credit a finished playback",
        description=(
            "Works out what someone just watched from their row when they stop playing. It reads "
            "nothing from Plex and changes nothing there."
            "\n\nPlex only records finished titles, so a pick someone starts and gives up on leaves no "
            "trace in its history. This job saves that partial watch so it shows on your dashboard "
            "straight away."
            "\n\nQueued when a playback session ends. There is nothing to schedule or run by hand."
        ),
        manual=False,
        writes_plex=False,  # local database only
        routine=True,  # one per playback stop; see JobKind.routine
        trigger=(
            "Runs when a playback session ends. If it never runs (Shortlist restarted mid-playback, "
            "say), nothing is lost: the nightly watch-history sync reaches the same result."
        ),
    ),
    JobKind(
        kind="maintenance.prune",
        label="Clear out old records",
        description=(
            "Deletes Shortlist's old records so the database doesn't grow without limit: run history "
            "older than the “Runs kept” limit in Settings → System (three months by default), and "
            "expired saved lookups from TMDB and your libraries. It also deletes play history (the plays and "
            "playback sessions recorded for every account) older than six months, or the “Runs kept” limit "
            "if that is longer. Finished background jobs are cleared on the “Runs kept” limit, keeping the "
            "newest of each kind. Cached posters nothing has used lately are dropped too (30 days for text "
            "posters, 400 for AI ones); images you uploaded are kept. AI row themes people moved on from are "
            "deleted too, keeping each person's last six. Nothing on Plex changes."
            "\n\nIt never deletes the figures on your dashboard or the record of which collection "
            "belongs to whom. It also trims the change log to the “Change log kept” limit in the same "
            "place. That limit is Forever by default, so nothing there is deleted until you choose one."
            "\n\nRuns nightly at 06:15 by default, after everything else has finished writing."
        ),
        manual=True,
        writes_plex=False,  # local database only
        # Queued by the run service the moment a run's results are safely persisted. Running it
        # INSIDE that persist's transaction would let a failed bulk delete take the whole persist with
        # it — discarding the record of a run that had already written to Plex.
        schedule_job_id="maintenance-prune",
        schedule_setting="maintenance.prune_cron",
        trigger=(
            "Also runs after every row build. The timer covers servers whose rows have no schedule "
            "or are paused in Settings → System → Run speed, which have no builds to trigger it."
        ),
    ),
    JobKind(
        kind="themes.rotate",
        label="Pick new row themes",
        description=(
            "For every AI row set to Explore, gives each person a new theme when their current one has "
            "run its course, and writes the following theme a day early so you can look at it and change "
            "it. It asks your AI provider for a theme only when one is needed, and the tokens are counted "
            "against that row."
            "\n\nIt also tops up an AI row's list once: when someone has watched most of the titles the AI "
            "named and their row has started filling with tag and genre matches, it asks the AI for about "
            "40 more titles for that theme and adds them. A theme is topped up once, ever; if the AI "
            "doesn't answer, the next pass tries again."
            "\n\nIt changes nothing on Plex. A row picks up its new theme the next time the row itself "
            "builds. If something goes wrong (the AI is paused or unreachable, TMDB has no key) the "
            "person keeps the theme they have, the problem is listed under Activity, Errors, and the next "
            "pass tries again."
            "\n\nRuns once a day by default. How often a theme changes is set on each row, not here."
        ),
        manual=True,
        supports_dry_run=True,
        writes_plex=False,  # reads the libraries to see what the server holds; writes only Shortlist's database
        schedule_job_id="themes-rotate",
        schedule_setting="themes.rotate_cron",
        schedule_optional=True,
    ),
    JobKind(
        kind="user.cleanup",
        label="Remove a disabled person's rows",
        description=(
            "Deletes the Plex collections belonging to somebody who has been switched off, so their "
            "row stops sitting in your Collections tab. What Shortlist knows about them stays, so "
            "switching them back on builds their row again on the next run."
        ),
        manual=False,
        trigger=(
            "Queued when you switch somebody off, and when a people sync notices somebody no longer "
            "has access to your server."
        ),
    ),
    JobKind(
        kind="user.hide",
        label="Hide a paused person's rows",
        description=(
            "Takes a paused person's rows off every Plex shelf without deleting anything. The "
            "collection stays where it is, so un-pausing puts the same row straight back without a "
            "rebuild."
        ),
        manual=False,
        step_only=True,
        trigger="Queued when you pause somebody.",
    ),
    JobKind(
        kind="rows.visibility",
        label="Show and hide rows for today",
        description=(
            "Puts each row on the Plex shelves its day schedule and seasons ask for. A row on its day "
            "off is hidden and keeps its titles, so it comes back without a rebuild. A "
            "row between seasons is hidden the same way, and its next season is built fresh the night "
            "before it opens. Everybody's share filters are updated before anything is shown. If that "
            "fails, nothing appears."
        ),
        manual=True,
        supports_dry_run=True,
        schedule_job_id="rows-visibility",
        schedule_setting="rows.visibility_cron",
        trigger="Runs at midnight, and whenever you change which days or seasons a row appears in.",
    ),
    JobKind(
        kind="user.restore",
        label="Put an un-paused person's rows back",
        description=(
            "Puts an un-paused person's rows back on the shelves that pausing took them off. "
            "Everybody else's share filters are updated first. If that fails, nothing is put back, so "
            "a row never reappears before the filters that hide it from other people."
        ),
        manual=False,
        step_only=True,
        trigger="Queued when you un-pause somebody.",
    ),
    JobKind(
        kind="run.promote",
        label="Show rows a restart left hidden",
        description=(
            "Puts rows on Home that a run had built when Shortlist restarted. Everybody's share filters are "
            "updated first. If that fails, nothing is shown."
        ),
        manual=False,
        trigger="Queued when Shortlist starts after a run that was cut short before its rows were shown.",
    ),
    JobKind(
        kind="watching_account.transfer",
        label="Copy your watch history to your watching account",
        description=(
            "Makes your watching account's watch history match yours: the same films and episodes "
            "ticked off, and anything you are part-way through at the same point in Continue Watching. "
            "Anything watched on that account that you have not watched is un-ticked. Your own account "
            "is never written to."
            "\n\nOn a large library this is several thousand writes to Plex, so it runs in the "
            "background. The account's state is saved before the first write, so it can be put back "
            "exactly."
        ),
        manual=False,
        # A writer, and the only one here that can REMOVE watch history. It takes the exclusive Plex
        # lock like every other writer: a run converging collections while this rewrites thousands of
        # watch flags is exactly the overlap that lock exists for.
        writes_plex=True,
        trigger="Queued from the watching-account page when you copy your history across.",
    ),
    JobKind(
        kind="watching_account.undo",
        label="Undo a watch-history copy",
        description=(
            "Puts a watching account back exactly as it was before the copy, including rewatch counts "
            "and part-watched positions. It restores from the snapshot the copy took."
        ),
        manual=False,
        writes_plex=True,
        trigger="Queued when you press Undo after copying a watch history across.",
    ),
    JobKind(
        kind="row.reconcile",
        label="Remove a row's collections from Plex",
        description=(
            "Takes a row's collections off Plex once they should no longer be there: the row was "
            "deleted or switched off, somebody was dropped from its audience, or it stopped covering a "
            "library it had built in. It only removes collections."
        ),
        manual=False,
        step_only=True,
        trigger=(
            "Queued when you delete a row, switch one off, change how it is built, narrow who gets "
            "it, or drop one of its libraries."
        ),
    ),
    JobKind(
        kind="assistant.run",
        label="Dispatch an approved assistant run",
        description="Starts one approved assistant run. A run with an unknown outcome is not retried.",
        manual=False,
        writes_plex=False,
        trigger="Queued when an assistant run is approved.",
    ),
    JobKind(
        kind="assistant.request_send",
        label="Send approved acquisition requests",
        description=(
            "Sends approved titles to the configured request destination once. "
            "A request with an unknown outcome is never sent again."
        ),
        manual=False,
        writes_plex=False,
        trigger="Queued when an assistant request send is approved.",
    ),
    JobKind(
        kind="assistant.converge",
        label="Apply a change to Plex",
        description=(
            "Applies what a saved change owes Plex, one step at a time. A retry resumes at the first unfinished step."
        ),
        manual=False,
        writes_plex=True,
        trigger="Queued when you save a change that needs work on Plex, or approve one an assistant proposed.",
    ),
    JobKind(
        kind="notify.send",
        label="Send an alert to your webhook",
        description=(
            "Posts one of Shortlist's alerts to the webhook address you saved in Settings. It sends "
            "the events you ticked there and never names anybody."
            "\n\nIt keeps trying for about four and a half hours. If it still cannot get through, it "
            "gives up and the bell shows a failed job."
        ),
        # Not manual: the payload IS the message, so a generic "run it" button would send an empty one.
        manual=False,
        writes_plex=False,  # an HTTP POST to the owner's own webhook; nothing on Plex is touched
        trigger="Queued for each event you ticked in Settings → Notifications, and when you press Send a test.",
        backoff_s=NOTIFY_BACKOFF_S,
    ),
)

BY_KIND: dict[str, JobKind] = {k.kind: k for k in CATALOG}

# Kinds the UI may trigger by hand.
KINDS = tuple(k.kind for k in CATALOG if k.manual)


class JobPostponed(Exception):
    """A handler could not do its work yet. The job goes back on the queue without spending an attempt."""


def handler(kind: str) -> Callable[[Handler], Handler]:
    """Register the function that performs `kind`. It must be idempotent (see module docstring)."""

    def register(fn: Handler) -> Handler:
        _HANDLERS[kind] = fn
        return fn

    return register


async def run_handler_inline(state, kind: str, payload: dict) -> dict:
    """Run a registered primitive inside an already locked convergence job.

    This deliberately does not enqueue or acquire the writer lock again.  Only
    trusted server code can construct convergence steps, and the convergence
    schema rejects ``assistant.converge`` itself.
    """
    if kind == "assistant.converge":
        raise ValueError("a convergence job cannot contain another convergence job")
    fn = _HANDLERS.get(kind)
    if fn is None:
        raise ValueError(f"unknown job kind {kind!r}")
    if inspect.iscoroutinefunction(fn):
        return await fn(state, payload)
    return await asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, state, payload))


def enqueue_in_session(
    session: Session,
    kind: str,
    payload: dict | None = None,
    *,
    max_attempts: int = 3,
    operation_id: str | None = None,
    effect_key: str | None = None,
) -> Job:
    """Add owed work to the caller's transaction, without committing or starting execution."""
    if kind not in _HANDLERS:
        raise ValueError(f"unknown job kind {kind!r}; known: {sorted(_HANDLERS)}")
    if (operation_id is None) != (effect_key is None):
        raise ValueError("operation_id and effect_key must be supplied together")
    job = Job(
        kind=kind,
        payload=payload or {},
        max_attempts=max_attempts,
        operation_id=operation_id,
        effect_key=effect_key,
    )
    session.add(job)
    session.flush()
    return job


def enqueue(sessions, kind: str, payload: dict | None = None, *, max_attempts: int = 3) -> int:
    """Queue a job and return its id. Cheap and synchronous — safe to call from a request handler."""
    with sessions() as session:
        job = enqueue_in_session(session, kind, payload, max_attempts=max_attempts)
        session.commit()
        logger.debug("queued job {} ({})", job.id, kind)
        return job.id


async def drain_now(state, reason: str) -> None:
    """Run whatever is queued, right now, without letting a failure reach the request.

    The queue is the SAFETY NET, not a delay: an operator who just changed something should see it
    take effect, and only when that is impossible (Plex down, a run mid-write) does the work fall back
    to the worker's retry-with-backoff. Nothing is lost either way — the jobs stay queued.
    """
    try:
        await run_pending(state)
    except Exception as e:
        # Named loudly: until these succeed the excludes are stale, which is the leak direction.
        logger.warning(
            "{}: queued work could not run now ({}: {}) — retrying", reason, type(e).__name__, redact(str(e))
        )


#: How many read-only jobs may run at once. Dial to 1 if a PMS complains about the concurrency.
DEFAULT_MAX_PARALLEL_READONLY = 3


@dataclass
class _DrainLifecycle:
    """What this app's drains share."""

    tasks: set[asyncio.Task] = field(default_factory=set)
    closing: bool = False
    # Set by a full drain that left the writers queued because another drain was running its own. That one starts
    # another pass when its writers are done; otherwise the job would wait for the next tick.
    writers_left: bool = False
    #: The loop the three below belong to (see `_WRITER_LOCKS`).
    loop: asyncio.AbstractEventLoop | None = None
    #: Held while claiming, never while a job runs.
    claiming: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: Held by the one drain that is running writers.
    writing: asyncio.Lock = field(default_factory=asyncio.Lock)
    #: The read-only jobs' slots, shared by every drain, and how many it was made with.
    readers: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(DEFAULT_MAX_PARALLEL_READONLY))
    reader_slots: int = DEFAULT_MAX_PARALLEL_READONLY

    def on_this_loop(self) -> None:
        """Fresh locks and slots for a new event loop."""
        loop = asyncio.get_running_loop()
        if self.loop is not loop:
            self.loop = loop
            self.claiming, self.writing = asyncio.Lock(), asyncio.Lock()
            self.readers = asyncio.Semaphore(self.reader_slots)

    def reader_limit(self, slots: int) -> asyncio.Semaphore:
        """The shared slots, remade when the setting has changed. Jobs already waiting keep the old ones."""
        if slots != self.reader_slots:
            self.reader_slots, self.readers = slots, asyncio.Semaphore(slots)
        return self.readers


def _drain_lifecycle(state) -> _DrainLifecycle:
    lifecycle = getattr(state, "_job_drain_lifecycle", None)
    if not isinstance(lifecycle, _DrainLifecycle):
        lifecycle = _DrainLifecycle()
        state._job_drain_lifecycle = lifecycle
    return lifecycle


def _track_drain(lifecycle: _DrainLifecycle, task: asyncio.Task) -> None:
    lifecycle.tasks.add(task)

    def finished(task: asyncio.Task) -> None:
        lifecycle.tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.warning("job drain failed ({}: {})", type(error).__name__, redact(str(error)))

    task.add_done_callback(finished)


def start_background(state) -> None:
    """Open job admission for a new application lifespan."""
    lifecycle = _drain_lifecycle(state)
    if lifecycle.tasks:
        raise RuntimeError("Cannot restart job drains while the previous lifespan still has active jobs")
    lifecycle.closing = False


async def shutdown_background(state) -> None:
    """Finish this app's started jobs before its database pool is closed.

    Stop admitting drains; work still queued remains durable for the next startup. Cancelling an
    executor's await does not stop its thread, so in-flight drains must finish, not be cancelled.
    """
    lifecycle = _drain_lifecycle(state)
    lifecycle.closing = True
    # A cancelled shutdown still waits: the pool and writer locks must outlive the executor work.
    await finish_tasks(lifecycle.tasks)


def drain_in_background(state, reason: str) -> None:
    """Run the queue now, without making the caller wait for it.

    For a mutation whose Plex work is a per-user walk: the DB change is done, and that is what the
    response reports. `drain_now` AWAITS every job it dispatches, so calling it from a handler holds
    the request open for the full sync/cleanup — seconds to minutes — while the page sits on a
    spinner and the toast that says "started" cannot appear until the thing has already finished.

    Nothing is lost by not waiting: the jobs are committed rows, the worker retries them with
    backoff, and they are visible in the header's activity popover while they run.
    """
    lifecycle = _drain_lifecycle(state)
    if lifecycle.closing:
        return
    _track_drain(lifecycle, asyncio.create_task(drain_now(state, reason)))


@dataclass(frozen=True)
class JobReport:
    """A job's row as `run_now` left it.

    A `queued` status with no error means it is waiting behind a run or another drain. With an error, that
    attempt failed and the worker will try again; `failed` means it will not.
    """

    id: int
    kind: str
    status: str
    detail: str
    error: str | None
    result: dict


async def run_now(state, kind: str, payload: dict | None = None, *, background: bool = False) -> JobReport:
    """Queue a job, run the queue, and report what became of that job.

    Never raises for the job's own failure: what a caller's response does with `error` differs (an HTTP error
    on one route, part of the body on another).

    Args:
        state: The application state.
        kind: A registered job kind.
        payload: The job's payload.
        background: Start the drain and report at once, without waiting for the job.

    Returns:
        The job's row. Its `error` is already redacted.
    """
    job_id = await asyncio.to_thread(enqueue, state.sessions, kind, payload)
    reason = f"{kind} was started by hand"
    if background:
        drain_in_background(state, reason)
    else:
        await drain_now(state, reason)
    with state.sessions() as session:
        job = session.get(Job, job_id)
        return JobReport(job.id, job.kind, job.status, job.detail, job.error, dict(job.result or {}))


async def queue_privacy_sync(state, reason: str) -> None:
    """Queue a share-filter pass because `reason` left a filter write owed, and drain it now.

    The one entry point for "something changed and somebody's `label!=` excludes are now wrong". The
    `privacy.sync` handler builds, creates and promotes nothing, which is what makes it safe to fire
    straight from a mutation handler. Its docstring records the one case where it widens what an account
    sees.
    """
    enqueue(state.sessions, "privacy.sync", {"reason": reason})
    await drain_now(state, reason)


@dataclass
class _Claims:
    """The jobs of one database that this process has claimed and not yet closed or put back."""

    held: set[int] = field(default_factory=set)
    #: Claimed here, then neither closed nor put back because the database would not take the write.
    #: Nothing is running them, so the sweep reclaims them whatever their age.
    stranded: set[int] = field(default_factory=set)


_CLAIMS: weakref.WeakKeyDictionary[object, _Claims] = weakref.WeakKeyDictionary()


def _claims(sessions) -> _Claims:
    return _CLAIMS.setdefault(sessions, _Claims())


def _let_go(sessions, job_id: int) -> None:
    claims = _claims(sessions)
    claims.held.discard(job_id)
    claims.stranded.discard(job_id)


def _strand(sessions, job_id: int) -> None:
    claims = _claims(sessions)
    claims.stranded.add(job_id)
    claims.held.discard(job_id)


def recover_stale(sessions, *, boot: bool = False) -> int:
    """Requeue jobs whose worker died — at boot, and periodically for a mid-flight process kill.

    This is the whole point of the table. Handlers are idempotent, so replaying is safe and losing
    the work is not.

    ``boot=True`` skips the age test. At startup NOTHING is running in this process, so every row
    still marked `running` is definitionally abandoned — making a container restart wait out
    ``STALE_AFTER`` before retrying a cleanup would be 30 minutes of doing nothing for no reason.
    The periodic sweep never touches a job this process holds, however long it has run.

    A job that was started and has already gone past its limit is failed instead: it is stopping the
    process, and requeuing it again would loop for ever. One pass beyond the limit is allowed, which
    the one-attempt assistant jobs need to find out whether their write went through.

    Returns:
        How many jobs went back on the queue.
    """
    now = datetime.now(UTC)
    claims = _claims(sessions)
    # Read before the rows: a job closed while we look was held at this point.
    held = set() if boot else set(claims.held)
    exhausted: list[int] = []
    requeued: list[int] = []
    with sessions() as session:
        for job in session.query(Job).filter(Job.status == "running").all():
            if job.id in held:
                continue
            started = job.started_at
            # `started_at is None` means claimed but not yet started. Outside boot, only a job this
            # process has given up on is safe to take from that state.
            if not boot and job.id not in claims.stranded and (started is None or now - started < STALE_AFTER):
                continue
            if started is None:
                job.attempts = max(0, job.attempts - 1)  # it never ran
            elif job.attempts > job.max_attempts:
                exhausted.append(job.id)
                continue
            job.status = "queued"
            job.started_at = None
            requeued.append(job.id)
        if requeued:
            session.commit()
            logger.warning("requeued {} abandoned job(s)", len(requeued))
    for job_id in requeued:
        _let_go(sessions, job_id)
    for job_id in exhausted:
        _finish(sessions, job_id, error="Shortlist stopped while running this job, too many times to try it again")
    return len(requeued)


def writes_plex(kind: str) -> bool:
    """Does this kind write to Plex or plex.tv? Unknown kinds are treated as writers — the safe
    default is "take the lock", never "assume it is harmless"."""
    entry = BY_KIND.get(kind)
    return True if entry is None else entry.writes_plex


def routine_kinds() -> tuple[str, ...]:
    """The kinds a successful one of which carries no news — see :attr:`JobKind.routine`.

    Unknown kinds are absent, so anything the catalogue doesn't describe is treated as newsworthy:
    the safe default for a feed whose job is to tell an operator that something happened.
    """
    return tuple(entry.kind for entry in CATALOG if entry.routine)


def _backoff_for(kind: str) -> tuple[int, ...]:
    """How long this kind waits between attempts. The shared schedule unless the catalogue overrides it.

    Unknown kinds get the shared one — the conservative direction, since an unknown kind is by
    definition not one we have decided needs longer.
    """
    entry = BY_KIND.get(kind)
    return (entry.backoff_s if entry else ()) or _BACKOFF_S


def _claimable(kind: str, *, allow_writers: bool, allow_history: bool) -> bool:
    """May a job of this kind START right now?

    Filtered at CLAIM time rather than after, so a job we cannot run is never marked `running` and
    then handed back — which would burn an attempt and its backoff for doing nothing.
    """
    if writes_plex(kind):
        return allow_writers
    # `sync.history` is read-only but is deferred during a run anyway: the run refreshes history
    # itself and both saturate the same PMS endpoints, so running them together is pure waste.
    return allow_history or kind != "sync.history"


def _claim(
    sessions, *, allow_writers: bool = True, allow_history: bool = True, only_kind: str | None = None
) -> tuple[int, str] | None:
    """Take the oldest runnable queued job whose backoff has elapsed, atomically. Returns (id, kind).

    SQLite has no ``SELECT ... FOR UPDATE SKIP LOCKED``, so the select-then-update is wrapped in
    ``BEGIN IMMEDIATE``, which takes the write lock up front and makes the pair atomic against any
    other claimer. An empty queue is found with a plain read first, which in WAL mode never waits
    for a writer.
    """
    now = datetime.now(UTC)
    with sessions() as session:
        query = session.query(Job).filter(Job.status == "queued")
        if only_kind is not None:
            query = query.filter(Job.kind == only_kind)
        if query.first() is None:
            return None
        session.rollback()  # end the read, so the write transaction below starts clean
        session.execute(text("BEGIN IMMEDIATE"))
        try:
            for job in query.order_by(Job.created_at, Job.id).all():
                if not _claimable(job.kind, allow_writers=allow_writers, allow_history=allow_history):
                    continue
                if job.attempts:
                    ready_at = job.finished_at or job.created_at
                    schedule = _backoff_for(job.kind)
                    wait = schedule[min(job.attempts - 1, len(schedule) - 1)]
                    if ready_at is not None and now - ready_at < timedelta(seconds=wait):
                        continue  # still backing off after a failure
                job.status = "running"
                # `started_at` is stamped when the job actually STARTS (see `_start`), not here.
                # A writer can be claimed and then stand down without running, and dating it from the
                # claim would age it toward STALE_AFTER.
                job.attempts += 1
                claimed = job.id, job.kind
                # Before the commit, so no sweep can see the row as running and not held.
                _claims(sessions).held.add(job.id)
                try:
                    session.commit()
                except Exception:
                    _claims(sessions).held.discard(claimed[0])
                    raise
                return claimed
            session.rollback()
            return None
        except Exception:
            session.rollback()
            raise


def _start(sessions, job_id: int) -> dict | None:
    """Stamp a claimed job as running now. Returns its payload, or None when the row is gone."""
    with sessions() as session:
        job = session.get(Job, job_id)
        if job is None:
            return None
        payload = dict(job.payload or {})
        job.started_at = datetime.now(UTC)
        session.commit()
        return payload


def _release(sessions, job_id: int) -> None:
    """Put a claimed job back on the queue without counting the attempt.

    For a job that never ran: it lost the race with a run, or the database would not let it start.
    Burning one of its attempts for that would retire a perfectly good job.
    """
    with sessions() as session:
        job = session.get(Job, job_id)
        if job is not None and job.status == "running":
            job.status = "queued"
            job.started_at = None
            job.attempts = max(0, job.attempts - 1)
            session.commit()
    _let_go(sessions, job_id)


def _finish(sessions, job_id: int, *, result: dict | None = None, error: str | None = None) -> None:
    """Close a job out. A failure that has attempts left goes back to `queued`; one that does not
    becomes `failed` and raises an Event, so the notification bell surfaces it (rule 10)."""
    with sessions() as session:
        job = session.get(Job, job_id)
        if job is None:
            _let_go(sessions, job_id)
            return
        job.finished_at = datetime.now(UTC)
        if error is None:
            job.status = "done"
            job.error = None  # an earlier attempt's text is kept in its job.attempt_failed event
            job.result = result or {}
            job.detail = str((result or {}).get("detail", ""))[:512]
        elif job.attempts < job.max_attempts:
            job.status = "queued"  # retried after backoff
            job.error = error
            logger.warning(
                "job {} ({}) failed, attempt {}/{}: {}", job.id, job.kind, job.attempts, job.max_attempts, error
            )
            # `job.error` is overwritten by the next attempt, so without this row the first failure of
            # a retried job is gone for good. Warning, not error: the bell counts error events, and a
            # retry is not news. The last attempt is recorded by `job.failed` below.
            add_audit(
                session,
                "job.attempt_failed",
                "warning",
                job_id=job.id,
                kind=job.kind,
                error=error,
                attempts=job.attempts,
                max_attempts=job.max_attempts,
            )
        else:
            job.status = "failed"
            job.error = error
            logger.error("job {} ({}) gave up after {} attempts: {}", job.id, job.kind, job.attempts, error)
            add_audit(session, "job.failed", "error", job_id=job.id, kind=job.kind, error=error, attempts=job.attempts)
        status = job.status
        measured = status == "done" and "privacy" in job.result
        session.commit()
    _let_go(sessions, job_id)
    # After the commit, so the webhook's own job is queued behind a settled row. A retry is not news.
    if status in ("done", "failed"):
        from shortlist.server.services import notify

        notify.enqueue_job_event(sessions, job_id, "job.finished" if status == "done" else "job.failed")
        if measured:
            notify.after_privacy_sync(sessions)


def _plex_busy(state) -> bool:
    """Is an engine run writing to Plex right now?

    Runs and jobs are separate systems but share one Plex and one throttled plex.tv. Interleaving
    their writes risks a job merging a share filter from a roster snapshot a run is mid-way through
    changing. Jobs simply wait — they are maintenance, never latency-critical.
    """
    service = getattr(state, "run_service", None)
    return bool(service is not None and getattr(service, "is_running", lambda: False)())


#: Per-event-loop locks. An `asyncio.Lock` binds itself to the loop of the first `await` that
#: CONTENDS on it and raises from any other loop thereafter — so a single module-level lock is only
#: safe while the process has exactly one loop for its lifetime. The server does; a test suite that
#: calls `asyncio.run()` per test does not, and the failure mode is silent (the second writer raises,
#: the drain swallows it, and the job simply never runs). Keyed by loop, pruned as loops close.
_WRITER_LOCKS: dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}


def plex_writer_lock() -> asyncio.Lock:
    """The one-writer lock for Plex/plex.tv, held by writer JOBS **and by engine runs**.

    Both sides must take it. A job checking `_plex_busy` is not enough on its own: that only makes
    jobs defer to runs, so a writer already mid-flight kept merging share filters straight through
    the start of a run. Share-filter writes are read-modify-write merges (plex-safety rule 3), so the
    second of two overlapping merges writes back a snapshot taken before the first's
    `label!=shortlist_<slug>` exclude existed — and since the Privacy Check was removed on
    2026-07-16, nothing catches it afterwards. `user.restore` is the worst case: it merges and then
    PROMOTES in straight-line code, so a clobbered merge puts a row on shared Home with the excludes
    gone.

    Public because `RunService` acquires it around the engine run — that is what makes the exclusion
    symmetric rather than one-directional.
    """
    loop = asyncio.get_running_loop()
    for stale in [key for key in _WRITER_LOCKS if key.is_closed()]:
        del _WRITER_LOCKS[stale]
    lock = _WRITER_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _WRITER_LOCKS[loop] = lock
    return lock


#: How long a writer will wait for the writer lock before standing down and requeueing.
#:
#: Long enough for another writer JOB to finish (a `user.cleanup` is seconds), short enough that a
#: writer which loses a late race to a RUN costs the queue a minute rather than the run's full
#: duration. A run is normally excluded by `_plex_busy` before we ever wait; this bounds the race.
WRITER_LOCK_WAIT_S = 60


def _max_parallel_readonly(state) -> int:
    try:
        with state.sessions() as session:
            value = SettingsStore(session).get("jobs.max_parallel_readonly")
    except Exception as e:
        # A warning: this is a read of our own database, so a failure here is a fault to see.
        log_failure("jobs.max_parallel_readonly unreadable; using the default", e, "WARNING")
        return DEFAULT_MAX_PARALLEL_READONLY
    if isinstance(value, int) and value >= 1:
        return value
    return DEFAULT_MAX_PARALLEL_READONLY


async def drain_kind(state, kind: str) -> int:
    """Run the queued jobs of ONE kind, and nothing else.

    `drain_now` drains the WHOLE queue, which is right for an operator action — they changed
    something and everything pending should settle. It is wrong as a reflex to someone pressing play:
    the listener's wake fires on every session start and stop, including from `_close_all` during
    shutdown, and must not be what starts a job that writes to Plex or plex.tv.

    So a playback event may only ever run the read-only pass it actually asked for. Same lock and
    same claim path; only the kind is narrowed.
    """
    return await _run_tracked_drain(state, only_kind=kind)


async def run_pending(state) -> int:
    """Drain the queue. Returns how many jobs were dispatched.

    A drain claims what is queued, runs it and waits for those jobs, so a caller can read its job's result.
    Drains overlap: a long job holds up only the jobs that cannot run beside it. Read-only kinds share
    `jobs.max_parallel_readonly` slots across every drain. Anything that writes to Plex runs one at a time, and
    a drain that finds another running writers leaves its writers queued and returns: a request never waits
    behind someone else's write. The drain that is writing picks them up with one more pass when it is done.

    It does not bail on `_plex_busy`: a run blocks WRITERS, not the whole queue. Backing up the
    database or re-reading the roster while a run is on is harmless.
    """
    return await _run_tracked_drain(state)


async def _run_tracked_drain(state, only_kind: str | None = None) -> int:
    lifecycle = _drain_lifecycle(state)
    if lifecycle.closing:
        return 0

    async def run() -> int:
        if lifecycle.closing:
            return 0
        return await _drain(state, state.sessions, only_kind=only_kind)

    task = asyncio.create_task(run())
    _track_drain(lifecycle, task)
    # A scheduler/request cancellation must not release the Plex writer lock while its executor
    # thread is still writing. The app owns this task until shutdown_background has awaited it.
    return await asyncio.shield(task)


#: The queue's own database steps run here, one at a time and off the event loop: each can wait out
#: SQLite's busy_timeout, which would stall every request and stream. Its own thread, so a handler
#: occupying the default executor cannot hold up the bookkeeping.
_QUEUE_THREAD = ThreadPoolExecutor(max_workers=1, thread_name_prefix="job-queue")

#: Tries at recording a job's outcome. Each already waits out the 5 s busy_timeout.
_RECORD_TRIES = 3


async def _off_loop[T](step: Callable[..., T], *args, **kwargs) -> T:
    return await asyncio.get_running_loop().run_in_executor(_QUEUE_THREAD, functools.partial(step, *args, **kwargs))


async def _record(sessions, job_id: int, **outcome) -> None:
    """Close a job out, retrying. A failure to record is never the handler's failure."""
    for attempt in range(1, _RECORD_TRIES + 1):
        try:
            await _off_loop(_finish, sessions, job_id, **outcome)
            return
        except Exception as e:
            logger.warning(
                "job {}: could not record its outcome, try {}/{} ({}: {})",
                job_id,
                attempt,
                _RECORD_TRIES,
                type(e).__name__,
                redact(str(e)),
            )
    _strand(sessions, job_id)


async def _execute(state, sessions, job_id: int, kind: str) -> None:
    """Run one claimed job and close it out. A handler's failure is the job's, not the drain's.

    Raises:
        Exception: the job could not be started, so its handler never ran (see `_guarded`).
    """
    payload = await _off_loop(_start, sessions, job_id)
    if payload is None:
        _let_go(sessions, job_id)
        return
    from shortlist.server.services import notify

    await _off_loop(notify.enqueue_job_event, sessions, job_id, "job.started")
    fn = _HANDLERS.get(kind)
    if fn is None:
        # The kind no longer exists (an upgrade dropped it while a job was queued). Nothing can run it.
        await _record(sessions, job_id, error=f"no handler registered for {kind!r}")
        return
    # Asked again here because a run may have started since the claim, and nothing is awaited between
    # this and the handler. Writers are re-checked in `_run_writer`, under the lock.
    if not writes_plex(kind) and not _claimable(kind, allow_writers=False, allow_history=not _plex_busy(state)):
        await _off_loop(_release, sessions, job_id)
        return
    # A handler that declares `job_id` gets its own row id, to tie what it saves to this job across
    # retries. Passed by signature, so the handlers that don't need it don't take it.
    if "job_id" in inspect.signature(fn).parameters:
        fn = functools.partial(fn, job_id=job_id)
    try:
        if inspect.iscoroutinefunction(fn):
            # An async handler is awaited on THIS loop rather than pushed to a worker thread.
            # `sync.users` and `sync.history` were written as endpoint/scheduler coroutines: they
            # publish to the SSE bus and hand their own blocking work to an executor. Running them
            # under a fresh `asyncio.run()` in a worker thread would put their SSE publishes on a
            # loop nothing is listening to. They already yield, so they do not stall the drain.
            result = await fn(state, payload)
        else:
            result = await asyncio.get_running_loop().run_in_executor(None, functools.partial(fn, state, payload))
    except JobPostponed as why:
        logger.info("job {} ({}) not run: {}", job_id, kind, why)
        await _off_loop(_release, sessions, job_id)
    except Exception as e:
        # redact: a Plex/plex.tv error can carry a tokened URL (rule 9).
        await _record(sessions, job_id, error=redact(f"{type(e).__name__}: {e}"))
    else:
        await _record(sessions, job_id, result=result or {})


async def _run_writer(state, sessions, job_id: int, kind: str) -> None:
    """A Plex-writing job: exclusive, and never alongside a run.

    Waiting behind ANOTHER JOB is fine and necessary — "disable everyone" queues one `user.cleanup`
    per person and drains them inline, and they have to run serially, not one-per-drain. Waiting
    behind a RUN is not: a run holds the lock for its whole duration, so a parked writer would hold
    every other writer, and whoever is waiting on this drain, for the length of the run.

    So the wait is bounded two ways: skip entirely if a run is already in flight, and cap the wait for
    the lock so losing a late race costs a minute rather than an hour. Standing down is not a failure,
    so the job goes back on the queue with its attempt RETURNED — three unlucky nights would
    otherwise retire a perfectly healthy job.
    """
    if _plex_busy(state):
        await _off_loop(_release, sessions, job_id)
        return
    lock = plex_writer_lock()
    try:
        await asyncio.wait_for(lock.acquire(), timeout=WRITER_LOCK_WAIT_S)
    except TimeoutError:
        logger.info("job {} ({}) stood down — the Plex writer lock stayed held", job_id, kind)
        await _off_loop(_release, sessions, job_id)
        return
    try:
        # Re-checked with the lock in hand: a run can start between the check above and here.
        if _plex_busy(state):
            await _off_loop(_release, sessions, job_id)
            return
        await _execute(state, sessions, job_id, kind)
    finally:
        lock.release()


async def _run_reader(sem: asyncio.Semaphore, state, sessions, job_id: int, kind: str) -> None:
    async with sem:
        await _execute(state, sessions, job_id, kind)


async def _guarded(dispatch: Coroutine, sessions, job_id: int, kind: str) -> None:
    """One claimed job. Whatever its bookkeeping raises, it is put back and the jobs behind it still run."""
    try:
        await dispatch
    except Exception as e:
        logger.opt(exception=e).error("job {} ({}) could not be run; putting it back", job_id, kind)
        try:
            await _off_loop(_release, sessions, job_id)
        except Exception as again:
            logger.warning("job {} ({}) could not be put back ({}); the sweep will", job_id, kind, type(again).__name__)
            _strand(sessions, job_id)


async def _drain(state, sessions, only_kind: str | None = None) -> int:
    lifecycle = _drain_lifecycle(state)
    lifecycle.on_this_loop()
    readers: list[tuple[int, str]] = []
    writers: list[tuple[int, str]] = []
    started: list[asyncio.Task] = []
    async with lifecycle.claiming:
        # Read once, before anything is awaited: the drain that is writing releases the flag it finds here. This
        # also covers a handler that drains from inside a writer (`sync.users`), which must not wait on itself.
        others_writing = lifecycle.writing.locked()
        if others_writing and only_kind is None:
            lifecycle.writers_left = True
        try:
            while True:
                busy = _plex_busy(state)
                claimed = await _off_loop(
                    _claim,
                    sessions,
                    allow_writers=not busy and not others_writing,
                    allow_history=not busy,
                    only_kind=only_kind,
                )
                if claimed is None:
                    break
                (writers if writes_plex(claimed[1]) else readers).append(claimed)
        finally:
            # Dispatched once claiming is over, so a job put straight back is not claimed again by this drain.
            if readers:
                slots = lifecycle.reader_limit(_max_parallel_readonly(state))
                started = [
                    asyncio.create_task(_guarded(_run_reader(slots, state, sessions, *job), sessions, *job))
                    for job in readers
                ]
            if writers:
                await lifecycle.writing.acquire()  # free: only a claimer takes it, and we hold `claiming`
                started.append(asyncio.create_task(_run_writers(state, sessions, lifecycle, writers)))
    # Await everything dispatched before returning: callers (and tests) treat a completed
    # `run_pending` as "what was queued has run", and a detached task outliving it would make
    # "did that job run?" unanswerable.
    if started:
        # `return_exceptions` so one bad task never strands the others — but the results are
        # LOOKED AT. Swallowing them silently is how a job that never ran looked like a job that
        # ran and did nothing.
        for outcome in await asyncio.gather(*started, return_exceptions=True):
            if isinstance(outcome, BaseException):
                logger.opt(exception=outcome).error("job dispatch failed")
    return len(readers) + len(writers)


async def _run_writers(state, sessions, lifecycle: _DrainLifecycle, writers: list[tuple[int, str]]) -> None:
    """One drain's writers, one after another in claim order. The caller has taken `lifecycle.writing`.

    Writers are serialised by the Plex lock anyway, so running them as concurrent tasks would just put all but one
    of them in a timed wait on that lock. A run can still interleave, because the lock is taken per job.
    """
    try:
        for job in writers:
            await _guarded(_run_writer(state, sessions, *job), sessions, *job)
    finally:
        lifecycle.writing.release()
        if lifecycle.writers_left:
            lifecycle.writers_left = False
            # Its own task, so a request that started this drain does not also wait for work it did not queue.
            drain_in_background(state, "work queued while the queue was writing")


# --- handlers ---------------------------------------------------------------------------------
#
# Each one MUST be idempotent: a job interrupted mid-flight is requeued and replayed on the next
# boot with no way to know how far it got. Every handler here is a converge-to-desired-state
# operation, never a delta, which is what makes replay safe.


def _job_context(state, payload: dict, **kwargs) -> tuple:
    """The engine context for a job, and the dry_run that governs it (plex-safety rule 8).

    `build_context` ORs `SHORTLIST_DRY_RUN` in, so the returned value, not the payload's, is what every
    decision, log line, audit field and detail string must use. The payload's is the floor: the context may
    force a preview on, never off.
    """
    requested = bool(payload.get("dry_run", False))
    ctx = state.run_service.build_context(dry_run=requested, **kwargs)
    return ctx, bool(ctx.config.dry_run) or requested


def _record_writes(state, ctx, dry_run: bool, kind: str) -> WriteRecorder:
    """Have a pass that persists no run audit each Plex write as it is made (plex-safety rule 10)."""
    from shortlist.server.services.run_persistence import WriteRecorder

    ctx.on_write = WriteRecorder(state.sessions, dry_run=dry_run, job=kind)
    return ctx.on_write


def _save_writes(writes: WriteRecorder) -> None:
    """Store anything the database would not take as it happened. Never raises, so the pass's own outcome stands."""
    try:
        writes.save()
    except Exception as e:
        log_failure("could not record what a job changed on Plex", e, "ERROR")


def _merge_filters(state, ctx, dry_run: bool, kind: str, what: str):
    """Merge every account's share filter, building nothing, and raise unless all of them took.

    The step a handler takes before it may show anyone a row (plex-safety rule 1). The shelf order is left
    alone: it belongs to the nightly run, and moving hubs here would also write `shelf.order` events that
    read as another tool fighting us.

    Returns:
        The engine's report.
    """
    from shortlist.engine.models import RunReport
    from shortlist.engine.pipeline import run as engine_run

    ctx.config.manage_shelf_order = False
    report = RunReport(started_at=datetime.now(UTC))
    writes = _record_writes(state, ctx, dry_run, kind)
    # Audited however the pass ends, and before the check that may raise: a row swept or an account repaired in
    # a pass that then failed is still swept or repaired, and the retry will find nothing left to report.
    try:
        report = engine_run(ctx, [], report=report)
    finally:
        _save_writes(writes)
        audit_restored_restrictions(state, report)
        _audit_runless_pass(state, report, dry_run, kind)
    _require_filters_merged(report, what)
    return report


@contextmanager
def _audited_writes(state, scope: str, level: str, changed: Callable[[], dict]) -> Iterator[None]:
    """Audit a job's Plex writes whether or not it finishes (plex-safety rule 10).

    A walk that fails part way has still changed Plex, and the retry finds that part already done, so it
    is recorded now or never. ``changed`` is read at the end, when it holds what was done.
    """
    try:
        yield
    except Exception as e:
        write_audit(state, scope, "warning", **changed(), error=redact(f"{type(e).__name__}: {e}"))
        raise
    write_audit(state, scope, level, **changed())


@handler("sync.check")
def _sync_check(state, payload: dict) -> dict:
    """Take every Shortlist row the last run could not reach off the OWNER's Home.

    Promotion only ever writes flags for people IN a run, so a row belonging to anyone paused,
    disabled, deselected or caught by a run that died keeps its flags indefinitely. Clearing
    own-home is monotonically private, so this needs no privacy gate.
    """
    from shortlist.engine.models import RunReport
    from shortlist.engine.pipeline import build_indexes, converge_phase, order_phase

    report = RunReport(started_at=datetime.now(UTC))
    ctx, dry_run = _job_context(state, payload)
    # Deleting is only ever a DELIBERATE act. This job now has a nightly schedule, so an unattended
    # pass must not be able to destroy a collection on its own — it demotes, and reports what it
    # WOULD remove. The owner sees that in the preview and presses Fix, which arrives here with
    # `confirmed`. Without this split, upgrading turned on a job that silently deleted from Plex.
    confirmed = bool(payload.get("confirmed"))
    # A DRY RUN is granted the same authority so that it REPORTS the orphans a real pass would
    # destroy. `may_delete=confirmed or dry_run` withheld it, so converge took the "not allowed
    # to delete" branch and filed every orphan under `converged` instead — leaving `orphans` empty in
    # the preview the UI reads, so its "this will delete N collections, this cannot be undone"
    # callout could never render and Fix deleted unannounced. Granting it here cannot delete
    # anything: `dry_run` is True only when `ctx.config.dry_run` is (it is one of the two terms it is
    # OR'd from), and converge checks that flag before every delete, logging the would-be removal.
    writes = _record_writes(state, ctx, dry_run, "sync.check")
    try:
        converge_phase(ctx, set(), report, may_delete=confirmed or dry_run)
    finally:
        _save_writes(writes)
    # Before the shelf pass, whose library read can raise: an orphan deleted here is gone from Plex, and the
    # retry's converge finds nothing left to record.
    _audit_runless_pass(state, report, dry_run, "sync.check")
    # A row stranded at the bottom of the Recommended shelf IS a row "in the wrong place", which is
    # what this button says it fixes — so put the shelf right here too, not only on a full run. It is
    # cosmetic and privacy-neutral (positions only, on hubs already promoted and browse-hidden), so it
    # needs no privacy gate and `_apply_placement` swallows its own failures. `build_indexes` with no
    # users names the libraries rows live in without reading a single item inside them.
    build_indexes(ctx, [], ctx.plex.sections())
    order_phase(ctx, report)
    _audit_hub_orderings(state, report, dry_run, job="sync.check")
    # Deletions are reported SEPARATELY and named first. Folding them into `fixed` would hide the one
    # irreversible thing this does behind a number, in the very preview an operator reads to decide
    # whether to run it for real.
    removed = report.orphans_removed
    detail = f"Checked every row; corrected {len(report.converged)}"
    if removed:
        detail += (
            f"; removed {len(removed)} orphaned collection(s)"
            if confirmed and not dry_run
            else f"; {len(removed)} orphaned collection(s) to remove"
        )
    detail += _shelf_detail(report, dry_run)
    return {"fixed": report.converged, "orphans": removed, "detail": detail}


def _shelf_detail(report, dry_run: bool) -> str:
    """What a job's detail line says about the Recommended shelf; "" when the pass had nothing to record."""

    def libraries(entries: list[dict]) -> str:
        return ", ".join(dict.fromkeys(entry.library for entry in entries))

    detail = ""
    moved_in = [e for e in report.hub_orderings if e.placed]
    if moved_in:
        detail += f"; {'would reposition' if dry_run else 'repositioned'} rows on the shelf in {libraries(moved_in)}"
    # Placements we could NOT honour (`place_rows`'s `refused`). Said out loud rather than folded into
    # the line above, which would report a burial as a reposition.
    unplaced = [e for e in report.hub_orderings if not e.placed]
    if refused := [e for e in unplaced if not e.nothing_built]:
        detail += f"; could NOT place rows in {libraries(refused)}"
    if empty := [e for e in unplaced if e.nothing_built]:
        detail += f"; no row built yet to place in {libraries(empty)}"
    return detail


def _require_filters_merged(report, what: str) -> None:
    """Raise unless every account's excludes were actually merged.

    `engine_run(ctx, [])` does NOT raise when the privacy pass fails — it reports by RETURN VALUE
    (`_privacy_sync_phase` gives back None for an unreadable roster, False for a failed write, and
    `run()` returns the report early). Two handlers here were written against a docstring that
    claimed otherwise, so they read a failed pass as a success:

    * `user.restore` promoted a row onto shared Home with no exclude hiding it from anyone else —
      the leak direction, on the one job whose whole purpose is making something MORE visible.
    * `privacy.sync` marked itself `done` with "Share filters merged for every account", retiring an
      owed HIDE from the durable queue so nothing ever retried it.

    Raising puts both back on the queue's retry-with-backoff, and on exhaustion into the `job.failed`
    audit that reaches the notification bell — which is what their own docstrings already promise.

    A plex.tv 422 for a restricted/managed account is NOT a blocker (the privacy pass skips it as
    expected), so this cannot fire nightly over an account Plex will never accept filters for.
    """
    if report.error or report.promotion_blockers:
        why = "; ".join(filter(None, [report.error, *report.promotion_blockers]))
        raise RuntimeError(f"share filters were not merged, so {what} is unsafe: {why}")


def _audit_hub_orderings(state, report, dry_run: bool, *, job: str) -> None:
    """Record a job's Recommended-shelf work. `sync.check` orders shelves outside a run, so persists none."""
    from shortlist.server.services.run_persistence import audit_hub_orderings

    with state.sessions() as session:
        audit_hub_orderings(session, report, dry_run=dry_run, job=job)
        session.commit()


def _audit_runless_pass(state, report, dry_run: bool, kind: str) -> None:
    """Audit what a pass that persists no run did to Plex and can only be told once it is over: group-label
    writes, what was verified and flushed, and what converge could not finish (plex-safety rule 10).

    Its sweep deletes, share-filter writes, demotions and orphan deletes were recorded as they happened
    (`_record_writes`). Committed in its own session, as `write_audit` is, so the record survives a raise later
    in the job.
    """
    from shortlist.server.services.run_persistence import audit_server_writes

    with state.sessions() as session:
        audit_server_writes(session, report, dry_run=dry_run, job=kind)
        session.commit()


@handler("privacy.sync")
def _privacy_sync(state, payload: dict) -> dict:
    """Merge every account's share filter without building anything.

    `engine_run(ctx, [])` with no users sweeps (deletes) rows Plex cannot hide and leftover helper
    collections, writes every share filter, and takes off Home what nothing should have promoted. It
    delivers, creates and promotes nothing (plex-safety rule 1), so it can only ever make the server
    more private. It never deletes an orphaned collection: `run()` passes `may_delete=bool(users)` to
    converge, so a run with nobody in it has no authority to.

    That is what makes it safe to fire from a mutation (a user disabled, a
    shared row's audience narrowed) rather than waiting for the nightly run.

    ONE EXCEPTION, and it is bounded: for an account the owner set `manage_sharing=0` ("leave their Plex sharing
    alone"), the pass REMOVES our per-person excludes from that one account instead of merging into it
    (`pipeline._leave_sharing_alone`). That widens what that account sees, by request. It stays handler-safe
    because it creates and promotes nothing — no row becomes visible that was not already on the server — and it
    touches nobody else's filter, so every other account still excludes that person's row. Anything else that
    widens visibility needs its own argument; rule 1 does not cover it.

    It does not order the Recommended shelf. This job runs on a cron and on every who-sees-what change,
    far more often than rows are built, which is when a position changes. `sync.check` repairs a
    broken shelf on demand.
    """
    from shortlist.server.services.run_persistence import privacy_measurements

    ctx, dry_run = _job_context(state, payload)
    report = _merge_filters(state, ctx, dry_run, "privacy.sync", "reporting the filters as merged")
    _audit_hub_orderings(state, report, dry_run, job="privacy.sync")
    swept = sum(len(titles) for key, titles in report.swept_rows.items() if not key.startswith(FREED_NAME_HELPER_KEY))
    helpers_removed = sum(
        len(titles) for key, titles in report.swept_rows.items() if key.startswith(FREED_NAME_HELPER_KEY)
    )
    # The reason is carried through to the detail line so the Jobs page answers "why did this fire?"
    # — "someone was removed from a shared row" reads very differently from a nightly housekeeping
    # pass, and an operator seeing filters rewritten deserves to know which.
    reason = str(payload.get("reason") or "")
    detail = "Share filters would be merged" if dry_run else "Share filters merged for every account"
    if reason:
        detail += f" after {reason}"
    if swept:
        detail += f"; swept {swept} unhidable row(s)"
    # Not rows: collections a run that was stopped left behind while freeing a row's name. The `run.sweep` event
    # is the audit (rule 10); this line is the Jobs page's answer to what the pass did.
    if helpers_removed:
        detail += f"; removed {helpers_removed} leftover name-freeing helper collection(s)"
    # `privacy.sync` persists no run, so `report.left_alone_failures` has nowhere else to surface —
    # and this handler is the one the "leave their sharing alone" PATCH fires. Without this the toast
    # says the filters were merged while that account kept every exclude we promised to remove.
    if report.left_alone_failures:
        failed = len(report.left_alone_failures)
        detail += f"; could NOT clear Shortlist's exclusions from {failed} left-alone account(s)"
    # Said on the Jobs page too: this job persists no run, and it is often the pass that repairs a #116
    # filter first (flipping who-sees-what queues it).
    if report.restrictions_restored:
        names = ", ".join(sorted(report.restrictions_restored.values()))
        detail += f"; switched the Plex restriction you set back on for {names}"
    if report.unreadable_filters:
        names = ", ".join(sorted(f["username"] for f in report.unreadable_filters.values()))
        detail += f"; could NOT hide rows from {names}. Plex can't read their share filter (a label with '&')"
    # Kept, though this job no longer orders: `report.hub_orderings` is empty when
    # `manage_shelf_order` is off, so this adds nothing to the detail line — and it is the one place
    # that would say so if that ever changed back. The audit event is written either way
    # (`_audit_hub_orderings`, rule 10).
    detail += _shelf_detail(report, dry_run)
    if report.converged:
        detail += f"; took {len(report.converged)} row(s) off Home that nothing should have promoted"
    if report.filters_not_enforced or report.unhideable_rows:
        exposed = {**report.filters_not_enforced, **report.unhideable_rows}
        seeing = sorted(f["username"] for f in exposed.values())
        detail += f"; {', '.join(seeing)} can still see other people's rows"
    # Quiet = started by the schedule, and nothing changed or went wrong. Only a quiet pass is kept out of
    # the header's Recent list: at every 30 minutes it would otherwise own it. Anything someone started —
    # the Jobs page button sends no `scheduled` — is their feedback.
    #
    # A standing warning (an account Plex will not take a hide-list for, a filter it ignores or cannot read)
    # is reported by EVERY pass, so it is news only when it differs from the last successful pass's. A read
    # that fails for one pass drops a warning and the next brings it back: two extra Recent entries, never
    # a hidden warning.
    standing = sorted(
        {f"unreadable: {f['username']}" for f in report.unreadable_filters.values()}
        | {f"not enforced: {f['username']}" for f in report.filters_not_enforced.values()}
        | {f"can see others' rows: {f['username']}" for f in report.unhideable_rows.values()}
    )
    quiet = bool(payload.get("scheduled")) and not (
        reason
        or swept
        or helpers_removed
        or report.filter_writes
        or report.filter_flushed
        or report.converged
        or report.left_alone_failures
        or report.restrictions_restored
        or report.hub_orderings
        or standing != _last_privacy_sync_standing(state)
    )
    result = {
        "swept": swept,
        "converged": report.converged,
        "reason": reason,
        "dry_run": dry_run,
        "detail": detail,
        "quiet": quiet,
        "standing": standing,
    }
    # This job saves no run, so its result is where the bell and the pages read what it saw. A dry run changed
    # nothing on Plex and records nothing: it must not clear an alert.
    if not dry_run and (measured := privacy_measurements(report)):
        result["privacy"] = {**measured, "measured_at": iso_utc(datetime.now(UTC))}
    return result


def _last_privacy_sync_standing(state) -> list[str]:
    """The standing warnings the newest successful privacy sync recorded (empty when there is none)."""
    from shortlist.server.db.models import Job

    with state.sessions() as session:
        last = (
            session.query(Job)
            .filter(Job.kind == "privacy.sync", Job.status == "done")
            .order_by(Job.finished_at.desc(), Job.id.desc())
            .first()
        )
        return list((last.result or {}).get("standing", [])) if last is not None else []


@handler("sync.users")
async def _sync_users(state, payload: dict) -> dict:
    """Pull the roster from plex.tv + Tautulli — the scheduled reconcile, as a durable job.

    Durable because it is what notices a new account (and writes the filters that stop them seeing
    everyone's rows) and what notices someone leaving the share: a failure has to be retried and seen.

    Idempotent — it upserts from whatever plex.tv currently says.
    """
    from shortlist.server.services.user_sync import PlexNotConnected, sync_users_from_state

    try:
        result = await sync_users_from_state(state)
    except PlexNotConnected as e:
        # An instance whose wizard is unfinished, or whose token was revoked, has nothing to sync.
        # That is a STATE, not a failure: retrying it three times and then ringing the notification
        # bell — nightly, for ever — is how an owner learns to ignore the bell. `sync_watched` already
        # treats the same condition this way (see `WatchSync.sync_watched`); these two must not disagree.
        logger.info("user-sync skipped: {}", e)
        return {"skipped": True, "detail": f"Skipped. {e}"}
    return {
        **result,
        "detail": f"Synced {result['total']} account(s): {result['added']} new, {result['updated']} updated",
    }


@handler("sync.history")
async def _sync_history(state, payload: dict) -> dict:
    """Re-read every enabled user's watched set, plus the owner's. Durable for the same reason
    `sync.users` is.

    The owner is included whether or not they have a row: `user_sync` creates them `enabled=False`,
    and their page in the app shows their watched set.

    Watch history drives every recommendation, so a silent failure here degrades picks server-wide
    while everything still looks healthy: `sync_watched` raises on anything but an unconnected Plex, and
    the queue retries it. Reads only — nothing on Plex changes.

    Not started while a run is in flight (`_claimable`): `sync_watched` takes `RunService._lock`, which a
    run holds for its whole duration, so waiting here would hold a reader slot, and whoever waits on this drain,
    for the length of the run. The job stays queued and the next
    drain picks it up.
    """
    from shortlist.server.services.watch_sync import plex_is_connected

    # A state, not a failure, as in `_sync_users`: `sync_watched` returns quietly on it, which read as done.
    counts = await state.run_service.sync_watched() if plex_is_connected(state.sessions) else None
    if counts is None:
        return {"skipped": True, "detail": "Skipped. Plex is not connected yet"}
    if not counts.total:
        return {"detail": "Nobody's watch history to re-read"}
    detail = f"Watch history re-read for {counts.read} of {counts.total} people"
    if counts.partly:
        detail += f"; {counts.partly} only partly, because a library could not be read"
    if counts.unread:
        detail += f"; could not read {counts.unread}"
    return {"detail": detail}


@handler("backup.take")
def _backup_take(state, payload: dict) -> dict:
    """Copy the database to /config/backups and prune to the keep limit.

    The one job whose failure nobody would notice until they needed the backup — which is the worst
    possible moment to discover a month of `logger.exception` nobody read.
    """
    from shortlist.server.services.backup import write_backup

    # A failed copy raises, so the job is retried and then reported as failed.
    path = write_backup(state.config_dir, label=payload.get("label") or "scheduled")
    if path is None:
        return {"path": "", "detail": "No database to back up yet"}
    return {"path": str(path), "detail": f"Backed up to {path.name}"}


@handler("watch.reconcile")
def _watch_reconcile(state, payload: dict) -> dict:
    """Credit what playback alone can justify, then tell the dashboard.

    The SSE is not a nicety. Without it the owner watches something, the credit lands in the database
    seconds later, and the page in front of them still says nothing until they reload — which reads as
    the feature not working. It rides `sync.finished`, the event the report query already invalidates
    on, rather than inventing a second channel for the same fact.

    But under its OWN kind. Sent as `watched` it impersonated the watch-history sync, and the Jobs
    page renders that as "Synced N users — watch history is up to date and the effectiveness report
    reflects it now" — so anyone stopping a video while that page was open saw a green success for
    work nobody did, with a count that means "users whose picks changed".

    Deliberately does NOT wait for a run, unlike the full watch sync which takes `run_lock`. That lock
    exists because the full pass re-reads Plex and rewrites every user; this writes only our own
    `picks` stamps and touches no Plex state at all. Running mid-build is safe in the direction that
    matters: `_apply_outcomes` will not stamp a delivery row whose `created_at` is later than the
    watch, so a pick the run is creating right now can never be credited for a play that predates it.
    The failure it can have is CONSERVATIVE — a row not yet in the delivery ledger yields no credit,
    and the nightly sync reaches the same conclusion later from the same records. Waiting instead
    would mean an 88-minute run silently swallowing every partial watch made during it.
    """
    from shortlist.server.services.report_cache import invalidate_report_cache
    from shortlist.server.services.run_persistence import reconcile_from_events

    changed = reconcile_from_events(state.sessions)
    if changed:
        invalidate_report_cache()
        state.bus.publish("sync.finished", {"kind": "credited", "ok": True, "count": changed})
    detail = f"Credited {changed} {'person' if changed == 1 else 'people'}" if changed else "Nothing new to credit"
    return {"users_credited": changed, "detail": detail}


@handler("themes.rotate")
def _themes_rotate(state, payload: dict) -> dict:
    """Promote and author explore rows' per-person themes (#138). Writes Shortlist's own database only.

    Authoring needs an AI provider, a TMDB key and a connected Plex. Without one, no theme changes: every
    person who needed one keeps theirs and gets an event saying why, and the next pass tries again.
    """
    from shortlist.server.services.theme_rotation import (
        authoring_tools,
        call_once,
        rotate_themes,
        rotation_targets,
        top_up_rows,
        top_up_themes,
    )

    # Nothing to do means nothing is built: an install with an AI provider but no AI row must not connect
    # to Plex every night, or ring the bell when Plex is down.
    targets = rotation_targets(state.sessions)
    if not targets and not top_up_rows(state.sessions):
        return {"targets": 0, "detail": _themes_detail({}, 0, dry_run=False)}
    now = datetime.now(UTC)
    tools = call_once(lambda: authoring_tools(state))
    dry_run = bool(payload.get("dry_run", False))
    outcomes = rotate_themes(
        state.sessions,
        dry_run=dry_run,
        now=now,
        secrets=state.secrets,
        tools=tools,
        profile_for=state.run_service.profile_with_history,
    )
    counts: dict[str, int] = {}
    for outcome in outcomes:
        counts[outcome.action] = counts.get(outcome.action, 0) + 1
    # After the rotation, so a theme just written is judged on its own list; before the nightly row run.
    topped_up = top_up_themes(
        state.sessions,
        now=now,
        secrets=state.secrets,
        tools=tools,
        dry_run=dry_run,
    )
    detail = _themes_detail(counts, topped_up, dry_run=dry_run)
    return {"targets": len(outcomes), **counts, "topped_up": topped_up, "detail": detail}


def _themes_detail(counts: dict[str, int], topped_up: int, *, dry_run: bool) -> str:
    """The Jobs page's line for a theme pass, failures first. ``counts`` is by `theme_rotation.Action`."""
    written = counts.get("authored_current", 0) + counts.get("authored_next", 0)
    unchanged = counts.get("kept", 0) + counts.get("skipped_paused", 0)
    parts = [
        f"{number} {what}"
        for number, what in (
            (counts.get("failed", 0), "theme(s) could not be written (Activity has the reasons)"),
            (written, "theme(s) written"),
            (counts.get("promoted", 0), "moved on to their next theme"),
            (unchanged, "left unchanged (Activity has the reasons)"),
            (topped_up, "theme(s) topped up"),
        )
        if number
    ]
    if not parts:
        return "No theme needed changing"
    return ("Preview: " if dry_run else "") + ", ".join(parts)


@handler("maintenance.prune")
def _maintenance_prune(state, payload: dict) -> dict:
    """Apply the retention limits to `runs`, `events` and the cache table.

    Its OWN transaction, which is the whole point of it being a job: inside the run-persist transaction,
    a bulk delete that failed (a locked database, a FK the delete order got wrong) would roll back the
    persist and discard the record of a run that had already written to Plex. Retention is
    housekeeping; it must never be able to cost a run.

    Idempotent by construction: it deletes whatever is currently older than the limit, so replaying
    it after a crash simply finds nothing left to delete.
    """
    from shortlist.server.assistant.retention import prune_assistant_state
    from shortlist.server.services.poster_service import prune_generated
    from shortlist.server.services.report_cache import invalidate_report_cache
    from shortlist.server.services.run_persistence import prune_events, prune_expired_cache, prune_runs
    from shortlist.server.services.theme_store import prune_rotated_themes

    with state.sessions() as session:
        store = SettingsStore(session)
        # `or 0` on BOTH: a hand-edited row storing null would make `int(None)` raise.
        months = int(store.get("runs.retention") or 0)
        event_months = int(store.get("events.retention") or 0)
        runs = prune_runs(session, months)
        events = prune_events(session, event_months)
        cached = prune_expired_cache(session)
        themes = prune_rotated_themes(session)
        finished_jobs = prune_jobs(session, months)
        posters = prune_generated(session)
        # Fixed windows, not owner settings: these rows are working state (codes, tokens, unapplied plans).
        assistant = prune_assistant_state(session, now=datetime.now(UTC))
        session.commit()
    # Pruning can delete runs, events and watch history without counting the last; the report reads all
    # three, so drop it rather than wait out the 120s TTL.
    invalidate_report_cache()
    return {
        "runs": runs,
        "events": events,
        "cache_rows": cached,
        "themes": themes,
        "jobs": finished_jobs,
        "posters": posters,
        "assistant": assistant,
        "detail": (
            f"Pruned {runs} run(s), {events} audit event(s), {cached} expired cache row(s), "
            f"{themes} old AI theme(s), "
            f"{finished_jobs} finished job(s), {posters} unused cached poster(s) and "
            f"{sum(assistant.values())} assistant row(s)"
        ),
    }


def prune_jobs(session: Session, retention_months: int) -> int:
    """Delete finished jobs older than the run history limit, returning how many went. 0 = keep them all.

    Job payloads, details and results name people, and a busy server queues hundreds a day. Kept whatever
    their age, because something still reads them:

    * queued and running jobs, which are owed work;
    * the newest job of each kind, and the newest of each kind in each finished state: the Jobs page's last
      run, the privacy sync's standing warnings, and the bell's alert for a failure nothing has repaired;
    * an assistant operation's jobs, whose receipt reads a missing one as an unknown outcome;
    * a job a watch-state snapshot names, which is how an undo's snapshot is told from a copy's.
    """
    if retention_months <= 0:
        return 0
    finished = Job.status.in_(("done", "failed"))
    rank = func.row_number().over(partition_by=(Job.kind, Job.status), order_by=(Job.finished_at.desc(), Job.id.desc()))
    ranked = select(Job.id, rank.label("rank")).where(finished).subquery()
    return (
        session.query(Job)
        .filter(
            finished,
            Job.finished_at < datetime.now(UTC) - timedelta(days=retention_months * 30),
            Job.operation_id.is_(None),
            Job.id.not_in(select(ranked.c.id).where(ranked.c.rank == 1)),
            Job.id.not_in(select(func.max(Job.id)).group_by(Job.kind)),
            Job.id.not_in(select(WatchStateSnapshot.job_id).where(WatchStateSnapshot.job_id.is_not(None))),
        )
        .delete(synchronize_session=False)
    )


@handler("user.cleanup")
def _user_cleanup(state, payload: dict) -> dict:
    """Remove a disabled user's collections. Retried, unlike the old fire-and-forget call — which is
    the bug: if Plex was down at the moment of disabling, nothing ever revisited them, because no
    run touches a disabled user."""
    from shortlist.server.db.models import User
    from shortlist.server.services.collection_reconcile import forget_user_deliveries, remove_and_record

    slug = payload["slug"]
    ctx, dry_run = _job_context(state, payload, plex_only=True)
    # Read now, not when it was queued: the job may have waited out a run or an outage while the owner
    # switched them back on. A person Shortlist no longer knows is still cleaned up. A preview writes
    # nothing, so it still shows what the job would touch.
    if not dry_run:
        with state.sessions() as session:
            user = session.query(User).filter_by(slug=slug).first()
            if user is not None and user.enabled and user.departed_at is None and user.removed_at is None:
                return {"removed": [], "dry_run": False, "detail": f"{slug} is switched on again. Nothing removed."}
    removed: list[str] = []

    def forget(libraries: set[str] | None) -> None:
        with state.sessions() as session:
            forget_user_deliveries(session, slug, libraries)
            session.commit()

    # A destructive Plex write, so it has its own audit row. `dry_run` is recorded because a preview fills
    # `removed` too.
    with _audited_writes(
        state, "user.disable.cleanup", "warning", lambda: {"user": slug, "removed": removed, "dry_run": dry_run}
    ):
        # Every library. A full walk forgets every ledger entry, one naming a library Plex no longer lists too; a
        # walk that fails part way records and forgets what it had deleted.
        remove_and_record(ctx, removed, forget, dry_run=dry_run, label=f"{LABEL_PREFIX}_{slug}", displays=None)
    return {
        "removed": removed,
        "dry_run": dry_run,
        "detail": f"{'Would remove' if dry_run else 'Removed'} {len(removed)} row(s) for {slug}",
    }


@handler("user.hide")
def _user_hide(state, payload: dict) -> dict:
    """Take a paused user's rows off every surface, keeping the collections.

    Pause is not delete: the collection and its label stay, so every other account's `label!=`
    exclude still matches it and unpausing is a re-promote rather than a full LLM rebuild. Only ever
    removes visibility, so it is safe to replay after a crash.
    """
    from shortlist.server.db.models import User

    slug = payload["slug"]
    # `demote_all` has no dry-run branch of its own (rule 8), so this handler honours it.
    ctx, dry_run = _job_context(state, payload, plex_only=True)
    # Read now, not when it was queued: a retry can run after the un-pause, and would hide what it restored.
    # A preview writes nothing, so it still shows what the job would touch.
    if not dry_run:
        with state.sessions() as session:
            user = session.query(User).filter_by(slug=slug).first()
            if user is not None and user.enabled and not (user.prefs or {}).get("paused"):
                return {"hidden": [], "dry_run": False, "detail": f"{slug} is no longer paused. Nothing hidden."}
    hidden: list[str] = []
    label = f"{LABEL_PREFIX}_{slug}"
    with _audited_writes(
        state, "user.pause.hide", "info", lambda: {"user": slug, "hidden": len(hidden), "dry_run": dry_run}
    ):
        for section in ctx.plex.sections():
            for collection in ctx.plex.find_owned_collections(section, label):
                if dry_run:
                    if ctx.plex.claims_any_surface(collection):
                        logger.info("[dry-run] {}: would take off every surface", collection.title)
                        hidden.append(collection.title)
                    continue
                if ctx.plex.demote_all(collection):
                    hidden.append(collection.title)
    verb = "Would hide" if dry_run else "Hid"
    return {"hidden": hidden, "dry_run": dry_run, "detail": f"{verb} {len(hidden)} row(s) for {slug}"}


def _promotion_of(state, slug: str) -> tuple[UserProfile, dict, dict] | None:
    """``(profile, {(library, title): row}, {ratingKey: row})`` to put a person's delivered rows back on their shelves.

    None when they are gone, disabled or paused: nothing of theirs may be shown.
    """
    from shortlist.engine.pipeline import identity_map
    from shortlist.server.db.models import Delivery, User
    from shortlist.server.services.pick_history import latest_delivered
    from shortlist.server.services.user_profiles import user_profile

    with state.sessions() as session:
        user = session.query(User).filter_by(slug=slug).first()
        if user is None or not user.enabled or (user.prefs or {}).get("paused"):
            # Re-queued after a crash but the world moved on (deleted, disabled, paused again). Doing
            # nothing is right: this handler only ever makes rows visible.
            return None
        profile = user_profile(
            user,
            nickname=user.nickname or user.friendly_name,
            # Their own row-name override, resolved the way `resolve_row_template` does. Without it the
            # GLOBAL template renders here and the per-library titles built below match nothing, so
            # every one of this person's collections falls to `_promote_one`'s no-spec branch and lands
            # on a surface their row's placement may have switched off.
            row_name_template=(user.prefs or {}).get("row_name_tpl"),
        )
        # {(library, delivered title) -> row slug} from what real runs delivered — the same map
        # `_promote_phase` passes. It is the only way to place a `{top_seed}` row with no ledger key: its
        # title is different every run, so it cannot be re-rendered from the template here.
        marker = row_marker(user.plex_account_id)
        # Keyed by LIBRARY and title, as `promote_user_rows` reads it: two of one person's rows may share
        # a title in different libraries (issue #121). An entry recorded without its library can't be
        # placed safely by title, so it is left to the ledger and the rendered-title fallback.
        placements: dict[tuple[str, str], str] = {}
        for entry in latest_delivered(session, user.id):
            if entry.get("row_slug") and entry.get("row_title") and entry.get("library_key"):
                # Newest first, so a title one row has handed on goes to the row that wears it now.
                placements.setdefault((str(entry["library_key"]), entry["row_title"] + marker), entry["row_slug"])
        # The AUTHORITATIVE map: {ratingKey -> row slug} straight from the delivery ledger. Titles
        # above are a fallback for rows delivered before the ledger existed; a `{top_seed}` row has no
        # renderable title at all, so without this it lands on `_promote_one`'s no-spec branch and gets
        # its audience's Home rather than the placement the row actually asks for.
        ledger = [d for d in session.query(Delivery).filter_by(user_slug=slug) if d.rating_key]
        # Through the engine's shared rule rather than a second copy of it: a ratingKey two rows claim
        # is DROPPED and falls back to the title map, instead of whichever row the query returned last
        # winning arbitrarily. Reachable if a run crashed between the delete and the persist on
        # a repair that recreates a row (wrong type, or refusing every add).
        keys = identity_map({(d.user_slug, d.collection_slug, d.library_key): d.rating_key for d in ledger}).get(
            slug, {}
        )
        if len(keys) != len(ledger):
            logger.warning(
                "{}: {} ledger key(s) claimed by more than one row — placing those by title",
                slug,
                len(ledger) - len(keys),
            )
    return profile, placements, keys


def _promote_delivered(ctx, person: tuple[UserProfile, dict, dict], into: set[int]) -> None:
    """Promote one person's delivered rows (`_promotion_of`). The caller has merged every share filter.

    A row hidden today is left alone, not shown: an unidentifiable `{top_seed}` collection might be that
    row, exactly as `_promote_phase` decides it. It stays hidden until its next delivery writes the ledger
    key that identifies it. Over-showing is the one this cannot risk.
    """
    from shortlist.engine.pipeline import any_row_hidden_today, built_seasons, promote_user_rows

    profile, placements, keys = person
    promote_user_rows(
        ctx,
        profile,
        placements,
        placement_keys=keys,
        into=into,
        skip_unmatched=any_row_hidden_today(ctx.config),
        built_for=built_seasons(ctx),
    )


@handler("user.restore")
def _user_restore(state, payload: dict) -> dict:
    """Put an un-paused user's rows back on the surfaces their rows ask for.

    The exact mirror of `user.hide`: pause demoted the collections but kept them and their labels, so
    this is a re-promote, not a rebuild. Leaving it to "the next run" — which is what used to happen —
    was wrong twice over: a row whose schedule is blank has no next run at all, and neither does one
    while `paused_all` is set, so an un-paused person could stay invisible indefinitely.

    This is the ONE job that makes something more visible, so plex-safety rule 1 applies — and the
    merge happens HERE, in straight-line code, rather than in a `privacy.sync` queued just before it.
    Two queued jobs would not have been ordered: `_claim` skips a job whose retry backoff has not
    elapsed and takes the next one, so a `privacy.sync` that failed against a 503 plex.tv would be
    stepped over and this handler would promote onto a healthy PMS with the excludes unmerged. That is
    exactly the leak the ordering exists to prevent, and nothing downstream would have caught it.

    `engine_run(ctx, [])` merges every account's filter and delivers, creates and promotes nothing. It
    does NOT raise on failure — it reports by RETURN VALUE — so `_require_filters_merged` checks the
    report and raises. The whole job is then retried, and nothing is promoted meanwhile.
    """
    slug = payload["slug"]
    ctx, dry_run = _job_context(state, payload)
    person = _promotion_of(state, slug)
    if person is None:
        # Re-queued after a crash but the world moved on. Doing nothing is right: this handler only ever
        # makes rows visible.
        return {"restored": [], "detail": f"{slug} is no longer an un-paused user. Nothing restored."}

    # Rule 1's ordering: every account's excludes are merged BEFORE anything is promoted — and the
    # merge is CHECKED, not assumed. `promote_user_rows` has no `filters_ok` guard of its own (only
    # `_promote_phase` does), so an unchecked failure here promotes a private row with nothing
    # hiding it.
    _merge_filters(state, ctx, dry_run, "user.restore", f"promoting {slug}'s rows")
    restored: set[int] = set()
    # `dry_run` recorded, not assumed False: `promote_user_rows` carries its own safe-mode guard, so
    # under SHORTLIST_DRY_RUN it returns the keys it WOULD have promoted and nothing on Plex moved.
    with _audited_writes(
        state, "user.unpause.restore", "info", lambda: {"user": slug, "restored": len(restored), "dry_run": dry_run}
    ):
        _promote_delivered(ctx, person, restored)
    verb = "Would put" if dry_run else "Put"
    return {
        "restored": sorted(restored),
        "dry_run": dry_run,
        "detail": f"{verb} {len(restored)} row(s) back for {slug}",
    }


@handler("run.promote")
def _run_promote(state, payload: dict) -> dict:
    """Show the rows a run delivered and a restart stopped it promoting (`unpromoted_by_restart`).

    `user.restore`'s sequence for several people: every filter merged and checked, then promotion.

    Raises:
        RuntimeError: a filter would not merge, so nothing was shown; or somebody's rows would not promote,
            after everybody else's were tried.
    """
    ctx, dry_run = _job_context(state, payload)
    people = [person for slug in payload["slugs"] if (person := _promotion_of(state, slug))]
    if not people:
        return {"restored": [], "detail": "Nobody left to show rows to."}
    _merge_filters(state, ctx, dry_run, "run.promote", "showing the rows a restart left hidden")
    restored: set[int] = set()
    failed: list[str] = []
    with _audited_writes(
        state,
        "run.promote_after_restart",
        "info",
        lambda: {"users": [p.slug for p, _, _ in people], "restored": len(restored), "dry_run": dry_run},
    ):
        for person in people:
            try:
                _promote_delivered(ctx, person, restored)
            except Exception as e:
                logger.warning("{}: could not show their rows: {}", person[0].slug, redact(str(e)))
                failed.append(person[0].slug)
    if failed:
        raise RuntimeError(f"could not show the rows of {', '.join(failed)}")
    verb = "Would show" if dry_run else "Showed"
    return {"restored": sorted(restored), "dry_run": dry_run, "detail": f"{verb} {len(restored)} row(s)"}


#: Removals asked for outright, whatever the row says by the time the job runs.
_UNCONDITIONAL_REMOVALS = ("collection.cleanup", "collection.delete")


def _removals_left_behind(state, payload: dict) -> list[tuple[set[int] | None, set[str] | None]]:
    """The removal owed by a narrowing made while Plex could not list its libraries.

    Targeted by the scope the row left minus the one it has now, so a row widened again in the meantime loses
    nothing. A deleted row owes nothing here: the delete queued its own removal of every copy.

    Raises:
        RuntimeError: Plex listed no libraries, so what was left behind is still unknown and the job retries.
    """
    from shortlist.server.db.models import Collection
    from shortlist.server.services.library_index import row_sections

    with state.sessions() as session:
        row = session.query(Collection).filter_by(slug=payload["slug"]).first()
        if row is None:
            return []
        media, library_keys = row.media, list(row.library_keys or [])

    plex = state.run_service.build_context(dry_run=True, plex_only=True).plex
    if not plex.sections():
        raise RuntimeError("Plex listed no libraries, so the ones this row left are unknown")
    left = row_sections(plex, **payload["left_scope"])
    kept = {str(section.key) for section in row_sections(plex, media=media, library_keys=library_keys)}
    stranded = {str(section.key) for section in left} - kept
    return [(None, stranded)] if stranded else []


def _removals_still_owed(state, payload: dict) -> list[tuple[set[int] | None, set[str] | None]]:
    """What a queued row removal still asks for, as ``(only_user_ids, in_sections)`` pairs.

    The job may have waited out a run or an outage, and the owner may have undone the change since. A row
    that is off, deleted or built the other way still owes the whole removal. A row that is on owes it only
    for the people and libraries it no longer builds for. Skipping is privacy-safe: the rows keep their
    labels and every account's exclude stays.
    """
    from shortlist.server.db.models import Collection, CollectionAudience, CollectionUserOverride, User
    from shortlist.server.services.library_index import row_sections

    if payload.get("left_scope") is not None:
        return _removals_left_behind(state, payload)
    only = set(payload["only_user_ids"]) if payload.get("only_user_ids") is not None else None
    # Carried by a NARROWED row: only the libraries it walked away from. Absent means every library.
    sections = set(payload["in_sections"]) if payload.get("in_sections") is not None else None
    asked = [(only, sections)]
    if payload.get("scope") in _UNCONDITIONAL_REMOVALS:
        return asked
    with state.sessions() as session:
        row = session.query(Collection).filter_by(slug=payload["slug"]).first()
        if row is None or not row.enabled or row.build != payload.get("build", "per_person"):
            return asked
        if row.build == "shared" and only is not None:
            return asked  # one collection for everyone: there is no person's copy to remove
        people = session.query(User.id).filter(
            User.enabled.is_(True), User.departed_at.is_(None), User.removed_at.is_(None)
        )
        if row.audience == "subset":
            audience = select(CollectionAudience.user_id).where(CollectionAudience.collection_id == row.id)
            people = people.filter(User.id.in_(audience))
        muted = select(CollectionUserOverride.user_id).where(
            CollectionUserOverride.collection_id == row.id, CollectionUserOverride.muted.is_(True)
        )
        built_for = {user_id for (user_id,) in people.filter(User.id.not_in(muted))}
        everyone = {user_id for (user_id,) in session.query(User.id)}
        shared, media, library_keys = row.build == "shared", row.media, list(row.library_keys or [])

    plex = state.run_service.build_context(dry_run=True, plex_only=True).plex
    built_in = {str(section.key) for section in row_sections(plex, media=media, library_keys=library_keys)}
    stranded = (sections if sections is not None else {str(section.key) for section in plex.sections()}) - built_in
    if shared:
        return [(None, stranded)] if stranded else []
    targeted = only if only is not None else everyone
    dropped = targeted - built_for
    if not dropped:
        return [(only, stranded)] if stranded else []
    owed = [(dropped, sections)]
    if stranded and targeted & built_for:
        owed.append((targeted & built_for, stranded))
    return owed


@handler("row.reconcile")
def _row_reconcile(state, payload: dict) -> dict:
    """Remove a row's collections from Plex after it was deleted, disabled, or lost an audience.

    Durable for the same reason `user.cleanup` is: the previous fire-and-forget call had no retry, so
    a Plex outage at the moment of the edit left the collections on the server with nothing to ever
    revisit them. `reconcile_row_removal` is removal-only and re-reads the server each time, so
    replaying it after a crash is safe.
    """
    from shortlist.server.services.collection_reconcile import reconcile_row_removal

    slug = payload["slug"]
    requested = bool(payload.get("dry_run", False))
    owed = _removals_still_owed(state, payload)
    if not owed:
        return {"removed": [], "dry_run": requested, "detail": f"Row {slug} applies again. Nothing removed."}
    removed: list[str] = []
    # The EFFECTIVE value: `build_context` ORs SHORTLIST_DRY_RUN in below the removal, and auditing the
    # payload's would record a preview as a real deletion. Seeded the same way for a failure before it.
    dry_run = force_dry_run() or requested
    with _audited_writes(
        state,
        payload["scope"],
        "warning",
        lambda: {"slug": slug, "removed": removed, "dry_run": dry_run},
    ):
        for only_user_ids, in_sections in owed:
            dry_run = reconcile_row_removal(
                state,
                slug=slug,
                build=payload.get("build", "per_person"),
                dry_run=requested,
                removed=removed,
                only_user_ids=only_user_ids,
                # Carried in the payload by the DELETE path only: the row is gone by the time a retry runs,
                # so the template it was titled with cannot be looked up any more.
                template=payload.get("template"),
                in_sections=in_sections,
            )
    verb = "Would remove" if dry_run else "Removed"
    return {
        "removed": removed,
        "dry_run": dry_run,
        "detail": f"{verb} {len(removed)} collection(s) for row {slug}",
    }


@handler("watching_account.transfer")
def _watching_account_transfer(state, payload: dict, job_id: int | None = None) -> dict:
    """Replicate one account's watch state onto a watching account.

    The source is the owner unless `from_user_id` names another — and it is read with THAT account's
    own server token, never the admin's, or the owner's history lands on the target while the audit
    row records somebody else as the source.

    On the queue rather than inline in the request for two reasons. It is ~11,000 PMS writes on a
    heavy account, which is minutes of work behind a reverse proxy that will happily time the request
    out at 60s — and the job row means the work still finishes, and is still recoverable from the
    Jobs page, when it does. And it is the only path in Shortlist that can DELETE watch history, so it
    needs the same durable record as every other writer.

    Idempotent, which the queue requires of every handler: the write plan is rebuilt from a fresh read
    of BOTH accounts each attempt, so a replay writes only what is still missing rather than
    re-applying what already landed. The rewatch counts are the case that would break under a naive
    replay, and `WriteOp.scrobbles` carries the shortfall precisely so they do not.
    """
    from shortlist.engine.history import ShareTokenWatchSource
    from shortlist.server.db.models import User
    from shortlist.server.services.user_profiles import user_profile
    from shortlist.server.services.watching_account import PlexStoppedAnswering, transfer_watch_history

    to_user_id = int(payload["to_user_id"])
    ctx, dry_run = _job_context(state, payload, plex_only=True)

    with state.sessions() as session:
        owner = session.query(User).filter(User.user_type == "owner").first()
        if owner is None:
            raise LookupError("No owner account is registered yet. Run a user sync first.")
        source_id = int(payload.get("from_user_id") or owner.id)
        source = session.get(User, source_id)
        target = session.get(User, to_user_id)
        if source is None or target is None:
            raise LookupError("both the source and the target must be known users")
        source_profile = user_profile(source)
        account_id = target.plex_account_id

    # The SOURCE's own token, not the admin's. Reading a shared account with the admin token would
    # replicate the OWNER's watching onto the target while claiming to copy that person's — one
    # account's history silently wearing another's name, which is the failure `_check_pair` guards
    # for the target and nothing guarded for the source while it was hardcoded to the owner.
    #
    # `server_token_for` is the single implementation of the owner/shared/managed split; a second
    # copy here would be a second place to get it wrong.
    source_token = ShareTokenWatchSource(ctx.plex, ctx.plextv, owner_token=ctx.plex.token).server_token_for(
        source_profile
    )
    if not source_token:
        raise LookupError(f"no server token could be obtained for {source.username!r}, so its watching cannot be read")

    token = ctx.plextv.home_user_server_token(account_id)
    with state.sessions() as session:
        report = transfer_watch_history(
            session,
            sessions=state.sessions,
            job_id=job_id,
            from_user_id=source_id,
            to_user_id=to_user_id,
            plex=ctx.plex,
            source_token=source_token,
            target_token=token,
            dry_run=dry_run,
        )
        add_audit(
            session,
            "watching_account.transfer",
            "warning" if report.failed or report.verify_mismatched else "info",
            from_user_id=source_id,
            to_user_id=to_user_id,
            **report.as_dict(),
        )
        session.commit()
        out = report.as_dict()

    if report.unanswered:
        # Raised only now, so the audit row and the copied play events are kept. The retry plans from a
        # fresh read of both accounts and writes only what is still missing.
        raise PlexStoppedAnswering(
            f"Plex did not answer for {report.unanswered:,} change(s). What was written stays, and the rest is "
            "tried again. If it keeps failing, run the copy again once Plex is back."
        )

    out["detail"] = _transfer_detail(report, dry_run)
    return out


def _transfer_detail(report, dry_run: bool) -> str:
    """The Jobs page's line for a history copy: the plan for a preview, what was written for a real one."""
    if dry_run:
        removed = report.unmarks + report.offsets_cleared
        removing = f", removing {removed}" if removed else ""
        return f"Would copy {report.marks} title(s) onto that account{removing} (preview)"
    detail = f"Copied {report.applied:,} of {report.planned:,} change(s) onto that account."
    for number, what in (
        (report.failed, "failed"),
        (report.unreachable, "skipped: libraries it can't see"),
        (report.verify_mismatched, "still different after checking"),
    ):
        if number:
            detail += f" {number:,} {what}."
    return detail


@handler("watching_account.undo")
def _watching_account_undo(state, payload: dict, job_id: int | None = None) -> dict:
    """Put a watching account back exactly as its transfer found it.

    Restores from the snapshot rather than replaying the writes backwards — see `undo_transfer`. Safe
    to replay: the snapshot is stamped `restored_at` on success and a second pass refuses rather than
    planning against a state it no longer describes.
    """
    from shortlist.server.db.models import User
    from shortlist.server.services.watching_account import TransferReport, undo_refusal, undo_transfer

    snapshot_id = int(payload["snapshot_id"])
    with state.sessions() as session:
        snapshot = session.get(WatchStateSnapshot, snapshot_id)
        if snapshot is None:
            raise LookupError("No snapshot with that id. Nothing to restore.")
        user_id = snapshot.user_id
        user = session.get(User, user_id)
        account_id = user.plex_account_id if user else 0
        # Before plex.tv is asked for the account's token: it cannot mint one for someone who left, and
        # that error is retried although no retry can succeed.
        refusal = undo_refusal(user)

    if refusal:
        dry_run = force_dry_run() or bool(payload.get("dry_run"))
    else:
        ctx, dry_run = _job_context(state, payload, plex_only=True)
        token = ctx.plextv.home_user_server_token(account_id)

    with state.sessions() as session:
        if refusal:
            report = TransferReport(dry_run=dry_run, errors=[refusal])
        else:
            report = undo_transfer(
                session,
                sessions=state.sessions,
                job_id=job_id,
                snapshot_id=snapshot_id,
                plex=ctx.plex,
                target_token=token,
                dry_run=dry_run,
            )
        add_audit(
            session,
            "watching_account.undo",
            "info",
            restored_snapshot_id=snapshot_id,
            to_user_id=user_id,
            **report.as_dict(),
        )
        session.commit()
        out = report.as_dict()

    out["detail"] = f"{'Would restore' if dry_run else 'Restored'} {report.planned} change(s) on that account"
    if report.errors:
        out["detail"] = report.errors[0]
    return out


#: How many nights after a seasonal row's turnover the midnight pass keeps converging it. One would be
#: enough if every pass succeeded that night; a failed pass whose retry lands after the next midnight, one
#: deferred behind a run, or one skipped under `paused_all` would otherwise never be redone. Stateless:
#: each night is the same pure comparison, a week back.
_SEASON_TURNOVER_LOOKBACK_DAYS = 7


@handler("rows.visibility")
def _rows_visibility(state, payload: dict) -> dict:
    """Make Plex match today's row day-schedules ("When it appears", issue #102).

    Rows build at 03:30, so a run cannot be what turns a row over: a Monday row would sit on people's
    Home until 03:30 Tuesday, and a weekly-rebuilding row for days. This is what makes a day schedule
    mean anything, and it is why the schedule is a MIDNIGHT job rather than a flag a run reads.

    **This handler keeps no state of its own.** Today's answer is
    ``row_shown_today(show_days, seasons, lead, after, now, catalogue=...)`` — schedule, seasons and
    calendar, nothing else — so there is nothing to cache, nothing to keep in sync, and no ordering rule
    about when to record it. An earlier version cached the last-applied answer per row to skip work, and that cache
    produced two bugs by itself: it recorded rows as converged under ``paused_all``, and again for a
    collection the pass had SKIPPED. Both left a row visible on a day its schedule said to hide it,
    permanently, because the cache then agreed that there was nothing to do. Recomputing is simpler AND
    self-healing — whatever one pass cannot do, the next one does. A seasonal row with no day schedule is
    in the gate only for ``_SEASON_TURNOVER_LOOKBACK_DAYS`` nights after its shown-state changed, so for
    those rows "the next one" is any pass within that week; after it, the promotion of each run that
    covers the row keeps it right.

    **The gate comes first, before anything is built.** ``build_context`` constructs a PMS client (an
    HTTP fetch), plex.tv, TMDB and the curator, so deciding whether there is work AFTER it would make
    the advertised "a quiet night costs nothing" false on every night of the year. A server where no
    row narrows its days — every server, until somebody uses this — does one query and stops.

    The converging night is NOT free, and the docs say so: it runs ``engine_run(ctx, [])``, which is
    a whole privacy sync, then re-promotes every row — or, when the row editor queued it for one row, that
    row alone. That is the price of holding no state, and it is paid only by servers that actually
    schedule a row.

    plex-safety rule 1: this can make a row MORE visible, so every account's excludes are merged and
    CHECKED first, exactly as ``user.restore`` does. Someone may have joined the server while a row was
    hidden, and their share carries no `label!=` exclude for it yet. A failed merge raises, and the
    durable queue retries the whole pass.

    The roster comes from ``enabled_profiles``, NOT a query written here: that is the one place the
    three exclusions live — the ``paused_all`` pause-all switch, an account with a parental
    restriction profile (Plex refuses it a label filter, so it can never have a private row), and a
    individually paused person. This is the first scheduled task that writes to people's shelves, so a
    kill switch it did not honour would be a kill switch in name only.
    """
    from shortlist.engine.pipeline import built_seasons, identity_map, promote_shared_row, promote_user_rows
    from shortlist.engine.row_settings import row_shown_today
    from shortlist.server.db.models import Collection, Delivery
    from shortlist.server.services.context_builder import local_now
    from shortlist.server.services.season_catalogue import load_catalogue

    requested = bool(payload.get("dry_run", False))
    now = local_now()

    # --- the gate: pure DB, no clients, no network -----------------------------------------
    with state.sessions() as session:
        scheduled: dict[str, bool] = {}
        # Every enabled row's answer, scheduled or not: a pass queued for ONE row reports that row, and a
        # seasonal row with no day schedule is missing from `scheduled` on most nights, hidden or shown.
        today: dict[str, bool] = {}
        catalogue = load_catalogue(session)
        for row in session.query(Collection).filter_by(enabled=True):
            calendar = (row.seasons, row.season_lead_days, row.season_after_days)
            shown = today[row.slug] = row_shown_today(row.show_days, *calendar, now, catalogue=catalogue)
            # A seasonal row with no day schedule takes a pass only in the week after a season opens or
            # closes for it (discussion #124) — stateless, since each earlier day's answer is the same pure
            # call — so a server whose only scheduled row is seasonal converges a few weeks a year, not
            # every night. Between those weeks, the runs that cover the row keep it right.
            if row.show_days or (
                row.seasons
                and any(
                    shown != row_shown_today(row.show_days, *calendar, now - timedelta(days=back), catalogue=catalogue)
                    for back in range(1, _SEASON_TURNOVER_LOOKBACK_DAYS + 1)
                )
            ):
                scheduled[row.slug] = shown
        paused_all = bool(SettingsStore(session, state.secrets).get("paused_all"))

    # `payload["row"]` is set when the ROW EDITOR queued this because a row's days changed. It is what
    # puts a row back when its LAST schedule is cleared: `scheduled` no longer holds it, so the gate
    # alone would skip the very pass that shows it again.
    if not scheduled and not payload.get("row"):
        return {"changed": [], "dry_run": requested, "detail": "No row narrows the days it appears on"}
    if payload.get("row") and payload["row"] not in today:
        # Disabled or deleted since it was queued: removing its collections is another job's work.
        return {"changed": [], "dry_run": requested, "detail": f"Row '{payload['row']}' is no longer enabled"}

    if paused_all:
        # The pause-all switch, honoured like every other scheduled task. Nothing is recorded
        # anywhere, so the pass is simply recomputed on the next tick — which is the whole reason this
        # handler keeps no state of its own.
        logger.info("all runs are paused (Settings → System → Run speed) — leaving today's row schedule unapplied")
        return {
            "changed": [],
            "dry_run": requested,
            "detail": f"{len(scheduled)} row(s) are waiting for today's schedule. Everything is paused.",
        }

    # A pass the row editor queued for ONE row applies that row only. Saving one row's seasons must not
    # re-promote every row on the server; the midnight tick, with no row, is the
    # server-wide pass.
    row = payload.get("row") or None
    changed = [row] if row else sorted(scheduled)
    shown = [slug for slug in changed if today[slug]]
    hidden = [slug for slug in changed if not today[slug]]
    parts = []
    if shown:
        parts.append(f"showing {', '.join(shown)}")
    if hidden:
        parts.append(f"hiding {', '.join(hidden)}")
    summary = f"Today's schedule: {' and '.join(parts)}"

    ctx, dry_run = _job_context(state, payload)

    if dry_run:
        # Audited like every other preview (rule 10): a visibility change nobody can account for is
        # the thing the events feed exists to prevent, and `user.hide`/`user.restore` both record one.
        write_audit(
            state,
            "rows.visibility",
            "info",
            scheduled=changed,
            row=row,
            collections=0,
            dry_run=True,
        )
        logger.info("[dry-run] rows.visibility: would converge {}", ", ".join(changed))
        return {"changed": changed, "dry_run": True, "detail": f"Would update {len(changed)} row(s) for today"}

    # Rule 1's ordering, in straight-line code — see the docstring. Rows shown at midnight sit in their
    # library's default slot until the run places them, which is a position, never a visibility.
    _merge_filters(state, ctx, dry_run, "rows.visibility", "applying today's row schedule")

    touched: set[int] = set()
    with state.sessions() as session:
        profiles = [p for p in state.run_service.enabled_profiles(session) if p.plex_account_id]
        # {ratingKey -> row slug} per user, from the delivery ledger. The AUTHORITATIVE answer to
        # "which of this person's rows is this collection": a per-person row's Plex label names the
        # PERSON, not the row (all of Sarah's rows carry `shortlist_sarah`).
        #
        # Through the engine's `identity_map`, not a second copy of the rule written here: an ambiguous
        # key must be DROPPED rather than arbitrated, and that is the branch where guessing wrong
        # promotes a row today's schedule says to hide. One implementation, one set of tests.
        ledger_by_user = identity_map(
            {(d.user_slug, d.collection_slug, d.library_key): d.rating_key for d in session.query(Delivery)}
        )

    # A seasonal row whose new season found nothing in a library still has LAST season's collection there:
    # it stays hidden on the day the season opens rather than being shown under last season's title (#137),
    # when the gate admits the row; a hand-over between seasons, shown on both days, is hidden by the run.
    built_for = built_seasons(ctx)
    # `scheduled`, not "changed": this pass applies today's answer to every scheduled row (or to the one row it
    # was queued for) rather than tracking which ones moved, so calling it "changed" would overstate what the
    # event records (rule 10 — the feed has to be readable as what happened).
    with _audited_writes(
        state,
        "rows.visibility",
        "info",
        lambda: {"scheduled": changed, "row": row, "collections": len(touched), "dry_run": False},
    ):
        for profile in profiles:
            # All-or-nothing on purpose: raising leaves the whole pass owed, and the durable queue retries
            # it with backoff. Carrying on would report a converge that only partly happened.
            promote_user_rows(
                ctx,
                profile,
                {},
                placement_keys=ledger_by_user.get(profile.slug, {}),
                into=touched,
                # A collection this cannot identify is LEFT ALONE. Promotion's no-spec fallback shows the
                # row, which is right for a run and exactly wrong here: a `{top_seed}` row with no ledger
                # key would be promoted onto Home on a day its schedule says to hide it.
                skip_unmatched=True,
                only_row=row,
                built_for=built_for,
            )

        for spec in ctx.config.shared_rows():
            if row is None or spec.slug == row:
                promote_shared_row(ctx, spec, into=touched, built_for=built_for)

    return {"changed": changed, "collections": len(touched), "dry_run": False, "detail": summary}


@handler("notify.send")
def _notify_send(state, payload: dict) -> dict:
    """Post one of the bell's alerts to the owner's webhook.

    The queue's half of `services/notify.py`: decrypt the address, hand the item to the one sender,
    and let anything that goes wrong become an ordinary job failure so the existing backoff and
    dead-letter path apply unchanged. `notify.deliver` has already scrubbed its own error text, so
    `_execute` writes a `Job.error` with no webhook token in it (plex-safety rule 9).

    Idempotent in the sense the queue needs — a replay re-sends the same message rather than doing
    something new — and a duplicate alert is the harmless direction for the failure it reports.
    """
    from shortlist.server.services import notify

    try:
        detail = notify.deliver(DetachedSettings(state.sessions, state.secrets), payload.get("item") or {})
    except notify.NotifyNotConfigured as e:
        # NOT a failure. A failed job dead-letters and raises the in-app "jobs have failed" alert,
        # which would be Shortlist reporting a fault because the owner switched something off
        # between the run failing and this job running. That is a change of mind, not a problem.
        logger.info("notify.send skipped — {}", e)
        # The exception already says WHICH of the two reasons it was — switched off, or no address
        # saved — so naming one here produced two contradictory sentences on the Jobs page.
        return {"sent": False, "detail": f"Not sent: {e}"}
    return {"sent": True, "detail": detail}


# Import after every primitive handler is registered.  The convergence handler
# delegates to this closed registry and must therefore be the final registration.
from shortlist.server.services import convergence as _convergence  # noqa: E402,F401


@handler("assistant.run")
async def _assistant_run(state, payload: dict) -> dict:
    from shortlist.server.assistant.run_adapter import dispatch_assistant_run

    return await dispatch_assistant_run(state, payload)


@handler("assistant.request_send")
async def _assistant_request_send(state, payload: dict, *, job_id: int) -> dict:
    from shortlist.server.assistant.request_adapter import dispatch_assistant_requests

    return await dispatch_assistant_requests(state, payload, job_id=job_id)
