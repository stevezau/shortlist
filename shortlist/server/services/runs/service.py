"""Run service — the server's run orchestrator, and nothing else.

Executes runs in a worker thread (the engine is sync) and emits SSE progress. A `runs` row is
inserted BEFORE execution so a container restart can see and abort orphaned runs. Cancellation,
the one-run-at-a-time lock and the Plex writer lock live here; everything a run *needs* is a
collaborator this module owns and delegates to:

* ``context_builder.ContextBuilder`` — clients, engine config, user profiles.
* ``runs.log.RunLogBuffer`` — the live narration tail and its batched durable writes.
* ``watching.sync.WatchSync`` — the watched-set cache top-up and the nightly read-only sweep.
* ``runs.persistence`` — run/run_user/pick/event rows, the approval inbox, and retention.

The thin methods below those section banners exist because `RunService` is the public surface:
`app.state.run_service` is how the API layer, the job queue and the scheduler reach all of this.
"""

from __future__ import annotations

import asyncio
import functools
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args

from loguru import logger
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

import shortlist
from shortlist.engine.clients.mdblist import MdbListClient
from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.context import EngineContext
from shortlist.engine.models import EngineConfig, RequestConfig, RequestSources, RunReport, UserProfile
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.provider_calls import ProviderCallGuard
from shortlist.engine.requests.missing import AcquisitionGuard
from shortlist.server.db.models import Collection, RowRefresh, Run, RunTrigger, RunUser, User
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services import jobs, notify, write_audit
from shortlist.server.services.agents.lists import deps_from
from shortlist.server.services.agents.rotation import make_missing_lists
from shortlist.server.services.report_cache import invalidate_report_cache
from shortlist.server.services.requests import arrivals, suggestions
from shortlist.server.services.rows.poster_service import PosterStudio
from shortlist.server.services.rows.title_clashes import row_template
from shortlist.server.services.runs import persistence as run_persistence
from shortlist.server.services.runs import pick_outcomes
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.runs.log import RunLogBuffer, capture_warnings, problem_line
from shortlist.server.services.setup.plex_reachability import error_text, log_failure
from shortlist.server.services.sse import EventBus
from shortlist.server.services.task_drain import finish_tasks
from shortlist.server.services.trailers import overseerr
from shortlist.server.services.trailers.prepare import queue_first
from shortlist.server.services.watching import refresh as watch_refresh
from shortlist.server.services.watching.sync import WatchSync, WatchSyncCounts
from shortlist.server.settings_store import SettingsStore

#: How long after it started a scheduled run cut short by a restart is still worth finishing. Past this a
#: daily row's next scheduled run is closer than the rebuild would be.
RESUME_WITHIN = timedelta(hours=20)

#: Waits between attempts to record a failed run. What fails a run is often a locked database, which also
#: refuses this write, and a run left "running" blocks clearing history and early request runs.
_ERROR_WRITE_WAITS_S = (1.0, 5.0)

#: `Run.stats` key: the run finished putting its rows on Home (`EngineContext.on_promoted`).
_PROMOTED = "promotion_finished"


def _scope_of(stats: dict) -> dict:
    """The (user, row) slugs a run covers, kept after the run finishes.

    `expected_*` are dropped when a run is finalized (the Runs page reads them only for in-flight runs), so
    the early-update poll (#191) reads this copy to know what a finished run covered.
    """
    return {
        "user_slugs": [u["slug"] for u in stats.get("expected_users", [])],
        "row_slugs": [r["slug"] for r in stats.get("expected_rows", [])],
    }


def missed_by_restart(session: Session, run: Run, now: datetime) -> tuple[list[int], list[int]] | None:
    """``(user ids, collection ids)`` a scheduled run cut short by a restart never built, or None.

    Owner decision 2026-09-14: finish it once, for only the people it had not reached. Only a SCHEDULED
    run qualifies (a run someone started by hand is theirs to start again), never a dry run, never one the
    owner cancelled, and never the resumed run itself, so a restart loop cannot re-curate the server over and
    over. People and rows switched off since are left out. Shared rows are not rebuilt: a run scoped to some
    people never builds them (`EngineConfig.users_scoped`), and they rebuild on the next full run.

    Args:
        session: an open session.
        run: a run the previous process died inside, still carrying its `stats`.
        now: the boot time.
    """
    if run.trigger != "schedule" or run.dry_run or run.started_at is None:
        return None
    started = run.started_at
    if now - started > RESUME_WITHIN:
        return None
    stats = run.stats if isinstance(run.stats, dict) else {}
    if stats.get("cancel_requested"):
        return None
    user_slugs = [u.get("slug") for u in stats.get("expected_users") or [] if isinstance(u, dict)]
    row_slugs = [r.get("slug") for r in stats.get("expected_rows") or [] if isinstance(r, dict)]
    reached = {user_id for (user_id,) in session.query(RunUser.user_id).filter(RunUser.run_id == run.id)}
    users = sorted(
        user_id
        for (user_id,) in session.query(User.id).filter(User.slug.in_(user_slugs), User.enabled.is_(True))
        if user_id not in reached
    )
    per_person = session.query(Collection.id).filter(
        Collection.slug.in_(row_slugs), Collection.enabled, Collection.build != "shared"
    )
    rows = sorted(row_id for (row_id,) in per_person)
    return (users, rows) if users and rows else None


def unpromoted_by_restart(session: Session, run: Run) -> list[str]:
    """Slugs of the people a run cut short by a restart delivered rows to and may never have put on Home.

    Any run that wrote to Plex, however it was started: promoting what is already delivered builds nothing.

    Args:
        session: an open session.
        run: a run the previous process died inside, still carrying its `stats`.
    """
    if run.trigger == "watch":  # it builds no collection and promotes none
        return []
    stats = run.stats if isinstance(run.stats, dict) else {}
    if run.dry_run or stats.get(_PROMOTED):
        return []
    delivered = session.query(User.slug).join(RunUser, RunUser.user_id == User.id)
    return sorted(
        slug for (slug,) in delivered.filter(RunUser.run_id == run.id, RunUser.status.in_(("ok", "cold_start")))
    )


def _expected_users(profiles: list[UserProfile]) -> list[dict]:
    """The people a run is for, as its stats list them before anybody is built."""
    return [{"slug": p.slug, "username": p.username, "display_name": p.nickname or p.username} for p in profiles]


