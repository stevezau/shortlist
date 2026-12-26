"""Group labels: claim a code per account, put the codes on private rows, clear leftover privacy checks.

A private row carries one `shortlistgroup_<bit>_<value>` label per bit of its owner's code. Every other account
excludes the opposite of each of its own bits, so any row with a different code is hidden by one exclude
(`privacy.group_excludes`). Nothing here narrows a share filter; this module only adds labels to rows and
corrects the ones that are wrong, so a row never hides less than it did.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from loguru import logger
from plexapi.collection import Collection

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_pms import PlexClient, content_sections, create_or_remove_stray, sentinel_title
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    GROUP_LABEL_PREFIX,
    LABEL_PREFIX,
    OwnedRow,
    RunReport,
    TrimChanged,
    UserProfile,
    UserType,
    is_group_label,
    is_shared_label,
)
from shortlist.engine.plex import filter_flush
from shortlist.engine.plex.privacy import (
    RESTRICTED_FILTER_FIELDS,
    FilterParseError,
    FilterWriteUnconfirmed,
    complete_code,
    enforced_excludes,
    expected_verified_code,
    group_excludes,
    has_allow_list,
    merge_label_excludes,
    plan_trim,
    put_filters,
    row_group_labels,
    row_groups_of,
    unhidden_rows_visible_to,
)

if TYPE_CHECKING:
    from shortlist.engine.clients.plextv import PlexTvUser

__all__ = [
    "backfill_group_labels",
    "believed_row_groups",
    "claim_codes",
    "has_private_row",
    "labels_unreadable",
    "remove_leftover_sentinels",
    "verify_and_trim",
]

#: Seconds between two reads of an account's collections while waiting for Plex to apply a filter.
_POLL_S = 2.0


def _owners(ctx: EngineContext) -> dict[str, int]:
    """Slug -> plex account id for every person Shortlist knows. A shared row's slug is never in here."""
    return {slug: account_id for account_id, slug in ctx.known_slugs.items()}


def _pms_as(ctx: EngineContext, user: UserProfile) -> PlexClient | None:
    """Plex opened as this account, or None when there is no token for it."""
    return ctx.pms_for_user(user) if ctx.pms_for_user is not None else None


def claim_codes(
    ctx: EngineContext, users: list[UserProfile], owned: dict[str, OwnedRow], labels_believed: bool = True
) -> None:
    """Put each run profile's group code on it, first giving every account that lacks one a code.

    Accounts that need one: the run's users, and the owners of private rows already on the server. `taken` is
    every complete code any row carries, so a claim never lands on a code some row already spells. Claims
    nothing in a dry run, when group labels are off or when the caller cannot persist a claim. The profiles get
    the codes the server already holds in every case: a coded owner's new row carries its code (and so stays
    hidden from trimmed accounts) whatever the setting says.
    """
    try:
        # Rows that only read as unlabelled would leave their codes out of `taken`, and a full pool then hands one
        # out again (rule 4: an empty label read proves nothing), so an unbelieved read claims nothing this run.
        if not ctx.config.dry_run and ctx.config.group_labels and ctx.claim_group_code is not None and labels_believed:
            _claim_missing(ctx, ctx.claim_group_code, users, owned)
    finally:
        # Whatever a claim raised, the profile (what delivery labels a row from) matches the map (what is credited).
        for user in users:
            user.group_code = ctx.group_codes.get(user.plex_account_id)


def _claim_missing(
    ctx: EngineContext,
    claim: Callable[[int, frozenset[int]], int | None],
    users: list[UserProfile],
    owned: dict[str, OwnedRow],
) -> None:
    owners = _owners(ctx)
    taken = {
        code for row in owned.values() for labels in row.group_labels if (code := complete_code(labels)) is not None
    }
    taken |= set(ctx.group_codes.values())
    needing = [user.plex_account_id for user in users]
    needing += [owners[slug] for slug in owned if slug in owners]
    for account_id in dict.fromkeys(needing):
        if account_id in ctx.group_codes:
            continue
        code = claim(account_id, frozenset(taken))
        if code is None:
            logger.warning("No free group code for account {}; its rows keep person labels only", account_id)
            continue
        ctx.group_codes[account_id] = code
        taken.add(code)


