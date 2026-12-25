"""Move the owner's watching onto a separate Plex account.

**The problem this exists for.** Plex hides a per-person row from everyone else through the SHARE
that person has with the server. The owner has no share with themselves, so nothing can hide
anything from them: the Recommended shelf inside every library shows them all N rows. Plex offers no
setting for this, and it is by a wide margin the most-asked question about Shortlist.

The only real fix is to stop watching as the admin account. This module makes that cheap: find a Home
user and replicate the owner's watch state onto it, so the new account's picks are right from the
first run and Plex shows the same checkmarks, the same half-finished shows and the same Continue
Watching shelf.

**Why it works per episode.** Scrobbling the `watched_titles` cache would be wrong: for a show its key is
the SHOW's, and a show-key scrobble marks every episode. On one real account 342 of 535 watched shows are
partial, so that is the common case, not an edge. The cache cannot do better: it is built from
`?unwatched=0`, which is show-level and completions-only, and knows how MANY episodes were watched but
never which. So the source of truth is a live per-EPISODE read of the source account, and
`shortlist.engine.watch_replica` turns two states into an ordered write plan.

**It mirrors.** State the source lacks is removed, which is what makes the result a replica and what
repairs an account a show-level scrobble spoiled. That makes this the one path in Shortlist that can delete
watch history, so it snapshots first (rule 2) and `undo_transfer` restores from that snapshot. A source
with nothing watched is the exception: mirroring it would only delete, so nothing is written.

**The date problem, and why `source_viewed_at` still exists.** Plex has no way to backdate a watch —
every write is stamped `now`, and no endpoint accepts a date. So the true dates are kept on our side:
`source_viewed_at` per cached title, and the source's own play-log rows copied into `watch_events`.
Writes are additionally ordered oldest-first, which cannot restore the dates but does make the
target's Continue Watching sort the way the source's does.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from functools import partial

import httpx
from loguru import logger
from sqlalchemy import func
from sqlalchemy.orm import Session

from shortlist.engine.delivery import section_kind
from shortlist.engine.models import MediaType, UserType
from shortlist.engine.timestamps import as_utc
from shortlist.engine.watch_replica import (
    ItemState,
    OpKind,
    WatchState,
    WriteOp,
    build_plan,
    removals_by_title,
    summarise,
)
from shortlist.server.db.models import Delivery, User, WatchedTitle, WatchEvent, WatchStateSnapshot, utcnow
from shortlist.server.services.audit import add_audit
from shortlist.server.services.watch_cache import COPY_CLOCK_SKEW
from shortlist.server.services.watch_identity import (
    LOCAL_OWNER_ACCOUNT_ID,
    canonical_account_id,
    verified_owner_account_id,
)

#: How many titles the dry run names before it stops listing. A removal list is for a human to sanity
#: check, and nobody reads eleven thousand lines — but a bare count is not something anyone can check
#: either, which is the whole reason the list exists.
REMOVAL_PREVIEW = 50

#: How many failed writes the report names. They are samples for the audit row; `failed` counts them all.
ERROR_PREVIEW = 10

#: How many writes in a row may go unanswered before a copy or an undo stops. A dead PMS costs a full
#: retry ladder or timeout on each of thousands of writes, with the Plex writer lock held throughout.
#: More than one or two, so a single slow title does not abandon the rest.
UNANSWERED_LIMIT = 5

#: The key `watched_titles` files a play under: the show's for an episode, the title's own for a film.
_CACHE_KEY = func.coalesce(WatchEvent.show_rating_key, WatchEvent.rating_key)


@dataclass
class TransferReport:
    """What a transfer did, or would do under `dry_run`. Every field is auditable (rule 10)."""

    planned: int = 0
    applied: int = 0
    #: The PMS answered 401/403/404 — the title is in a library this account cannot see. A normal
    #: outcome for a target shared fewer libraries than the source, not a failure.
    unreachable: int = 0
    #: A write that RAISED — a timeout, a 500, a broken connection. Counted apart from `unreachable`
    #: because they are opposite claims: one says "that title isn't there for them", the other says
    #: "we don't know what happened". Folding them together made three timeouts render as "3 were in
    #: libraries that account can't see" AND "that account now matches yours", both false.
    failed: int = 0
    #: How many of `failed` got no answer (a timeout, a refused connection, a 5xx), so running it again can
    #: still land them. The job retries on it; it is not part of the report (`as_dict`).
    unanswered: int = 0
    marks: int = 0
    unmarks: int = 0
    offsets_set: int = 0
    offsets_cleared: int = 0
    #: Titles this run would un-mark or rewind, by name. The only destructive part of the feature, so
    #: it is reported as names rather than a number — see REMOVAL_PREVIEW.
    removals_preview: list[str] = field(default_factory=list)
    #: Set by the verify pass: leaves that still disagree after everything was applied.
    verify_mismatched: int = 0
    verify_checked: int = 0
    #: Show rows un-scrobbled because every episode of them was removed. Counted separately because
    #: they are not leaves and the audit row must still be able to explain them (rule 10).
    shows_cleared: int = 0
    #: Libraries the TARGET account cannot see. Not a failure — but it makes the snapshot partial, so
    #: `undo_transfer` refuses to restore from it.
    target_unreadable: list[str] = field(default_factory=list)
    events_copied: int = 0
    titles_cached: int = 0
    snapshot_id: int | None = None
    dry_run: bool = False
    #: The SOURCE has nothing to copy. Reported apart from `planned == 0`, because "they already
    #: match" is success and this is the copy being impossible — collapsing the two into one bare 0 is
    #: what made the setup wizard silently useless (#88).
    source_empty: bool = False
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        report = asdict(self)
        del report["unanswered"]
        return report


class PlexStoppedAnswering(RuntimeError):
    """Plex stopped answering part way through the writes. The message is shown to the owner."""


def _unanswered(error: Exception) -> bool:
    """Whether a failed write says Plex is not answering, rather than something about that one title."""
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code >= 500
    return isinstance(error, httpx.TransportError)


class _Writes:
    """Sends the writes of one copy or undo, counting on `report` what did not land."""

    def __init__(self, report: TransferReport) -> None:
        self.report = report
        self._unanswered_in_a_row = 0

    def send(self, label: object, write: Callable[[], bool]) -> bool | None:
        """Make one write.

        Returns:
            True if Plex took it, False if it refused (401/403/404: not writable for this account),
            None if it raised. One failure must not abandon the other eleven thousand.

        Raises:
            PlexStoppedAnswering: `UNANSWERED_LIMIT` writes in a row got no answer.
        """
        try:
            taken = write()
        except Exception as e:
            self.report.failed += 1
            self.report.unanswered += _unanswered(e)
            if len(self.report.errors) < ERROR_PREVIEW:
                self.report.errors.append(f"{label}: {type(e).__name__}")
            self._unanswered_in_a_row = self._unanswered_in_a_row + 1 if _unanswered(e) else 0
            if self._unanswered_in_a_row >= UNANSWERED_LIMIT:
                raise PlexStoppedAnswering(
                    "Plex stopped answering, so Shortlist stopped writing part way through. What was already "
                    "written stays. It is tried again; if Plex stays down, run it again once Plex is back."
                ) from e
            return None
        self._unanswered_in_a_row = 0
        if not taken:
            self.report.unreachable += 1
        return taken


def candidate_home_users(plextv, session: Session) -> list[dict]:
    """Home users on the owner's account that could become their watching account.

    Excludes the owner themselves. Lists and flags anyone who already has a row of their own, since moving
    to an account that has its own Picked-for-You would merge two people's taste into one. PIN-protected
    accounts are listed but flagged: `home_user_server_token` cannot switch to them, so a
    transfer to one cannot mint the token it needs.
    """
    known = _accounts_with_a_row(session)
    out = []
    for home_user in plextv.home_users():
        account_id = int(home_user.get("id") or 0)
        if not account_id or home_user.get("admin"):
            continue
        out.append(
            {
                "plex_account_id": account_id,
                "title": home_user.get("title") or home_user.get("username") or f"account {account_id}",
                "protected": bool(home_user.get("protected")),
                "already_a_shortlist_user": account_id in known,
            }
        )
    return out


def _accounts_with_a_row(session: Session) -> set[int]:
    """Plex account ids that have a row on the server, by the delivery ledger.

    Not `User.enabled`: the setup wizard switches everyone on before anything is built. Not past picks
    either: they outlive switching someone off, while the ledger is cleared with their collections.
    """
    rows = session.query(User.plex_account_id).join(Delivery, Delivery.user_slug == User.slug)
    return {account_id for (account_id,) in rows}


def _has_left_home(user: User) -> bool:
    """Whether this is no longer one of the owner's Home users, whose watching is theirs to overwrite.

    The type alone does not say: someone who left keeps `managed`.
    """
    return UserType(user.user_type) is not UserType.MANAGED or bool(user.departed_at or user.removed_at)


def target_refusal(session: Session, target: User) -> str | None:
    """Why a history must not be copied onto `target`, or None when it may."""
    # A WATCHING account is one of the owner's own Home profiles. Copying their history onto a SHARED
    # user would build that person's Picked-for-You from the owner's taste and exclude titles they
    # have never seen — one person's data silently wearing another's name. Now it would also DELETE
    # that person's real watch history, since the mirror removes whatever the source lacks. The UI
    # only ever offers Home users; this is the same rule at the layer that actually writes.
    if UserType(target.user_type) is not UserType.MANAGED:
        return (
            "A watching account must be one of your own Plex Home users. "
            f"{target.username!r} is a {target.user_type} account"
        )
    if _has_left_home(target):
        return f"{target.username!r} is no longer one of your own Plex Home users"
    if target.plex_account_id in _accounts_with_a_row(session):
        return (
            f"{target.username!r} already has a row of its own, so copying onto it would blend two people's "
            "taste. Switch it off under Users first"
        )
    return None


def undo_refusal(target: User | None) -> str | None:
    """Why a snapshot must not be restored onto `target`, or None when it may.

    The same identity rule as the copy, checked again because it can drift: `user_sync` reassigns
    `user_type` on every roster sync, so a Home user removed from Home and re-invited as a shared account
    flips MANAGED → SHARED while their snapshot stays undoable. The undo is a mirror too, and would delete
    that person's real watch history.
    """
    if target is None or _has_left_home(target):
        return (
            "That account is no longer one of your own Plex Home users, so its watch history will not be overwritten."
        )
    return None


def _check_pair(session: Session, from_user_id: int, to_user_id: int) -> tuple[User, User]:
    """The two users, or a refusal."""
    source = session.get(User, from_user_id)
    target = session.get(User, to_user_id)
    if source is None or target is None:
        raise LookupError("both the source and the target must be known users")
    if from_user_id == to_user_id:
        raise ValueError("cannot transfer a watch history onto the same account")
    refusal = target_refusal(session, target)
    if refusal:
        raise ValueError(refusal)
    return source, target


def _section_pairs(plex) -> list[tuple[str, MediaType]]:
    """`(section_key, media_type)` for every library that can hold a watch."""
    return [(str(s.key), section_kind(s)) for s in plex.sections(("movie", "show"))]


def take_snapshot(sessions, user_id: int, state: WatchState, job_id: int | None) -> int:
    """Persist the target's state BEFORE the first write, IN ITS OWN COMMITTED TRANSACTION (rule 2).

    Its own transaction is the point: the caller commits only after every Plex write has landed, so
    anything raising in between would roll a merely flushed snapshot back while the writes stayed on
    Plex. The retry would then read a half-mirrored target, find nothing to plan and take no snapshot:
    the un-marked watches would be gone with no record, which is what rule 2 exists to prevent.

    Returns the snapshot id. Reuses an existing un-restored snapshot for the same job, so a retry
    keeps pointing at the state the account was really in before the FIRST attempt, not the state the
    first attempt left behind.

    Counts and offsets, not just watched/unwatched: a restore that re-marked a rewatched film once, or
    a part-watched episode as finished, would produce a third state that existed on neither account.
    """
    with sessions() as session:
        existing = _pending_snapshot_id(session, user_id, job_id)
        if existing is not None:
            logger.info("watch replication: reusing snapshot {} from an earlier attempt", existing)
            return existing
        row = _snapshot_row(user_id, state, job_id)
        session.add(row)
        session.commit()
        return row.id


def _pending_snapshot_id(session: Session, user_id: int, job_id: int | None) -> int | None:
    """The un-restored snapshot an earlier attempt of this job took of this account, if any."""
    if job_id is None:
        return None
    existing = (
        session.query(WatchStateSnapshot.id)
        .filter(
            WatchStateSnapshot.job_id == job_id,
            WatchStateSnapshot.user_id == user_id,
            WatchStateSnapshot.restored_at.is_(None),
        )
        .first()
    )
    return existing[0] if existing else None


def _snapshot_row(user_id: int, state: WatchState, job_id: int | None) -> WatchStateSnapshot:
    row = WatchStateSnapshot(
        user_id=user_id,
        job_id=job_id,
        # Whether the read behind it saw every library. A snapshot taken from a partial read describes
        # less than the account holds, and restoring from it would un-mark everything it never
        # recorded — so `undo_transfer` refuses rather than trusting it.
        complete=state.is_complete,
        # Five elements, not four: the show key is what `_clear_emptied_shows` needs to tell a show
        # the restore has emptied from one it still holds episodes of. Reconstructing an `ItemState`
        # without it made every restored op carry `show_rating_key=None`, so nothing could be cleared
        # and a naive call would have un-scrobbled shows the snapshot still wanted.
        state=[
            [i.rating_key, i.view_count, i.view_offset_ms, i.media_type, i.show_rating_key]
            for i in state.items.values()
        ],
    )
    return row


def transfer_watch_history(
    session: Session,
    *,
    sessions,
    from_user_id: int,
    to_user_id: int,
    plex,
    source_token: str,
    target_token: str,
    dry_run: bool = False,
    job_id: int | None = None,
) -> TransferReport:
    """Make the target account's watch state match the source's, exactly.

    Args:
        session: An open session; the caller owns the transaction.
        sessions: The session FACTORY. Required separately from `session` because the snapshot must
            be committed in its own transaction before the first Plex write — the caller's
            transaction is not committed until every write has landed, so a flush would be rolled
            back by anything that raised in between, leaving writes on Plex and no undo.
        from_user_id: Whose watching to replicate. Usually the owner, but any account: someone who
            already moved once has their history on THAT account, not on the admin one.
        to_user_id: The watching account receiving it. Must be a Plex Home (managed) user.
        plex: A `PlexClient`.
        source_token: Server token to read the SOURCE as. The admin token for an OWNER source, and
            that account's OWN server token for any other — never the admin token for a non-owner, or
            the owner's history is copied while the audit row names somebody else.
        target_token: The target's own server token, from `home_user_server_token`. Every write uses it.
        dry_run: Read and plan, write nothing — including no snapshot, since there is nothing to
            protect (rule 8).
        job_id: The job this runs under, so an undo can find this transfer's snapshot rather than the
            newest one.

    Returns:
        A `TransferReport`. A source with nothing watched returns `source_empty` with nothing planned
        and nothing written. No database row is written until the last Plex call is done, so the
        caller's commit never waits on the network with SQLite's write lock held. If writing to Plex
        or a later step raises, the session is rolled back, an audit row of what was written is
        committed on its own, and the error is re-raised.

    Raises:
        LookupError: Either user is unknown.
        ValueError: The target is refused (`target_refusal`), or is the source, or the source could not
            be read in full.
        PlexStoppedAnswering: Plex stopped answering part way through the writes.
    """
    source_user, target_user = _check_pair(session, from_user_id, to_user_id)
    sections = _section_pairs(plex)

    source_state = plex.read_watch_state(sections, source_token)
    # REFUSED, not worked around. `build_plan` treats the source as authoritative and removes whatever
    # it does not contain, so mirroring from a read that could not see a library un-marks every title
    # that library holds on the target — measured shape: 10,995 episodes — while reporting a clean
    # run, because the target genuinely does match the truncated source.
    #
    # There is no safe partial behaviour here worth guessing at: a source that cannot see a library
    # has no opinion about it, which is not the same as "nothing watched there".
    if not source_state.is_complete:
        raise ValueError(
            "cannot copy from an account that cannot see every library in full. "
            f"Shortlist could not read all of library {', '.join(source_state.unreadable)}: it is not shared "
            "with that account, or Plex returned an incomplete list. Share it with that account, copy from "
            "one that can see everything, or try again."
        )

    report = TransferReport(dry_run=dry_run)
    # Nothing to copy. Mirroring it would un-mark everything the target has watched.
    if not source_state.items:
        report.source_empty = True
        logger.info("watch replication {} -> {}: the source has nothing watched", from_user_id, to_user_id)
        return report

    target_state = plex.read_watch_state(sections, target_token)

    # NOT refused: a target shared fewer libraries than the source is a legitimate setup, and nothing
    # can be written there anyway (those writes 404 and land in `unreachable`). But the SNAPSHOT is
    # then partial, and an undo restoring from a partial snapshot would remove watches it never
    # recorded — so it is flagged here and `undo_transfer` refuses to act on it.
    report.target_unreadable = list(target_state.unreadable)

    try:
        could_not_write = _mirror(
            session,
            sessions,
            report,
            plex=plex,
            wanted=source_state,
            current=target_state,
            sections=sections,
            token=target_token,
            user_id=to_user_id,
            job_id=job_id,
        )
        if not dry_run:
            # Both Plex reads (the re-read, then the play log) come before the first row is added.
            _verify(plex, sections, source_state, target_token, report, could_not_write)
            report.events_copied = _copy_play_events(session, source_user, target_user, plex, source_state)
            # Flushed so `stamp_true_dates` can read the events this transfer just wrote — it queries the
            # table rather than the in-memory list, precisely so `WatchSync` can re-run it later.
            session.flush()
            report.titles_cached = stamp_true_dates(session, to_user_id)
    except Exception as e:
        if not dry_run:
            _audit_interrupted(
                session,
                sessions,
                "watching_account.transfer",
                report,
                e,
                from_user_id=from_user_id,
                to_user_id=to_user_id,
            )
        raise

    if report.failed:
        # FIRST: the page shows `errors[0]`, and the per-title entries behind it are for the audit row.
        report.errors.insert(0, f"{_failed_writes(report.failed)}. Run the copy again.")

    logger.info(
        "watch replication {} -> {}: {} planned ({} marks, {} un-marks, {} offsets), "
        "{} applied, {} unreachable, {} mismatched after verify (dry_run={})",
        source_user.username,
        target_user.username,
        report.planned,
        report.marks,
        report.unmarks,
        report.offsets_set + report.offsets_cleared,
        report.applied,
        report.unreachable,
        report.verify_mismatched,
        dry_run,
    )
    return report


def _failed_writes(failed: int) -> str:
    """The owner's words for writes that raised, for a copy and an undo alike."""
    return f"{failed} change{'' if failed == 1 else 's'} could not be written"


