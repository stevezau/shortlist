"""Run persistence + audit — everything a finished run leaves behind in SQLite.

The run rows, per-user results, picks, the delivery ledger, the approval inbox, the `events` audit
trail (plex-safety rule 10) and the retention prunes that trim them. Written as plain functions
taking a session (or a session factory) so the retention pass can be driven by the
`maintenance.prune` job without going through a live `RunService`.

Nothing here talks to Plex. It reads a finished ``RunReport`` and writes what it says."""

from __future__ import annotations

import threading
from collections import Counter
from datetime import UTC, datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.models import (
    SHARED_SLUG_PREFIX,
    RunReport,
)
from shortlist.engine.plex.delivery import FREED_NAME_HELPER_KEY
from shortlist.server.db.models import (
    Delivery,
    PickRow,
    RequestCandidate,
    Run,
    RunSharedRow,
    RunUser,
    User,
)
from shortlist.server.services import jobs
from shortlist.server.services.audit import RESTRICTION_RESTORED_SCOPE, add_audit
from shortlist.server.services.requests.actions import UNDECIDED
from shortlist.server.services.requests.pool import save_pool
from shortlist.server.services.rows.delivery_snapshots import (
    close_snapshots,
    record_delivery_boundaries,
    record_snapshots,
)
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.trailers.ledger import record_offers as record_trailer_offers
from shortlist.server.services.write_audit import (
    add_event,
    audit_converge_failures,
    audit_exclusions_skipped,
    audit_group_labels,
    audit_hub_orderings,
    persist_group_verifications,
    shared_row_audit,
)


def _record_deliveries(session: Session, user_slug: str, breakdown: list[dict]) -> None:
    """Upsert this user's delivery-ledger rows from a run's per-(row, library) breakdown.

    The ledger is what lets a later reconcile find a collection it cannot re-derive a title for (a
    `{top_seed}` row renders differently every run). It is written here, on the persist path, so it
    stays in step with what the run actually delivered.

    Entries with no `rating_key` are skipped: legacy breakdowns predate the field, and a dry run never
    reaches this function at all. A row without a key is simply not in the ledger, which leaves the
    reconciles exactly where they were before it existed — the fallback still applies.
    """
    for entry in breakdown or []:
        rating_key = int(entry.get("rating_key") or 0)
        slug, library_key = entry.get("row_slug") or "", str(entry.get("library_key") or "")
        if not rating_key or not slug or not library_key:
            continue
        row = session.get(Delivery, (slug, user_slug, library_key))
        if row is None:
            row = Delivery(collection_slug=slug, user_slug=user_slug, library_key=library_key)
            session.add(row)
        row.rating_key = rating_key
        row.title = entry.get("row_title") or ""
        # Absent on an entry delivery never reached the description step with (and on legacy breakdowns):
        # keep the record rather than forget a value Plex may still hold.
        if "summary_written" in entry:
            row.summary_written = entry["summary_written"]
        if "title_sort_written" in entry:
            row.title_sort_written = entry["title_sort_written"]
        # Absent only on a breakdown written before seasons were recorded: leave the record as it was.
        if "season" in entry:
            row.season = entry["season"]
        row.updated_at = datetime.now(UTC)


def _forget_removed_deliveries(session: Session, user_slug: str, removed: list[dict]) -> None:
    """Drop the ledger rows for collections this run DELETED in-run (a muted/retired row, or one a
    cold start skipped), so the ledger stays a record of what IS on the server.

    The on-demand reconciles already do this via `collection_reconcile._forget_deliveries`; an in-run
    removal had no equivalent, so its ratingKey survived its collection. That matters because these
    paths REPEAT — a cold-skipped user is skipped again every night — and Plex reuses
    `metadata_items.id`, so a kept key can come to name a different collection. `promote_user_rows`
    reads this ledger too, so it is not only removals that a stale key would misdirect.
    """
    for entry in removed or []:
        slug, library_key = entry.get("row_slug") or "", str(entry.get("library_key") or "")
        if not slug or not library_key:
            continue
        row = session.get(Delivery, (slug, user_slug, library_key))
        if row is not None:
            close_snapshots(session, user_slug=user_slug, collection_slug=slug, libraries={library_key})
            session.delete(row)


def _why_json(why) -> list[dict]:
    """Serialize a missing title's provenance for storage + the API: [{user, row, seed, source, row_slug}], and
    `account_id` when the reason records whose account it is.

    `row` is the RENDERED name the person sees; `row_slug` is the stable identity beside it, which is
    what resolves the row's Sonarr/Radarr target when the owner approves months later.
    """
    return [
        {"user": w.user, "row": w.row, "seed": w.seed, "source": w.source, "row_slug": w.row_slug}
        | ({"account_id": w.account_id} if w.account_id else {})
        for w in why
    ]


#: Reasons a run never records itself, so its own list of reasons says nothing about them.
_KEPT_SOURCES = {"agent", "watchlist"}


