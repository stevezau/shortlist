"""FastAPI app factory: /api routers + SSE + static SPA, one process, one container."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets as pysecrets
from collections.abc import Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from loguru import logger
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response

import shortlist
from shortlist.engine.clients.http_retry import DISK_FULL, is_disk_full
from shortlist.logging_config import configure_logging, normalize_level
from shortlist.server import auth, sso_store, whats_new
from shortlist.server.api import (
    agent_rows,
    ai,
    collections,
    email_template,
    events,
    library,
    movie_nights,
    notifications,
    openrouter,
    picks,
    plans,
    privacy,
    report,
    requests,
    row_ideas,
    runs,
    schedule,
    seasons,
    setup,
    sso,
    suggestions,
    support,
    system,
    themes,
    trailers,
    user_rows,
    users,
    watching_account,
)
from shortlist.server.api import email as email_api
from shortlist.server.api import settings as settings_api
from shortlist.server.base_path import BasePathMiddleware, base_path_from_env, render_shell
from shortlist.server.body_limit import BodyLimitMiddleware
from shortlist.server.coded_error import CodedError, coded_error_response
from shortlist.server.db.models import Job, Run
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.scheduler import build_scheduler
from shortlist.server.services import backup as backups
from shortlist.server.services.audit import add_audit
from shortlist.server.services.email.stop import STOP_PATH
from shortlist.server.services.people.new_accounts import NewAccountWatch
from shortlist.server.services.plans import conversation, sign_in
from shortlist.server.services.requests.watchlist_feed import WatchlistFeedWatch
from shortlist.server.services.runs.service import RunService, missed_by_restart, unpromoted_by_restart
from shortlist.server.services.settings.secrets import SecretBox, write_secret_file
from shortlist.server.services.setup.linked_server import linked_server
from shortlist.server.services.sse import EventBus, close_on_stop_signals
from shortlist.server.services.watching.stream import WatchStream
from shortlist.server.settings_store import SECRET_KEYS, SettingsStore, UnreadableSecret

WEB_DIST = Path(__file__).parent.parent.parent / "web" / "dist"


#: Shortest secret we will trust. `token_urlsafe(48)` yields 64 chars, so anything materially shorter
#: was not written by us — a truncated write, a disk-full first boot, or a `touch`.
_MIN_SECRET_LEN = 32

#: How often boot looks again while something else holds the job queue or the Plex writer lock.
_SETTLE_POLL_S = 1.0


def _instance_secret(config_dir: Path, name: str) -> str:
    """The instance's signing secret, regenerating it if what's on disk is unusable.

    A blank or truncated file used to be returned as-is, and `itsdangerous` will happily sign AND
    verify with an empty key — so a zero-byte `session.secret` meant anyone could forge an owner
    cookie, with nothing logged. Treat too-short as absent: regenerating invalidates live sessions,
    which is the correct trade against accepting a forgeable one.
    """
    path = config_dir / name

    def usable(data: bytes) -> bool:
        return len(data.strip()) >= _MIN_SECRET_LEN

    if not path.exists() or not usable(path.read_bytes()):
        if path.exists():
            logger.warning("{} was empty or truncated — generating a new one (existing sessions end)", name)
        write_secret_file(path, pysecrets.token_urlsafe(48).encode(), usable=usable)
    return path.read_text().strip()


#: How a restore applied (or not) at boot is audited: `backups.apply_pending_restore`'s status -> (scope, level).
_RESTORE_AUDIT = {
    "restored": ("backup.restore", "warning"),
    "failed": ("backup.restore_failed", "error"),
    "expired": ("backup.restore_expired", "warning"),
}


# Baseline response headers. Deliberately NOT a locked-down CSP: Shortlist renders Plex avatars and
# TMDB artwork from hosts that vary per install, and Vite's build emits inline styles — a strict
# policy would blank the UI on somebody else's server, which is how security headers get switched off
# entirely. This is the subset that is safe everywhere.
_SECURITY_HEADERS = {
    # Clickjacking: nothing here should ever be framed.
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'",
    # Stop a browser second-guessing a declared Content-Type (an uploaded "image" sniffed as HTML).
    "X-Content-Type-Options": "nosniff",
    # Don't leak the instance URL — which often carries the server name — to TMDB/plex.tv/GitHub.
    "Referrer-Policy": "same-origin",
    # This app needs none of these.
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), interest-cohort=()",
}


class _SecurityHeaders(BaseHTTPMiddleware):
    """Add the baseline headers to every response, without clobbering one a handler set itself."""

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        for header, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        # HSTS only when the request actually arrived over TLS — sending it over plain HTTP is
        # meaningless, and sending it from a LAN install could strand someone on https they don't have.
        if request.url.scheme == "https":
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response


def _access_args(record: logging.LogRecord) -> tuple | None:
    """uvicorn's access-log arguments ``(client, method, path with query, HTTP version, status)``, else None."""
    args = record.args
    return args if isinstance(args, tuple) and len(args) == 5 else None


