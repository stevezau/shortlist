"""Uninstall: take everything Shortlist put on Plex and plex.tv back off.

The order is the privacy rule in reverse (plex-safety rules 1 and 2): switch every row off, delete the rows,
check none is left, and only then take our entries out of the share filters and make Plex apply them. The whole
Plex phase holds the one-writer lock.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial

from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error, is_disk_full
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    LABEL_PREFIX,
    FilterSnapshot,
    RunReport,
    UserProfile,
    UserType,
    is_shared_label,
    owner_labels,
)
from shortlist.engine.plex import filter_flush
from shortlist.engine.plex.marker import has_marker, marker_account
from shortlist.engine.plex.privacy import (
    RESTRICTED_FILTER_FIELDS,
    PartlyRestoredError,
    RestoreVerificationError,
    resolve_restore_targets,
    restore_user_restrictions,
)
from shortlist.server.db.models import Collection, RestrictionSnapshotRow, User
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.removal import remove_all
from shortlist.server.services.trailers.state import Outcome
from shortlist.server.settings_store import UNINSTALLED_AT_KEY, SettingsStore

#: How long an uninstall waits for the trailer clips to go. The rest of it is done and on record by then.
_CLIPS_FOR_S = 300.0


class UninstallStopped(Exception):
    """The uninstall died partway; the message says how far it got and is safe to show."""


def _uninstall_message(result: dict, *, dry_run: bool) -> str:
    """The one line the Uninstall page shows, and the only one an API consumer gets.

    "Your server is as we found it" is the whole claim the operator is trusting, so it is said only
    when it is TRUE. Every caveat composes rather than short-circuits, so failures never hide departed accounts.
    """
    skipped = len(result["filters_skipped"])
    unreachable = len(result["filters_unreachable"])
    failed = len(result["filters_failed"])

    def accounts(n: int) -> str:
        return f"{n} account{'' if n == 1 else 's'}"

    # plex.tv listed NONE of the accounts on file. Two readings, and nothing here can tell them
    # apart: the owner really has stopped sharing with everybody, or the roster read failed. Saying
    # "run it again to retry" sends an owner in the first case round a loop that can never close —
    # `user_sync` never stamps `departed_at` from an empty roster, so their last account can never
    # become corroborated and would report this on every attempt, for ever.
    #
    # Gated on how many accounts the ROSTER carried, never on how many were restored. `restored`
    # counts accounts that NEEDED a write, so an account already matching its snapshot doesn't
    # increment it — and a second uninstall run (the retry the page instructs) has everyone matching
    # already. Keyed on `restored`, that run told an operator whose roster was perfectly healthy that
    # they might have unshared everybody, which is the opposite of the truth and stops them retrying
    # the one account that still carries our labels.
    if unreachable and not result["accounts_listed"]:
        lead = "Preview only, nothing was changed. " if dry_run else ""
        on_file = accounts(unreachable + skipped)
        return (
            f"{lead}plex.tv listed none of the {on_file} on file. If you have already stopped sharing "
            "this server with those people, there is nothing left to put back. Otherwise this looks "
            "like a failed read, so try again."
        )

    parts = []
    if not result["filters_flushed"]:
        parts.append("plex.tv has the restored share filters, but Plex Media Server may not have applied them yet.")
    if failed:
        parts.append(f"{failed} share filter{'' if failed == 1 else 's'} could not be restored. See the event log.")
    if unreachable:
        says = "is" if unreachable == 1 else "are"
        parts.append(f"plex.tv did not list {accounts(unreachable)} our records say {says} on this server.")
    if skipped:
        parts.append(f"{accounts(skipped)} {'has' if skipped == 1 else 'have'} since left this server.")

    done = []
    if trailers := result["trailers_deleted"]:
        clips = f"{trailers} clip{'' if trailers == 1 else 's'}"
        done.append(f"It also deletes {clips}." if dry_run else f"It also deleted {clips}.")
    if left := result["trailers_left"]:
        parts.append(f"Some clips may still be in your clips folder: {'; '.join(left)}.")

    if dry_run:
        # The preview is the rehearsal the FAQ tells people to trust (rule 8). Swallowing "plex.tv
        # could not see N of your accounts" here hides the one signal that should make an operator
        # wait before typing UNINSTALL.
        return " ".join(["Preview only, nothing was changed.", *parts, *done])
    if not parts:
        return " ".join(["Your server is as we found it.", *done])
    if failed or unreachable:
        return " ".join(["Finished, with some accounts left over:", *parts, *done])
    if not result["filters_flushed"]:
        return " ".join(["Finished, but:", *parts, *done])
    return " ".join(["Your server is as we found it, apart from this:", *parts, *done])


async def uninstall_server(state: State, *, dry_run: bool, actor: str, rebuild_schedule: Callable[[], None]) -> dict:
    """Run the uninstall, or preview it, and return the report the route answers with.

    Every share filter restored and the run's summary are audited, also when it dies partway.

    Args:
        state: The app state.
        dry_run: Report what would happen and change nothing.
        actor: Who asked, for the audit.
        rebuild_schedule: Drops the cron triggers of the rows just switched off.

    Raises:
        UninstallStopped: a step failed. After a real run the rows stay switched off and a second run finishes
            the rest.
    """
    loop = asyncio.get_running_loop()

    def emit(label: str, **extra: object) -> None:
        # Stream one live step to the SSE bus from the executor thread, so the Uninstall page shows
        # exactly what's happening (like the run activity log). Real uninstall only — the dry-run
        # preview is instant and needs no stream.
        if not dry_run:
            loop.call_soon_threadsafe(state.bus.publish, "uninstall.progress", {"label": label, **extra})

    # PHASE 1, before anything reaches Plex: switch every row off and clear its schedule.
    #
    # First, not last, and that ordering is load-bearing. It is a local DB write — the cheapest and
    # most reversible step in the whole flow — and doing it first means every failure below lands on
    # a Shortlist that is genuinely switched off. Run it last (as this did) and a crash anywhere in
    # the Plex phases leaves `rows_disabled == 0` with the schedule still armed, so the nightly run
    # rebuilds the collections and re-merges the excludes the operator just paid to remove. The 500
    # says "run it again to finish the rest"; the scheduler could get there first.
    def switch_rows_off() -> int:
        with state.sessions() as session:
            enabled_rows = session.query(Collection).filter_by(enabled=True).all()
            if not dry_run:
                for row in enabled_rows:
                    row.enabled = False
                SettingsStore(session).set(UNINSTALLED_AT_KEY, datetime.now(UTC).isoformat())
                # So whatever is left of the clips at the end, the nightly job finishes removing.
                trailer_state.update_in_transaction(session, on=False, first=False, waiting=0)
                session.commit()
            return len(enabled_rows)

    rows_disabled = await asyncio.to_thread(switch_rows_off)
    if not dry_run:
        rebuild_schedule()
        emit(f"Switched off {rows_disabled} row{'' if rows_disabled == 1 else 's'} and cleared their schedules")

    ctx: EngineContext | None = None

    def do_uninstall() -> tuple[dict, list[dict], Exception | None]:
        nonlocal ctx
        per_user_events: list[dict] = []
        restored = 0
        skipped: list[dict] = []
        unreachable_out: list[dict] = []
        failed: list[dict] = []
        accounts_listed = 0
        flushed = True
        deleted: list[str] = []
        deleted_detail: list[dict] = []
        unconfirmed: list[dict] = []

        def report() -> dict:
            # Built from whatever has actually happened so far, so a run that dies partway still
            # returns a truthful report to be audited (rule 10) instead of losing it with the frame.
            return {
                "filters_restored": restored,
                "filters_skipped": skipped,
                "filters_unreachable": unreachable_out,
                "filters_failed": failed,
                "collections_deleted": deleted,
                "collections_detail": deleted_detail,
                # A delete that raised may still have reached Plex. Audit only, like `accounts_listed`.
                "collections_unconfirmed": unconfirmed,
                "trailers_deleted": 0,  # both filled in once this is over: see `delete_clips`
                "trailers_left": [],
                "rows_disabled": rows_disabled,
                "dry_run": dry_run,
                # How many of our snapshotted accounts plex.tv's roster carried. Stripped from the
                # API response, but KEPT in the audit event on purpose: it is what distinguishes a
                # failed roster read from a no-op run after the fact. It exists because the summary
                # line has to tell "the roster listed nobody" apart from "nobody needed a write",
                # which produce the same number of restores.
                "accounts_listed": accounts_listed,
                # False when Plex may not have applied the restored filters; the message says so.
                "filters_flushed": flushed,
            }

        # Built here, inside the guard, rather than at the top: Phase 1 has ALREADY switched every
        # row off by this point, so a failure to build a Plex client (no server row, a token that
        # will not decrypt) must still reach the audit log and the "your rows are switched off"
        # message — not escape the executor as a bare 500 that says nothing about what it left behind.
        try:
            ctx = state.run_service.build_context(dry_run=dry_run)
        except Exception as e:
            return report(), per_user_events, e

        def delete(delete_it, collection, library: str, person: str) -> None:
            # Listed as deleted only once Plex answered: `delete_owned_collection` hides the row first, and a
            # timeout may or may not have landed.
            entry = {"library": library, "person": person, "title": collection.title}
            if not dry_run:
                try:
                    delete_it()
                except Exception:
                    unconfirmed.append(entry)
                    raise
            deleted.append(collection.title)
            deleted_detail.append(entry)

        # PHASE 2: delete the rows BEFORE restoring the filters that hide them.
        #
        # Rule 1 in reverse. Restoring first strips each account's `label!=shortlist_*` while the rows
        # still exist and are still promoted to Shared Home — issue #88's exact state, for as long as
        # a full section+collection walk takes. Deleting first cannot leak: a failure here leaves the
        # excludes in place, which is an omission, not exposure. There is no failure mode where
        # restore-first wins.
        try:
            emit("Reading your Plex libraries to find Shortlist collections…")
            with state.sessions() as session:
                users = session.query(User).all()
                names_by_slug = {u.slug: u.username for u in users}
                names_by_account = {u.plex_account_id: u.username for u in users}
            for section in ctx.plex.sections():
                for collection in section.collections():
                    label = next((tag.lower() for tag in owner_labels(lb.tag for lb in collection.labels)), None)
                    # The title marker alone proves a collection is ours. A label read can come back empty, and a
                    # row skipped here would be left with nothing hiding it once the filters are restored.
                    if label is None and not has_marker(collection.title):
                        continue
                    if label is None:
                        account = marker_account(collection.title)
                        # A shared row's marker carries account 0.
                        person = names_by_account.get(account, f"account {account}") if account else "Shared row"
                    elif is_shared_label(label):
                        # A shared row's label is `shortlist__shared_<slug>`; slicing off "shortlist_" would name
                        # a person "_shared_<slug>".
                        person = "Shared row"
                    else:
                        slug = label[len(LABEL_PREFIX) + 1 :]
                        person = names_by_slug.get(slug, slug)
                    if not dry_run:
                        emit(f"Deleting collection “{collection.title}” from Plex…")
                    delete(
                        partial(ctx.plex.delete_owned_collection, collection),
                        collection,
                        section.title,
                        person,
                    )
            # Privacy-check collections an interrupted run left behind carry no `shortlist_` label, so the walk
            # above never matched them. `delete_privacy_sentinel` accepts nothing else.
            for sentinel in ctx.plex.privacy_sentinels():
                if not dry_run:
                    emit(f"Deleting privacy check collection “{sentinel.title}” from Plex…")
                delete(partial(ctx.plex.delete_privacy_sentinel, sentinel), sentinel, "Privacy check", "Shortlist")
            if not dry_run:
                # Read again before any filter is touched: a row still on the server needs the excludes hiding it.
                ctx.plex.invalidate_collections_cache()
                left = [f"{row['library']}: {row['title']}" for row in ctx.plex.owned_row_surfaces(flags=False)]
                if left:
                    raise RuntimeError(
                        f"{len(left)} Shortlist row(s) are still on Plex, so their share filters were left in "
                        f"place ({', '.join(left)})"
                    )
        except Exception as e:
            return report(), per_user_events, e

        # PHASE 3: take Shortlist's entries back out of every account's share filters.
        with state.sessions() as session:
            users = {u.id: u for u in session.query(User).all()}
            snapshots = [
                FilterSnapshot(
                    plex_account_id=user.plex_account_id,
                    username=user.username,
                    taken_at=row.taken_at,
                    filters=row.filters_before,
                )
                for row in session.query(RestrictionSnapshotRow).filter_by(reason="initial").all()
                # A snapshot whose users row has gone: nothing left to name it by (migration 0064).
                if (user := users.get(row.user_id)) is not None
            ]
            # What our OWN records say about who has left, so "the roster omits them" can be
            # corroborated rather than guessed at. See `resolve_restore_targets`.
            believed_departed = frozenset(
                u.plex_account_id
                for u in session.query(User).filter((User.departed_at.isnot(None)) | (User.removed_at.isnot(None)))
            )

        if snapshots:
            # Narrated BEFORE the read, not after: this is a plex.tv round-trip. Resolving first left
            # the page silent through it — on the scariest button in the product a wordless pause
            # reads as a hang.
            emit("Checking which of these accounts are still on your Plex server…")
        try:
            targets, departed, unreachable = resolve_restore_targets(
                ctx.plextv, snapshots, believed_departed=believed_departed
            )
        except Exception as e:
            return report(), per_user_events, e
        # Set the moment `targets` exists, so nothing between here and the summary line can leave it
        # reading a stale 0 — which would report "plex.tv listed nobody" over a healthy roster.
        accounts_listed = len(targets)

        for snapshot in departed:
            logger.info("uninstall: {} is no longer on this Plex server — nothing to restore", snapshot.username)
            skipped.append(
                {
                    "user": snapshot.username,
                    "plex_account_id": snapshot.plex_account_id,
                    "reason": "no longer on this Plex server",
                }
            )
        for snapshot in unreachable:
            # Distinct from departed on purpose: our records say this account IS here, so a roster
            # that omits it is a disagreement, not a departure. Their filters keep Shortlist's
            # entries, and saying so is the only thing that makes a partial read actionable.
            logger.warning("uninstall: plex.tv did not list {}, who our records say is here", snapshot.username)
            unreachable_out.append(
                {
                    "user": snapshot.username,
                    "plex_account_id": snapshot.plex_account_id,
                    "reason": "plex.tv did not list this account, but our records say it is on this server",
                }
            )

        written = RunReport(started_at=datetime.now(UTC), dry_run=dry_run)

        def to_flush(snapshot: FilterSnapshot, diff: dict[str, tuple[str, str]]) -> None:
            # Both fields the flush can re-send, changed or not: the re-send is what makes Plex read them all again.
            # A field left alone has nothing for the flush to put back.
            user = UserProfile(snapshot.username, snapshot.plex_account_id, UserType.SHARED)
            fields = {name: diff.get(name, ("", "")) for name in RESTRICTED_FILTER_FIELDS}
            filter_flush.record_filter_write(ctx, written, user, fields)

        def filters_event(snapshot: FilterSnapshot, diff: dict[str, tuple[str, str]], **extra) -> dict:
            return {
                "user": snapshot.username,
                "before": {name: before for name, (before, _after) in diff.items()},
                **extra,
                "dry_run": dry_run,
            }

        total = len(targets)
        if total:
            emit(
                f"Restoring share filters for {total} {'person' if total == 1 else 'people'} via plex.tv "
                f"(it slows down if plex.tv rate-limits)…"
            )
        if skipped:
            emit(
                f"Skipping {len(skipped)} account{'' if len(skipped) == 1 else 's'} no longer on your server, "
                "so their settings can't be reached to restore"
            )
        if unreachable_out:
            # Narrated too, not only reported at the end. The live log is what the operator watches;
            # without this, accounts in this bucket are simply missing from it — "restoring 38 users"
            # on a 40-account server, with nothing saying where the other two went.
            emit(
                f"plex.tv did not list {len(unreachable_out)} account"
                f"{'' if len(unreachable_out) == 1 else 's'} our records say are on this server. "
                "Their filters keep Shortlist's entries until a retry"
            )
        for i, (snapshot, remote) in enumerate(targets, 1):
            emit(f"[{i}/{total}] Restoring {snapshot.username}'s share filter on plex.tv…")
            try:
                diff = restore_user_restrictions(ctx.plextv, snapshot, remote, dry_run=dry_run)
                if diff:
                    restored += 1
                    to_flush(snapshot, diff)
                    now = {name: after for name, (_before, after) in diff.items()}
                    per_user_events.append(filters_event(snapshot, diff, restored_to=now))
                    emit(f"    ✓ {snapshot.username} restored", done=restored, total=total)
            except Exception as e:
                # One account must never abort the rest. The operator has already typed UNINSTALL, and
                # every account the loop does not reach keeps Shortlist's excludes for ever (#96).
                detail = describe_error(e)
                logger.error("uninstall: {} could not be restored — {}", snapshot.username, detail)
                failed.append({"user": snapshot.username, "error": detail})
                # A write that plex.tv ACCEPTED and we then failed to verify still changed that
                # account, so it is audited as a write we could not confirm rather than dropped
                # (rule 10). Only RestoreVerificationError means the write may have reached plex.tv;
                # a failure before the PUT changed nothing and has nothing to record.
                if isinstance(e, RestoreVerificationError):
                    to_flush(snapshot, e.diff)
                    attempted = {name: after for name, (_before, after) in e.diff.items()}
                    per_user_events.append(
                        filters_event(snapshot, e.diff, attempted=attempted, verified=False, error=detail)
                    )
                elif isinstance(e, PartlyRestoredError):
                    to_flush(snapshot, e.diff)
                    now = {name: after for name, (_before, after) in e.diff.items()}
                    per_user_events.append(filters_event(snapshot, e.diff, restored_to=now, error=detail))
                emit(f"    ✗ {snapshot.username} could not be restored: {detail}")

        # Plex drops the notice for a filter write made seconds after another one (plex-safety rule 3), and no
        # later run follows an uninstall to catch up.
        if written.unflushed_filter_writes and not dry_run:
            emit("Waiting a moment, then making Plex apply the restored share filters…")
        flushed = filter_flush.flush_filters(ctx, written)

        return report(), per_user_events, None

    async def delete_clips(result: dict) -> None:
        trailers, stop = Outcome(dry_run), threading.Event()
        try:
            await asyncio.wait_for(asyncio.to_thread(remove_all, state, ctx, trailers, stop), _CLIPS_FOR_S)
        except TimeoutError:
            stop.set()  # the thread can't be ended, and must not go on without the writer lock
            trailers.problems.append("the clips folder took too long to answer")
        except Exception as e:  # clips left on disk are no reason to call the uninstall a failure
            trailers.problems.append(describe_error(e))
        result["trailers_deleted"], result["trailers_left"] = len(trailers.removed), trailers.problems
        if trailers.removed and not dry_run:
            emit(f"Deleted {len(trailers.removed)} clips")

    def record_filters(per_user: list[dict]) -> None:
        with state.sessions() as session:
            for entry in per_user:
                add_audit(session, "uninstall.user", "warning", **entry, actor=actor)
            session.commit()

    # The one-writer lock for Plex/plex.tv, the same one engine runs and writer jobs take. A real
    # uninstall deletes collections and merges share filters, so it is a writer like any other —
    # without this a privacy sync firing mid-uninstall re-merges the `label!=shortlist_*` excludes
    # onto accounts the restore loop has already put back, silently, with nothing to catch it since
    # the Privacy Check was removed (2026-07-16). Held across the whole Plex phase, not per user.
    #
    # A PREVIEW never takes it. It writes nothing, so it has no business holding the one-writer lock
    # — and taking it would quietly undo the `not dry_run` gate on the route's 409, leaving the
    # preview to spin for the length of a run with nothing on screen to explain why.
    writer = jobs.plex_writer_lock() if not dry_run else contextlib.nullcontext()
    async with writer:
        result, per_user, fatal = await asyncio.get_running_loop().run_in_executor(None, do_uninstall)
        # On record before the clips go: a trailer folder on a dead network mount can hang until the container is
        # restarted, and by then what changed on whose share must not be lost (plex-safety rule 10).
        await asyncio.to_thread(record_filters, per_user)
        if fatal is None:
            await delete_clips(result)

    def record() -> None:
        with state.sessions() as session:
            summary = dict(result)
            if fatal is not None:
                # Without this the audit row asserts a clean uninstall that actually died partway.
                summary["stopped_by"] = describe_error(fatal)
            add_audit(session, "system.uninstall", "warning", **summary, actor=actor)
            session.commit()

    await asyncio.to_thread(record)
    if fatal is not None:
        detail = describe_error(fatal)
        logger.error("UNINSTALL stopped partway: {} — partial result {}", detail, result)
        # The page shows this, so without the exception's class name unless that is all there is.
        message = detail.split(": ", 1)[-1].rstrip(".") or type(fatal).__name__
        if is_disk_full(fatal):
            message = "the disk Shortlist saves its data on is full, so free some space first"
        elif isinstance(fatal, SQLAlchemyError):
            message = "Shortlist's own database could not be used"
        if dry_run:
            raise UninstallStopped(
                f"The preview stopped: {message}. Nothing was changed. You can try again."
            ) from fatal
        done = result["filters_restored"]
        raise UninstallStopped(
            f"Uninstall stopped after restoring {done} share filter{'' if done == 1 else 's'}: {message}. "
            "Your rows are switched off. The event log shows what changed. "
            "Run it again to finish the rest."
        ) from fatal
    logger.warning("UNINSTALL {}: {}", "preview" if dry_run else "executed", result)
    message = _uninstall_message(result, dry_run=dry_run)
    # The `internal` keys are for the message above and the audit event, not part of the contract. Response
    # models here are `extra="allow"` on purpose (an undeclared key must never be silently dropped),
    # which means an internal key would ship as a public field unless it is taken out by hand.
    internal = ("accounts_listed", "collections_unconfirmed")
    return {**{k: v for k, v in result.items() if k not in internal}, "message": message}