def _refresh_pending(row: RequestCandidate, m, slugs: dict[int, str]) -> None:
    """Update a still-pending inbox row with what this run now knows about the title.

    ``slugs`` is each Plex account's person slug, for the tag of someone who asked outside the run.
    """
    if not m.text_unread:
        row.title = m.title
    row.year = m.year
    row.imdb_id = m.imdb_id or row.imdb_id  # keep a known id if a later run couldn't re-fetch it
    # Same rule as imdb_id, and it is also what backfills rows queued before 0044: the first run to
    # re-surface the title fills the artwork in.
    if not m.text_unread:
        row.poster_path = m.poster_path or row.poster_path
        row.overview = m.overview or row.overview  # same rule again — and the backfill for pre-0071 rows
    row.rating = m.rating
    row.vote_count = m.vote_count
    # Same keep-what-we-know rule as imdb_id above, and the backfill for rows queued before 0085: a
    # run that re-surfaces the title from a TMDB source fills the language in. A later run that only
    # saw it via Trakt must not blank it back to unknown, which would drop the inbox chip and, worse,
    # re-classify the title as preferred at the next gate.
    row.language = m.language or row.language
    kept = [why for why in row.why or [] if why.get("source") in _KEPT_SOURCES]
    asked = {why["user"] for why in kept if why.get("user")}
    row.demand = m.demand + len(asked - m.wanters)
    # A person is tagged only while the owner has that on, which their tag from before says.
    row.tags = sorted(m.tags | ({slugs.get(why.get("account_id", 0), "") for why in kept} & set(row.tags or [])))
    row.wanters = sorted(m.wanters | asked)
    row.why = _why_json(m.why) + kept
    # Keep the newest claim: that is the row whose target an approval would use now.
    row.row_slug = _row_slug(m) or row.row_slug
    # A queued title now always carries a reason ("over your per-run limit of 5"), so a plain
    # `m.detail or row.detail` would overwrite yesterday's REAL failure ("Sonarr returned HTTP 503")
    # with today's threshold note — erasing the only record that Sonarr was broken. A failure detail
    # is the more important fact, so it survives until a send actually succeeds.
    if m.detail and (m.send_failed or not row.send_failed):
        row.detail, row.send_failed = m.detail, m.send_failed
    row.excluded = m.excluded  # refresh the exclusion flag each run (a removed exclusion clears it)


def _candidate_row(m, run_id: int, *, status: str) -> RequestCandidate:
    """One inbox row for a missing title, in whichever state the run left it."""
    return RequestCandidate(
        tmdb_id=m.tmdb_id,
        media_type=m.media_type.value,
        title=m.title,
        year=m.year,
        imdb_id=m.imdb_id,
        poster_path=m.poster_path,
        overview=m.overview,
        rating=m.rating,
        vote_count=m.vote_count,
        language=m.language,
        demand=m.demand,
        tags=sorted(m.tags),
        wanters=sorted(m.wanters),
        why=_why_json(m.why),
        status=status,
        detail=m.detail,  # why it is not here yet: a threshold, or a real send failure
        send_failed=m.send_failed,
        excluded=m.excluded,  # on a Sonarr/Radarr exclusion list — flagged in the inbox
        arr_slug=m.arr_slug,  # set for auto-sent titles, so the inbox deep-links to the arr page
        row_slug=_row_slug(m),
        first_seen_run_id=run_id,
    )


def _row_slug(m) -> str | None:
    """Which row this title came from, for resolving its Sonarr/Radarr target on a later approval.

    Reads the slug the ENGINE recorded on the title, not the first `why` entry. Those diverged the
    moment `_merge_across_rows` began unioning provenance across rows: a title two rows wanted now
    carries both their slugs in `why`, and the one that matters is the row that actually CLAIMED it —
    the row whose Sonarr/Radarr target the run used, and the one a later approval must reuse.

    Falls back to the first recorded slug for a title that was never claimed (everything queued), and
    to None when there is no provenance at all — which sends the approval to the global config, the
    same behaviour as every row queued before per-row settings existed.
    """
    if m.row_slug:
        return m.row_slug
    return next((w.row_slug for w in (m.why or []) if w.row_slug), None)


def persist_user_live(
    sessions: sessionmaker[Session],
    persist_lock: threading.Lock,
    run_id: int,
    profile,
    user_report,
    dry_run: bool,
) -> None:
    """Persist ONE user's results as they finish (called from the engine's worker threads), so the
    run page shows each person on completion rather than the whole roster only at run's end. Its
    commits are serialized (SQLite single-writer) and it never re-writes a user already stored, so
    the end-of-run `persist_report` stays a safe backstop + reconciler. A shared-row/unknown slug
    has no user row here and is handled only at run end."""
    with persist_lock, sessions() as session:
        user = session.query(User).filter_by(slug=profile.slug).first()
        if user is None:
            return
        if session.query(RunUser).filter_by(run_id=run_id, user_id=user.id).first() is not None:
            return
        _persist_user_report(session, run_id, user, user_report, dry_run)
        session.commit()


def _masked(error: str | None) -> str | None:
    """An error as it may be stored: exception text can carry a tokened URL (plex-safety rule 9)."""
    return redact(error) if error else error