def _audit_interrupted(
    session: Session, sessions, scope: str, report: TransferReport, error: Exception, **who: int
) -> None:
    """Record what a failed copy or undo had already written to Plex (rule 10).

    Rolled back first: a second connection would otherwise wait on this session's own write lock. The
    retry plans from a fresh read and finds those writes done, so no later audit row would name them.
    """
    session.rollback()
    report.events_copied = report.titles_cached = 0
    with sessions() as audit:
        add_audit(audit, scope, "error", **who, error=type(error).__name__, **report.as_dict())
        audit.commit()


def _mirror(
    session: Session,
    sessions,
    report: TransferReport,
    *,
    plex,
    wanted: WatchState,
    current: WatchState,
    sections: list[tuple[str, MediaType]],
    token: str,
    user_id: int,
    job_id: int | None,
    clear_shows: bool = True,
) -> set[int]:
    """Plan and write what turns `current` into `wanted` on one account, filling in `report`.

    The order is fixed: the snapshot is committed, then the leaf writes, then one repair pass over the
    writes that raised, then the show clears.

    Args:
        wanted: The state the account should end up in.
        current: The account as just read. It is what gets snapshotted.
        user_id: Whose account is being written.
        clear_shows: False when `wanted` does not know its show keys, so no show can be told apart
            from an emptied one.

    Returns:
        The rating keys Plex refused, which `_verify` leaves out of its mismatches. A write that
        raised is not among them: we do not know the title is unwritable.
    """
    plan = build_plan(wanted, current)
    report.planned = len(plan)
    counts = summarise(plan)
    report.marks = counts[OpKind.MARK.value]
    report.unmarks = counts[OpKind.UNMARK.value]
    report.offsets_set = counts[OpKind.SET_OFFSET.value]
    report.offsets_cleared = counts[OpKind.CLEAR_OFFSET.value]
    report.removals_preview = removals_by_title(plan, limit=REMOVAL_PREVIEW)

    dry_run = report.dry_run
    if not dry_run and plan:
        # Before the first write, never after — a crash between the two is exactly what the snapshot
        # is for, and one taken afterwards would record our own changes as the user's own state.
        report.snapshot_id = take_snapshot(sessions, user_id, current, job_id)
    elif not dry_run:
        # A retry that finds nothing left to write still has to name the first attempt's snapshot.
        report.snapshot_id = _pending_snapshot_id(session, user_id, job_id)

    writes = _Writes(report)
    could_not_write: set[int] = set()
    raised: list[WriteOp] = []
    for op in plan:
        taken = writes.send(op.title or op.rating_key, partial(plex.apply_watch_op, op, token, dry_run=dry_run))
        if taken:
            report.applied += 1
        elif taken is False:
            could_not_write.add(op.rating_key)
        else:
            raised.append(op)

    if raised:
        _repair(plex, sections, wanted, token, writes, raised, could_not_write)

    # AFTER the leaf writes, never before: un-scrobbling a show key clears every episode under it, so
    # doing it first would wipe the very episodes the plan had just been asked to mark. Dry-run aware
    # rather than skipped, because a preview that omits them understates what a real run does.
    if clear_shows:
        _clear_emptied_shows(plex, plan, wanted, token, writes, dry_run=dry_run)
    return could_not_write