class _AccessNoiseFilter(logging.Filter):
    """Drop the access-log lines of successful health checks and event streams, which otherwise flood
    `docker logs` every few seconds and bury the app's own run logs. Every other request is still logged."""

    _NOISY = ("/api/system/health", "/api/events")

    def filter(self, record: logging.LogRecord) -> bool:
        args = _access_args(record)
        if args is None:
            return True
        # `endswith`, because uvicorn logs the path with APP_BASE_PATH still on it.
        path = str(args[2]).partition("?")[0]
        return not (path.endswith(self._NOISY) and int(args[4]) < 400)


class _RedactSsoCallback(logging.Filter):
    """Keep the queries that are credentials out of the access log: the sign-in code and state, and the token of a
    "Stop these emails" link, which never expires."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = _access_args(record)
        if args is not None and any(path in str(args[2]) for path in ("/api/auth/sso/callback?", f"{STOP_PATH}?")):
            record.args = (*args[:2], str(args[2]).partition("?")[0], *args[3:])
        return True


def _open_database_and_wire_state(app: FastAPI, config_dir: Path) -> tuple[dict | None, str | None, Engine]:
    """Apply a queued restore, migrate, open the database and hang the shared services on ``app.state``.

    Returns the restore outcome (``None`` when none was pending), the what's-new notes the owner had
    closed before a restore swapped the database, and the engine (disposed at shutdown).
    """
    # A restore the owner queued is swapped in here, before migrations or anything else opens the
    # database: swapping it under open connections is how a restore gets undone by the very
    # restart it asked for (see `backups.restore_backup`). The notes they had closed are read first,
    # so an older copy does not reopen them.
    closed_notes = (
        backups.read_setting(config_dir, whats_new.SEEN_KEY)
        if (config_dir / backups.RESTORE_PENDING).exists()
        else None
    )
    restore = backups.apply_pending_restore(config_dir)
    run_migrations(config_dir)
    engine = make_engine(config_dir)
    sessions = make_session_factory(engine)
    secret_box = SecretBox(config_dir)
    bus = EventBus()

    app.state.sessions = sessions
    app.state.secrets = secret_box
    app.state.bus = bus
    app.state.session_secret = _instance_secret(config_dir, "session.secret")
    app.state.client_id = _instance_secret(config_dir, "client.id")[:32]
    app.state.run_service = RunService(sessions, bus, secret_box, library_db=config_dir / "library.db")
    app.state.last_movie_night = None  # see `movie_night._night`
    # Handed back so a finished run can drain the queue it was blocking, instead of the jobs
    # waiting out the worker's next 60s tick. Set after construction because `run_pending` needs
    # the whole state (handlers reach for `runs.service`, `secrets`, `sessions`), and that state
    # is not complete until this line.
    app.state.run_service.state = app.state
    app.state.started_at = datetime.now(UTC)
    # Plex tokens minted during setup, held server-side only (account_id -> token).
    app.state.pending_plex_tokens = {}

    def owner_account_id() -> int | None:
        with sessions() as session:
            server = linked_server(session)
            return server.owner_account_id if server else None

    def holds_secrets() -> bool:
        """Is there anything on this instance worth protecting yet?

        A linked server is the obvious case. The subtle one — and the kind that made an earlier
        version of the open-wizard gate a secret-exfiltration hole — is a credential the
        environment seeds with no server row: `PLEX_TOKEN` or `TAUTULLI_APIKEY` (docker-compose
        ships these commented out). Either is a real, working secret an attacker would want.
        "Nobody has claimed it" and "there is nothing to steal" are NOT the same question, and
        only the second one may open the door — so this counts EVERY secret Shortlist stores, not
        just the token (a curator key has no env-seed today, but SECRET_KEYS is the right list
        to guard against, not a hand-picked subset that drifts).
        """
        with sessions() as session:
            if linked_server(session) is not None:
                return True
            store = SettingsStore(session, secret_box)
            # Not `get`: a credential this secret.key cannot decrypt is still one to protect.
            return any(store.has_secret(key) for key in SECRET_KEYS)

    def verify_api_token(token: str) -> bool:
        """True iff ``token`` matches the stored owner API token (decrypted, constant-time compare).

        Fails closed on any error (e.g. a rotated/corrupt secret.key that can't decrypt) — a bad
        token must yield a clean 401, never a 500.
        """
        if not token:
            return False
        try:
            with sessions() as session:
                stored = SettingsStore(session, secret_box).get(auth.API_TOKEN_KEY)
        except Exception:
            logger.exception("API-token verify failed to read/decrypt the stored token")
            return False
        # Bytes, because `compare_digest` raises on non-ASCII text and a header can carry any byte.
        return bool(stored) and hmac.compare_digest(str(stored).encode(), token.encode())

    def sso_connection() -> sso_store.SsoConnection | None:
        """The provider account the current owner connected, or None."""
        owner = owner_account_id()
        with sessions() as session:
            return sso_store.read_connection(SettingsStore(session, secret_box), owner)

    app.state.owner_account_id = owner_account_id
    app.state.sso_connection = sso_connection
    app.state.holds_secrets = holds_secrets
    app.state.verify_api_token = verify_api_token
    return restore, closed_notes, engine


def _seed_settings_and_configure_logging(
    session: Session,
    store: SettingsStore,
    config_dir: Path,
    restore: dict | None,
    closed_notes: str | None,
) -> None:
    """Tidy the settings table, audit a restore, then configure logging from the DB setting."""
    store.purge_legacy()  # drop stale rows from removed settings (e.g. old API-token hash)
    # Heal any secret still stored in the clear — `tmdb.apikey` was, on every install that
    # predates it joining SECRET_KEYS (rule 9). Both results are REPORTED below, after the
    # file sink exists: `configure_logging` attaches /config/logs later, so a log here would be
    # written to a sink that does not exist yet and never reach the log file.
    healed = store.encrypt_plaintext_secrets()
    unreadable = store.undecryptable_secrets()
    store.seed_from_env(dict(os.environ))
    if restore is not None:
        if restore["status"] == "restored":
            whats_new.keep_closed(store, closed_notes)
        # Audited in the database the boot ended up on: the restored one, or the one it kept (rule 10).
        scope, level = _RESTORE_AUDIT[restore["status"]]
        add_audit(session, scope, level, backup=restore["backup"])
        session.commit()
    # Before the wizard can finish, so a fresh install starts with nothing to announce.
    whats_new.initialise(store, shortlist.__version__)
    # Configure logging from the DB setting (seeded from LOG_LEVEL on first boot). The
    # rotating file sink under /config/logs always captures DEBUG, so a quiet console still
    # leaves a full on-disk trail to diagnose a run after the fact.
    (config_dir / "logs").mkdir(parents=True, exist_ok=True)
    configure_logging(store.get("log.level"), log_file=str(config_dir / "logs" / "shortlist.log"))
    # Said again here: the restore is applied before the file sink exists, so a failure reached the console only.
    if restore is not None and restore["status"] != "restored":
        level, outcome = ("ERROR", "failed") if restore["status"] == "failed" else ("WARNING", "had expired")
        logger.log(
            level,
            "restoring the backup {} {}, so the previous database is still in use",
            restore["backup"] or "(unreadable request)",
            outcome,
        )
    if healed:
        logger.warning("encrypted {} setting(s) that were stored in the clear: {}", len(healed), ", ".join(healed))
    if unreadable:
        # Boot DEGRADED rather than refusing to start. The irreversible damage is the
        # overwrite (now prevented in `encrypt_plaintext_secrets`), not the boot — and a
        # crash-loop is the worst possible diagnosis channel on a headless, auto-recreated
        # host, because it removes the UI, which is exactly where these get re-entered.
        logger.error(
            "{} saved credential(s) cannot be decrypted with this /config/secret.key: {}. "
            "They were encrypted with a different key — restore the original secret.key from "
            "a backup, or re-enter them in Settings. Nothing has been overwritten.",
            len(unreadable),
            ", ".join(unreadable),
        )
    # State the console level plainly at boot, so `docker logs` answers "is DEBUG on?" at a
    # glance (the log file is always DEBUG regardless).
    logger.info(
        "logging ready — console at {} (docker logs), file always DEBUG at {}",
        normalize_level(store.get("log.level")),
        config_dir / "logs" / "shortlist.log",
    )


def _abort_orphaned_runs(session: Session, restore: dict | None) -> tuple[list[Run], list[tuple], list[str], bool]:
    """Mark runs a previous process left queued/running as aborted, and commit.

    Returns the aborted runs, the interrupted scheduled runs worth finishing (``missed_by_restart``
    plans), the slugs of people whose delivered rows may not have been put on Home (none after a restore)
    and whether a restore was applied this boot.
    """
    stale = session.query(Run).filter(Run.status.in_(("queued", "running"))).all()
    # Queued assistant work has a durable dispatch job. A committed handoff, however,
    # may already have reached external services and must never be replayed on restart.
    stale = [
        run
        for run in stale
        if not (
            run.trigger == "assistant"
            and run.status == "queued"
            and run.began_at is None
            and not (run.stats or {}).get("assistant_handoff_at")
        )
    ]
    booted_at = datetime.now(UTC)
    # Not after a restore: a run the BACKUP caught mid-flight is history, not a run this restart cut short.
    restored = restore is not None and restore["status"] == "restored"
    unfinished = [] if restored else [plan for run in stale if (plan := missed_by_restart(session, run, booted_at))]
    unpromoted = [] if restored else sorted({slug for run in stale for slug in unpromoted_by_restart(session, run)})
    for run in stale:
        if run.trigger == "assistant" and (run.stats or {}).get("assistant_handoff_at"):
            run.stats = {**run.stats, "assistant_outcome_unknown": True}
        run.status = "aborted"
        run.finished_at = booted_at
    if stale:
        logger.warning("aborted {} orphaned run(s) from a previous process", len(stale))
    session.commit()
    return stale, unfinished, unpromoted, restored


def _recover_from_previous_process(
    sessions: sessionmaker[Session], stale: list[Run], unpromoted: list[str], restored: bool
) -> int | None:
    """Notify about cut-short runs and requeue the jobs a previous process died inside.

    Returns the id of the privacy pass queued for the cut-short runs, or None when there was nothing to
    queue or it could not be queued.
    """
    crashed_runs = len(stale)
    if not restored:
        from shortlist.server.services import notify

        # `run.stopped`: a restart cut these short. Not after a restore — those are history.
        for run in stale:
            notify.enqueue_run_outcome(sessions, run.id)

    # Requeue jobs a previous process died inside. Handlers are idempotent (converge-to-desired,
    # never a delta), so replaying is safe — and losing the work is not: a disable cleanup lost to
    # a restart is never retried by anything, because no run revisits a disabled user.
    from shortlist.server.assistant.run_spend import recover_assistant_run_calls
    from shortlist.server.services.jobs import recover_stale
    from shortlist.server.services.requests.actions import recover_abandoned_request_dispatches

    recover_stale(sessions, boot=True)
    recover_abandoned_request_dispatches(sessions)  # after `recover_stale`: it reads which jobs are still open
    recover_assistant_run_calls(sessions)

    # A run the previous process died inside can leave rows delivered but not yet promoted, and a first row can
    # show in the Collections tab until its exclude lands. This pass settles share filters at boot (before any
    # resume run, see `_settle_filters_then_resume`) instead of at the next scheduled privacy sync, and it
    # covers runs started by hand, which are not restarted.
    # An interrupted scheduled run also gets one resume run (`_resume_interrupted_runs`). A full rebuild waits for
    # the schedule, so a crash loop cannot re-curate the whole server over and over.
    from shortlist.server.services.job_catalog import RUN_PROMOTE_ATTEMPTS
    from shortlist.server.services.jobs import enqueue

    job_id = None
    if crashed_runs:
        try:
            job_id = enqueue(sessions, "privacy.sync", {})
        except Exception:
            logger.exception(
                "{} run(s) were interrupted by a restart and the privacy sync was not queued. "
                "The next scheduled privacy sync covers it",
                crashed_runs,
            )
        else:
            logger.warning(
                "{} run(s) were interrupted by a restart — queued a privacy sync to make the server consistent",
                crashed_runs,
            )
    if unpromoted:
        # After the privacy pass in the queue. The job merges every filter itself, so it is safe in any order.
        try:
            enqueue(sessions, "run.promote", {"slugs": unpromoted}, max_attempts=RUN_PROMOTE_ATTEMPTS)
        except Exception:
            logger.exception("the rows a restart left hidden were not queued to be shown. The next run shows them")
    return job_id


async def _settle_filters_then_resume(app: FastAPI, privacy_job_id: int, unfinished: list[tuple]) -> None:
    """Run the owed privacy pass to its end, then start the resume runs.

    A queued run blocks every writer job, so a resume run started first keeps the pass waiting until it
    ends, while a first row can be seen by other accounts. The resume run does not write that exclude
    early: its people already have a row on the server. A pass that fails stays queued for its retry and
    the runs are resumed anyway.
    """
    from shortlist.server.services import jobs

    try:
        while True:
            await jobs.drain_kind(app.state, "privacy.sync")
            with app.state.sessions() as session:
                job = session.get(Job, privacy_job_id)
                # Untried: something else held the queue or the writer lock, so nothing has run it yet.
                waiting = job is not None and (job.status == "running" or (job.status == "queued" and not job.attempts))
            if not waiting:
                break
            await asyncio.sleep(_SETTLE_POLL_S)
    except Exception:
        logger.exception("the privacy sync owed after a restart could not be run; it stays queued")
    await _resume_interrupted_runs(app, unfinished)


async def _resume_interrupted_runs(app: FastAPI, unfinished: list[tuple]) -> None:
    """Finish, once, a scheduled run a restart cut short, for the people it never reached."""
    # An auto-updater replacing the container mid-run otherwise costs them a day (see `missed_by_restart`).
    for user_ids, collection_ids in unfinished:
        try:
            await app.state.run_service.start_run(
                trigger="resume", dry_run=False, user_ids=user_ids, collection_ids=collection_ids
            )
            logger.warning(
                "a scheduled run was cut short by a restart — rebuilding the {} person(s) it never reached",
                len(user_ids),
            )
        except Exception:
            logger.exception("could not start the run that finishes an interrupted scheduled run")


async def _drain_playback(app: FastAPI) -> None:
    """Run what a live event queued. Every kind here reads only, so none can start a Plex write."""
    from shortlist.server.services import jobs

    await jobs.drain_kind(app.state, "watch.reconcile")
    await jobs.drain_kind(app.state, "rows.watch_refresh")
    await jobs.drain_kind(app.state, "library.update")


def _start_watch_stream(app: FastAPI) -> tuple[WatchStream, asyncio.Task]:
    """Start the live playback listener as a background task."""

    # A long-lived socket rather than a scheduled job, because the
    # thing it captures — someone STARTING something and giving up — exists nowhere else: Plex's
    # own history log records completions only, so a poll of any frequency would miss it. It
    # reconnects on its own and every gap it leaves is repaired by the play log on the next sweep,
    # so a failure here degrades the data rather than breaking the app.
    # `drain=`: the listener wakes the job worker the moment it queues a credit pass, instead of
    # the job sitting out the worker's 60s tick. Measured before this: 87s from pressing play to
    # the dashboard, 58.6s of it queue wait for 0.5s of work.
    watch_stream = WatchStream(
        app.state.sessions,
        app.state.run_service.build_context,
        # `drain_kind`, not `drain_now`: a playback event may only run the read-only credit
        # pass it asked for. Draining the whole queue let pressing play start a plex.tv write.
        drain=lambda: _drain_playback(app),
    )
    app.state.watch_stream = watch_stream
    return watch_stream, asyncio.create_task(watch_stream.run())


def _warn_if_safe_mode_is_set_or_misspelt() -> None:
    from shortlist.server.safe_mode import force_dry_run, misconfigured_dry_run

    if force_dry_run():
        logger.warning("SHORTLIST_DRY_RUN is ON — safe mode: nothing will be written to Plex/plex.tv")
    elif (bad := misconfigured_dry_run()) is not None:
        logger.warning("SHORTLIST_DRY_RUN={!r} is not a recognized value (use 1/true/yes/on) — safe mode is OFF", bad)


async def _shutdown_services(
    app: FastAPI,
    bus: EventBus,
    scheduler: AsyncIOScheduler | None,
    watch_stream: WatchStream | None,
    stream_task: asyncio.Task | None,
    resume_task: asyncio.Task | None,
    engine: Engine,
    watches: Sequence[NewAccountWatch | WatchlistFeedWatch] = (),
) -> None:
    """Stop everything `lifespan` started, in dependency order; the awaited teardown steps each run even if one
    before them raises (the synchronous stops are not guarded)."""
    from shortlist.server.services import jobs

    app.state.shutting_down = True  # a timer refused new work from here on is not a fault to report
    # First: what follows can wait on a long job, and a run not yet told to stop would keep delivering meanwhile.
    app.state.run_service.request_stop()
    conversation.closing.set()  # nothing waits on for its turn on an AI plan
    sign_in.cancel(app.state)
    bus.close()
    if resume_task is not None:
        # A pass already running is the job queue's, which `shutdown_background` waits for below.
        resume_task.cancel()
    if scheduler is not None:
        scheduler.shutdown(wait=False)
    if watch_stream is not None:
        watch_stream.stop()
    # Awaited, not just cancelled: `run()` closes every in-flight session on its way out, and
    # cancelling immediately makes that unreachable — every open session would survive the
    # restart with no `ended_at`, reading as "still playing" for ever.
    try:
        await asyncio.gather(*(watch.stop() for watch in watches))
        if resume_task is not None:
            await asyncio.gather(resume_task, return_exceptions=True)
        if stream_task is not None:
            try:
                await asyncio.wait_for(stream_task, timeout=5)
            except (TimeoutError, asyncio.CancelledError):
                stream_task.cancel()
                await asyncio.gather(stream_task, return_exceptions=True)
    finally:
        try:
            if watch_stream is not None:
                await watch_stream.shutdown()
        finally:
            # Cancelled callers can still own executor threads. Jobs may launch runs, so
            # join in that order before disposing the pool both services use.
            try:
                await jobs.shutdown_background(app.state)
            finally:
                try:
                    await app.state.run_service.shutdown()
                finally:
                    engine.dispose()


def _bundle_file(web_root: Path, path: str) -> Path | None:
    """The file of the web bundle that a request path names, or None when it names none.

    Args:
        web_root: The resolved bundle folder.
        path: The caller-controlled request path, already percent-decoded.

    Returns:
        A file inside ``web_root``, or None.
    """
    # Containment guard: uvicorn does NOT collapse `..`/`%2e%2e`, so a crafted `../../config/secret.key` would
    # otherwise escape the bundle and leak the Fernet key + DB. Resolve and require the target stays inside
    # web_root before serving it as a file (plex-safety: secrets never leave the box).
    try:
        target = (web_root / path).resolve()
        return target if target.is_relative_to(web_root) and target.is_file() else None
    except (OSError, ValueError):
        # A null byte, or a segment longer than the filesystem allows: no such file.
        return None


def create_app(config_dir: Path | None = None, *, background: bool = True) -> FastAPI:
    """Build the app. `background=False` is for tests: the lifespan then starts neither the scheduler (with its
    job worker) nor the Plex listeners. The server never passes it."""
    config_dir = config_dir or Path(os.environ.get("SHORTLIST_CONFIG", "/config"))
    config_dir.mkdir(parents=True, exist_ok=True)
    # Quiet uvicorn's per-request access log for the noise endpoints, so a run's DEBUG narration is
    # actually readable in `docker logs`.
    logging.getLogger("uvicorn.access").addFilter(_AccessNoiseFilter())
    logging.getLogger("uvicorn.access").addFilter(_RedactSsoCallback())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from shortlist.server.services import jobs

        # Read at startup rather than closed over, so one app can be started against a fresh config
        # dir each time: the test suite reuses one app per worker, because FastAPI builds every
        # route's request state on an app's first request (~0.12s for ~190 routes).
        config_dir: Path = app.state.config_dir
        jobs.start_background(app.state)
        app.state.shutting_down = False
        conversation.closing.clear()
        restore, closed_notes, engine = _open_database_and_wire_state(app, config_dir)
        sessions = app.state.sessions
        bus = app.state.bus

        with sessions() as session:
            store = SettingsStore(session, app.state.secrets)
            _seed_settings_and_configure_logging(session, store, config_dir, restore, closed_notes)
            stale, unfinished, unpromoted, restored = _abort_orphaned_runs(session, restore)
        privacy_job_id = _recover_from_previous_process(sessions, stale, unpromoted, restored)

        scheduler = None
        if app.state.background:
            scheduler = build_scheduler(app)
            scheduler.start()
            app.state.scheduler = scheduler

        resume_task = None
        # At once, not when the queue is next looked at: any run killed part way, started by hand too, can leave a
        # first row in others' Collections tabs. With no server linked there are no share filters to settle.
        if privacy_job_id is not None and app.state.owner_account_id() is not None:
            resume_task = asyncio.create_task(_settle_filters_then_resume(app, privacy_job_id, unfinished))
        else:
            await _resume_interrupted_runs(app, unfinished)
        watch_stream = stream_task = None
        watches: list[NewAccountWatch | WatchlistFeedWatch] = []
        if app.state.background:
            watch_stream, stream_task = _start_watch_stream(app)
            app.state.new_accounts = NewAccountWatch(app.state)
            app.state.watchlist_feed = WatchlistFeedWatch(app.state)
            watches = [app.state.new_accounts, app.state.watchlist_feed]
            for watch in watches:
                watch.start()
        _warn_if_safe_mode_is_set_or_misspelt()
        sign_in.clear_leftovers(app.state)
        # A stop signal ends the open event streams, which uvicorn otherwise waits on before shutting down.
        close_on_stop_signals(bus, asyncio.get_running_loop())
        logger.info("shortlist server up (config: {})", config_dir)
        try:
            from shortlist.server.assistant.runtime import assistant_lifespan

            async with assistant_lifespan(app):
                yield
        finally:
            await _shutdown_services(app, bus, scheduler, watch_stream, stream_task, resume_task, engine, watches)
            logger.info("shutdown complete: scheduler and playback listener stopped, database closed")

    # The interactive API docs + schema disclose the whole API surface unauthenticated. They're off
    # by default (nothing sensitive, but no reason to advertise); set SHORTLIST_ENABLE_DOCS=1 to
    # re-enable them for local development.
    docs_enabled = os.environ.get("SHORTLIST_ENABLE_DOCS") == "1"
    app = FastAPI(
        title="Shortlist",
        version=shortlist.__version__,
        lifespan=lifespan,
        docs_url="/api/docs" if docs_enabled else None,
        openapi_url="/api/openapi.json" if docs_enabled else None,
    )
    app.state.config_dir = config_dir
    app.state.background = background
    # Added before the headers, which therefore go on its 413 too.
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(_SecurityHeaders)

    async def unreadable_secret(_request: Request, exc: UnreadableSecret) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # The usual answer repeats what was sent, and a pasted sign-in address holds a one-time code.
        if request.url.path.endswith("/plans/sign-in/code"):
            return JSONResponse({"detail": "Paste everything the sign-in page asks you to copy."}, 422)
        if request.url.path.endswith("/openrouter/sign-in/finish"):
            return JSONResponse({"detail": "Paste the code OpenRouter shows you."}, 422)
        try:
            return await request_validation_exception_handler(request, exc)
        except ValueError:  # it repeats what was sent, and a NaN cannot be sent back
            return JSONResponse({"detail": [{k: e[k] for k in ("type", "loc", "msg")} for e in exc.errors()]}, 422)

    # Nearly always what was sent, but our own mistake would look the same, so both leave their traceback in the log.
    async def number_too_large(request: Request, exc: OverflowError) -> JSONResponse:
        logger.opt(exception=exc).warning("{} {} was refused: a number too large", request.method, request.url.path)
        return JSONResponse({"detail": "That number is too large. Enter a smaller one."}, status_code=422)

    async def unusable_character(request: Request, exc: UnicodeEncodeError) -> JSONResponse:
        logger.opt(exception=exc).warning("{} {} was refused: an unusable character", request.method, request.url.path)
        return JSONResponse(
            {"detail": "That holds a character Shortlist can't use here. Delete it and try again."}, 422
        )

    async def database_failure(request: Request, exc: OperationalError) -> JSONResponse:
        if not is_disk_full(exc):
            raise exc
        logger.error("{} {} was not saved: the disk is full", request.method, request.url.path)
        return JSONResponse({"detail": DISK_FULL}, status_code=507)

    app.add_exception_handler(OperationalError, database_failure)
    app.add_exception_handler(UnreadableSecret, unreadable_secret)
    app.add_exception_handler(RequestValidationError, invalid_request)
    app.add_exception_handler(OverflowError, number_too_large)
    app.add_exception_handler(UnicodeEncodeError, unusable_character)
    app.add_exception_handler(CodedError, coded_error_response)

    # Added last so it runs first, before routing.
    app_base_path = base_path_from_env()
    # Read by `auth` to scope the session cookie; always set, so nothing has to guess.
    app.state.base_path = app_base_path
    if app_base_path:
        # Said out loud once at startup: when a subpath install is misconfigured the symptom is a
        # blank page, and the first question is always "what does the app think its prefix is".
        logger.info("serving under the base path {} (APP_BASE_PATH)", app_base_path)
        app.add_middleware(BasePathMiddleware, base_path=app_base_path)

    app.include_router(auth.router, prefix="/api")
    app.include_router(sso.router, prefix="/api")
    for module in (
        setup,
        ai,
        users,
        user_rows,
        picks,
        privacy,
        runs,
        collections,
        agent_rows,
        row_ideas,
        openrouter,
        plans,
        library,
        movie_nights,
        trailers,
        suggestions,
        seasons,
        themes,
        requests,
        settings_api,
        system,
        events,
        report,
        notifications,
        schedule,
        support,
        watching_account,
        email_api,
        email_template,
    ):
        app.include_router(module.router, prefix="/api")
    app.include_router(email_api.stop_router, prefix="/api")

    from starlette.routing import Route

    from shortlist.server.assistant.ask_routes import router as ask_router
    from shortlist.server.assistant.routes import catalog_router
    from shortlist.server.assistant.routes import router as assistant_router
    from shortlist.server.assistant.runtime import AssistantEndpoint
    from shortlist.server.assistant_auth.routes import create_assistant_auth_router

    app.include_router(assistant_router, prefix="/api")
    app.include_router(catalog_router, prefix="/api")
    app.include_router(ask_router, prefix="/api")
    app.include_router(create_assistant_auth_router())
    app.router.routes.append(Route("/mcp", AssistantEndpoint(app), methods=["GET", "POST", "DELETE"]))

    if WEB_DIST.exists():
        app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")
        web_root = WEB_DIST.resolve()
        # `.resolve()`d because `target` is: the comparison below now decides whether the
        # rewritten shell is served at all, and a symlinked index.html would fail it silently.
        index = (web_root / "index.html").resolve()
        #: `index.html` is the only file that NAMES the hashed bundles, so it is the one file a
        #: browser must never reuse without asking. It was served with no `cache-control` at all,
        #: which leaves the browser to guess from `last-modified` — and a browser that guesses "still
        #: fresh" keeps both the old shell AND the old bundle it names, so a deploy is invisible
        #: until someone hard-refreshes. Reported 2026-08-25: an owner looking straight at wording
        #: that had already shipped. `no-cache` means revalidate, not "do not store".
        #: It does NOT currently save the round trip: `FileResponse` sets an `etag` but does no
        #: conditional handling — `is_not_modified` lives in `StaticFiles`, which this route does
        #: not use — so an unchanged shell is still answered with a full 200. The validator is worth
        #: sending anyway, because a caching proxy in front of us can act on it even though we don't.
        SHELL_HEADERS = {"cache-control": "no-cache, must-revalidate"}

        # Rendered once: APP_BASE_PATH cannot change without a restart. Only ever built when
        # there IS a prefix to write in, so a root install keeps serving the file straight off disk
        # — same bytes, same `etag`/`last-modified` headers, no behaviour to re-verify.
        shell_html = (
            render_shell(index.read_text(encoding="utf-8"), app_base_path)
            if app_base_path and index.is_file()
            else None
        )
        # A rewritten shell is not the file on disk, so `FileResponse`'s validators (built from
        # mtime + size) would describe the wrong bytes. Hash what we actually serve instead: a
        # caching proxy in front of a subpath install is the whole point of this feature, and a
        # response with no validator is one it can never revalidate cheaply.
        shell_headers = SHELL_HEADERS
        if shell_html is not None:
            digest = hashlib.md5(shell_html.encode("utf-8"), usedforsecurity=False).hexdigest()
            shell_headers = SHELL_HEADERS | {"etag": f'"{digest}"'}

        def shell_response() -> Response:
            if shell_html is None:
                return FileResponse(index, headers=SHELL_HEADERS)
            return HTMLResponse(shell_html, headers=shell_headers)

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str):  # SPA fallback: every non-API path serves the app shell
            if path == "api" or path.startswith("api/"):
                # Not a page: an endpoint that does not exist. The shell here answered a removed or misspelt
                # endpoint with HTML and a 200, so a JSON client parsed a web page and "this endpoint is gone"
                # could only be checked on a server whose SPA had not been built.
                raise HTTPException(status_code=404)
            target = _bundle_file(web_root, path) if path else None
            # `/index.html` needs the same rewrite as the fallback shell.
            if target is None or target == index:
                return shell_response()
            return FileResponse(target)

    return app


def __getattr__(name: str) -> FastAPI:
    """``main:app``, the uvicorn target in the container, built only when it is asked for.

    Building it at import gave `uvicorn --factory` (devrun.sh) a second app it never served.
    """
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()["app"] = app = create_app()
    return app
