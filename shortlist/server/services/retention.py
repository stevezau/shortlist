"""Deleting what has aged out: run history, events and expired cache entries."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy.orm import Session

from shortlist.server.db.assistant_models import AssistantOperation
from shortlist.server.db.models import (
    Event,
    PickRow,
    RowDeliverySnapshot,
    Run,
    RunLogLine,
    RunSharedRow,
    RunUser,
    WatchEvent,
    WatchSession,
)
from shortlist.server.services.audit import reset_cleared_mark
from shortlist.server.services.runs.outcomes import run_outcome_status, run_usages

#: Watch history is kept this long, or for `runs.retention` when that is longer; "keep runs forever" (0) still
#: prunes it here. It is the one table here that grows with the whole server's viewing rather than with
#: Shortlist's own activity.
WATCH_RETENTION_MONTHS = 6
#: A pause between one run's picks and the next. SQLite has no queue for the write lock, so without one a loop that
#: takes it straight back can keep another writer waiting for its whole `busy_timeout`.
_LET_OTHERS_WRITE_S = 0.05


# Key prefixes nothing reads any more. Renaming a cache namespace strands every row under the old
# name: no code can reach them again, but they keep their TTL and sit in the file the nightly backup
# copies whole. Expiry alone clears them eventually; naming the retired prefixes clears them now.
_RETIRED_CACHE_PREFIXES = ("websearch:", "index2:")


def prune_expired_cache(session: Session) -> int:
    """Drop cache rows whose TTL has passed, plus any left behind by a renamed key namespace.

    `DbCache.get` filters on `expires_at`, but nothing ever DELETED an expired row, so the table
    only grew. `library_index` is the worst of them: its key deliberately changes whenever the
    library changes, so every library edit stranded a whole-library JSON blob that could never be
    read again — in the same file the nightly backup copies in full and keeps ten of.

    Retired prefixes are the same problem arriving a different way: the row is live by its TTL and
    dead by its key. Matching on the key rather than `kind` is required — the old and new web-search
    namespaces share `kind='websearch'`, so a kind-wide delete would take the live rows too.
    """
    from shortlist.server.db.models import CacheRow

    removed = session.query(CacheRow).filter(CacheRow.expires_at < time.time()).delete(synchronize_session=False)
    if removed:
        logger.info("pruned {} expired cache row(s)", removed)
    for prefix in _RETIRED_CACHE_PREFIXES:
        # `startswith(autoescape=True)`, never a hand-built LIKE: in LIKE, `_` matches ANY character,
        # so a future prefix such as `library_index:` would over-match — and this loop DELETES. An
        # assert would not do as a guard either, since `python -O` strips it.
        stranded = (
            session.query(CacheRow)
            .filter(CacheRow.key.startswith(prefix, autoescape=True))
            .delete(synchronize_session=False)
        )
        if stranded:
            logger.info("pruned {} cache row(s) under the retired '{}' key namespace", stranded, prefix)
            removed += stranded
    return removed


def prune_runs(session: Session, retention_months: int) -> int:
    """Delete runs older than `retention_months`, returning how many went. 0 = keep forever.

    What is pruned: the run row, its per-user results/traces, and its activity log — the storage
    hog (~100 KB per user per run in trace blobs).

    What is NOT, and must never be:

    * **picks** — the impact ledger. Their `run_id` is nulled, not the row deleted, so the
      dashboard's history survives a run being pruned.
    * **deliveries** — the record of which Plex collection is which row for which person. It is
      keyed by SLUG rather than by foreign key precisely so it outlives runs and rows; deleting
      it would strand real collections on real users' servers with nothing left that knows to
      clean them up.
    * **shared_row_watches** — the impact ledger for SHARED rows, and kept for the same reason as
      `picks`. It is deliberately NOT on the watch-table ceiling below: that ceiling exists because
      `watch_events`/`watch_sessions` grow with every play by every account on the server, while this
      is bounded by (people x titles a shared row has recommended) and is the only record that a
      shared row ever worked.
    """
    # Watch history ages out FIRST, on its own ceiling, before any of the run bookkeeping below. It is
    # not tied to a run and it grows with every play by every account on the server rather than with
    # Shortlist's own activity — so behind the run guards it grew without bound in three reachable
    # states: `runs.retention = 0` ("keep run history for ever", a supported setting), no run old
    # enough to prune yet, and after `DELETE /api/runs`, which is offered as a way to RECLAIM space.
    watch_cutoff = datetime.now(UTC) - timedelta(days=max(retention_months, WATCH_RETENTION_MONTHS) * 30)
    # `source='transfer'` rows are EXEMPT. They are not plays that happened here — they are a
    # watching-account transfer's copy of the source's true watch dates, and they are the only carrier
    # of those dates: `stamp_true_dates` reads them back from this table so `WatchSync` can re-run it
    # once the target's `watched_titles` rows exist. Most are years old by construction, so the
    # six-month ceiling deletes them almost in full — and a prune landing between the transfer and the
    # target's first watch sync leaves `source_viewed_at` NULL for ever, silently, which is exactly the
    # failure that column exists to prevent.
    #
    # They are also not what the ceiling is for: it bounds rows that grow with every play by every
    # account, while these are bounded by titles-on-one-account and are written once.
    (
        session.query(WatchEvent)
        .filter(WatchEvent.viewed_at < watch_cutoff, WatchEvent.source != "transfer")
        .delete(synchronize_session=False)
    )
    session.query(WatchSession).filter(WatchSession.started_at < watch_cutoff).delete(synchronize_session=False)
    session.query(RowDeliverySnapshot).filter(
        RowDeliverySnapshot.ended_at.isnot(None), RowDeliverySnapshot.ended_at < watch_cutoff
    ).delete(synchronize_session=False)

    if retention_months <= 0:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=retention_months * 30)
    old = session.query(Run.id).filter(Run.started_at < cutoff).all()
    old_ids = [rid for (rid,) in old]
    if not old_ids:
        return 0
    return delete_runs(session, old_ids)


def delete_runs(session: Session, run_ids: list[int]) -> int:
    """Delete runs and their per-run records, returning how many runs went. Commits as it goes.

    Picks are kept and only detached: they are the history of what each person was given. The per-run
    tables are deleted by name because `run_users` has no ON DELETE CASCADE.
    """
    _detach_picks(session, run_ids)
    _keep_assistant_outcomes(session, session.query(Run).filter(Run.id.in_(run_ids), Run.trigger == "assistant").all())
    for model in (RunUser, RunLogLine, RunSharedRow):
        session.query(model).filter(model.run_id.in_(run_ids)).delete(synchronize_session=False)
    return session.query(Run).filter(Run.id.in_(run_ids)).delete(synchronize_session=False)


def _detach_picks(session: Session, run_ids: list[int]) -> None:
    """Take these runs' picks off them, committing after each run.

    In one write, a table of 900,000 picks held the lock for longer than other writers wait (`busy_timeout`).
    """
    for run_id in run_ids:
        picks = session.query(PickRow).filter(PickRow.run_id == run_id)
        detached = picks.update({PickRow.run_id: None}, synchronize_session=False)
        session.commit()
        if detached:
            time.sleep(_LET_OTHERS_WRITE_S)


def _keep_assistant_outcomes(session: Session, runs: list[Run]) -> None:
    """Keep how each assistant run ended on its operation, which outlives the run record.

    Done as the record is removed, the one point every way a run can settle passes through.
    """
    if not runs:
        return
    operation_ids = {run.id: (run.stats or {}).get("assistant_actor", {}).get("operation_id") for run in runs}
    usages = run_usages(session, operation_ids)
    for run in runs:
        operation = session.get(AssistantOperation, operation_ids[run.id]) if operation_ids[run.id] else None
        if operation is not None:
            # An underscore key is never disclosed in a receipt.
            operation.result = {**operation.result, "_run_status": run_outcome_status(run, usages[run.id])}


def prune_events(session: Session, retention_months: int) -> int:
    """Trim the audit trail, returning how many events went. 0 = keep forever, the default.

    Separate from run retention on purpose: `events` is the answer to "what changed on whose
    share at 03:31" (plex-safety rule 10), so it is the one thing an operator may want to keep
    far longer than the run detail around it.
    """
    if retention_months <= 0:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=retention_months * 30)
    removed = session.query(Event).filter(Event.ts < cutoff).delete(synchronize_session=False)
    # SQLite numbers an emptied table from 1 again, so a kept "errors cleared up to" mark would hide new errors.
    if removed and session.query(Event.id).first() is None:
        reset_cleared_mark(session)
    return removed