def _repair(
    plex,
    sections: list[tuple[str, MediaType]],
    wanted: WatchState,
    token: str,
    writes: _Writes,
    raised: list[WriteOp],
    could_not_write: set[int],
) -> None:
    """Read the account again and write what is still missing for the titles whose write raised.

    A scrobble is never re-sent blindly, because a timed-out one may have landed and a second would count
    the play twice. A fresh read says which happened, and the plan rebuilt from it holds only the shortfall.
    The counts on the report then describe the outcome rather than the first try.

    Args:
        raised: The leaf writes that raised. Their tally on `writes.report` is replaced here.
        could_not_write: Added to for any title Plex refuses this time.
    """
    report = writes.report
    after = plex.read_watch_state(sections, token)
    keys = {op.rating_key for op in raised}
    # A read that did not cover everything cannot say a missing title is unwatched: re-sending its
    # scrobble could count it twice, so those stay failed.
    unseen = set() if after.is_complete else keys - after.items.keys()
    left = [op for op in build_plan(wanted, after) if op.rating_key in keys - unseen]

    unknown = [op for op in raised if op.rating_key in unseen]
    report.failed = report.unanswered = len(unknown)
    report.errors.clear()
    report.errors.extend(f"{op.title or op.rating_key}: not re-read" for op in unknown[:ERROR_PREVIEW])
    still_missing = set(unseen)
    for op in left:
        taken = writes.send(op.title or op.rating_key, partial(plex.apply_watch_op, op, token))
        if not taken:
            still_missing.add(op.rating_key)
        if taken is False:
            could_not_write.add(op.rating_key)
    report.applied += sum(1 for op in raised if op.rating_key not in still_missing)