def _engine_run_logged(
    run_id: int, log_sink: Callable[[dict], None], ctx: EngineContext, profiles: list, report: RunReport
) -> RunReport:
    """The engine run, with its warnings and errors copied into the run's own activity log. ``report`` is the
    caller's, so what was recorded on it survives the run raising.

    Called ON the executor thread, because the capture is scoped by a contextvar and has to be set on
    the thread doing the work — set in the event loop it would reach nothing the engine does.
    """
    with capture_warnings(run_id, log_sink):
        report = engine_run(ctx, profiles, report=report)
    report.ai_stopped = getattr(getattr(ctx, "curator", None), "stopped", "")
    # The engine sees only a poster artist; the images the AI one paid for are counted by the studio itself.
    if isinstance(ctx.poster_artist, PosterStudio):
        report.ai_posters_made = ctx.poster_artist.images_generated
        report.ai_posters_failed = ctx.poster_artist.images_failed
    return report


def record_seerr_identities(sessions: sessionmaker[Session], seen: dict[int, dict]) -> int:
    """Store the identity of each chosen Overseerr account that has none yet; returns how many were stored.

    Only a NULL identity is filled: one already stored is what a later mismatch is judged against.
    """
    recorded = 0
    with sessions() as session:
        for account_id, identity in seen.items():
            recorded += (
                session.query(User)
                .filter(User.seerr_user_id == account_id, User.seerr_identity.is_(None))
                .update({User.seerr_identity: identity}, synchronize_session=False)
            )
        session.commit()
    return recorded