def persist_report(sessions: sessionmaker[Session], run_id: int, report, *, status: str | None = None) -> None:
    """Persist a run's outcome. `status` overrides the report's own (a cancelled run is stored as
    `aborted`)."""
    with sessions() as session:
        # From the first read: a request rejected, sent or filed before the commit would be overwritten, or clash.
        session.execute(text("BEGIN IMMEDIATE"))
        run = session.get(Run, run_id)
        users_by_slug = {u.slug: u for u in session.query(User).all()}
        # Whoever the live per-user persist already wrote.
        stored = set(session.scalars(select(RunUser.user_id).where(RunUser.run_id == run_id)))
        # Skipped is its OWN outcome, not a success: a skipped user built nothing, and folding
        # them into `ok` made a run where every single person was skipped report "3 succeeded ·
        # all succeeded" above three rows badged "Skipped".
        ok = errors = skipped = 0
        # A shared row is nobody, so it is counted apart from the three counters of people.
        shared = dict.fromkeys(("ok", "error", "skipped"), 0)
        for user_report in report.users:
            user = users_by_slug.get(user_report.slug)
            if user is None:
                # A SHARED row files its report under `shared_<slug>`, which is nobody's user
                # slug — so this `continue` silently dropped it: a real Plex collection was
                # created, labelled and promoted with no run record and NO AUDIT EVENT at all
                # (plex-safety rule 10), and a failed shared row produced an errored run with
                # nothing to show for it.
                if user_report.slug.startswith(f"{SHARED_SLUG_PREFIX}_"):
                    shared[user_report.status if user_report.status in shared else "ok"] += 1
                    # The event is the AUDIT record (rule 10) and stays. The row beside it is the
                    # queryable one: the event carries status and diff titles, but not the trace,
                    # breakdown, token spend or picks, so "why did this row pick that" had no answer.
                    _persist_shared_row_report(session, run_id, user_report, report.dry_run)
                    _emit_shared_row_event(session, run_id, user_report, report.dry_run)
                continue
            if user_report.status == "error":
                errors += 1
            elif user_report.status == "skipped":
                skipped += 1
            else:
                ok += 1
            # Skip anyone already written by the live per-user persist — still counted above for
            # the finalize stats. This backstops users the live path missed (e.g. it errored).
            if user.id not in stored:
                _persist_user_report(session, run_id, user, user_report, report.dry_run)
                stored.add(user.id)
            elif user_report.status == "error" and status != "running":
                # A run cut short stays "running": the next boot promotes the people saved as built, which is
                # the step that failed (`unpromoted_by_restart`).
                _record_late_failure(session, run_id, user, user_report, report.dry_run)
        audit_exclusions_skipped(session, report, dry_run=report.dry_run, run_id=run_id)
        audit_server_writes(session, report, dry_run=report.dry_run, run_id=run_id)
        audit_hub_orderings(session, report, dry_run=report.dry_run, run_id=run_id)
        # Filed first: the audit event and the run stats both say how many titles truly wait.
        requests_waiting = persist_request_queue(session, run_id, report)
        _emit_request_events(session, run_id, report, waiting=requests_waiting)
        if report.error:
            add_event(session, "run", "error", run_id, error=_masked(report.error))
        _finalize_run(run, report, status, ok, errors, skipped, requests_waiting, shared)
        _emit_restored_restriction_events(session, report)
        session.commit()
    # Retention is applied AFTER this transaction commits, as its own `maintenance.prune` job.
    # Sharing this transaction would let a failed bulk delete across runs/run_users/run_log_lines/picks
    # take the persist down with it, discarding the results of a run that had already written to Plex.
    # Housekeeping must never be able to cost a run its record.
    _queue_retention_prune(sessions)


def audit_server_writes(
    session: Session, report: RunReport, *, dry_run: bool, run_id: int | None = None, job: str | None = None
) -> None:
    """Add the events for what a pass did to Plex and plex.tv (plex-safety rule 10), and store what it verified.

    The one list of what is still read off the report at the end, shared by a saved run, a failed run and a job
    that persists no run. Sweep deletes, share-filter writes, trims, demotions, orphan deletes and cleared
    verifications are not here: each was recorded as it happened (`WriteRecorder`). Each emitter adds nothing
    for an empty list.
    """
    audit_group_labels(session, report, dry_run=dry_run, run_id=run_id, job=job)
    persist_group_verifications(session, report, dry_run=dry_run)
    audit_converge_failures(session, report, dry_run=dry_run, run_id=run_id, job=job)


def audit_failed_run(sessions: sessionmaker[Session], run_id: int, report: RunReport) -> None:
    """Record what a run that raised had already done to Plex, which `persist_report` will never see.

    The retry finds that work done, so it is recorded now or never (rule 10). People's rows are saved as each
    person finishes; a shared row is only in the report.
    """
    with sessions() as session:
        for user_report in report.users:
            if user_report.slug.startswith(f"{SHARED_SLUG_PREFIX}_"):
                _persist_shared_row_report(session, run_id, user_report, report.dry_run)
                _emit_shared_row_event(session, run_id, user_report, report.dry_run)
        audit_exclusions_skipped(session, report, dry_run=report.dry_run, run_id=run_id)
        audit_server_writes(session, report, dry_run=report.dry_run, run_id=run_id)
        audit_hub_orderings(session, report, dry_run=report.dry_run, run_id=run_id)
        _emit_restored_restriction_events(session, report)
        session.commit()


def _emit_restored_restriction_events(session: Session, report: RunReport) -> None:
    for account_id, username in report.restrictions_restored.items():
        add_audit(session, RESTRICTION_RESTORED_SCOPE, "info", account_id=account_id, username=username)


def _queue_retention_prune(sessions: sessionmaker[Session]) -> None:
    """Queue the retention pass. Never raises — the run is already persisted and safe."""
    try:
        # Marked as the timer's own, so it doesn't pop up as something the owner started.
        jobs.enqueue(sessions, "maintenance.prune", {"scheduled": True})
    except Exception as e:
        log_failure("could not queue the retention prune; the next run will", e, "WARNING")


def _emit_shared_row_event(session: Session, run_id: int, user_report, dry_run: bool) -> None:
    """The audit record for a shared row, unless `WriteRecorder` already stored it as the row stands."""
    if user_report.recorded_outcome == (user_report.status, user_report.error):
        return
    level, fields = shared_row_audit(user_report)
    add_event(session, "run.shared", level, run_id, dry_run=dry_run, **fields)