def _clear_emptied_shows(plex, plan, wanted: WatchState, token: str, writes: _Writes, *, dry_run: bool = False) -> None:
    """Un-scrobble the SHOW key of any show whose episodes we just emptied.

    Un-scrobbling an episode does not clear its show: the show row keeps its own `viewCount` and
    `lastViewedAt`, so the account is left flagged as having watched a show it has none of. It is the
    same residue that explains the 63 zero-episode shows found on a real account.

    Two reasons. The person's own library: 62 phantom shows in their Recently Watched is exactly what
    "Put back exactly as it was" promises not to leave behind. And Shortlist's own watched set: since
    issue #173 the show read asks for `viewedLeafCount!=0` OR `unwatched=0`, so a show key left
    un-cleared comes back as a show they started (`WatchedItem.only_played_earlier`), and their 0% and
    unstarted-only rows leave it out.

    Only shows we actually emptied, and only when `wanted` has nothing left in them — never a show
    the account should still have episodes of.
    """
    emptied: set[int] = set()
    for op in plan:
        if op.kind in (OpKind.UNMARK, OpKind.CLEAR_OFFSET) and op.show_rating_key:
            emptied.add(op.show_rating_key)
    if not emptied:
        return
    # A show that keeps episodes keeps its row — those episodes were re-marked, not removed.
    still_wanted = {i.show_rating_key for i in wanted.items.values() if i.show_rating_key}
    for show_key in sorted(emptied - still_wanted):
        # The return value matters, like it does in the leaf loop: a show in a library the target
        # cannot see answers False, and auditing that as "cleared" is a rule-10 inaccuracy.
        if writes.send(f"show {show_key}", partial(plex.unscrobble_as, show_key, token, dry_run=dry_run)):
            writes.report.shows_cleared += 1