def labels_unreadable(
    owned: Mapping[str, OwnedRow], marked_accounts: set[int] | None, marked_keys: Iterable[int]
) -> bool:
    """Whether the enumeration of our rows cannot be believed, so no group exclude may be credited or person label
    trimmed on it. Two cases, both an empty label read posing as an unlabelled row (rule 4): rows of ours exist by
    their title marker and not one reads as labelled, or any marked collection (`marked_keys`) is missing from the
    labelled rows. The second is one row among many: it is in nobody's set, still carries only its owner's person
    label, and would become visible once that label is trimmed."""
    if marked_accounts and not owned:
        return True
    labelled = {key for row in owned.values() for key in row.rating_keys}
    return not set(marked_keys) <= labelled


def has_private_row(owned: Mapping[str, OwnedRow], marked_accounts: set[int]) -> bool:
    """Whether the server holds any person's row, by its label or by its title marker. A shared row's label is no
    person's, and its marker carries account 0."""
    return any(not is_shared_label(row.label) for row in owned.values()) or any(marked_accounts)


def believed_row_groups(
    owned: Mapping[str, OwnedRow], marked_accounts: set[int] | None, marked_keys: Iterable[int]
) -> dict[str, list[frozenset[str]]] | None:
    """The group labels of each person's rows, or None when the enumeration of our rows cannot be believed
    (`labels_unreadable`), so no group exclude may be credited on it."""
    if labels_unreadable(owned, marked_accounts, marked_keys):
        return None
    return row_groups_of(owned.values())


def _record_conflicts(rows: dict[str, OwnedRow], report: RunReport) -> None:
    """A complete code carried by rows of two different owners: log it and record it, leave the rows to the fix."""
    owners_by_code: dict[int, set[str]] = defaultdict(set)
    for slug, row in rows.items():
        for labels in row.group_labels:
            code = complete_code(labels)
            if code is not None:
                owners_by_code[code].add(slug)
    for code, slugs in sorted(owners_by_code.items()):
        if len(slugs) > 1:
            logger.error(
                "Group code {} is carried by the rows of {} different people: {}", code, len(slugs), sorted(slugs)
            )
            report.group_label_writes.append(
                {"action": "conflict", "code": code, "slugs": sorted(slugs), "applied": False}
            )


def backfill_group_labels(ctx: EngineContext, report: RunReport) -> None:
    """Make every coded person's private rows carry exactly their own 7 group labels.

    One `edit_labels_batch` per (library, label), every add before any remove. A failed call is recorded and the
    rest go on, but no remove runs after a failed add: a row is never left with fewer labels than it had while
    one it needs is missing. Shared rows, foreign collections and rows of an owner with no code are not touched.
    """
    if not ctx.config.group_labels:
        return
    ctx.plex.invalidate_collections_cache()
    owners = _owners(ctx)
    owned = {slug: row for slug, row in ctx.plex.owned_collections().items() if slug in owners}
    _record_conflicts(owned, report)
    adds: dict[tuple[str, str], list[int]] = defaultdict(list)
    removes: dict[tuple[str, str], list[int]] = defaultdict(list)
    for slug, row in owned.items():
        code = ctx.group_codes.get(owners[slug])
        if code is None:
            continue
        wanted = set(row_group_labels(code))
        for key, section, have in zip(row.rating_keys, row.section_keys, row.group_labels, strict=True):
            for label in wanted - have:
                adds[(section, label)].append(key)
            for label in {name for name in have if is_group_label(name)} - wanted:
                removes[(section, label)].append(key)

    add_failed = False
    for action, batches in (("add", adds), ("remove", removes)):
        if action == "remove" and add_failed:
            logger.warning("Group-label removals skipped: an add failed, so no row loses a label this run")
            break
        for (section, label), keys in sorted(batches.items()):
            entry = {"action": action, "section_key": section, "label": label, "rating_keys": keys, "applied": False}
            report.group_label_writes.append(entry)
            if ctx.config.dry_run:
                logger.info("[dry-run] would {} {} on {} collections in library {}", action, label, len(keys), section)
                continue
            try:
                with ctx.write_lock:
                    ctx.plex.edit_labels_batch(section, keys, label, remove=action == "remove")
                entry["applied"] = True
            except Exception as exc:
                logger.warning(
                    "Group label {} {} failed on library {} ({})", action, label, section, describe_error(exc)
                )
                entry["error"] = describe_error(exc)
                add_failed = add_failed or action == "add"
    if not ctx.config.dry_run:
        ctx.plex.invalidate_collections_cache()