def _pick_dicts(user_report) -> list[dict]:
    """A shared row's picks as JSON, matching the field set `get_run` renders for a user's picks.

    Kept out of the `picks` TABLE on purpose: `PickRow.user_id` is non-nullable and RESTRICT-keyed to
    a real account, and nullable-user pick rows would leak titles nobody watched into every per-user
    hit-rate and history query.
    """
    return [
        {
            # The ids come FIRST because they are what makes this blob joinable. Without them a
            # shared row's picks — which live only here, never in `picks` — could not be matched to a
            # watch event at all: the event arrives carrying a rating key, and this carried title and
            # year. Title matching is the kind of guess that has bitten this codebase before.
            "tmdb_id": p.tmdb_id,
            # TMDB ids are namespaced PER TYPE — movie 1399 is not show 1399 — so the id alone does
            # not identify a title: a shared-row credit matches on `(tmdb_id, media_type)`, so without
            # this it silently never matches.
            "media_type": p.media_type.value,
            "rating_key": p.rating_key,
            "rank": p.rank,
            "title": p.title,
            "reason": p.reason,
            "seed_title": p.seed_title,
            "sources": list(p.sources),
            "affinity": p.affinity,
            "year": p.year,
            "rating": p.rating,
        }
        for p in user_report.picks
    ]


def _persist_shared_row_report(session: Session, run_id: int, user_report, dry_run: bool) -> None:
    """One shared row's `run_shared_rows` record, and its delivery-ledger entries.

    The ledger write is not incidental. `_record_deliveries` was only ever called from
    `_persist_user_report`, which a shared row never reached — so a shared row's collections were
    absent from the ledger entirely, and a later reconcile had no ratingKey to find a row whose title
    it cannot re-derive. `delivery.py` already files them under this same `shared_<slug>` key.
    """
    slug = user_report.slug.removeprefix(f"{SHARED_SLUG_PREFIX}_")
    breakdown = user_report.breakdown or []
    # As RENDERED this run, from what was actually delivered — a row renamed later must not rewrite
    # what a past run says it built. Falls back to the slug when nothing was delivered (a skip).
    row_title = next((entry.get("row_title") or "" for entry in breakdown if entry.get("row_title")), slug)
    # Upsert: `persist_report` is a backstop that can run over a row a live path already wrote, and a
    # second INSERT on the same (run_id, collection_slug) would raise and cost the whole persist.
    row = session.get(RunSharedRow, (run_id, slug))
    if row is None:
        row = RunSharedRow(run_id=run_id, collection_slug=slug)
        session.add(row)
    row.row_title = row_title
    row.status = user_report.status
    row.error = _masked(user_report.error)
    row.reason = user_report.reason
    row.reason_code = user_report.reason_code
    row.duration_ms = int(user_report.duration_s * 1000)
    row.llm_tokens = user_report.llm_tokens
    row.llm_tokens_by_step = dict(user_report.llm_tokens_by_step)
    row.exa_searches = user_report.exa_searches
    row.diff = user_report.diff.__dict__ if user_report.diff else {}
    row.breakdown = breakdown
    row.trace = user_report.trace
    row.picks = _pick_dicts(user_report)
    # Stamped HERE, as the row is persisted, which is the moment its contents are on Plex. See the
    # column's own comment for why `Run.started_at` is the wrong clock.
    row.delivered_at = datetime.now(UTC)
    if not dry_run:
        _forget_removed_deliveries(session, user_report.slug, user_report.removed_deliveries)
        _record_deliveries(session, user_report.slug, breakdown)
        record_snapshots(session, run_id, user_report.slug, breakdown, user_id=None)


def _cost_blob(user_report) -> dict | None:
    """The per-row cost record for `RunUser.cost`, in integer milliseconds, or None when nothing
    was measured.

    None rather than `{}` on the empty case: an empty blob is indistinguishable from a real
    measurement of zero, and a person who never reached the shared gather (no rows due for them)
    has nothing recorded rather than a zero cost.
    """
    if not user_report.row_timing and not user_report.pool_costs and not user_report.setup_s:
        return None
    return {
        "setup_ms": int(user_report.setup_s * 1000),
        "rows": {
            slug: {"duration_ms": int(cost["duration_s"] * 1000), "blocked_ms": int(cost["blocked_s"] * 1000)}
            for slug, cost in user_report.row_timing.items()
        },
        "pools": [
            {
                "label": pool["label"],
                "tokens": pool["tokens"],
                "exa_searches": pool["exa_searches"],
                "duration_ms": int(pool["duration_s"] * 1000),
                "rows": list(pool["rows"]),
            }
            for pool in user_report.pool_costs
        ],
    }


def _stored_trace(user_report, dry_run: bool) -> dict:
    """The user's trace as stored: plus what the run page needs that the engine keeps off the trace.

    ``"exclusions_skipped"`` names the rows whose no-repeat and keep-out rules were set aside.

    ``"picks"`` carries a dry run's picks. A dry run writes no `PickRow` (`previous_picks` carries those
    forward, and a rehearsal must not seed tomorrow's run), so without this a practice run ("Try it" on an
    AI row) had nothing to show. `get_run` serves them from here for dry runs only.
    """
    trace = user_report.trace
    if user_report.exclusions_skipped:
        trace = {**(trace or {}), "exclusions_skipped": list(user_report.exclusions_skipped)}
    if dry_run:
        trace = {**(trace or {}), "picks": _pick_dicts(user_report)}
    return trace