def _verify(
    plex,
    sections,
    source_state: WatchState,
    target_token: str,
    report: TransferReport,
    could_not_write: set[int],
) -> None:
    """Re-read the target and diff it against the source. Fills the verify fields on `report`.

    Re-derived rather than assumed from the write results: a write the PMS accepted is not a write
    that took effect. Comparing LEAVES only — a show row is state Plex derives and can disagree with its own episodes.

    Titles the PMS refused are excluded BY KEY, not by count. They are legitimately still different —
    a target shared fewer libraries cannot hold them — and counting them here would make a correct run
    look broken. By key because the refused and the mismatched are different sets: subtracting one
    count from the other hides real failures.
    """
    after = plex.read_watch_state(sections, target_token)
    remaining = build_plan(source_state, after)
    report.verify_checked = len(source_state.items)
    report.verify_mismatched = sum(1 for op in remaining if op.rating_key not in could_not_write)


def _copy_play_events(session: Session, source: User, target: User, plex, source_state: WatchState) -> int:
    """Copy the source's play log onto the target's account id, keeping the TRUE timestamps.

    This is the only dated history the new account will ever have: probed live, a scrobble writes no
    row to `/status/sessions/history/all`, so the target's own log stays empty however much we write.

    `source='transfer'` is what keeps these out of pick attribution. They are real watches and must
    feed recency and seeds, but they are not this person pressing play on a Shortlist row, and a
    back-dated credit is a bug shape this codebase has shipped before.
    """
    rows = plex.play_history(since=None)
    owner_account_id = (
        verified_owner_account_id(session, plex)
        if any(e.plex_account_id == LOCAL_OWNER_ACCOUNT_ID for e in rows)
        else None
    )
    mine = [e for e in rows if canonical_account_id(e.plex_account_id, owner_account_id) == source.plex_account_id]
    # NO early return on an empty log — the fallback below is the path that actually carries the
    # dates on a real server, and returning here skipped it entirely.
    #
    # An earlier copy's events are REPLACED, not skipped: `stamp_true_dates` reads `created_at` as the
    # time of the copy that wrote the watch to Plex.
    session.query(WatchEvent).filter(
        WatchEvent.plex_account_id == target.plex_account_id, WatchEvent.source == "transfer"
    ).delete(synchronize_session=False)
    # Namespaced so a copy can never collide with a genuine row from Plex's own log, whose keys are
    # bare paths.
    already: set[str] = set()
    added = 0
    for event in mine:
        key = f"transfer:{target.plex_account_id}:{event.history_key or event.rating_key}"
        if key in already:
            continue
        already.add(key)
        session.add(
            WatchEvent(
                plex_account_id=target.plex_account_id,
                rating_key=event.rating_key,
                show_rating_key=event.show_rating_key,
                media_type=event.media_type,
                viewed_at=event.viewed_at,
                source="transfer",
                history_key=key,
            )
        )
        added += 1

    # --- and the fallback, which on a real server turned out to be the MAIN path ---------------
    #
    # Measured on one real account: 10,948 watched leaves and no usable play-log rows. A bulk "mark as
    # watched" never writes one, and the log only reaches back so far.
    #
    # The leaf read does carry `lastViewedAt`, so anything the log could not date is dated from that,
    # and so is a title marked watched after its last logged play. It is a weaker fact — the LATEST
    # view rather than each play — and it is recorded as such: one synthesised row per title.
    logged: dict[int, datetime] = {}
    for event in mine:
        logged[event.rating_key] = max(event.viewed_at, logged.get(event.rating_key, event.viewed_at))
    for item in source_state.items.values():
        if not item.last_viewed_at:
            continue
        viewed_at = datetime.fromtimestamp(item.last_viewed_at, tz=UTC)
        if item.rating_key in logged and viewed_at <= as_utc(logged[item.rating_key]):
            continue
        key = f"transfer:{target.plex_account_id}:state:{item.rating_key}"
        if key in already:
            continue
        already.add(key)
        session.add(
            WatchEvent(
                plex_account_id=target.plex_account_id,
                rating_key=item.rating_key,
                show_rating_key=item.show_rating_key,
                media_type=item.media_type,
                viewed_at=viewed_at,
                source="transfer",
                history_key=key,
            )
        )
        added += 1
    return added