def remove_leftover_sentinels(ctx: EngineContext, report: RunReport) -> None:
    """Delete privacy-check collections an interrupted run left behind. `delete_privacy_sentinel` refuses
    anything else."""
    sentinels = ctx.plex.privacy_sentinels()
    if not ctx.config.dry_run:
        _remove_sentinels(ctx, sentinels, report)
        return
    for sentinel in sentinels:
        report.group_label_writes.append(
            _sentinel_entry("delete_sentinel", str(sentinel.librarySectionID), sentinel.title, [sentinel.ratingKey])
        )
        logger.info("[dry-run] would delete leftover privacy check {!r}", sentinel.title)


@dataclass
class _Candidate:
    """An account the verify and trim steps may look at: on the server, not the owner, not left alone, no parental
    profile, with a token, and a filter that already enforces all of its group excludes (the pair, with no code)
    in both fields, and no allow list in either (it could hide the privacy check by itself). `record` is the value a
    verification record must hold for it."""

    user: UserProfile
    remote: PlexTvUser
    code: int | None
    record: int


def _holds_group_excludes(remote: PlexTvUser, code: int | None) -> bool:
    needed = {label.casefold() for label in group_excludes(code)}
    try:
        return all(needed <= enforced_excludes(remote.filters.get(name, "")) for name in RESTRICTED_FILTER_FIELDS)
    except FilterParseError:
        return False


def _has_allow_list(remote: PlexTvUser) -> bool:
    try:
        return any(has_allow_list(remote.filters.get(name, "")) for name in RESTRICTED_FILTER_FIELDS)
    except FilterParseError:
        return True


def _candidates(
    ctx: EngineContext, audience: Sequence[UserProfile], roster: Mapping[int, PlexTvUser], report: RunReport
) -> list[_Candidate]:
    found = []
    for user in audience:
        if user.user_type is UserType.OWNER or user.plex_account_id in ctx.unmanaged_account_ids:
            continue
        remote = roster.get(user.plex_account_id)
        code = ctx.group_codes.get(user.plex_account_id)
        if remote is None or (remote.restricted and remote.restriction_profile):
            continue
        if not _holds_group_excludes(remote, code):
            report.trim_skipped[user.username] = "group_excludes_missing"
        elif _has_allow_list(remote):
            # Its own allow list may hide the privacy check, so the check's absence proves nothing for it.
            report.trim_skipped[user.username] = "allow_list"
        else:
            # Opens Plex as the account, a network call: one that fails costs that account alone.
            try:
                pms = _pms_as(ctx, user)
            except Exception as exc:
                logger.warning("{}: could not open Plex as this account ({})", user.username, describe_error(exc))
                report.trim_skipped[user.username] = "read_failed"
                continue
            if pms is None:
                report.trim_skipped[user.username] = "no_token"
            else:
                found.append(_Candidate(user, remote, code, expected_verified_code(code)))
    return found


