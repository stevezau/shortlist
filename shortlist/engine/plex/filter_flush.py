"""Make the PMS apply every share-filter write of a pass.

Measured live (PMS 1.43.6): the PMS applies a filter change when plex.tv pushes it a notice, and then re-reads every
account. A write a few seconds after the previous one gets no push of its own and is never applied, though plex.tv
shows the new value. An identical re-PUT outside that gap does push, and the PMS catches up on everything. So after
the last filter write of any pass, wait out the gap and write the last account's filter back unchanged.

That a flush is owed is recorded before the write (`EngineContext.flush_debt`) and cleared only after the flush, so
a pass whose flush failed, or a process that died in the wait, is made good by the next pass before it promotes.
"""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import unquote

from loguru import logger

from shortlist.engine.clients.plextv import FilterWriteRefused, PlexTvUser
from shortlist.engine.context import EngineContext
from shortlist.engine.models import LABEL_PREFIX, FilterWritten, RunReport, UserProfile, VerificationCleared
from shortlist.engine.plex.privacy import (
    RESTRICTED_FILTER_FIELDS,
    FilterParseError,
    enforced_excludes,
    merge_label_excludes,
    shortlist_labels_in,
)

__all__ = [
    "clear_group_verification",
    "flush_filters",
    "record_filter_write",
    "record_unconfirmed_write",
    "resend_soon",
    "write_applied_at",
]

#: After the re-PUT, time for the PMS to apply what the push carried (a narrowing that arrives applies in ~3 s),
#: so a read that follows sees the applied filters.
_SETTLE_S = 5.0


def record_filter_write(
    ctx: EngineContext,
    report: RunReport,
    user: UserProfile,
    written: dict[str, tuple[str, str]],
    *,
    unconfirmed: bool = False,
) -> None:
    """Audit a share-filter write (rule 10): handed to `ctx.on_write`, and tallied on the report keeping the
    earliest `before` when one account is written twice in a run, so the tally still says what the account started
    as. The write is unflushed until a flush covers it (`report.unflushed_filter_writes`)."""
    entry = report.filter_writes.setdefault(user.plex_account_id, {"username": user.username, "fields": {}})
    entry.pop("unconfirmed", None)
    for field_name, (before, after) in written.items():
        entry["fields"][field_name] = (entry["fields"].get(field_name, (before, after))[0], after)
    if unconfirmed:
        entry["unconfirmed"] = True
    report.unflushed_filter_writes[user.plex_account_id] = ctx.clock()
    ctx.on_write(FilterWritten(user.plex_account_id, user.username, dict(written), unconfirmed=unconfirmed))


def record_unconfirmed_write(
    ctx: EngineContext, report: RunReport, user: UserProfile, written: dict[str, tuple[str, str]]
) -> None:
    """Record a write that may or may not be stored: audited as unconfirmed, and flushed like any other, since
    plex.tv may hold it."""
    record_filter_write(ctx, report, user, written, unconfirmed=True)


def clear_group_verification(ctx: EngineContext, report: RunReport, account_id: int) -> None:
    """Stop trusting an account's group-label verification, on the report and through `ctx.on_write`."""
    report.group_verifications_cleared.append(account_id)
    ctx.on_write(VerificationCleared(account_id))


def _mark_flushed(ctx: EngineContext, report: RunReport) -> None:
    for account_id in report.resent_filter_writes:
        report.unflushed_filter_writes.setdefault(account_id, report.flushed_filter_writes[account_id][0])
    report.resent_filter_writes.clear()
    _mark_sent_again(ctx, report)
    report.filter_flushed = True


def _mark_sent_again(ctx: EngineContext, report: RunReport) -> None:
    now = ctx.clock()
    for account_id, written_at in report.unflushed_filter_writes.items():
        report.flushed_filter_writes[account_id] = (written_at, now)
    report.unflushed_filter_writes.clear()


def _settle(ctx: EngineContext) -> None:
    try:
        ctx.flush_debt.settle()
    except Exception as e:
        # Still recorded as owed, so the next pass flushes again: a spare write, never a missing one.
        logger.warning("could not record that the share-filter writes were flushed ({})", type(e).__name__)


def write_applied_at(report: RunReport, account_id: int, apply_s: float) -> float | None:
    """When Plex has applied this run's latest write to the account, or None when the run wrote nothing to it:
    `apply_s` after the write or, once flushed, after the flush ended, whichever is later."""
    if (written_at := report.unflushed_filter_writes.get(account_id)) is not None:
        return written_at + apply_s
    if (flushed := report.flushed_filter_writes.get(account_id)) is not None:
        return max(flushed) + apply_s
    return None


def _with_what_this_run_wrote(fresh: str, written: str) -> str:
    """The filter plex.tv returns now, plus any exclude of ours that this run wrote and the read lacks. A stale read
    sent back unchanged would undo the run's write; adding the missing excludes only ever hides more."""
    try:
        enforced = enforced_excludes(fresh)
        owed = {
            label for label in shortlist_labels_in(written, LABEL_PREFIX) if unquote(label).casefold() not in enforced
        }
        return merge_label_excludes(fresh, owed) if owed else fresh
    except FilterParseError:
        return fresh