def stamp_true_dates(session: Session, user_id: int) -> int:
    """Stamp `source_viewed_at` on a transferred account's cached titles, from the copied play log.

    Plex reports every replicated title as watched TODAY — it accepts no date — and the sync writes
    that into `watched_titles.viewed_at`. Seeds come from the most RECENT watches, so a set sharing
    one timestamp orders arbitrarily and the new account's recommendations become noise.

    Derived from `watch_events` rows carrying `source='transfer'`, NOT from the state read that
    produced them, because of an ordering problem: on a FIRST transfer the target has no
    `watched_titles` rows at all — they are created by the next watch sync, reading back what we just
    wrote to Plex. Stamping from the in-memory read would therefore find nothing to stamp and the true
    dates would never land. Sourcing it from a table means it can be re-run afterwards, which is what
    `WatchSync` does once the rows exist.

    A show is stamped with the newest of its EPISODES: `watched_titles` is keyed at show level, while
    the replica and the play log both work in leaves.

    Only a row whose Plex date is still the copy's own write is stamped: one Plex dates after the copy
    (beyond `COPY_CLOCK_SKEW`) is the person watching it themselves, and keeps that date.

    Returns how many rows were stamped. Idempotent — a row that already has a date is left alone.
    """
    # Runs for EVERY user on EVERY watch sync and all but a transferred account have nothing to do, so
    # the cheapest question goes first: one indexed existence check. Gating on un-stamped
    # `watched_titles` would load each person's whole watched set, since `source_viewed_at` is NULL on
    # every row of someone who never had a transfer.
    account_id = _account_for(session, user_id)
    has_transfer = (
        session.query(WatchEvent.id)
        .filter(WatchEvent.plex_account_id == account_id, WatchEvent.source == "transfer")
        .first()
    )
    if has_transfer is None:
        return 0

    rows_to_stamp = (
        session.query(WatchedTitle)
        .filter(WatchedTitle.user_id == user_id, WatchedTitle.source_viewed_at.is_(None))
        .all()
    )
    if not rows_to_stamp:
        return 0
    wanted = {row.rating_key for row in rows_to_stamp}

    newest: dict[int, datetime] = {}
    copied_at: dict[int, datetime] = {}
    events = (
        session.query(_CACHE_KEY, WatchEvent.viewed_at, WatchEvent.created_at)
        .filter(
            WatchEvent.plex_account_id == account_id,
            WatchEvent.source == "transfer",
        )
        .yield_per(2_000)
    )
    # Filtered in Python, not with a giant `IN`: `wanted` is one entry per un-stamped title, which on
    # a fresh transfer is every title the account has — far past SQLite's variable limit.
    for key, viewed_at, created_at in events:
        if key not in wanted:
            continue
        newest[key] = max(as_utc(viewed_at), newest.get(key, as_utc(viewed_at)))
        copied_at[key] = max(as_utc(created_at), copied_at.get(key, as_utc(created_at)))
    if not newest:
        return 0

    stamped = 0
    for row in rows_to_stamp:
        when = newest.get(row.rating_key)
        if when is None or as_utc(row.viewed_at) > copied_at[row.rating_key] + COPY_CLOCK_SKEW:
            continue
        row.source_viewed_at = when
        stamped += 1
    return stamped