def _persist_user_report(session: Session, run_id: int, user: User, user_report, dry_run: bool) -> None:
    """One user's RunUser row, their picks (non-dry-run only), and their run.user audit event."""
    user.cold_start = user_report.status == "cold_start"
    session.add(
        RunUser(
            run_id=run_id,
            user_id=user.id,
            status=user_report.status,
            error=_masked(user_report.error),
            reason=user_report.reason,
            duration_ms=int(user_report.duration_s * 1000),
            llm_tokens=user_report.llm_tokens,
            llm_tokens_by_step=dict(user_report.llm_tokens_by_step),
            exa_searches=user_report.exa_searches,
            diff=user_report.diff.__dict__ if user_report.diff else {},
            breakdown=user_report.breakdown,
            trace=_stored_trace(user_report, dry_run),
            rows_considered=user_report.rows_considered or {},
            cost=_cost_blob(user_report),
        )
    )
    if not dry_run:
        if user_report.missing_picks is not None:
            save_pool(session, user.id, user_report.missing_picks)
        # Forget BEFORE recording: a row removed and then re-delivered in the same run (a repair that
        # recreates it) must end up with the entry the delivery just wrote, not without one.
        record_delivery_boundaries(session, user, user_report.delivery_boundaries)
        _forget_removed_deliveries(session, user.slug, user_report.removed_deliveries)
        _record_deliveries(session, user.slug, user_report.breakdown)
        for pick in user_report.picks:
            session.add(
                PickRow(
                    run_id=run_id,
                    user_id=user.id,
                    tmdb_id=pick.tmdb_id,
                    media_type=pick.media_type.value,
                    rating_key=pick.rating_key,
                    rank=pick.rank,
                    collection_slug=pick.collection_slug,
                    section_key=pick.section_key,
                    library=pick.library,
                    title=pick.title,
                    reason=pick.reason,
                    sources=",".join(pick.sources),
                    affinity=pick.affinity,
                    seed_tmdb_id=pick.seed_tmdb_id,
                    seed_title=pick.seed_title,
                    rating=pick.rating,
                    year=pick.year,
                    recipe=pick.recipe,
                    built_at=pick.built_at,
                    lead_seed_tmdb_id=pick.lead_seed_tmdb_id,
                    lead_seed_title=pick.lead_seed_title or None,
                )
            )
        record_snapshots(session, run_id, user.slug, user_report.breakdown, user_id=user.id)
        record_trailer_offers(session, user.id, user_report.picks)
    add_event(
        session,
        "run.user",
        "error" if user_report.status == "error" else "info",
        run_id,
        dry_run=dry_run,
        user=user_report.slug,
        status=user_report.status,
        diff=user_report.diff.__dict__ if user_report.diff else {},
        privacy_synced=user_report.privacy_synced,
        llm_tokens=user_report.llm_tokens,
        exa_searches=user_report.exa_searches,
        error=_masked(user_report.error),
    )


def _record_late_failure(session: Session, run_id: int, user: User, user_report, dry_run: bool) -> None:
    """Mark a person failed when a later step failed after `persist_user_live` had saved them.

    A share filter plex.tv refuses and a row Plex won't put on Home both come after a person's rows are built. The
    picks and the delivery stay as saved, because the rows are on Plex.
    """
    row = session.get(RunUser, (run_id, user.id))
    error = _masked(user_report.error)
    if row is None or (row.status, row.error) == ("error", error):
        return
    row.status, row.error = "error", error
    add_event(session, "run.user", "error", run_id, dry_run=dry_run, user=user_report.slug, status="error", error=error)


def _requests_warnings(requests) -> list[str]:
    """What the run page says beside "Requested": settings gaps, and why the whole pass failed if it did."""
    if requests is None:
        return []
    failed = [f"The request pass failed: {requests.error}"] if requests.error else []
    return [*requests.warnings, *failed]