class RunService:
    def __init__(
        self, session_factory: sessionmaker[Session], bus: EventBus, secret_box, *, library_db: Path | None = None
    ):
        self._sessions = session_factory
        self._bus = bus
        self._secrets = secret_box
        self._ctx = ContextBuilder(
            session_factory, secret_box, bus, library_db=library_db, app_state=lambda: self.state
        )
        self._lock = asyncio.Lock()  # one run at a time; nightly + manual runs must not overlap
        # SQLite is single-writer, but the engine finishes users on a thread POOL — so the live
        # per-user persist (below) must serialize its commits across those worker threads.
        self._persist_lock = threading.Lock()
        # run_id -> cancel flag for the one in-flight run, so the /cancel endpoint can ask the engine
        # to stop. The engine checks it before each user (cooperative), so an in-flight user finishes.
        self._cancels: dict[int, threading.Event] = {}
        # Runs whose engine has returned and whose results are being saved; see `cancel_run_off_loop`.
        self._settling: set[int] = set()
        # Runs whose cancel flag shutdown set, as opposed to a person; see `request_stop`.
        self._interrupted: set[int] = set()
        #: The run now executing is only asking the AI for first lists. It writes nothing to Plex until it takes
        #: the writer lock, so writer jobs (the privacy sync among them) go on meanwhile.
        self.making_lists = False
        self._tasks: set[asyncio.Task] = set()  # strong refs so in-flight runs aren't GC'd
        self._closing = False
        self._log = RunLogBuffer(session_factory)
        self._watch = WatchSync(session_factory, bus)
        # `app.state`, assigned by `main.create_app` right after this object exists. Only used to
        # drain the job queue when a run ends; None in tests that build a RunService directly.
        self.state = None

    async def shutdown(self) -> None:
        """Finish owned runs and watch syncs before the application closes its database."""
        self.request_stop()
        await finish_tasks(self._tasks)

    def request_stop(self) -> None:
        """Refuse new work and ask every run to stop, without waiting for any of them. Safe to call twice.

        A running run finishes the people in flight, merges filters and promotes; a queued one does not
        start. The run log is flushed here because the process may be killed before the run ends.
        """
        self._closing = True
        for run_id, cancel in self._cancels.items():
            if not cancel.is_set() and run_id not in self._settling:
                self._interrupted.add(run_id)
                cancel.set()
            self.flush_run_log(run_id)

    # -- run narration (delegated to RunLogBuffer) ---------------------------------------

    def _new_run_log(self, run_id: int) -> Callable[[dict], None]:
        return self._log.start(run_id)

    def flush_run_log(self, run_id: int) -> None:
        self._log.flush(run_id)

    def run_log(self, run_id: int, after_seq: int | None = None) -> list[dict]:
        return self._log.lines(run_id, after_seq)

    # -- context assembly (delegated to ContextBuilder) ----------------------------------

    @property
    def library_table(self):
        """The searchable copy of the libraries (`ContextBuilder.library_table`)."""
        return self._ctx.library_table

    @property
    def embedder(self):
        """What makes the library's vectors (`ContextBuilder.embedder`)."""
        return self._ctx.embedder

    def similar_titles(self):
        """The search by what titles are about, None when it is off (`ContextBuilder.similar_titles`)."""
        return self._ctx.similar_titles()

    def build_context(
        self,
        *,
        dry_run: bool,
        loop: asyncio.AbstractEventLoop | None = None,
        run_id: int | None = None,
        log_sink: Callable[[dict], None] | None = None,
        collection_ids: list[int] | None = None,
        plex_only: bool = False,
        session: Session | None = None,
        call_guard: ProviderCallGuard | None = None,
        acquisition_guard: AcquisitionGuard | None = None,
    ) -> EngineContext:
        """The engine context for any Plex-touching path.

        ``plex_only`` builds just the PMS + plex.tv + history source (see
        ``ContextBuilder.build_plex_only``) — for the handlers that only walk collections under a
        label and would otherwise be coupled to TMDB, the LLM provider and the poster studio.
        """
        # Safe-mode chokepoint: EVERY Plex-touching path (runs AND the manual row
        # delete/rename/poster-reset/disable-user reconciles) gets its context here, so forcing
        # dry-run on the built context makes SHORTLIST_DRY_RUN cover all of them. Callers read the
        # effective value back off `ctx.config.dry_run`.
        dry_run = force_dry_run() or dry_run
        if plex_only:
            return self._ctx.build_plex_only(dry_run=dry_run)
        return self._ctx.build(
            dry_run=dry_run,
            loop=loop,
            run_id=run_id,
            log_sink=log_sink,
            collection_ids=collection_ids,
            session=session,
            **(
                {"call_guard": call_guard, "acquisition_guard": acquisition_guard}
                if call_guard is not None or acquisition_guard is not None
                else {}
            ),
        )

    def build_requests_context(self) -> tuple[RequestConfig | None, TmdbClient]:
        """Requests config + TMDB client for the approval inbox's manual send — no Plex/LLM I/O."""
        return self._ctx.build_requests_only()

    def build_tmdb_only(self) -> TmdbClient | None:
        """A TMDB client, or None without an API key — for the season editor (issue #137)."""
        return self._ctx.build_tmdb_only()

    def build_mdblist_only(self) -> MdbListClient | None:
        """An MDBList client, or None without an API key, for the scores in an email."""
        return self._ctx.build_mdblist_only()

    def engine_config(
        self, session: Session, store: SettingsStore, *, dry_run: bool = False, collection_ids: list[int] | None = None
    ) -> EngineConfig:
        """The engine config a run of these rows would be given."""
        return self._ctx.engine_config(session, store, dry_run=dry_run, collection_ids=collection_ids)

    def build_plex_reader(self) -> PlexClient | None:
        """The owner's PMS, or None before setup — for the season editor's reads (issue #137). Connects."""
        return self._ctx.build_plex_reader()

    def profile_with_history(self, session: Session, user_id: int) -> UserProfile:
        """One person's profile with their watch history filled in, as a run reads it — for theme authoring."""
        return self._ctx.profile_with_history(session, user_id)

    def libraries(self) -> list:
        """The server's video libraries, for the history-mix preview."""
        return self._ctx.libraries()

    def build_request_sources_only(self) -> tuple[RequestSources | None, list[UserProfile], dict[int, int]]:
        """Request sources + enabled roster + plex id -> DB id for the requests-row setup check."""
        return self._ctx.build_request_sources_only()

    def enabled_profiles(self, session: Session, user_ids: list[int] | None = None) -> list[UserProfile]:
        return self._ctx.enabled_profiles(session, user_ids)

    def user_history(self, user_id: int, *, limit: int = 25) -> list[dict] | None:
        return self._ctx.user_history(user_id, limit=limit)

    def user_watched(
        self,
        user_id: int,
        *,
        q: str = "",
        media_type: str = "",
        library: str = "",
        since: datetime | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> dict | None:
        return self._ctx.user_watched(
            user_id, q=q, media_type=media_type, library=library, since=since, limit=limit, offset=offset
        )

    # -- watch-cache orchestration (delegated to WatchSync) -------------------------------

    async def sync_watched(self) -> WatchSyncCounts | None:
        """Run a watch sweep owned by this service, even if its caller is cancelled.

        Returns:
            How many people were read, or None when Plex is not connected yet.

        Raises:
            jobs.JobPostponed: the app is closing, so nothing was read and the job stays queued.
        """
        if self._closing:
            raise jobs.JobPostponed("Shortlist is shutting down")
        task = asyncio.create_task(self._sync_watched())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return await asyncio.shield(task)

    async def _sync_watched(self) -> WatchSyncCounts | None:
        """The nightly read-only watch sweep. The four collaborators are resolved HERE, per call, not
        captured when `WatchSync` was built — `build_context` in particular is replaced wholesale by
        tests and by nothing else owning it."""
        built: list[EngineContext] = []

        def build_context(**kwargs) -> EngineContext:
            ctx = self.build_context(**kwargs)
            built.append(ctx)
            return ctx

        try:
            return await self._watch.sync_watched(
                build_context=build_context,
                enabled_profiles=self.enabled_profiles,
                reconcile_watched=self._reconcile_watched,
                run_lock=self._lock,
            )
        finally:
            # The sync reads everyone through the one history source it built, so that source's tally of
            # watched titles dropped for want of a tmdb:// guid covers the whole job. Said once, after it,
            # and also when it raised.
            for ctx in built:
                ctx.history_source.log_unmatched_summary()

    # -- execution -----------------------------------------------------------------------

    def _expected_row(self, session: Session, slug: str, build: str) -> dict:
        """One row as a run's stats list it before building it, titled by the template delivery uses."""
        return {"slug": slug, "title": row_template(session, slug, self._secrets), "build": build}

    def queue_run_in_session(
        self,
        session: Session,
        *,
        trigger: str,
        dry_run: bool,
        user_ids: list[int] | None = None,
        collection_ids: list[int] | None = None,
        assistant_contract: dict | None = None,
        refresh_ids: list[int] | None = None,
    ) -> Run:
        """Insert a run without committing or launching; a durable caller owns dispatch.

        Raises:
            ValueError: `trigger` is not a `RunTrigger`.
        """
        # Every run is created here, so a new producer fails in its own test instead of on the Runs page.
        if trigger not in get_args(RunTrigger):
            raise ValueError(f"unknown run trigger: {trigger!r}")
        dry_run = force_dry_run() or dry_run
        named_dry = bool(dry_run and collection_ids)
        wanted = session.query(Collection).filter(
            Collection.enabled | Collection.id.in_(collection_ids) if named_dry else Collection.enabled
        )
        if collection_ids:
            wanted = wanted.filter(Collection.id.in_(collection_ids))
        # A run for chosen people builds no shared row, so it must not claim to cover one. An assistant's run
        # names its rows, and is refused when a shared one is among them without the say-so to build it.
        if user_ids is not None and assistant_contract is None:
            wanted = wanted.filter(Collection.build != "shared")
        stats = {
            "expected_users": _expected_users(self.enabled_profiles(session, user_ids)),
            "expected_rows": [
                self._expected_row(session, row.slug, row.build)
                for row in wanted.order_by(Collection.sort_order, Collection.id)
            ],
        }
        stats["scope"] = _scope_of(stats)
        if refresh_ids is not None:
            # No `requested`: "Run again" must not turn a contents-only refresh into a full build.
            stats["refresh_ids"] = refresh_ids
        elif assistant_contract is None:
            # What was asked for, null meaning everything, so the run page's "Run again" can send it back
            # unchanged. `scope` cannot stand in: naming everyone would stop shared rows being built.
            stats["requested"] = {"user_ids": user_ids, "collection_ids": collection_ids, "dry_run": dry_run}
        else:
            stats["assistant_contract"] = assistant_contract
        run = Run(trigger=trigger, dry_run=dry_run, status="queued", stats=stats)
        session.add(run)
        session.flush()
        for entry in session.query(RowRefresh).filter(RowRefresh.id.in_(refresh_ids or [])):
            entry.cause = {**entry.cause, "run_id": run.id}
        return run

    async def dispatch_queued_assistant_run(self, run_id: int) -> dict:
        """Hand off once; a committed handoff without a live task is an unknown outcome."""
        if self._closing:
            raise RuntimeError("Run service is shutting down")
        from shortlist.server.assistant.adapters.run import validate_execution_in_session
        from shortlist.server.assistant.changes import ChangeError

        with self._sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            run = session.get(Run, run_id)
            if run is None or run.trigger != "assistant":
                raise ChangeError("invalid_selection", "The assistant run does not exist.")
            if run.status not in {"queued", "running"}:
                return {"run_id": run_id, "status": run.status, "detail": f"Run {run_id} has already finished"}
            if (run.stats or {}).get("assistant_handoff_at"):
                if run_id in self._cancels:
                    return {"run_id": run_id, "status": "handed_off", "detail": f"Run {run_id} is already running"}
                run.status = "error"
                run.finished_at = datetime.now(UTC)
                run.stats = {
                    **run.stats,
                    "assistant_outcome_unknown": True,
                    "error": "The process stopped after run handoff; this run will not be replayed.",
                }
                session.commit()
                raise ChangeError("outcome_unknown", "Run handoff has an unknown outcome; it was not replayed.")
            try:
                contract, _ = validate_execution_in_session(session, self.state, run)
            except (ValueError, PermissionError):
                run.status = "aborted"
                run.finished_at = datetime.now(UTC)
                run.stats = {**run.stats, "error": "The queued assistant run is no longer authorized or current."}
                session.commit()
                raise
            run.stats = {**run.stats, "assistant_handoff_at": datetime.now(UTC).isoformat()}
            dry_run = run.dry_run
            session.commit()
        intent = contract["intent"]
        self._cancels[run_id] = threading.Event()
        task = asyncio.create_task(self._execute(run_id, dry_run, intent["person_ids"], intent["row_ids"]))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {"run_id": run_id, "status": "handed_off", "detail": f"Started run {run_id}"}

    def _build_assistant_context(self, run_id: int, *, dry_run: bool, loop, log_sink):
        """Pin credentials and config in an explicit SQLite read snapshot before network I/O."""
        from shortlist.server.assistant.adapters.run import config_fingerprint, validate_execution_in_session
        from shortlist.server.assistant.changes import ChangeError
        from shortlist.server.assistant.run_spend import RunSpendGuard

        with self._sessions() as session:
            session.connection().exec_driver_sql("BEGIN")
            run = session.get(Run, run_id)
            contract, profiles = validate_execution_in_session(session, self.state, run)
            guard = RunSpendGuard(self.state, run_id)
            ctx = self.build_context(
                dry_run=dry_run,
                loop=loop,
                run_id=run_id,
                log_sink=log_sink,
                collection_ids=contract["intent"]["row_ids"],
                session=session,
                call_guard=guard,
                acquisition_guard=guard.acquisition,
            )
            if config_fingerprint(ctx.config) != contract["config_hash"]:
                raise ChangeError("stale_plan", "The built run context differs from its approved contract.")
            # A full-roster shared run is explicitly authorized, never inferred from omitted selectors.
            ctx.config.users_scoped = not contract["intent"]["include_shared"]
            return ctx, profiles

    async def start_run(
        self,
        *,
        trigger: str,
        dry_run: bool,
        user_ids: list[int] | None = None,
        collection_ids: list[int] | None = None,
        refresh_ids: list[int] | None = None,
    ) -> int:
        """Insert the runs row and launch execution as a background task; returns run id.

        ``collection_ids`` scopes the run to specific rows (a per-row scheduled run builds only its
        own rows); ``None`` builds every enabled row. The leak-safe privacy sync always covers every
        account regardless, so rows not built this run stay hidden.

        A ``watch`` run is the exception (`engine.refresh`): it changes only what `refresh_ids` names, members,
        order and name, and writes no share filter.
        """
        if self._closing:
            raise RuntimeError("Run service is shutting down")
        if force_dry_run() and not dry_run:
            logger.warning("SHORTLIST_DRY_RUN is set — forcing this {} run to dry-run (no Plex writes)", trigger)
            dry_run = True

        def save() -> int:
            with self._sessions() as session:
                run = self.queue_run_in_session(
                    session,
                    trigger=trigger,
                    dry_run=dry_run,
                    user_ids=user_ids,
                    collection_ids=collection_ids,
                    refresh_ids=refresh_ids,
                )
                session.commit()
                return run.id

        # Off the loop: the commit can wait on a locked database.
        run_id = await asyncio.to_thread(save)
        if self._closing:
            return run_id  # left queued, so the next boot reaps and resumes it
        self._cancels[run_id] = threading.Event()  # armed here so /cancel works the instant it's queued
        task = asyncio.create_task(self._execute(run_id, dry_run, user_ids, collection_ids))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return run_id

    async def _execute(
        self, run_id: int, dry_run: bool, user_ids: list[int] | None, collection_ids: list[int] | None = None
    ) -> None:
        loop = asyncio.get_running_loop()
        try:
            work = asyncio.create_task(self._run_locked(run_id, dry_run, user_ids, collection_ids, loop))
            cancelled = False
            while not work.done():
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError:
                    # An executor cannot be cancelled. Keep its writer lock and database alive
                    # until the cooperative stop has settled the people already being delivered.
                    if (cancel := self._cancels.get(run_id)) is not None:
                        cancel.set()
                    cancelled = True
            work.result()
            if cancelled:
                raise asyncio.CancelledError
        finally:
            # A run holds the Plex writer lock, so `_plex_busy` parks every writer job behind it.
            # Without telling the queue when that ends, jobs sit idle until the worker's
            # next 60s tick (measured at 29s of doing nothing on a real server). Draining here is a
            # latency fix only; the tick stays as the backstop.
            #
            # In a `finally`, so a run that ERRORED or was CANCELLED drains too: it released the
            # lock just the same, and an aborted run is exactly when a `privacy.sync` is most likely
            # to be queued and most important — that is the leak direction.
            #
            # After `_run_locked` returns, so the lock is released and `_cancels` is empty: draining
            # while `is_running()` is still true would re-park every writer and achieve nothing.
            #
            # Do not launch more work from a cancelled caller. The engine has now settled safely,
            # but the application may be shutting down; committed jobs remain queued for next boot.
            # `cancel_run_off_loop` is not this: it lets the engine return, and that run still drains.
            task = asyncio.current_task()
            if not self._closing and (task is None or not task.cancelling()):
                await self._drain_jobs_after_run(run_id)

    async def _run_locked(
        self,
        run_id: int,
        dry_run: bool,
        user_ids: list[int] | None,
        collection_ids: list[int] | None,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        async with self._lock:
            cancel = self._cancels.get(run_id)
            if run_id in self._interrupted:
                # Shutting down before its turn: left queued, so the next boot reaps and resumes it.
                self._cancels.pop(run_id, None)
                self._interrupted.discard(run_id)
                self.flush_run_log(run_id)
                return
            # Cancelled while it sat in the queue. `cancel_run_off_loop` finishes such a run itself; this is the
            # backstop for when that write failed. Nothing has been built, so there is nothing to
            # unwind: finish it and give the lock straight back.
            if cancel is not None and cancel.is_set():
                try:
                    with self._sessions() as session:
                        if self._abort_unstarted(session, run_id):
                            self._announce_aborted(run_id)
                            logger.info("run {} was cancelled before it started — nothing was built", run_id)
                finally:
                    # The SAME cleanup the main path's `finally` does, and it is not optional here.
                    # `is_running()` is `bool(self._cancels)`, and the job worker reads it to decide
                    # whether to claim WRITER jobs, so returning without dropping the Event would park
                    # `privacy.sync` and every other writer until a restart.
                    self._cancels.pop(run_id, None)
                    self.flush_run_log(run_id)
                return
            log_sink: Callable[[dict], None] | None = None
            trigger = ""
            assistant_run = False
            assistant_authorized = False
            # What the engine records as it writes, until it is saved: the audit of a run that raises.
            unsaved: RunReport | None = RunReport(started_at=datetime.now(UTC))
            try:
                # Inside the try so a failure here (e.g. reading users) still marks the run errored
                # AND runs the finally that frees the cancel Event — never leaves a run stuck "running".
                with self._sessions() as session:
                    pending = session.get(Run, run_id)
                    # A cancel writes from a worker thread, so it can land before this run's flag is armed.
                    if pending.status == "aborted":
                        return
                    trigger = pending.trigger
                    assistant_run = trigger == "assistant"
                    if assistant_run and (pending.status == "aborted" or pending.stats.get("cancel_requested")):
                        raise RuntimeError("The queued assistant run was cancelled before execution.")
                    if assistant_run:
                        from shortlist.server.assistant.adapters.run import validate_execution_in_session

                        validate_execution_in_session(session, self.state, pending)
                        assistant_authorized = True
                if not self._mark_started(run_id):
                    return
                self._bus.publish("run.progress", {"run_id": run_id, "status": "running"})
                # A refresh after a watch is routine: nobody is told it started or ended.
                if trigger != watch_refresh.TRIGGER:
                    notify.enqueue_run_started(self._sessions, run_id)
                log_sink = self._new_run_log(run_id)
                list_notes: dict[tuple[str, str], str] = {}
                if trigger == "manual" and collection_ids:
                    self.making_lists = True
                    try:
                        list_notes = await loop.run_in_executor(
                            None,
                            functools.partial(
                                self._make_missing_lists,
                                run_id,
                                collection_ids,
                                user_ids,
                                dry_run=dry_run,
                                log_sink=log_sink,
                                cancel=cancel,
                            ),
                        )
                    finally:
                        self.making_lists = False
                # The ONE-WRITER lock, held from the first read of people, rows and the delivery ledger to the
                # engine's last write (plex-safety rule 3 and jobs-and-runs-design.md, "Principles"). Jobs
                # deferring to runs via `_plex_busy` is only half of it: a writer job already mid-flight
                # would otherwise change what this run had read, or merge a share filter straight through
                # the start of it, and the second of two read-modify-write merges drops the first's
                # `label!=shortlist_<slug>` excludes with nothing left to catch it.
                if self.state is not None and not dry_run and trigger != watch_refresh.TRIGGER:
                    # Or a film Overseerr takes a clip for reads as one the server has, and is not asked for.
                    await loop.run_in_executor(None, overseerr.put_right, self.state)
                async with jobs.plex_writer_lock():
                    ctx, profiles, report, live_picks, reached = await self._build_and_deliver(
                        run_id,
                        assistant_run=assistant_run,
                        dry_run=dry_run,
                        user_ids=user_ids,
                        collection_ids=collection_ids,
                        loop=loop,
                        log_sink=log_sink,
                        cancel=cancel,
                        report=unsaved,
                        list_notes=list_notes,
                    )
                self._record_seerr_identities(run_id, ctx)
                # People whose turn never came; the engine reports them as skipped.
                unreached = {
                    u.slug
                    for u in report.users
                    if u.status == "skipped" and u.slug in {p.slug for p in profiles} and u.slug not in reached
                }
                if run_id in self._interrupted and unreached and trigger == "schedule" and not dry_run:
                    report.users = [u for u in report.users if u.slug not in unreached]
                    self._settling.add(run_id)
                    await loop.run_in_executor(None, self._persist_interrupted, run_id, report)
                    unsaved = None
                    return
                aborted = cancel is not None and cancel.is_set()
                # Settling: from here the run is finished as far as Cancel is concerned. `cancel_run_off_loop`
                # writes `Run.stats`, which the save below also writes, so it must stay out of the
                # way (a lost update) — and a flag set on a finished run is stale anyway.
                self._settling.add(run_id)
                if trigger == watch_refresh.TRIGGER:
                    # Before the save: once the run reads as over, an entry still marked running is tried again.
                    settle = functools.partial(watch_refresh.settle, interrupted=run_id in self._interrupted)
                    await loop.run_in_executor(None, settle, self._sessions, run_id, report)
                # Off the loop: the save, crediting and alert measured 4.4s+ on a 46-user run. Only the
                # reconcile commits per person; `persist_report` is one transaction, so loop-side writers
                # can wait on SQLite's write lock for its duration.
                await loop.run_in_executor(
                    None,
                    functools.partial(self._persist_report, run_id, report, status="aborted" if aborted else None),
                )
                unsaved = None
                # The engine filled each profile's history in place, so this is the one moment we hold
                # both "what we recommended" and "what they have since watched". A dry run is a
                # preview and mutates nothing, matching the rest of persistence.
                if not dry_run and trigger != watch_refresh.TRIGGER:
                    # Guarded, and the guard is the point. Every row is already built and delivered
                    # on Plex by the time this runs; crediting is bookkeeping over our own database.
                    # An exception here would land in the `except` below and mark a completely
                    # successful run as ERROR — the same shape as the retention prune, which runs
                    # outside the persist transaction for exactly this reason. Whatever this
                    # pass misses, the nightly sync reaches from the same records.
                    try:
                        await loop.run_in_executor(None, self._reconcile_watched, profiles, live_picks)
                    except Exception as e:
                        log_failure(
                            f"run {run_id}: crediting watches failed; the run itself is unaffected", e, "WARNING"
                        )
                status = "aborted" if aborted else ("ok" if report.ok else "error")
                if trigger != watch_refresh.TRIGGER:
                    await loop.run_in_executor(None, notify.enqueue_run_outcome, self._sessions, run_id)
                    # In an executor: the update check can reach GitHub (3s timeout, cached for 6h).
                    await loop.run_in_executor(None, notify.after_run, self._sessions, run_id, shortlist.__version__)
            except Exception as e:
                logger.exception("run {} failed", run_id)
                error = error_text(e)
                # The engine's own warnings are captured only while it runs; a failure before that
                # (or one it raised rather than logged) would leave the run's Log tab with no reason.
                if log_sink is not None:
                    log_sink(problem_line(run_id, "error", f"The run failed: {error}"))
                # Settling, as on the success path: a Cancel from here on must not write `Run.stats`.
                self._settling.add(run_id)
                if unsaved is not None:
                    await loop.run_in_executor(None, self._record_failed_run_writes, run_id, unsaved)
                await loop.run_in_executor(None, self._record_run_error, run_id, {"error": error})
                if trigger == watch_refresh.TRIGGER:
                    await loop.run_in_executor(None, watch_refresh.settle, self._sessions, run_id, None)
                # Both ways a run reaches `error` get the alert, and they are genuinely two paths: the
                # engine returning a not-ok report, and it raising. Hooking only the tidy one would
                # stay silent for exactly the failures worth waking up for.
                if trigger != watch_refresh.TRIGGER and (not assistant_run or assistant_authorized):
                    notify.enqueue_run_outcome(self._sessions, run_id, status="error")
                    await loop.run_in_executor(None, notify.after_run, self._sessions, run_id, shortlist.__version__)
                self._bus.publish("run.finished", {"run_id": run_id, "status": "error", "error": error})
                return
            finally:
                self._cancels.pop(run_id, None)
                self._interrupted.discard(run_id)
                invalidate_report_cache()
                self._settling.discard(run_id)
                # In the `finally` so a crashed run still leaves its narration behind — that is
                # exactly the run whose log someone will want to read.
                self.flush_run_log(run_id)
            # Carry the reason on failure so the UI (e.g. the wizard's first run) can show it inline
            # rather than only pointing at the Runs page.
            self._bus.publish(
                "run.finished",
                {"run_id": run_id, "status": status, "error": None if report.ok else report.error},
            )

    def _make_missing_lists(
        self,
        run_id: int,
        collection_ids: list[int],
        user_ids: list[int] | None,
        *,
        dry_run: bool,
        log_sink: Callable[[dict], None],
        cancel: threading.Event | None,
    ) -> dict[tuple[str, str], str]:
        """A first list for each agent row a hand-started run names that has none. Never raises.

        Returns:
            (person's slug or "", row slug) -> why it still has no list, for the run to say.
        """
        if self.state is None:
            return {}
        cancelled = cancel.is_set if cancel is not None else lambda: False
        try:
            notes = make_missing_lists(
                deps_from(self.state, cancelled=cancelled),
                collection_ids,
                user_ids,
                dry_run=dry_run,
                cancelled=cancelled,
            )
        except Exception as e:
            log_failure(f"run {run_id}: could not make the missing agent lists", e, "WARNING")
            return {}
        for (person, row_slug), note in notes.items():
            log_sink(problem_line(run_id, "warning", f"{row_slug}{f' for {person}' if person else ''}: {note}"))
        return notes

    async def _build_and_deliver(
        self,
        run_id: int,
        *,
        assistant_run: bool,
        dry_run: bool,
        user_ids: list[int] | None,
        collection_ids: list[int] | None,
        loop: asyncio.AbstractEventLoop,
        log_sink: Callable[[dict], None],
        cancel: threading.Event | None,
        report: RunReport,
        list_notes: dict[tuple[str, str], str] | None = None,
    ) -> tuple[EngineContext, list[UserProfile], RunReport, dict, set[str]]:
        """Read who and what the run is for, then run the engine. The caller holds the Plex writer lock.

        Returns:
            The context, the people the run was for, the engine's report, what was in each person's rows
            before it (`_live_pick_ids`), and the slugs of the people whose turn came.
        """
        refresh = None
        with self._run_for_update(run_id) as (session, run):
            profiles = self.enabled_profiles(session, user_ids)
            expected = profiles
            if run.trigger == watch_refresh.TRIGGER:
                refresh = watch_refresh.plan(session, run.stats.get("refresh_ids") or [])
                # A shared row reads everyone's history; only the people with a row of their own are built.
                expected = [p for p in profiles if p.slug in {slug for slug, _row in refresh.targets}]
            for_an_arrival = run.trigger == arrivals.TRIGGER
            run.stats = {**(run.stats or {}), "expected_users": _expected_users(expected)}
            run.stats = {**run.stats, "scope": _scope_of(run.stats)}
            session.commit()
        # In an executor: building the context makes a PMS request (up to the 45s timeout),
        # which on the loop stalled /api/system/health and SSE for as long.
        if assistant_run:
            ctx, profiles = await loop.run_in_executor(
                None,
                functools.partial(
                    self._build_assistant_context,
                    run_id,
                    dry_run=dry_run,
                    loop=loop,
                    log_sink=log_sink,
                ),
            )
        else:
            ctx = await loop.run_in_executor(
                None,
                functools.partial(
                    self.build_context,
                    dry_run=dry_run,
                    loop=loop,
                    run_id=run_id,
                    log_sink=log_sink,
                    collection_ids=collection_ids,
                ),
            )
        # "Run now" for one person hands the engine a subset of the roster. Tell it so, or it
        # reads that subset as the whole server and builds/judges shared rows against it.
        if not assistant_run:
            ctx.config.users_scoped = user_ids is not None
        shared_rows = [] if ctx.config.users_scoped else ctx.config.shared_rows()
        # Which rows this run will build, recorded UP FRONT — the row twin of
        # `expected_users` above. Without it the page cannot know a run's SCOPE until the
        # first person finishes, because scope only exists in `rows_considered`, which is
        # written per user as each completes. A running run therefore had nothing to draw
        # and said so, which is no way to watch a run that takes half an hour.
        with self._run_for_update(run_id) as (session, run):
            run.stats = {
                **(run.stats or {}),
                "expected_rows": [
                    self._expected_row(session, spec.slug, "shared" if spec.shared else "per_person")
                    for spec in (*ctx.config.per_person_rows(), *shared_rows)
                    if ctx.config.should_build(spec)
                ],
            }
            run.stats = {**run.stats, "scope": _scope_of(run.stats)}
            session.commit()
        ctx.agent_list_notes = list_notes or {}
        ctx.watchlists_listed = for_an_arrival
        # Cooperative cancel: the engine checks this before each user and skips the rest. An
        # in-flight user still finishes (per-user transactional), and the privacy merge +
        # promote still run for who was delivered, so a cancel leaves a consistent server.
        if cancel is not None:
            ctx.cancelled = cancel.is_set
        if refresh is not None:
            ctx.config.contents_only = True
            ctx.config.refresh_targets = refresh.targets
            ctx.config.refresh_media = refresh.media
            ctx.just_watched = refresh.just_watched
        # Persist each user's results the moment they finish, so the run page fills in person by
        # person instead of staying empty until the whole run ends (the end-of-run persist below
        # is the backstop + reconciler).
        reached: set[str] = set()

        def user_done(profile: UserProfile, user_report) -> None:
            reached.add(profile.slug)
            self._persist_user_live(run_id, profile, user_report, dry_run)

        ctx.on_user_done = user_done
        ctx.on_promoted = functools.partial(
            self._retried, run_id, "that its rows are on Home", functools.partial(self._mark_promoted, run_id)
        )
        # Fill each person's history from the cache BEFORE the engine runs. The run's own
        # complete per-user read would repeat the one the nightly sync did hours earlier, and
        # was half the total cost of a night.
        await loop.run_in_executor(None, self._watch.prefill_history, ctx, profiles)
        # What is in each person's rows RIGHT NOW, before the engine rebuilds them. This is
        # the shelf they were actually looking at during the window they were watching in,
        # and it stops existing the moment the run persists tonight's picks — so it has to be
        # read here, not at the reconcile below. See `reconcile_watched`.
        live_picks = await loop.run_in_executor(None, self._live_pick_ids)
        writes = write_audit.WriteRecorder(self._sessions, dry_run=ctx.config.dry_run, run_id=run_id)
        ctx.on_write = writes
        try:
            report = await loop.run_in_executor(None, _engine_run_logged, run_id, log_sink, ctx, profiles, report)
        finally:
            await loop.run_in_executor(None, self._retried, run_id, "what it changed on Plex", writes.save)
        return ctx, profiles, report, live_picks, reached

    async def _drain_jobs_after_run(self, run_id: int) -> None:
        """Start whatever this run was blocking, now that it is not. Never raises.

        The queue is durable and the worker re-ticks regardless, so a failure here costs latency and
        nothing else — it must never turn a finished run into a failed one.
        """
        if self.state is None:
            return
        try:
            await asyncio.to_thread(queue_first, self.state)
        except Exception as e:  # its own try: the privacy jobs below must start whatever happens to the clips
            log_failure(f"run {run_id}: could not queue the first clips", e, "WARNING")
        try:
            await jobs.drain_now(self.state, f"run {run_id} finished")
        except Exception as e:  # defensive: drain_now already swallows, this is the belt
            log_failure(f"run {run_id}: could not drain the job queue", e, "WARNING")
        try:
            await asyncio.to_thread(self._update_suggestions, run_id)
        except Exception as e:
            log_failure(f"run {run_id}: could not update the suggestions on the Requests page", e, "WARNING")

    def _update_suggestions(self, run_id: int) -> None:
        """Bring the suggestions on the Requests page up to date, unless this run was a dry run or a refresh after
        somebody watched something: neither changes what people are shown."""
        with self._sessions() as session:
            run = session.get(Run, run_id)
            if run is None or run.dry_run or run.trigger == watch_refresh.TRIGGER:
                return
        suggestions.sync(self.state)

    def is_running(self) -> bool:
        """Is an engine run executing in THIS process right now?

        Read by the job queue: runs and jobs are separate systems but share one Plex and one
        throttled plex.tv, and interleaving their writes risks a job merging a share filter from a
        roster snapshot a run is halfway through changing. `_cancels` holds exactly the runs this
        process is executing — an entry is added the moment a run is QUEUED (`start_run`, so /cancel
        works before execution begins) and removed when it finishes — so it is the authoritative
        in-flight set, unlike the DB status (which a crashed process leaves stale until the boot
        reap). Counting a queued run as running is deliberately conservative: it is about to take the
        writer lock, and letting a job in first only to have it lose the race achieves nothing.

        A CANCELLED run still counts. Cancellation is cooperative: the engine stops taking new users
        but then falls through to the privacy merge and promote for everyone already delivered.
        Treating "cancel requested" as "finished" would open the job queue precisely inside the
        merge→promote window that rule 1 exists to protect, letting a second share-filter writer
        clobber an exclude the run had just added.
        """
        return bool(self._cancels)

    def _mark_started(self, run_id: int) -> bool:
        """Mark a run as executing, and stamp WHEN — the moment the engine actually began.

        Its own method rather than two lines inside `_run_locked` because the two must not drift:
        `started_at` is stamped at INSERT (when the run was asked for), so a run that waited behind
        another for nine minutes and was then cancelled reported nine minutes of work it had never
        done. Anything that sets the status to running owes the timestamp too, and a named method is
        what makes that visible — this status write has already been moved once, for the
        cancel-while-queued fix, and a stamp left behind would read as "never ran" on every run.
        """
        with self._sessions() as session:
            # One statement, so a cancel that committed first is never overwritten.
            started = session.execute(
                update(Run)
                .where(Run.id == run_id, Run.status != "aborted")
                .values(status="running", began_at=datetime.now(UTC))
            ).rowcount
            session.commit()
        return bool(started)

    def signal_stop(self, run_id: int) -> bool:
        """Ask the run executing here to stop, without recording it as cancelled.

        Sets the in-memory flag only. It must not write to the database: callers hold `BEGIN IMMEDIATE`, so a
        second write here would wait on their own lock.

        Returns:
            False when the run is not executing here.
        """
        event = self._cancels.get(run_id)
        if event is None:
            return False
        event.set()
        return True

    async def cancel_run_off_loop(self, run_id: int) -> bool:
        """Cancel a run, for every caller: signal it, record that it was cancelled and announce it.

        A queued run is finished here and now, whether or not it has been handed off: it has written nothing.
        A running one stops cooperatively: the engine stops before the next user, so a user already being built
        finishes and the privacy merge + promote still run for everyone delivered — the server stays
        consistent. No requests are sent after the stop. The database write, which can wait on a locked database,
        runs in a thread; the signal and the events stay on the loop.

        Returns:
            True if the run is stopping or cancelled, False if it is neither queued nor executing here (already
            finished, or a stale id).
        """
        signalled, answer = self._signal_cancel(run_id)
        if answer is not None:
            return answer
        status = await asyncio.to_thread(self._record_cancel, run_id, signalled)
        return self._announce_cancel(run_id, signalled, status)

    def _signal_cancel(self, run_id: int) -> tuple[bool, bool | None]:
        """Set the run's cancel flag, before anything that can wait: the flag IS the cancellation of a running run.

        Returns:
            Whether the run is executing here, and the answer to give without writing anything, or None.
        """
        event = self._cancels.get(run_id)
        if event is not None and event.is_set():
            return True, True  # already stopping — pressing again is a no-op, and a no-op is not an error
        signalled = self.signal_stop(run_id)
        if signalled and run_id in self._settling:
            # The engine has returned and the run is being saved. The flag is moot, and the save owns
            # `Run.stats` now: writing to it would race the save or outlive the run.
            logger.info("run {} cancel ignored — it is already finishing", run_id)
            return True, True
        return signalled, None

    def _record_cancel(self, run_id: int, signalled: bool) -> str | None:
        """Write the cancellation to the run's row.

        Returns:
            "aborted" when this call finished a queued run, "running" when an executing run is stopping, and
            None when there was nothing to record.

        Raises:
            Exception: The database would not take it and the run has no flag, so nothing was cancelled.
        """
        try:
            with self._sessions() as session:
                # The write lock first: the status read here is still the status when the write lands.
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                run = session.get(Run, run_id)
                if run is None or run.status not in {"queued", "running"}:
                    return None
                if run.status == "running" and (run_id not in self._cancels or run_id in self._settling):
                    return None
                run.stats = {**(run.stats or {}), "cancel_requested": True}
                # A queued run is not left to finish when its turn comes: it would wait on exactly what it
                # is queued behind. The flag stays set, so one already mid-start bails there too.
                if run.status == "queued":
                    session.flush()
                    self._abort_unstarted(session, run_id)
                    return "aborted"
                session.commit()
                return "running"
        except Exception as e:
            if not signalled:
                raise
            # Best-effort for a signalled run: its own thread is writing users and log lines, so a busy
            # timeout here must not surface as a failed cancel.
            log_failure(f"run {run_id}: cancel accepted but not recorded", e, "WARNING")
            return "running"

    def _announce_cancel(self, run_id: int, signalled: bool, status: str | None) -> bool:
        """Publish what `_record_cancel` did, and answer the caller."""
        # A run handed off while the row was being written has a flag only now.
        armed = self.signal_stop(run_id)
        if status == "aborted":
            self._announce_aborted(run_id)
            logger.info("run {} cancelled while queued — it never started", run_id)
            return True
        if status == "running" and run_id not in self._settling:
            self._bus.publish("run.progress", {"run_id": run_id, "status": "cancelling"})
            logger.info("run {} cancel requested", run_id)
        return signalled or (armed and status is not None)

    def _abort_unstarted(self, session: Session, run_id: int) -> bool:
        """Finish a queued run that was cancelled before anything was built.

        Returns:
            False when it was no longer queued: whoever finished it announces it.
        """
        aborted = session.execute(
            update(Run)
            .where(Run.id == run_id, Run.status == "queued")
            .values(status="aborted", finished_at=datetime.now(UTC))
        ).rowcount
        session.commit()
        return bool(aborted)

    def _announce_aborted(self, run_id: int) -> None:
        invalidate_report_cache()
        self._bus.publish("run.finished", {"run_id": run_id, "status": "aborted"})

    def _persist_interrupted(self, run_id: int, report: RunReport) -> None:
        """Save what a run cut short by shutdown did, leaving it for the next boot to reap and resume.

        It stays "running" with its `expected_*` stats, which `missed_by_restart` needs: saved as
        "aborted" it would never be finished for the people it did not reach. `unpromoted_by_restart`
        reads whether it got as far as promoting.
        """
        with self._sessions() as session:
            queued = session.get(Run, run_id).stats or {}
            expected = {k: v for k, v in queued.items() if k.startswith("expected_") or k == _PROMOTED}
        self._persist_report(run_id, report, status="running")
        with self._sessions() as session:
            run = session.get(Run, run_id)
            run.stats = {**run.stats, **expected}
            run.finished_at = None
            session.commit()

    @contextmanager
    def _run_for_update(self, run_id: int) -> Iterator[tuple[Session, Run]]:
        """The run's row, read under the write lock: `stats` is changed and written back whole, so a cancel
        recorded from another thread in between would be dropped. The caller commits."""
        with self._sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            yield session, session.get(Run, run_id)

    def _mark_promoted(self, run_id: int) -> None:
        with self._run_for_update(run_id) as (session, run):
            run.stats = {**(run.stats or {}), _PROMOTED: True}
            session.commit()

    def _record_run_error(self, run_id: int, stats: dict) -> None:
        """`_mark_run_error`, retried. Never raises, so a failed run is still announced."""
        self._retried(run_id, "that it failed", functools.partial(self._mark_run_error, run_id, stats))

    def _record_failed_run_writes(self, run_id: int, report: RunReport) -> None:
        """`runs.persistence.audit_failed_run`, retried. Never raises."""
        write = functools.partial(run_persistence.audit_failed_run, self._sessions, run_id, report)
        self._retried(run_id, "what it changed on Plex", write)

    def _retried(self, run_id: int, what: str, write: Callable[[], None]) -> None:
        """Make a failed run's database write, retried. Never raises.

        Blocks between attempts, so call it off the event loop.
        """
        for wait in (*_ERROR_WRITE_WAITS_S, None):
            try:
                write()
                return
            except Exception as e:
                if wait is None:
                    log_failure(f"run {run_id}: could not record {what}", e, "ERROR")
                    return
                log_failure(f"run {run_id}: recording {what} failed, retrying", e, "WARNING")
                time.sleep(wait)

    def close_unrecorded_runs(self) -> list[int]:
        """Fail any run that reads "running" though nothing here is executing it: the write of how it ended
        never landed. It would otherwise block clearing history and early requests runs until a restart.

        A "queued" run is left alone: a queued assistant run is owned by its durable job and has no cancel
        flag here. Call it on the event loop, which is where `_cancels` is dropped, so a run cannot finish
        between the read and the write.

        Returns:
            The ids of the runs closed.
        """
        if self._closing:
            return []  # a run cut short by shutdown stays "running" for the next boot to resume
        with self._sessions() as session:
            ids = [run_id for (run_id,) in session.query(Run.id).filter(Run.status == "running")]
        closed = [run_id for run_id in ids if run_id not in self._cancels]
        for run_id in closed:
            logger.warning("run {}: not executing but still marked running — marking it failed", run_id)
            self._mark_run_error(run_id, {"error": "Shortlist could not record how this run ended."})
            invalidate_report_cache()
            self._bus.publish("run.finished", {"run_id": run_id, "status": "error"})
        return closed

    def _mark_run_error(self, run_id: int, stats: dict) -> None:
        """Force a run to a finished error state with the given stats (a build failure)."""
        with self._sessions() as session:
            run = session.get(Run, run_id)
            run.status = "error"
            run.finished_at = datetime.now(UTC)
            run.stats = {**stats, **run_persistence.kept_stats(run.stats)}
            session.commit()

    # -- persistence + audit (delegated to run_persistence) -------------------------------

    def _record_seerr_identities(self, run_id: int, ctx: EngineContext) -> None:
        """Keep what the run read about chosen Overseerr accounts. A database write only, so dry runs do it too."""
        try:
            ledger = ctx.request_ledger
            if ledger is None or not ledger.seerr_identity_seen:
                return
            record_seerr_identities(self._sessions, ledger.seerr_identity_seen)
        except Exception as e:
            log_failure(f"run {run_id}: recording Overseerr account identities failed", e, "WARNING")

    def _reconcile_watched(self, profiles, live_picks: dict[int, set[int]] | None = None) -> None:
        pick_outcomes.reconcile_watched(self._sessions, profiles, live_picks)

    def _live_pick_ids(self) -> dict[int, set[int]]:
        """What is in everyone's rows right now — read BEFORE a run rebuilds them (see
        `reconcile_watched`, which cannot ask this question after the fact)."""
        with self._sessions() as session:
            return pick_outcomes.live_pick_ids(session)

    def _persist_user_live(self, run_id: int, profile, user_report, dry_run: bool) -> None:
        run_persistence.persist_user_live(self._sessions, self._persist_lock, run_id, profile, user_report, dry_run)

    def _persist_report(self, run_id: int, report, *, status: str | None = None) -> None:
        run_persistence.persist_report(self._sessions, run_id, report, status=status)