def undo_transfer(
    session: Session,
    *,
    sessions,
    snapshot_id: int,
    plex,
    target_token: str,
    dry_run: bool = False,
    job_id: int | None = None,
) -> TransferReport:
    """Put the target account back exactly as the snapshot found it.

    Restores from the snapshot rather than replaying the writes backwards. Those are different
    operations once the transfer can also REMOVE things: re-marking what we un-marked, without the
    counts and offsets that sat behind it, leaves a third state that existed on neither account.

    Idempotent by the `restored_at` stamp — a second press reports "already restored" instead of
    replaying against a state the account no longer has.

    **It is itself a mirror, so it is itself destructive.** Anything on the account that the snapshot
    does not contain — including everything the person watched on it AFTER the transfer — is
    un-marked. That got none of the protection the transfer's destructive half got, so it takes its
    own snapshot first (rule 2: an undo has to be undoable), reports its removals by name, and the UI
    previews it before running it for real.
    """
    snapshot = session.get(WatchStateSnapshot, snapshot_id)
    if snapshot is None:
        raise LookupError("No snapshot with that id. Nothing to restore.")
    report = TransferReport(dry_run=dry_run)
    if snapshot.restored_at is not None:
        report.errors.append("That transfer has already been undone.")
        return report
    refusal = undo_refusal(session.get(User, snapshot.user_id))
    if refusal:
        report.errors.append(refusal)
        return report
    # A snapshot taken from a partial read describes less than the account held, and this restore is a
    # MIRROR of it, so it would un-mark every watch the snapshot never recorded.
    if not snapshot.complete:
        report.errors.append(
            "That snapshot is incomplete. A library was not readable when it was taken, so restoring "
            "from it could remove watches it never recorded."
        )
        return report

    # Rows written before the show key was added carry four elements; unpacked leniently so an older
    # snapshot still restores. It must NOT try to clear show rows in that case — see `knows_shows`.
    # `all`, not `any`, and `all([])` is True — both halves are load-bearing.
    #
    #   * `any` is False for an EMPTY snapshot, which is what a brand-new watching account records
    #     (the normal setup), so undoing it would skip the show clear and leave scrobbled shows behind.
    #   * `any` is True for a MIXED snapshot, whose 4-element rows contribute nothing to
    #     `still_wanted`, so a show the snapshot asked to keep would be un-scrobbled and every episode
    #     under it destroyed.
    knows_shows = all(len(row) > 4 for row in (snapshot.state or []))
    wanted = WatchState(
        items={
            int(row[0]): ItemState(
                rating_key=int(row[0]),
                media_type=str(row[3]),
                view_count=int(row[1]),
                view_offset_ms=int(row[2]),
                show_rating_key=int(row[4]) if len(row) > 4 and row[4] else None,
            )
            for row in (snapshot.state or [])
        }
    )
    sections = _section_pairs(plex)
    current = plex.read_watch_state(sections, target_token)

    # Show rows are cleared ONLY when the snapshot knows its show keys. `_clear_emptied_shows` decides
    # what to spare from `wanted`, and a 4-element snapshot yields `show_rating_key=None` for every
    # item, so nothing would be spared while the live read supplies real show keys. It would then
    # un-scrobble a show the snapshot explicitly asked to keep, which clears every episode under it:
    # the restore would destroy the very watches it was restoring, and report success. Backfilling the
    # keys from the live read is not a fix either — a snapshot item that needs a MARK is by definition
    # absent from the live read.
    try:
        could_not_write = _mirror(
            session,
            sessions,
            report,
            plex=plex,
            wanted=wanted,
            current=current,
            sections=sections,
            token=target_token,
            user_id=snapshot.user_id,
            job_id=job_id,
            clear_shows=knows_shows,
        )
    except Exception as e:
        if not dry_run:
            _audit_interrupted(
                session,
                sessions,
                "watching_account.undo",
                report,
                e,
                restored_snapshot_id=snapshot_id,
                to_user_id=snapshot.user_id,
            )
        raise

    if not dry_run:
        # Read back for the same reason the transfer does: an accepted write may not have taken effect.
        try:
            _verify(plex, sections, wanted, target_token, report, could_not_write)
        except Exception as e:
            # Not raised: the writes are on Plex, so the caller still has to audit this report.
            report.errors.append(f"check after restoring: {type(e).__name__}")

    # ONLY when the restore actually landed: the snapshot is the one recovery record (rule 2). A PMS
    # that 500s mid-undo, or a library un-shared since the copy (every write returns False, nothing
    # raises), must leave it pending. A retry re-plans from a fresh read and writes only what is missing.
    landed = (
        not dry_run
        and report.unreachable == 0
        and report.failed == 0
        and report.verify_mismatched == 0
        and not report.errors
    )
    if not dry_run and not landed:
        # INSERTED first, not appended: the UI renders `errors[0]`, and the per-title entries from the
        # write loop are not sentences a person can act on. They stay behind it for the audit row.
        sentence = "The restore did not complete, so this transfer can still be undone."
        if report.failed:
            sentence = (
                f"The restore did not complete: {_failed_writes(report.failed)}. This transfer can still be "
                "undone, so run the undo again."
            )
        report.errors.insert(0, sentence)
    if landed:
        snapshot.restored_at = utcnow()
        # The copied play events describe watches that are no longer on the account, so they go with the
        # restore. Only ours — `source='transfer'` — never Plex's own rows.
        copied = session.query(WatchEvent).filter(
            WatchEvent.plex_account_id == _account_for(session, snapshot.user_id),
            WatchEvent.source == "transfer",
        )
        # Before the events are deleted: they are what names the titles this transfer put on the account.
        report.titles_cached = -_forget_copied_titles(session, snapshot.user_id, copied, wanted, knows_shows)
        report.events_copied = -copied.delete(synchronize_session=False)

    logger.info(
        "watch replication undo from snapshot {}: {} planned, {} applied, {} unreachable (dry_run={})",
        snapshot_id,
        report.planned,
        report.applied,
        report.unreachable,
        dry_run,
    )
    return report


