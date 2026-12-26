"""The audit events for what a run wrote to Plex and plex.tv, and what it could not."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.models import (
    FilterWritten,
    OrphanDeleted,
    RowDemoted,
    RowSwept,
    RunReport,
    SharedRowChanged,
    ShelfChanged,
    ShelfRecord,
    TrimChanged,
    UserRunReport,
    VerificationCleared,
    WriteEvent,
)
from shortlist.server.db.models import (
    Event,
    User,
)
from shortlist.server.services.audit import Level, add_audit
from shortlist.server.services.setup.plex_reachability import log_failure


def add_event(session: Session, scope: str, level: Level, run_id: int | None, *, dry_run: bool | None = None, **fields):
    """Append one audit Event, injecting the run_id (and dry_run, where relevant) that every
    emitter shares (plex-safety rule 10). Callers pass only their distinctive message fields."""
    extra = {"dry_run": dry_run} if dry_run is not None else {}
    add_audit(session, scope, level, run_id=run_id, **extra, **fields)


def audit_exclusions_skipped(session: Session, report: RunReport, *, dry_run: bool, run_id: int | None = None) -> None:
    """Add one `row.exclusions_skipped` event per person and row whose no-repeat or keep-out rules were set aside.

    The engine does that when honouring them would leave a row with nothing new to pick (#138): the row still
    delivers, and this says why it repeated titles it was told to avoid. Engine code cannot write events, so the
    report carries the row slugs and this turns them into events.

    Args:
        session: An open session; the caller owns the commit.
        report: The run's report; nothing is added when no person has any.
        dry_run: Whether the run only previewed.
        run_id: The persisted run.
    """
    for user_report in report.users:
        for row_slug in user_report.exclusions_skipped:
            add_event(
                session,
                "row.exclusions_skipped",
                "info",
                run_id,
                dry_run=dry_run,
                user=user_report.slug,
                row=row_slug,
                reason="Skipping the no-repeat and keep-out rules for this person tonight: following them would "
                "have left the row with nothing new to pick.",
            )


def audit_converge_failures(
    session: Session, report: RunReport, *, dry_run: bool, run_id: int | None = None, job: str | None = None
) -> None:
    """Record that converge could not finish, so a row it should have taken down may still be showing."""
    if report.converge_failures:
        origin = {"job": job} if job is not None else {}
        failed = report.converge_failures
        add_event(session, "run.converge_incomplete", "warning", run_id, dry_run=dry_run, failed=failed, **origin)


@dataclass(frozen=True)
class _WriteAudit:
    """The audit event one write belongs on. Writes with the same ``key`` in one pass share one event: ``merge``
    takes the stored message and returns the fields that change. A ``key`` of None is an event of its own, never
    merged into."""

    key: tuple | None
    scope: str
    level: Level
    fields: dict
    merge: Callable[[dict], dict]


def shared_row_audit(user_report: UserRunReport) -> tuple[Level, dict]:
    """The `run.shared` event of one shared row, which has no RunUser row to carry its outcome.

    Rule 10: "what changed on the shared row at 03:31" must be answerable from the UI, and so must "why did it
    build nothing" (issue #3).
    """
    return "error" if user_report.status == "error" else "info", {
        "row": user_report.slug,
        "status": user_report.status,
        "picks": len(user_report.picks),
        # Exception text can carry a tokened URL (plex-safety rule 9).
        "error": redact(user_report.error) if user_report.error else user_report.error,
        "reason": user_report.reason,
        "diff": user_report.diff.__dict__ if user_report.diff else {},
    }


def _shelf_audit(entry: ShelfRecord, dry_run: bool) -> tuple[Level, dict]:
    """The event of one Recommended-shelf record. See `audit_hub_orderings` for its scope."""
    # `verified` is the whole point of the record. "We asked" and "it happened" are different
    # facts — a co-managing tool (agregarr, Kometa) reorders the same shelf on its own clock — and an
    # audit that only ever said the first would report a shelf owned by another tool as a
    # successful reorder. An unplaced entry asked Plex for nothing, so it carries no `verified`.
    failed = (not entry.placed and not entry.nothing_built) or entry.verified is False
    # A dry run asked Plex for nothing, so it is a preview either way, never a warning.
    level: Level = "warning" if failed and not dry_run else "info"
    return level, {
        "library": entry.library,
        "anchor": entry.anchor,
        "moved": entry.moved,
        # How many hubs the pass repositioned in TOTAL. A bottom-build writes to the backbone as
        # well as to our rows, and `moved` names only ours — so without this the feed understates
        # what reached Plex (plex-safety rule 10).
        "repositioned": entry.repositioned,
        "verified": entry.verified,
        "reason": entry.reason,
        # The row that could not be placed, when the record is about one. Kept apart from
        # `anchor`, which everywhere else names what we anchored TO (rule 10).
        "row": entry.row,
        **({"nothing_built": True} if entry.nothing_built else {}),
    }


def _write_audit(write: WriteEvent, *, dry_run: bool, in_run: bool) -> _WriteAudit:
    match write:
        case SharedRowChanged():
            level, fields = shared_row_audit(write.report)
            return _WriteAudit(
                ("run.shared", write.report.slug),
                "run.shared",
                level,
                fields,
                lambda old: {name: value for name, value in fields.items() if value is not None},
            )
        case ShelfChanged():
            level, fields = _shelf_audit(write.record, dry_run)
            unplaced = not write.record.placed
            if in_run:
                scope = "run.hub_unplaced" if unplaced else "run.hub_order"
            else:
                scope = "shelf.unplaced" if unplaced else "shelf.order"
            return _WriteAudit(None, scope, level, fields, lambda old: {})
        case RowSwept():
            # The sweep is SERVER-wide, and deleting someone's row is the most destructive thing a pass does.
            return _WriteAudit(
                ("run.sweep",),
                "run.sweep",
                "warning",
                {
                    "reason": "row was broken beyond repair in place: no share filter could hide it (wrong "
                    "type for its library, or no shortlist label at all, an orphan from an interrupted "
                    "run), or it shared a collection tag with other people's rows and held their picks. Keys "
                    "starting 'freed-name helper:' are not rows: a helper a stopped run left behind while "
                    "freeing a row's name",
                    "deleted": {write.slug: [write.title]},
                },
                lambda old: {
                    "deleted": {**old["deleted"], write.slug: [*old["deleted"].get(write.slug, []), write.title]}
                },
            )
        case FilterWritten():
            # Changing someone's Plex share permissions is the most sensitive thing Shortlist does. A write
            # plex.tv never answered may or may not be stored: say so, as the uninstall audit does.
            fields = {field: {"before": before, "after": after} for field, (before, after) in write.fields.items()}

            def rewritten(old: dict) -> dict:
                # The earliest `before` stands, so the event says what the account started as.
                kept = {
                    name: {"before": old["fields"].get(name, value)["before"], "after": value["after"]}
                    for name, value in fields.items()
                }
                return {"fields": {**old["fields"], **kept}, "verified": False if write.unconfirmed else None}

            return _WriteAudit(
                ("run.privacy_sync", write.account_id),
                "run.privacy_sync",
                "info",
                {
                    "plex_account_id": write.account_id,
                    "username": write.username,
                    "fields": fields,
                    **({"verified": False} if write.unconfirmed else {}),
                },
                rewritten,
            )
        case TrimChanged():
            trim = write.trim
            undone = bool(trim.get("undone"))
            undo_error = trim.get("undo_error")
            stands = {
                "step": "trim_undo_failed" if undo_error else "trim_undo" if undone else "trim",
                "plex_account_id": write.account_id,
                "username": trim["username"],
                "fields": {
                    field: {"before": before, "after": after} for field, (before, after) in trim["fields"].items()
                },
                "removed": trim["removed"],
                "verified": trim["verified"],
                **({"undo_error": undo_error} if undo_error else {}),
            }
            return _WriteAudit(
                ("run.privacy_sync", write.account_id, "trim"),
                "run.privacy_sync",
                "error" if undone or undo_error else "info",
                stands,
                lambda old: stands,
            )
        case RowDemoted():
            # Info, not warning: each demotion is the intended effect of a setting or a correction that only
            # hides more.
            return _WriteAudit(
                ("run.demote",),
                "run.demote",
                "info",
                {"demoted": [write.entry]},
                lambda old: {"demoted": [*old["demoted"], write.entry]},
            )
        case OrphanDeleted():
            # The one irreversible thing converge does, so it has its own scope: "what was destroyed at 03:31"
            # must be answerable without reading through demotions.
            return _WriteAudit(
                ("run.orphan_delete",),
                "run.orphan_delete",
                "warning",
                {
                    "reason": "its label names no one Shortlist knows (the person was removed from the server or "
                    "from Shortlist) and the roster read was complete, so the collection was deleted",
                    "deleted": [write.entry],
                },
                lambda old: {"deleted": [*old["deleted"], write.entry]},
            )
        case VerificationCleared():
            return _WriteAudit(
                ("run.privacy_check",),
                "run.privacy_check",
                "info",
                {"cleared": [write.account_id]},
                lambda old: {"cleared": [*old["cleared"], write.account_id]},
            )


class WriteRecorder:
    """`EngineContext.on_write` for the server: each write is stored the moment it is made, so a pass that raises,
    or a process that is killed, keeps the record of what it had already done (plex-safety rule 10).

    Most of the accounts and rows these name are NOT in the run's user list — people the server is merely shared
    with, paused and disabled people — so they have no RunUser row to carry the audit.

    Called from the engine's worker threads. A write the database would not take is kept and saved with the next
    one, or by `save` at the end of the pass.
    """

    def __init__(
        self, sessions: sessionmaker[Session], *, dry_run: bool, run_id: int | None = None, job: str | None = None
    ) -> None:
        """Args:
        sessions: The app's session factory.
        dry_run: Whether the pass only previews.
        run_id: The persisted run, or None when a job runs the pass.
        job: The job kind running the pass. Omitted from a run's event.
        """
        self._sessions = sessions
        self._dry_run = dry_run
        self._run_id = run_id
        self._job = job
        self._unsaved: list[WriteEvent] = []
        self._events: dict[tuple, int] = {}  # `_WriteAudit.key` -> the event this pass stored for it
        self._lock = threading.Lock()

    def __call__(self, write: WriteEvent) -> None:
        with self._lock:
            self._unsaved.append(write)
        try:
            self.save()
        except Exception as e:
            log_failure("could not record a Plex write yet; it is kept and tried again", e, "WARNING")

    def save(self) -> None:
        """Store every write not stored yet; raises when the database will not take them."""
        with self._lock:
            if not self._unsaved:
                return
            events = dict(self._events)
            with self._sessions() as session:
                for write in self._unsaved:
                    self._store(session, write, events)
                session.commit()
            self._events = events
            for write in self._unsaved:
                if isinstance(write, ShelfChanged):
                    write.record.recorded = True
                elif isinstance(write, SharedRowChanged):
                    write.report.recorded_outcome = (write.report.status, write.report.error)
            self._unsaved.clear()

    def _store(self, session: Session, write: WriteEvent, events: dict[tuple, int]) -> None:
        if isinstance(write, VerificationCleared):
            user = session.scalar(select(User).where(User.plex_account_id == write.account_id))
            # The engine clears an account left alone every night, whether or not anything was stored for it.
            if user is None or user.group_verified_code is None:
                return
            if not self._dry_run:
                user.group_verified_code = None
        audit = _write_audit(write, dry_run=self._dry_run, in_run=self._run_id is not None)
        stored = session.get(Event, events[audit.key]) if audit.key in events else None
        if stored is not None:
            changes = audit.merge(stored.message)
            # A change to None says the key no longer applies.
            dropped = {name for name, value in changes.items() if value is None}
            stored.message = {
                name: value for name, value in {**stored.message, **changes}.items() if name not in dropped
            }
            stored.level = audit.level
            return
        origin = {"job": self._job} if self._job is not None else {}
        event = add_audit(
            session, audit.scope, audit.level, run_id=self._run_id, dry_run=self._dry_run, **audit.fields, **origin
        )
        if audit.key is not None:
            session.flush()
            events[audit.key] = event.id


def audit_group_labels(
    session: Session, report: RunReport, *, dry_run: bool, run_id: int | None = None, job: str | None = None
) -> None:
    """Audit the group-label side of a pass (plex-safety rule 10).

    One `run.group_labels` event per label write (backfill adds and removes, privacy-check collections deleted,
    code conflicts), and one `run.privacy_check` event for what the pass verified, skipped and flushed. Each adds
    nothing when the pass had nothing to say.
    """
    origin = {"job": job} if job is not None else {}
    for entry in report.group_label_writes:
        conflict = entry["action"] == "conflict"
        failed = entry.get("error") is not None
        add_event(
            session,
            "run.group_labels",
            "error" if conflict else "warning" if failed else "info",
            run_id,
            dry_run=dry_run,
            action=entry["action"],
            section_key=entry.get("section_key"),
            label=entry.get("label"),
            rating_keys=entry.get("rating_keys", []),
            applied=entry["applied"],
            error=entry.get("error"),
            **({"code": entry["code"], "slugs": entry["slugs"]} if conflict else {}),
            **origin,
        )
    flushed = report.filter_flushed
    if report.group_verifications or report.trim_skipped or flushed:
        add_event(
            session,
            "run.privacy_check",
            "info",
            run_id,
            dry_run=dry_run,
            verified=dict(report.group_verifications),
            skipped=dict(report.trim_skipped),
            flushed=flushed,
            **origin,
        )


def persist_group_verifications(session: Session, report: RunReport, *, dry_run: bool) -> None:
    """Store the codes the engine verified this pass, and delete the records it cleared.

    A dry run verifies nothing real, so it stores nothing. The engine lists a record to clear when an account's
    sharing is left alone, a trim leaks or is not flushed, or a write is unconfirmed; a code change clears it in
    `group_codes.claim_group_code`. A trim also deletes the record itself before it writes, and lists it here as
    verified again only after a clean check. Cleared records are applied first.
    """
    if dry_run:
        return
    wanted = set(report.group_verifications) | set(report.group_verifications_cleared)
    if not wanted:
        return
    users = {u.plex_account_id: u for u in session.query(User).filter(User.plex_account_id.in_(wanted))}
    for account_id in report.group_verifications_cleared:
        if account_id in users:
            users[account_id].group_verified_code = None
    for account_id, code in report.group_verifications.items():
        if account_id in users:
            users[account_id].group_verified_code = code


def audit_hub_orderings(
    session: Session, report: RunReport, *, dry_run: bool, run_id: int | None = None, job: str | None = None
) -> None:
    """Add one event per Recommended-shelf record not yet audited: a library we moved rows in, or a placement we
    did not apply.

    Moving a managed hub shifts every collection's position on a server-wide shelf that a co-managing tool
    (Kometa) also cares about, so "what changed on the shelf at 03:31" has to be answerable (plex-safety
    rule 10). A run's events are `run.hub_*`; a job persists no run and writes `shelf.*`.

    An unplaced record gets its OWN scope. `_shelf_contention` reads `shelf.order`/`run.hub_order` within a
    bounded event budget looking for rows moved over and over; one stale anchor writes a record every pass,
    so sharing the scope would let a setting nobody has fixed crowd out the evidence contention needs. A row
    with nothing built in a library yet (`nothing_built`) is expected there, so it is info, not a warning.

    Args:
        session: An open session; the caller owns the commit.
        report: The pass's report; one event per `hub_orderings` entry.
        dry_run: Whether the pass only previewed its moves.
        run_id: The persisted run, or None when a job ran the pass.
        job: The job kind that ran the pass. Omitted from a run's event, as on `run.sweep`.
    """
    origin = {"job": job} if job is not None else {}
    for entry in report.hub_orderings:
        if entry.recorded:
            continue
        level, fields = _shelf_audit(entry, dry_run)
        fields = {**fields, **origin, "dry_run": dry_run}
        unplaced = not entry.placed
        # Spelled out at each call: `test_plex_write_scopes` reads the scopes off the writers.
        if run_id is None:
            add_event(session, "shelf.unplaced" if unplaced else "shelf.order", level, run_id, **fields)
        else:
            add_event(session, "run.hub_unplaced" if unplaced else "run.hub_order", level, run_id, **fields)