def _sentinel_entry(action: str, section_key: str, title: str, rating_keys: Sequence[object] = ()) -> dict:
    return {
        "action": action,
        "section_key": section_key,
        "label": title,
        "applied": False,
        "rating_keys": list(rating_keys),
    }


def _poll_until_applied(ctx: EngineContext, pending: list, recheck: Callable[[list], list]) -> list:
    """Run `recheck` on what is pending, again every `_POLL_S` for up to `filter_apply_wait_s` while it returns
    anything. Plex applies a filter change seconds after it is written. Returns what is still pending."""
    waited = 0.0
    while pending:
        pending = recheck(pending)
        if not pending or waited >= ctx.config.filter_apply_wait_s:
            break
        ctx.sleep(_POLL_S)
        waited += _POLL_S
    return pending


def _create_sentinels(ctx: EngineContext, report: RunReport) -> list[Collection]:
    """One privacy-check collection per delivery library. It carries both group-0 labels, which every coded
    account's filter excludes one of, and the constant `shortlist` label (an allow list naming it would otherwise
    hide the sentinel and not the rows), and no person label. Titles are server-wide tags, so each is unique. The
    plain `SENTINEL_TITLE_PREFIX` is what marks it as ours, never the invisible title marker of a person's row:
    the orphan sweep and `delete_owned_collection` read that as ownership of a row."""
    created: list[Collection] = []
    try:
        for section in content_sections(ctx.delivery_sections or ctx.plex.sections()):
            items = section.all(maxresults=1)
            if not items:
                continue
            title = sentinel_title()
            entry = _sentinel_entry("create_sentinel", str(section.key), title)
            report.group_label_writes.append(entry)
            with ctx.write_lock:
                collection = create_or_remove_stray(
                    ctx.plex,
                    section,
                    title,
                    create=partial(ctx.plex.create_collection, section, title, items),
                    delete=ctx.plex.delete_privacy_sentinel,
                )
                created.append(collection)
                ctx.plex.stored_label(
                    collection, LABEL_PREFIX, required=(f"{GROUP_LABEL_PREFIX}_0_0", f"{GROUP_LABEL_PREFIX}_0_1")
                )
                ctx.plex.hide_from_browse(collection)
            entry["rating_keys"] = [collection.ratingKey]
            entry["applied"] = True
    except Exception:
        _remove_sentinels(ctx, created, report)
        raise
    return created


def _remove_sentinels(ctx: EngineContext, sentinels: list[Collection], report: RunReport) -> None:
    for sentinel in sentinels:
        entry = _sentinel_entry("delete_sentinel", str(sentinel.librarySectionID), sentinel.title, [sentinel.ratingKey])
        report.group_label_writes.append(entry)
        try:
            with ctx.write_lock:
                ctx.plex.delete_privacy_sentinel(sentinel)
            entry["applied"] = True
        except PermissionError as exc:
            # The guard says this is not provably ours: leave it, a person can remove it.
            logger.warning(
                "Left a privacy check collection in place: the delete guard refused it ({})", describe_error(exc)
            )
            entry["error"] = describe_error(exc)
        except Exception as exc:
            logger.warning("Could not delete a privacy check collection ({})", describe_error(exc))
            entry["error"] = describe_error(exc)