def _forget_copied_titles(session: Session, user_id: int, copied, wanted: WatchState, knows_shows: bool) -> int:
    """Take an undone transfer's titles out of the watched cache. Returns how many rows were deleted.

    The dead-library sweep keeps a row carrying `source_viewed_at`, so one left stamped here would outlive its
    library. Deleted now rather than un-stamped for the next sync, which never drops anything on a PMS that
    reports no `totalSize`.

    Scoped to what the transfer copied, and narrower still for what the account had before it: a title
    the snapshot holds is only un-stamped, so the next full read decides. Over-deleting can be permanent
    (a library no longer shared is skipped with its rows kept, and an account whose token cannot be
    minted is never refilled). A snapshot without show keys cannot say which shows it holds, so every
    show is only un-stamped.

    Args:
        copied: Query over the transfer's `watch_events` for this account.
        wanted: The snapshot's state.
        knows_shows: Whether every snapshot row carries its show key.
    """
    held = {item.show_rating_key or item.rating_key for item in wanted.items.values()}
    rows = (
        session.query(WatchedTitle)
        .filter(
            WatchedTitle.user_id == user_id,
            WatchedTitle.source_viewed_at.isnot(None),
            # A subquery, not a list of keys: one bound variable per title can pass SQLite's limit.
            WatchedTitle.rating_key.in_(copied.with_entities(_CACHE_KEY)),
        )
        .all()
    )
    removed = 0
    for row in rows:
        if row.rating_key in held or (not knows_shows and row.media_type == MediaType.SHOW):
            row.source_viewed_at = None
        else:
            session.delete(row)
            removed += 1
    return removed


def _account_for(session: Session, user_id: int) -> int:
    user = session.get(User, user_id)
    return user.plex_account_id if user else 0