def _emit_request_events(session: Session, run_id: int, report, waiting: int = 0) -> None:
    # Ran out of quota ordering a row or gating requests, so ratings fell back to TMDB. Drives the quota alert.
    if report.mdblist_rate_limited:
        add_event(session, "requests.rate_limited", "warning", run_id, dry_run=report.dry_run)
    # Not under a `run.` scope: the bell counts errors outside it, and no other alert covers a failed pass.
    if report.requests is not None and report.requests.error:
        add_event(session, "requests.failed", "error", run_id, dry_run=report.dry_run, detail=report.requests.error)
    # Sonarr/Radarr requests. Adding a title to a download app is a real outward-facing
    # write (it consumes disk and bandwidth), so every request — and every skip — is audited
    # with the app's own outcome message, dry-run included (plex-safety rule 10 spirit).
    if report.requests is not None and report.requests.warnings:
        for msg in report.requests.warnings:
            add_event(session, "requests.incomplete_config", "warning", run_id, dry_run=report.dry_run, detail=msg)
    if report.requests is not None and report.requests.ratings_unavailable:
        add_event(session, "requests.ratings_unavailable", "warning", run_id, dry_run=report.dry_run)
    # A run that asked for nothing still emits an event: otherwise "Shortlist has sent Radarr nothing
    # for five days" leaves no trace in the app beyond one INFO line in the
    # container log. Record the shape of the zero: how many titles cleared the base floors, how many
    # the rating gate got to rate, and what that cost. A gate that stopped short of the pool is the
    # actionable case (raise max_per_run / lower the floor); one that rated everything and still
    # passed nothing means the floors themselves are too high for this library.
    # Fires on `wanted`, not on `pool_size`: a run that wanted 702 titles and passed none of them
    # through the base floors is the MOST actionable shape there is (loosen min_demand or the year
    # window), and keying on the pool skipped exactly that case. `wanted == 0` stays silent — nothing
    # was missing, which is not a problem to report.
    if report.requests is not None and report.requests.wanted and not report.requests.considered:
        # How many people's demand fed this pass, and the floor it had to clear. Demand counts
        # DISTINCT wanters, so a run covering fewer people than the floor cannot fill the pool no
        # matter what the settings say — a one-user manual run against `min_demand=2` is guaranteed
        # to land here. That is not a warning and it is not the owner's floors: it is the run's own
        # scope, so it is recorded as INFO and `notifications._requests_found_nothing` skips it.
        population = len(report.users)
        unreachable = report.requests.demand_floor > population
        add_event(
            session,
            "requests.none_qualified",
            "info" if unreachable else "warning",
            run_id,
            dry_run=report.dry_run,
            wanted=report.requests.wanted,
            pool_size=report.requests.pool_size,
            dropped_by_language=report.requests.dropped_by_language,
            examined=report.requests.examined,
            lookups_spent=report.requests.lookups_spent,
            exhausted_pool=report.requests.examined >= report.requests.pool_size,
            users=population,
            demand_floor=report.requests.demand_floor,
            demand_unreachable=unreachable,
            ratings_unavailable=report.requests.ratings_unavailable,
        )
    # Written when the pass queued OR sent anything. `outcomes` holds only what was asked of an Arr, so
    # gating on it alone left a night that queued 51 titles for approval with no audit record at all.
    if report.requests is None or not (report.requests.outcomes or report.requests.queued):
        return
    add_event(
        session,
        "run.requests",
        "info",
        run_id,
        dry_run=report.dry_run,
        considered=report.requests.considered,  # qualifying: cleared the rating/vote thresholds
        queued=len(report.requests.queued),
        # `queued` includes titles already requested or already in the library, which wait nowhere;
        # `waiting` is the part that actually reached the Requests inbox.
        waiting=waiting,
        sent=len(report.requests.sent),
        outcomes=[
            {
                "tmdb_id": o.tmdb_id,
                "title": o.title,
                "media_type": o.media_type.value,
                "status": o.status,
                "detail": o.detail,
            }
            for o in report.requests.outcomes
        ],
    )


def persist_request_queue(session: Session, run_id: int, report) -> int:
    """Save the titles a run wanted but did not auto-send, for the owner to approve by hand.

    Real runs only — a dry run is a preview and must not mutate the inbox. One row per
    (tmdb_id, media_type): a re-surfaced title refreshes the live facts of a still-pending row, and one
    that was only suggested to people becomes pending; a title already sent or rejected is left alone, so a
    download-in-progress isn't re-queued and a rejected title can't reappear every night.

    A pending title that has since ARRIVED in the library (grabbed elsewhere) is dropped, so the
    inbox never lingers on titles the owner already has. Same for one an ARR now tracks (added
    by hand, by another tool, or before the sent-ledger existed): while it downloads — or
    forever, if unaired — it's absent from Plex, so only the arr-presence prune can catch it.

    Returns:
        How many queued titles are now WAITING in the inbox because of this run (newly filed or
        refreshed pending rows). Queued titles already sent or already present wait nowhere.
    """
    if report.requests is None or report.dry_run:
        return 0
    waiting: set[tuple[int, str]] = set()
    existing = {(r.tmdb_id, r.media_type): r for r in session.query(RequestCandidate).all()}
    # Drop candidates the library now holds; leave sent/rejected alone (owner-actioned).
    # `arr_present` is best-effort: empty when a check was skipped or failed.
    present = report.library_present | report.requests.arr_present
    # A title this run SENT is never pruned, however the presence checks read it: the send is the
    # newer fact, and filing it as `sent` is the whole reason a downloading title isn't re-requested
    # tomorrow night. Without this the sent pass below re-inserts the key the prune just deleted.
    sent_keys = {m.key for m in report.requests.sent}
    for key in [k for k, r in existing.items() if r.status in UNDECIDED and k in present and k not in sent_keys]:
        session.delete(existing.pop(key))
    # The deletes go out BEFORE any insert below. SQLAlchemy orders a flush by mapper, not by the
    # order you called it in, so INSERTs for a table precede its DELETEs — and one key that is both
    # pruned and re-filed then trips the UNIQUE constraint, losing the ENTIRE report, not just the
    # inbox row (issue #104). Nothing below re-files a pruned key any more; this keeps it that way.
    session.flush()
    slugs = {account_id: slug for account_id, slug in session.query(User.plex_account_id, User.slug)}
    for m in report.requests.queued:
        key = m.key
        if key in present:
            # The library or an Arr already has it — the prune above is the right answer, and
            # re-queueing would put the row straight back for the next run to delete again.
            continue
        row = existing.get(key)
        if row is None:
            # Registered, not just added: a key reaching this loop twice would otherwise insert
            # twice and lose the ENTIRE report to the UNIQUE constraint. The engine dedupes before
            # this point, but the barrier belongs on both sides of that contract (issue #104).
            existing[key] = _candidate_row(m, run_id, status="pending")
            session.add(existing[key])
            waiting.add(key)
        elif row.status in UNDECIDED:
            _refresh_pending(row, m, slugs)
            row.status = "pending"
            waiting.add(key)

    # The titles this run AUTO-SENT are filed as `sent` too. Without this the ledger only knew
    # about titles the owner sent by hand, so an auto-sent title still downloading was "missing"
    # again tomorrow: it out-ranked everything by demand, re-consumed one of `max_per_run` every
    # single night, and the queue starved on the same few titles forever.
    # The Arr's answer per auto-sent title, so the sent log records the outcome ("requested",
    # "already in Radarr", …), not just that it went.
    auto_outcomes = {o.key: o for o in report.requests.outcomes}
    for m in report.requests.sent:
        key = m.key
        row = existing.get(key)
        outcome = auto_outcomes.get(key)
        if row is None:
            new_row = _candidate_row(m, run_id, status="sent")
            new_row.sent_at = datetime.now(UTC)
            if outcome is not None:
                new_row.detail, new_row.send_failed = outcome.detail, outcome.send_failed
            existing[key] = new_row  # same barrier as the queued pass above
            session.add(new_row)
        else:
            # Only on the TRANSITION: a title re-surfaced by a later run is not a second send,
            # and re-stamping would keep sliding it into the current window for ever.
            if row.status != "sent":
                row.sent_at = datetime.now(UTC)
            if row.status == "suggested":
                _refresh_pending(row, m, slugs)
            row.status = "sent"
            if outcome is not None:
                row.detail, row.send_failed = outcome.detail, outcome.send_failed
            if m.arr_slug:  # keep an existing slug if this pass somehow didn't resolve one
                row.arr_slug = m.arr_slug
            waiting.discard(key)
    return len(waiting)