def _verify(ctx: EngineContext, candidates: list[_Candidate], report: RunReport) -> None:
    """Record, per account with no record for its code, that the server really hides what its group excludes name.

    The proof: the privacy-check collection is in the owner's listing and absent from the account's own. Read
    after the pass's flush, polling for up to `filter_apply_wait_s` because Plex applies a change seconds later.
    Absence only counts in a library the account can list, so the check of every library it lists must be absent
    and an account that lists none of them gets no record. A still-visible check on a filter that holds every
    group exclude is Plex storing but not applying them.
    """
    waiting = [c for c in candidates if ctx.group_verified.get(c.user.plex_account_id) != c.record]
    if not waiting:
        return
    if ctx.config.dry_run:
        logger.info("[dry-run] would create a privacy check collection and verify {} account(s)", len(waiting))
        return
    sentinels: list[Collection] = []
    try:
        sentinels = _create_sentinels(ctx, report)
        section_of = {int(str(s.ratingKey)): str(s.librarySectionID) for s in sentinels}
        ctx.plex.invalidate_collections_cache()
        if not section_of or not set(section_of) <= ctx.plex.visible_collection_keys():
            logger.warning("The owner cannot list the privacy check collection; no account is verified this run")
            return
        checks = _checks_per_account(ctx, waiting, section_of, report)
        checks = _poll_until_applied(ctx, checks, lambda pending: _record_the_absent(ctx, pending, report))
        for candidate, _keys in checks:
            report.trim_skipped[candidate.user.username] = "sentinel_visible"
            logger.error(
                "{}: the share filter holds every group exclude and Plex still lists the privacy check collection: "
                "the excludes are stored but not applied",
                candidate.user.username,
            )
    finally:
        _remove_sentinels(ctx, sentinels, report)


def _checks_per_account(
    ctx: EngineContext, waiting: list[_Candidate], section_of: Mapping[int, str], report: RunReport
) -> list[tuple[_Candidate, set[int]]]:
    """Each account with the privacy checks in the libraries it can list. One that lists none is skipped."""
    checks = []
    for candidate in waiting:
        try:
            pms = _pms_as(ctx, candidate.user)
            listed = None if pms is None else {str(section.key) for section in pms.sections()}
        except Exception as exc:
            logger.warning("{}: could not list libraries to verify ({})", candidate.user.username, describe_error(exc))
            report.trim_skipped[candidate.user.username] = "read_failed"
            continue
        if listed is None:
            report.trim_skipped[candidate.user.username] = "read_failed"
            continue
        keys = {key for key, section_key in section_of.items() if section_key in listed}
        if keys:
            checks.append((candidate, keys))
        else:
            report.trim_skipped[candidate.user.username] = "no_library"
    return checks


def _record_the_absent(
    ctx: EngineContext, checks: list[tuple[_Candidate, set[int]]], report: RunReport
) -> list[tuple[_Candidate, set[int]]]:
    """Record every account whose checks are all absent from its listing; return the ones that still list one."""
    still = []
    for candidate, keys in checks:
        try:
            pms = _pms_as(ctx, candidate.user)
            seen = None if pms is None else pms.visible_collection_keys()
        except Exception as exc:
            logger.warning(
                "{}: could not list collections to verify ({})", candidate.user.username, describe_error(exc)
            )
            report.trim_skipped[candidate.user.username] = "read_failed"
            continue
        if seen is None:
            report.trim_skipped[candidate.user.username] = "read_failed"
            continue
        if keys & seen:
            still.append((candidate, keys))
        else:
            report.group_verifications[candidate.user.plex_account_id] = candidate.record
    return still


def _exposed(ctx: EngineContext, user: UserProfile, owned: Mapping[str, OwnedRow]) -> list[int] | None:
    """Other people's rows this account can list, or None when it could not be read (never read as clean).

    Counts any listed collection carrying a title marker that is neither the account's own nor a shared row's,
    including one whose labels read empty and so is in no `owned` row."""
    try:
        pms = _pms_as(ctx, user)
        if pms is None:
            return None
        exposed = set(unhidden_rows_visible_to(pms, dict(owned), user.slug))
        marked = ctx.plex.marked_collections()
        if any(account not in (0, user.plex_account_id) for account in marked.values()):
            visible = pms.visible_collection_keys()
            exposed |= {key for key, account in marked.items() if account not in (0, user.plex_account_id)} & visible
        return sorted(exposed)
    except Exception as exc:
        logger.warning("{}: could not list collections after the trim ({})", user.username, describe_error(exc))
        return None