def flush_filters(ctx: EngineContext, report: RunReport) -> bool:
    """Wait out the gap since the last filter write, then re-send an account's filters unchanged.

    One call per pass, after its last write. The account re-sent is the most recently written one that is still on
    the server's roster and that plex.tv does not refuse. A pass that wrote nothing re-sends one account only when an
    earlier pass's flush is still owed. Does nothing otherwise, or when the flush is off. A dry run only logs.
    Returns False when the re-send could not be made: the PMS may not have applied the writes, and the caller must
    not treat them as enforced.
    """
    gap = ctx.config.filter_flush_gap_s
    unflushed = report.unflushed_filter_writes
    if gap <= 0:
        return True
    if not unflushed:
        return not ctx.flush_debt.owed() or _flush_owed(ctx, report, gap)
    if ctx.config.dry_run:
        name = report.filter_writes[max(unflushed, key=lambda account_id: unflushed[account_id])]["username"]
        logger.info("[dry-run] would wait {:.0f}s and re-send {}'s share filters to flush the pass", gap, name)
        _mark_flushed(ctx, report)
        return True
    sent = _resend_newest(ctx, report, gap)
    if sent is None:
        return False
    ctx.sleep(_SETTLE_S)
    _mark_flushed(ctx, report)
    _settle(ctx)
    logger.info("share-filter writes flushed through {}", report.filter_writes[sent.id]["username"])
    return True


def resend_soon(ctx: EngineContext, report: RunReport, gap_s: float) -> None:
    """Re-send an account's filters `gap_s` after the last write, where the full gap would leave rows on show.

    A shorter gap is not proof, so the durable record still says a flush is owed, and the pass makes it after the full
    gap: through any account, because the one written here may have left by then. Does nothing when nothing was
    written, in a dry run, or when the flush is off."""
    gap = min(ctx.config.filter_flush_gap_s, gap_s)
    if gap <= 0 or ctx.config.dry_run or not report.unflushed_filter_writes:
        return
    if _resend_newest(ctx, report, gap) is not None:
        report.resent_filter_writes.update(report.unflushed_filter_writes)
        _mark_sent_again(ctx, report)


def _resend_newest(ctx: EngineContext, report: RunReport, gap: float) -> PlexTvUser | None:
    """Wait until `gap` after the newest unflushed write, then send that account's filters again unchanged, or the next
    newest's when plex.tv refuses it. Returns the account sent, or None when none could be."""
    unflushed = report.unflushed_filter_writes
    newest_first = sorted(unflushed, key=lambda account_id: unflushed[account_id], reverse=True)
    wait = gap - (ctx.clock() - unflushed[newest_first[0]])
    if wait > 0:
        ctx.sleep(wait)
    try:
        roster = {u.id: u for u in ctx.plextv.list_users()}
        written = [roster[a] for a in newest_first if a in roster]
        if not written:
            logger.warning("no account written this pass still shares this server; nothing to flush through")
            return None

        def as_written(account: PlexTvUser) -> dict[str, str]:
            fields = report.filter_writes[account.id]["fields"]
            return {
                name: _with_what_this_run_wrote(account.filters[name], fields[name][1])
                for name in RESTRICTED_FILTER_FIELDS
                if name in fields
            }

        sent = _send_to_first_accepted(ctx, written, as_written)
        if sent is None:
            logger.warning("plex.tv refused every account written this pass: its share filters are unflushed")
        return sent
    except Exception as e:
        logger.warning("could not flush share-filter writes ({})", type(e).__name__)
        return None


def _send_to_first_accepted(
    ctx: EngineContext, accounts: list[PlexTvUser], filters_of: Callable[[PlexTvUser], dict[str, str]]
) -> PlexTvUser | None:
    """Send the first account plex.tv does not refuse its `filters_of`, and return it; None when all are refused."""
    for account in accounts:
        try:
            ctx.plextv.update_user_filters(account.id, filters_of(account))
        except FilterWriteRefused:
            continue
        return account
    return None


def _holds_our_excludes(account: PlexTvUser) -> bool:
    try:
        return any(shortlist_labels_in(account.filters[name], LABEL_PREFIX) for name in RESTRICTED_FILTER_FIELDS)
    except FilterParseError:
        return False


def _flush_owed(ctx: EngineContext, report: RunReport, gap: float) -> bool:
    """The flush an earlier pass never made. That pass's writes are unknown here, so one account's filters are
    sent back exactly as plex.tv holds them now; the push that follows makes the PMS re-read every account."""
    if ctx.config.dry_run:
        logger.info("[dry-run] would re-send one account's share filters: an earlier pass's writes were never flushed")
        return True
    ctx.sleep(gap)
    try:
        # Never an account whose sharing is left alone, nor a managed one with a restriction profile (rule 5).
        accounts = [
            account
            for account in ctx.plextv.list_users()
            if account.id not in ctx.unmanaged_account_ids and not account.restriction_profile
        ]
        if not accounts:
            logger.warning("an earlier pass's share filters are unflushed and there is no account to flush through")
            return True
        # One already holding our excludes has taken a write of ours before.
        account = _send_to_first_accepted(
            ctx,
            sorted(accounts, key=lambda a: not _holds_our_excludes(a)),
            lambda a: {name: a.filters[name] for name in RESTRICTED_FILTER_FIELDS},
        )
        if account is None:
            logger.warning("plex.tv refused every account: an earlier pass's share filters are still unflushed")
            return False
    except Exception as e:
        logger.warning("could not flush an earlier pass's share-filter writes ({})", type(e).__name__)
        return False
    ctx.sleep(_SETTLE_S)
    _mark_flushed(ctx, report)
    _settle(ctx)
    logger.info("an earlier pass's share-filter writes flushed through {}", account.username)
    return True