def kept_stats(stats: dict | None) -> dict:
    """The queue-time stats keys a run keeps when it finishes, by either road (finalised or errored).

    `assistant_*` is the assistant handoff; `scope` lets the early requests-row poll tell what the run covered
    (#191); `requested` is what "Run again" repeats. One helper for both writers so they cannot drift.
    `expected_*` stay dropped: the Runs page falls back to `run.users` once a run is done.
    """
    return {
        key: value
        for key, value in (stats or {}).items()
        if key.startswith("assistant_") or key in ("scope", "requested")
    }


def privacy_measurements(report: RunReport) -> dict:
    """What a pass actually looked at of who can see whose rows, under the keys `Run.stats` uses.

    A key is present only when this pass measured it, so an empty value is a finding that clears an alert and an
    absent one says nothing. A saved run and the privacy sync both store exactly this.
    """
    stats: dict = {}
    # Present ONLY when the pass reached the privacy phase and actually looked. Readers pick the
    # latest run or privacy sync carrying this key and treat it as the truth, so writing it unconditionally meant a
    # run that died in the sweep phase published an empty finding and silently cleared a live alert
    # and every badge. Absent now means "this run did not measure", which is what they already
    # assumed it meant.
    if report.unhideable_measured:
        stats["unhideable_rows"] = dict(report.unhideable_rows)
        # Same measured-flag discipline, same reason: the privacy loop that fills it ran, so empty is a
        # finding that clears the alert (#116 — filters Plex itself cannot read).
        stats["unreadable_filters"] = dict(report.unreadable_filters)
        # Accounts the privacy loop could not vouch for, written empty too: absent reads as "not recorded",
        # which the run page shows as not fully measured, never as "nobody".
        stats["privacy_unchecked"] = list(report.privacy_unchecked)
        stats["privacy_write_failed"] = list(report.privacy_write_failed)
        stats["privacy_left_alone"] = list(report.privacy_left_alone)
    # Accounts whose filter Shortlist wrote and Plex is not applying. Written on every run that
    # actually MEASURED, empty included — that empty dict is what lets a fixed server clear the
    # alert. Keyed on the measured flag rather than on emptiness, because the notification reads the
    # newest run carrying the key: writing only when non-empty pinned an undismissable error card
    # through every clean run that followed one bad night.
    if report.filters_enforcement_measured:
        stats["filters_not_enforced"] = dict(report.filters_not_enforced)
    return stats