def _announce_trim(ctx: EngineContext, report: RunReport, account_id: int) -> None:
    """Hand the account's trim, as it stands now, to `ctx.on_write`."""
    ctx.on_write(TrimChanged(account_id, dict(report.filter_trims[account_id])))


def _trim_not_put_back(ctx: EngineContext, report: RunReport, account_id: int, why: str) -> None:
    """Record that a leaking trim is not known to be undone."""
    report.filter_trims[account_id]["undo_error"] = why
    _announce_trim(ctx, report, account_id)


def _undo_trims(ctx: EngineContext, leaked: list[_Candidate], report: RunReport, owned: Mapping[str, OwnedRow]) -> None:
    """Merge the removed person labels back into the accounts that leaked, flush, and look again.

    Each account is its own try: one that cannot be put back is recorded (`undo_error`) and logged at ERROR, and
    the others still are.
    """
    try:
        fresh = {u.id: u for u in ctx.plextv.list_users()}
    except Exception as exc:
        logger.error("could not read plex.tv to put the trimmed labels back ({})", describe_error(exc))
        for candidate in leaked:
            _trim_not_put_back(ctx, report, candidate.user.plex_account_id, describe_error(exc))
        return
    restored: list[_Candidate] = []
    for candidate in leaked:
        account_id = candidate.user.plex_account_id
        entry = report.filter_trims[account_id]
        try:
            written = {}
            for name, labels in entry["removed_by_field"].items():
                before = fresh[account_id].filters[name]
                written[name] = (before, merge_label_excludes(before, set(labels)))
            put_filters(ctx.plextv, account_id, written)
        except Exception as exc:
            if isinstance(exc, FilterWriteUnconfirmed):
                filter_flush.record_unconfirmed_write(ctx, report, candidate.user, exc.diff)
            _trim_not_put_back(ctx, report, account_id, describe_error(exc))
            logger.error("{}: the trim could not be put back ({})", candidate.user.username, describe_error(exc))
            continue
        filter_flush.record_filter_write(ctx, report, candidate.user, written)
        entry["undone"] = True
        _announce_trim(ctx, report, account_id)
        restored.append(candidate)
    if not restored:
        return
    if not filter_flush.flush_filters(ctx, report):
        for candidate in restored:
            _trim_not_put_back(
                ctx,
                report,
                candidate.user.plex_account_id,
                "put back on plex.tv, but the flush failed, so Plex may not have applied it",
            )
            logger.error("{}: the trim was put back but could not be flushed to the server", candidate.user.username)
    waiting = _poll_until_applied(
        ctx, restored, lambda pending: [c for c in pending if _exposed(ctx, c.user, owned) != []]
    )
    for candidate in waiting:
        logger.error("{}: still shows other people's rows after the trim was undone", candidate.user.username)


def _plan_trims(
    candidates: list[_Candidate], row_groups: Mapping[str, Sequence[frozenset[str]]], report: RunReport
) -> list[tuple[_Candidate, dict[str, tuple[str, str]], dict[str, list[str]]]]:
    """For each account verified in an EARLIER run, the filters to write and the person labels each loses."""
    planned = []
    for candidate in candidates:
        written: dict[str, tuple[str, str]] = {}
        removed_by_field: dict[str, list[str]] = {}
        try:
            for name in RESTRICTED_FILTER_FIELDS:
                before = candidate.remote.filters[name]
                after, removed = plan_trim(before, row_groups, group_code=candidate.code)
                if after != before:
                    written[name] = (before, after)
                    removed_by_field[name] = sorted(removed)
        except FilterParseError:
            report.trim_skipped[candidate.user.username] = "unparseable"
            continue
        if written:
            planned.append((candidate, written, removed_by_field))
    return planned


def _replan_trim(
    ctx: EngineContext, user: UserProfile, row_groups: Mapping[str, Sequence[frozenset[str]]], report: RunReport
) -> tuple[_Candidate, dict[str, tuple[str, str]], dict[str, list[str]]] | None:
    """This account's trim planned again from its filter as plex.tv holds it now, or None when it must not be
    trimmed any more. The verify step and the canary's wait put minutes between the plan and the write, and the owner
    may have edited the filter in Plex Web since."""
    try:
        fresh = ctx.plextv.current_user(user.plex_account_id)
        roster = {} if fresh is None else {user.plex_account_id: fresh}
        # Inside the try: a raise from here would end the step with the accounts already trimmed neither
        # flushed nor checked for a leak.
        planned = _plan_trims(_candidates(ctx, [user], roster, report), row_groups, report)
    except Exception as exc:
        logger.warning("{}: could not re-read the account before the trim ({})", user.username, describe_error(exc))
        report.trim_skipped[user.username] = "read_failed"
        return None
    return planned[0] if planned else None


def _apply_trims(
    ctx: EngineContext,
    planned: list[tuple[_Candidate, dict[str, tuple[str, str]], dict[str, list[str]]]],
    row_groups: Mapping[str, Sequence[frozenset[str]]],
    owned: Mapping[str, OwnedRow],
    report: RunReport,
) -> tuple[bool, bool]:
    """Write these trims, flush, wait for Plex to apply them, then look as each account for a leak. A leak is
    merged back and the account's verification cleared, so the next merge re-adds its person labels and it is
    verified again before any future trim. Returns (the flush succeeded and every write is accounted for, an account
    leaked). A write that raised and could not be read back may be stored: its record stays, unverified and cleared."""
    trimmed: list[_Candidate] = []
    unconfirmed = False
    for candidate, written, removed_by_field in planned:
        user = candidate.user
        if not ctx.config.dry_run:
            replanned = _replan_trim(ctx, user, row_groups, report)
            if replanned is None:
                continue
            candidate, written, removed_by_field = replanned
        report.filter_trims[user.plex_account_id] = {
            "username": user.username,
            "fields": written,
            "removed": sorted({label for labels in removed_by_field.values() for label in labels}),
            "removed_by_field": removed_by_field,
            "verified": False,
            "undone": False,
        }
        if ctx.config.dry_run:
            logger.info(
                "[dry-run] {}: would trim {}", user.username, report.filter_trims[user.plex_account_id]["removed"]
            )
            _announce_trim(ctx, report, user.plex_account_id)
            continue
        try:
            # Forgotten before the write: a process that dies before the check below must not leave it trusted.
            ctx.forget_group_verification(user.plex_account_id)
            put_filters(ctx.plextv, user.plex_account_id, written)
        except FilterWriteUnconfirmed as exc:
            # Kept in the report and unverified: an unchecked trim must not pass as a failed one.
            logger.error("{}: {}", user.username, describe_error(exc))
            filter_flush.record_unconfirmed_write(ctx, report, user, exc.diff)
            _announce_trim(ctx, report, user.plex_account_id)
            filter_flush.clear_group_verification(ctx, report, user.plex_account_id)
            unconfirmed = True
            continue
        except Exception as exc:
            logger.warning("{}: trim write failed ({}); retried next run", user.username, describe_error(exc))
            report.filter_trims.pop(user.plex_account_id)
            report.trim_skipped[user.username] = "write_failed"
            report.group_verifications[user.plex_account_id] = candidate.record  # nothing was written
            continue
        filter_flush.record_filter_write(ctx, report, user, written)
        _announce_trim(ctx, report, user.plex_account_id)
        trimmed.append(candidate)
    if not trimmed:
        if unconfirmed:
            filter_flush.flush_filters(ctx, report)  # plex.tv may hold the write
        return not unconfirmed, False
    flushed = filter_flush.flush_filters(ctx, report)
    if not flushed:
        # The server may not have applied these trims, so a clean read proves nothing. Cleared, the next merge
        # re-adds the person labels and the account is verified again before any further trim.
        for candidate in trimmed:
            filter_flush.clear_group_verification(ctx, report, candidate.user.plex_account_id)
        logger.error("trim: the flush failed, so {} trim(s) are unverified and their records cleared", len(trimmed))
        return False, False
    ctx.sleep(ctx.config.filter_apply_wait_s)
    leaked = []
    for candidate in trimmed:
        exposed = _exposed(ctx, candidate.user, owned)
        entry = report.filter_trims[candidate.user.plex_account_id]
        entry["verified"] = exposed == []
        _announce_trim(ctx, report, candidate.user.plex_account_id)
        if exposed != []:
            leaked.append(candidate)
            filter_flush.clear_group_verification(ctx, report, candidate.user.plex_account_id)
            logger.error(
                "{}: other people's rows are visible after the trim ({}); putting the labels back",
                candidate.user.username,
                "unreadable" if exposed is None else f"{len(exposed)} row(s)",
            )
        else:
            report.group_verifications[candidate.user.plex_account_id] = candidate.record
            logger.info("trim: {} -{} labels, verified", candidate.user.username, len(entry["removed"]))
    if leaked:
        _undo_trims(ctx, leaked, report, owned)
    return not unconfirmed, bool(leaked)