def _finalize_run(
    run: Run,
    report,
    status: str | None,
    ok: int,
    errors: int,
    skipped: int = 0,
    requests_waiting: int = 0,
    shared: dict[str, int] | None = None,
) -> None:
    # `report.ok` — not `errors == 0`. A run-level failure (the sweep could not run, so we
    # refused to write) has no per-user error to count, and must never report success.
    run.status = status or ("ok" if report.ok else "error")
    run.finished_at = datetime.now(UTC)
    # Run-total AI cost, summed from every user (real + shared). by_step merges each user's
    # {llm_web: n} so the run header can show WHERE the tokens went. (Since the curate step was
    # removed, llm_web — web-search title discovery — is the only paid AI path left.)
    tokens_by_step: dict[str, int] = {}
    for user_report in report.users:
        for step, n in user_report.llm_tokens_by_step.items():
            tokens_by_step[step] = tokens_by_step.get(step, 0) + n
    # Titles added to / rotated out of everyone's rows this run (summed across users' diffs), so
    # the runs list can show at a glance how much actually changed on Plex.
    titles_added = sum(len(u.diff.added) for u in report.users if u.diff)
    titles_removed = sum(len(u.diff.removed) for u in report.users if u.diff)
    stats = {
        "users_ok": ok,
        "users_error": errors,
        # Built nothing, but nothing went wrong — see RunUser.reason for which case it was.
        "users_skipped": skipped,
        "shared_ok": (shared or {}).get("ok", 0),
        "shared_error": (shared or {}).get("error", 0),
        "shared_skipped": (shared or {}).get("skipped", 0),
        "dry_run": report.dry_run,
        "rows_swept": sum(
            len(titles) for key, titles in report.swept_rows.items() if not key.startswith(FREED_NAME_HELPER_KEY)
        ),
        "shares_updated": sum(1 for write in report.filter_writes.values() if not write.get("unconfirmed")),
        "titles_added": titles_added,
        "titles_removed": titles_removed,
        "titles_requested": report.requests.requested if report.requests else 0,
        "requests_warnings": _requests_warnings(report.requests),
        # How many are WAITING for the owner. Without it "0 requested" reads as a failure even when
        # the run worked perfectly and simply put five titles in the inbox for approval.
        "requests_queued": len(report.requests.queued) if report.requests else 0,
        # The part of `requests_queued` that really sits in the Requests inbox. The rest was already
        # requested or already in the library, so "N waiting for approval" would be false for it.
        "requests_waiting": requests_waiting,
        # What "0 requested" was arrived at from — see RequestReport. Kept beside the count because a
        # zero on its own is unreadable, and the run page is where it gets read.
        "requests_wanted": report.requests.wanted if report.requests else 0,
        # Per row, because the aggregates cannot answer the question the feature exists to make
        # answerable: WHICH row was starved. Written only when there is something to say — a run with
        # requests off, or one that never reached the request phase, records no empty dicts.
        **(
            {
                "requests_by_row": {
                    slug: {
                        "pool": report.requests.pool_by_row.get(slug, 0),
                        "examined": report.requests.examined_by_row.get(slug, 0),
                        "considered": report.requests.considered_by_row.get(slug, 0),
                        "claimed": report.requests.claimed_by_row.get(slug, 0),
                        "sent": report.requests.sent_by_row.get(slug, 0),
                    }
                    for slug in report.requests.pool_by_row
                }
            }
            if report.requests and report.requests.pool_by_row
            else {}
        ),
        "requests_pool": report.requests.pool_size if report.requests else 0,
        "requests_examined": report.requests.examined if report.requests else 0,
        "requests_lookups": report.requests.lookups_spent if report.requests else 0,
        "requests_ratings_unavailable": bool(report.requests and report.requests.ratings_unavailable),
        "llm_tokens": sum(u.llm_tokens for u in report.users),
        # The output share of that total, which the provider bills at a higher rate. Absent on runs
        # recorded before it was measured — the UI then shows the total alone.
        "llm_output_tokens": sum(u.llm_output_tokens for u in report.users),
        "llm_tokens_by_step": tokens_by_step,
        "ai_posters_made": report.ai_posters_made,
        "ai_posters_failed": report.ai_posters_failed,
        "exa_searches": sum(u.exa_searches for u in report.users),
        # Cache hits served from the shared web-search cache (`WEB_SEARCH_CACHE_TTL_S`). Reported so the UI can read
        # "1 searched · N from cache" — without it a fully-cached run shows a bare exa_searches:1
        # and looks like the source did nothing (it didn't: the cache did the work).
        "exa_cache_hits": sum(u.exa_cache_hits for u in report.users),
        # Which sources failed, and for how many people. Written only by a run that gathered for somebody, empty
        # included: the bell reads the newest run carrying the key, so a clean run clears it and a run that never
        # searched does not.
        **(
            {"failed_sources": dict(Counter(source for u in report.users for source in u.failed_sources))}
            if any(u.pool_costs or u.failed_sources for u in report.users)
            else {}
        ),
        "error": _masked(report.error),
        **({"ai_stopped": report.ai_stopped} if report.ai_stopped else {}),
        # Every account whose share filter Plex refused this run. These are the reason nothing
        # was promoted, so the UI can say so instead of leaving "Failed" unexplained (issue #1).
        "promotion_blockers": list(report.promotion_blockers),
    }
    if report.trim_ran:
        stats["privacy_trim"] = {
            "trimmed": len(report.filter_trims),
            "skipped": dict(report.trim_skipped),
            "undone": sum(1 for t in report.filter_trims.values() if t.get("undone")),
        }
    # Accounts Plex refuses a hide-list for that can nonetheless SEE other people's rows. Not a
    # blocker — nothing we do hides them — so the run succeeds and this is how the owner finds out.
    #
    stats.update(privacy_measurements(report))
    # Written only on a run that measured, empty included: the notification reads the newest run carrying the key.
    if report.slow_smart_collections is not None:
        stats["slow_smart_collections"] = [
            {
                "section_key": c.section_key,
                "section_title": c.section_title,
                "rating_key": c.rating_key,
                "title": c.title,
            }
            for c in report.slow_smart_collections
        ]
    # Accounts the owner left alone whose excludes could not be taken back off. Written only when
    # non-empty: an empty key would read as a measurement on every run that never got this far.
    if report.left_alone_failures:
        stats["left_alone_failures"] = {
            str(account): _masked(why) for account, why in report.left_alone_failures.items()
        }
    # Assigned whole rather than mutated in place: `stats` is a JSON column, and an in-place edit
    # after assignment would not reliably mark it dirty.
    # `scope` rides along so the early requests-row poll can tell what a finished run covered (#191);
    # `expected_*` stay dropped, because the Runs page falls back to `run.users` once a run is done.
    run.stats = {**stats, **kept_stats(run.stats)}