def _trim(
    ctx: EngineContext,
    candidates: list[_Candidate],
    row_groups: Mapping[str, Sequence[frozenset[str]]],
    owned: Mapping[str, OwnedRow],
    report: RunReport,
) -> bool:
    """Drop the person labels that group excludes already hide, from accounts verified in an EARLIER run, then
    look as each of them for a leak. One account goes first as the canary: it is trimmed, flushed and checked
    before any other is touched, and a leak there stops the rest. Returns False when any leak was seen."""
    verified = [c for c in candidates if ctx.group_verified.get(c.user.plex_account_id) == c.record]
    planned = _plan_trims(verified, row_groups, report)
    if ctx.config.dry_run:
        _apply_trims(ctx, planned, row_groups, owned, report)
        return True
    canary, rest = planned[:1], planned[1:]
    flushed, leaked = _apply_trims(ctx, canary, row_groups, owned, report)
    if leaked or not flushed:
        reason = "canary_leaked" if leaked else "canary_unflushed"
        for candidate, _written, _removed in rest:
            report.trim_skipped[candidate.user.username] = reason
        return False
    if canary and canary[0][0].user.plex_account_id not in report.filter_trims:
        # Nothing was written, so nothing was checked: the rest would go without a canary.
        failed = report.trim_skipped.get(canary[0][0].user.username) == "write_failed"
        for candidate, _written, _removed in rest:
            report.trim_skipped[candidate.user.username] = "canary_write_failed" if failed else "canary_skipped"
        return True
    if rest:
        rest_flushed, leaked = _apply_trims(ctx, rest, row_groups, owned, report)
        flushed = flushed and rest_flushed
    return flushed and not leaked


def verify_and_trim(
    ctx: EngineContext,
    audience: Sequence[UserProfile],
    roster: Mapping[int, PlexTvUser],
    owned: Mapping[str, OwnedRow],
    row_groups: Mapping[str, Sequence[frozenset[str]]],
    report: RunReport,
) -> bool:
    """The step after a run's merge and flush: verify accounts that have no record, then trim the ones whose
    record is from an earlier run. Returns False when a trim leaked, which blocks promotion.

    `roster` is read fresh after the merge. A dry run records the plan and writes nothing. May raise: the caller
    (`pipeline._trim_phase`) must not let that end the run.
    """
    report.trim_ran = True
    candidates = _candidates(ctx, audience, roster, report)
    _verify(ctx, candidates, report)
    return _trim(ctx, candidates, row_groups, owned, report)
