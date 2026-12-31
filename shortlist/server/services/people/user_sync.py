"""Roster reconciliation: pull shared + Home users — and the owner — from plex.tv into `users`.

It lives outside ``api/`` because the nightly job runs it unattended. There is no HTTP in any of it:
it takes ``app.state``, reads plex.tv and Tautulli, and writes users.

The follow-up Plex work lives here too, because it is decided by what the sync found: rows come down
for anyone who left the share, share filters are written for accounts that are new or back on it, and
titles are re-rendered for anyone whose display name drifted.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from loguru import logger
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plextv import PlexTvClient, PlexTvUser, can_have_rows
from shortlist.engine.clients.tautulli import TautulliClient
from shortlist.engine.models import UserType
from shortlist.engine.rows import placeholders
from shortlist.server.db.adapters import unique_slug
from shortlist.server.db.models import DEFAULT_SLUG, User
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.people import names
from shortlist.server.services.people.new_person import add_new_person
from shortlist.server.services.setup.linked_server import linked_server
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.setup.probe import plextv_account
from shortlist.server.settings_store import SettingsStore


class PlexNotConnected(Exception):
    """The roster cannot be read: setup is unfinished or the Plex token is gone."""


def _refusal_event(session: Session, half: str, slugs: list[str], population: int) -> None:
    """Record a departure sweep declining to act on what looks like a truncated plex.tv read.

    Recorded rather than silently dropped, so a genuine mass removal is still visible to the owner
    (plex-safety rule 10). ``half`` says WHICH decision was declined — "mark" (badge them gone) or
    "disable" (take their rows down); they are guarded independently, so a run can refuse one and
    perform the other, and an event that did not say which would be unreadable.
    """
    add_audit(session, "user.departed.refused", "error", half=half, users=slugs, population=population)


async def remove_users_rows(state: Any, user_slugs: list[str]) -> None:
    """Queue the removal of ALL of every just-disabled user's Shortlist collections (their whole label).

    A durable job rather than inline work: if Plex is down at the moment of disabling, nothing else retries it,
    because no run revisits a disabled user, and their rows would stay on Plex indefinitely. Removal only, so it
    is gate-exempt (it can only make the server more private).

    Deleting their collections is only half of "disabled". The other half is their OWN share filter: with
    `privacy.hide_shared_from_disabled`, an opted-out account must stop seeing even the PUBLIC shared rows, and
    only a filter write does that. The caller queues that pass AFTER this, so one FIFO queue runs every cleanup
    first and the excludes are computed once, from what is actually left.

    Args:
        state: The app state (sessions).
        user_slugs: The slugs whose collections must come down. Empty is a no-op.
    """
    for slug in user_slugs:
        jobs.enqueue(state.sessions, "user.cleanup", {"slug": slug})


async def rename_after_nickname(state: Any, was_called: dict[str, str]) -> str | None:
    """Re-render every per-person row's titles so a name change lands on Plex now, not next run.

    Reuses the row-rename reconcile with each row's UNCHANGED template. What moved is not the template
    but what `{user}` renders to, so `was_called` ({user slug -> the PREVIOUS name in their titles}) is how
    the collection already on Plex is recognised: rendering the CURRENT name on both sides would match
    nothing, leave the old-titled collection in place, and let the next run build a second one beside
    it. Best-effort and privacy-neutral — titles move, the label (and every filter excluding it) doesn't.

    Args:
        state: The app state.
        was_called: {user slug -> the name their collections are still titled with}.

    Returns:
        The failures asking again may cure (see `RenameResult.passing_error`), or None. They are returned
        rather than raised so a roster sync still handles the people who left or joined.

    The caller holds the Plex writer lock.
    """
    from shortlist.server.db.models import Collection
    from shortlist.server.services.rows.collection_reconcile import run_row_rename_from_plex
    from shortlist.server.services.rows.title_clashes import row_template

    if not was_called:
        return None
    with state.sessions() as session:
        # `row_template`, not `c.name_template`: the DEFAULT row deliberately has no per-collection
        # template — its title IS the global `row.name_template`. Reading the column left it blank, so
        # the `{user}` test below always failed and a nickname change never touched the one row nearly
        # every server actually has.
        rows = [
            (c.slug, row_template(session, c.slug, state.secrets))
            for c in session.query(Collection).filter_by(enabled=True, build="per_person").all()
        ]
        # A person's own name for the default row may mention them when the row's does not.
        overridden = any(
            placeholders.USER in ((user.prefs or {}).get("row_name_tpl") or "") for user in session.query(User)
        )
    passing: list[str] = []
    for slug, template in rows:
        if placeholders.USER not in (template or "") and not (overridden and slug == DEFAULT_SLUG):
            continue  # this row's title doesn't mention them, so a name change can't have moved it
        result = await run_row_rename_from_plex(
            state,
            slug=slug,
            build="per_person",
            new_template=template,
            old_template=template,
            scope="user.nickname",
            old_display_names=was_called,
        )
        if result.passing_error:
            passing.append(result.passing_error)
    return "; ".join(passing) or None


def _row_names_drifted(session: Session, before: dict[int, str], choice: str) -> dict[str, str]:
    """{slug -> their PREVIOUS row name} for every EXISTING user whose `{user}` name just changed.

    The previous name, not merely the fact that one changed: it is what their collections on Plex are
    still titled with, and therefore the only way to find them. New users are excluded deliberately —
    they have no rows on Plex yet, so there is nothing to rename and no reason to make a sync do Plex I/O.
    """
    return {
        user.slug: before[user.id]
        for user in session.query(User)
        if user.id in before and names.name_for(user, choice) != before[user.id]
    }


def _sync_owner(
    session: Session,
    account: dict | None,
    owner_account_id: int | None,
    friendly_names: dict[int, str] | None = None,
) -> str | None:
    """Add (or refresh) the server owner as a user. Returns "added", "updated", or None if skipped.

    plex.tv's `/api/users` lists everyone the server is shared WITH and never the account that owns
    it, so without this the person running Shortlist can never get a row of their own — the whole app
    is unusable for a one-person server. The owner is stored like any other user (history, labels and
    delivery all key off `plex_account_id`); `user_type="owner"` marks the one account Plex cannot
    restrict, which `sync_user_restrictions` skips and the UI badges.

    New rows land disabled like everyone else, so an existing install gains a user to switch on
    rather than a row that appears on the owner's Home unannounced.
    """
    if account is None or owner_account_id is None:
        return None
    if int(account.get("id") or 0) != owner_account_id:
        # The stored Plex token no longer belongs to the owner this instance was claimed by. Building
        # a row from THIS account's history and labelling it as the owner's would hand one person
        # another's picks, so skip — loudly, because it also means the token needs re-linking.
        logger.warning(
            "plex.tv token belongs to account {} but this server's owner is {} — owner not synced",
            account.get("id"),
            owner_account_id,
        )
        return None
    # `username`, never `title`: store the owner's plex.tv username ("home_admin"), not their display
    # title ("Home_Admin"), to match how every other account is keyed on the roster.
    username = account.get("username") or account.get("title") or "owner"
    # The owner is in Tautulli like anyone else, so their `{user}` row should honour the name set
    # there rather than falling straight through to their Plex username.
    friendly = (friendly_names or {}).get(owner_account_id, "")
    # Re-linking Plex under a different admin leaves the PREVIOUS owner marked `owner` forever, and
    # that type is the one `sync_user_restrictions` skips — so an account that is no longer the owner
    # must lose the badge, or it keeps its "never restricted" exemption on a server it merely shares.
    # SHARED is the safe landing type (it is simply "restrictable"). Anyone still on the share was
    # already re-typed by the roster loop, which commits before this runs and queues their filter pass, so
    # what is left here is an account that can no longer see this server.
    for stale in session.query(User).filter(
        User.user_type == UserType.OWNER.value, User.plex_account_id != owner_account_id
    ):
        logger.warning("{} is no longer this server's owner — demoting to a shared user", stale.username)
        stale.user_type = UserType.SHARED.value
    user = session.query(User).filter_by(plex_account_id=owner_account_id).one_or_none()
    if user is None:
        session.add(
            User(
                plex_account_id=owner_account_id,
                username=username,
                slug=unique_slug(session, username),
                avatar_url=account.get("thumb") or "",
                friendly_name=friendly,
                user_type=UserType.OWNER.value,
            )
        )
        return "added"
    user.username = username
    user.avatar_url = account.get("thumb") or ""
    user.friendly_name = friendly or user.friendly_name
    user.user_type = UserType.OWNER.value  # a pre-existing row for this account was never really "shared"
    # Plex has no share filters for the owner, so "leave their sharing alone" stops meaning anything
    # the moment an account becomes one. Cleared here as well as refused in `patch_user`, or an
    # account that carried the flag before an owner transfer keeps badging the owner for a state
    # that cannot exist.
    user.manage_sharing = True
    # Nothing else can: the owner is in neither the roster loop nor the departure sweep.
    _mark_present(user)
    return "updated"


@dataclass
class _RosterChanges:
    """What the people sync saved, and what that leaves owed to Plex."""

    added: int = 0
    updated: int = 0
    total: int = 0
    #: Usernames whose share filter nobody has been writing: new, back after leaving, or the server's previous
    #: owner. Until a pass writes it they can see every private row made in the meantime.
    refilter: list[str] = field(default_factory=list)
    #: Slugs of the enabled users who left the share, now switched off and owed a cleanup.
    departed: list[str] = field(default_factory=list)
    #: {slug -> previous row name} for everyone whose `{user}` name moved.
    renamed: dict[str, str] = field(default_factory=dict)


def _mark_present(user: User) -> None:
    """This account is on the server now, so it has neither left nor is it filed away."""
    # Re-DERIVED every sync, never latched: plex.tv lists them (or they own the server). A re-invite, a
    # re-link back, or a roster blip that slipped past the sweep's guards therefore heals itself instead of
    # leaving a permanent "gone" badge on a present account.
    user.departed_at = None
    # `removed_at` too. It is the owner's INTENT, so it is not re-derived lightly — but the intent was "file
    # away someone who is gone", and they are not gone. Left latched, a re-invited person is absent from
    # `/api/users` for ever with no field able to restore them: the list filters on it, and DELETE 409s because
    # they are no longer departed.
    user.removed_at = None


def _save_roster(
    session: Session,
    users: dict[int, User],
    roster: list[PlexTvUser],
    friendly_names: dict[int, str],
    profiles_known: set[int],
    progress: Callable[[int], None],
    changes: _RosterChanges,
) -> None:
    """Add or refresh every account plex.tv lists, recording who needs their share filter written.

    ``users`` is every saved account by ``plex_account_id``; an account added here is put into it.
    """
    for i, r in enumerate(roster, start=1):
        user = users.get(r.id)
        if user is None:
            users[r.id] = add_new_person(
                session,
                plex_account_id=r.id,
                username=r.username,
                can_have_rows=can_have_rows(r, profile_known=r.id in profiles_known),
                avatar_url=r.avatar_url,
                user_type=r.user_type.value,
                restricted=r.restricted,
                restriction_profile=r.restriction_profile,
                friendly_name=friendly_names.get(r.id, ""),
            )
            changes.added += 1
            changes.refilter.append(r.username)
        else:
            # Read before the fields below overwrite what says so. While off the roster nothing wrote their
            # filter, and while typed `owner` nothing was allowed to (rule 5).
            if user.departed_at or user.removed_at or user.user_type == UserType.OWNER.value:
                changes.refilter.append(r.username)
            user.username = r.username
            user.avatar_url = r.avatar_url
            user.user_type = r.user_type.value
            user.restricted = r.restricted
            # Only when we actually found out — an account outside `profiles_known` keeps what it had.
            if r.id in profiles_known:
                user.restriction_profile = r.restriction_profile
            # Refreshed every sync so a rename in Tautulli follows through — but `nickname`
            # (the owner's own choice) is never touched, so an override always survives.
            user.friendly_name = friendly_names.get(r.id, user.friendly_name)
            _mark_present(user)
            changes.updated += 1
        progress(i)


def _sweep_departed(session: Session, roster: list[PlexTvUser], owner_account_id: int | None) -> list[str]:
    """Mark and switch off whoever is no longer on the share. Returns the slugs whose rows must come down."""
    # Anyone Shortlist knows who is NO LONGER on the share has lost access to the server, so their
    # rows must come down. Left enabled, every run would try their
    # dead share token and fail, and their collection would sit promoted to Shared Home indefinitely
    # with no user left to see it. Turning them OFF (rather than deleting the row) reuses the whole
    # tested disable path — remove their collections, then write the filters — and keeps their
    # history, so if they come back the owner switches them on again.
    #
    # Bounded twice over, because this runs UNATTENDED on the daily user sync and its follow-up
    # DELETES collections. "plex.tv returned nothing" is indistinguishable from "nobody shares this
    # server any more", and a truncated read is indistinguishable from a mass departure — so an
    # incomplete picture must do nothing rather than guess, the same way `converge_phase` gates
    # orphan deletion on a non-empty user list.
    on_roster = {r.id for r in roster} | ({owner_account_id} if owner_account_id else set())
    # Everyone the Users list can still show. Being switched off does not make somebody present,
    # so comparing only ENABLED accounts against the roster would leave a user who was
    # already off when they left Plex stuck twice over: nothing would explain why their row is
    # blank, and Remove refuses anyone not marked departed (409), so they could not be filed away
    # either.
    #
    # Marking creates and promotes nothing. It does make their stale `label!=shortlist_<slug>`
    # exclude eligible for pruning from other accounts' filters on the next privacy pass
    # (`context_builder` reads `departed_at` into `ctx.departed_slugs`, which `privacy`'s
    # `dead_private` gates on), under that prune's own two independent server reads. That is the
    # POINT of the flag rather than a side effect: it is what stops a filter string growing for ever.
    #
    # `owner` is excluded BY TYPE, not left to `on_roster`. plex.tv's `/api/users` never returns
    # the account that owns the server, so an owner row is off-roster by construction and would
    # read as a departure any sync where `owner_account_id` came back empty.
    known = session.query(User).filter(User.removed_at.is_(None), User.user_type != UserType.OWNER.value).all()
    gone = [u for u in known if u.plex_account_id not in on_roster] if roster else []
    enabled = session.query(User).filter(User.enabled, User.removed_at.is_(None)).all()
    # Removed by the owner yet still switched on: an older bulk enable could do that. The departure is already
    # confirmed, so the partial-read guard below does not apply to them.
    stranded = session.query(User).filter(User.enabled, User.removed_at.is_not(None)).all() if roster else []
    stranded = [u for u in stranded if u.plex_account_id not in on_roster]
    # The two halves, decided SEPARATELY. Folded into one `or`-ed guard, the marking ratio could
    # veto the destructive half — the one that actually matters, because a genuinely departed
    # account left enabled keeps every run trying their dead share token while their collection
    # sits promoted to Shared Home. That is the exact condition this sweep exists to end.
    to_mark = [u for u in gone if u.departed_at is None]
    to_disable = [u for u in gone if u.enabled]
    # Marking measures a RATE, against what we currently believe is present. `gone` is a STOCK: an
    # account marked on an earlier sync stays in `known` until the owner removes it, so it never
    # leaves `gone` — measuring that against `known` climbs for ever and would eventually refuse
    # every sweep on a server that merely has old departures nobody filed away.
    believed_present = [u for u in known if u.departed_at is None]
    if not roster:
        logger.info("plex.tv listed no shared users — skipping the departure sweep rather than disabling everyone")
    else:
        # One person leaving the share is routine and acts immediately. HALF of them leaving at once
        # is not a thing that happens — it is a partial read — and acting on it would switch off a
        # whole server's worth of people, each needing a manual re-enable and a full LLM rebuild.
        # Reported as a notification rather than silently dropped, so a genuine mass removal is
        # still visible and the owner can do it by hand.
        if len(to_mark) > 1 and len(to_mark) * 2 >= len(believed_present):
            logger.error(
                "plex.tv stopped listing {} of the {} accounts we believed were on this server — not "
                "marking them gone, because that looks like a partial read. If it is real, press "
                "Remove on each of them.",
                len(to_mark),
                len(believed_present),
            )
            _refusal_event(session, "mark", [u.slug for u in to_mark], len(believed_present))
            to_mark = []
        # Unchanged by the split, and still measured against the ENABLED population: widening its
        # denominator to everyone would let a partial read through on a server whose accounts are
        # mostly switched off.
        if len(to_disable) > 1 and len(to_disable) * 2 >= len(enabled):
            logger.error(
                "plex.tv says {} of {} enabled users left the share — refusing to take their rows "
                "down on what looks like a partial read. Disable them by hand if it is real.",
                len(to_disable),
                len(enabled),
            )
            _refusal_event(session, "disable", [u.slug for u in to_disable], len(enabled))
            to_disable = []
    to_disable += stranded
    departed = [u.slug for u in to_disable]
    for user in to_disable:
        logger.warning("{} no longer shares this server — turning them off and removing their rows", user.username)
        user.enabled = False
    for user in to_mark:
        logger.info("{} is no longer on this Plex server — marking them gone", user.username)
        # Recorded as a DEPARTURE, not just an off switch. `enabled=0` is also what the owner sets
        # by hand, and the Users list cannot explain a row it cannot tell apart — nor prompt for
        # the clean-up that a departure, unlike a manual toggle, leaves behind. Stamped at the
        # FIRST sync that missed them; `to_mark` excludes anyone already stamped, so "gone since"
        # keeps the date it happened instead of re-reading as today every night.
        user.departed_at = datetime.now(UTC)
    # Either half earns an audit row on its own. Gated on the mark alone, a sync that deleted the
    # collections of an already-marked account the owner had re-enabled by hand wrote nothing at
    # all, leaving "what changed on whose share" answerable only from the jobs ledger (rule 10).
    if to_mark or departed:
        add_audit(session, "user.departed", "warning", users=[u.slug for u in to_mark], rows_removed=departed)
    return departed


def _save_users(
    sessions: sessionmaker[Session],
    roster: list[PlexTvUser],
    owner_account: dict | None,
    owner_account_id: int | None,
    friendly_names: dict[int, str],
    profiles_known: set[int],
    emit: Callable[[str, dict], None],
) -> _RosterChanges:
    """The database half of the sync: the roster and departures in one transaction, then the owner in another.

    Blocking, so the caller runs it in an executor: it can wait on the SQLite write lock, and progress published
    from the event loop's own thread would all arrive after the save.
    """
    changes = _RosterChanges()
    total = len(roster) + 1  # + the owner's own transaction below

    def progress(done: int) -> None:
        emit("sync.progress", {"phase": "save", "done": done, "total": total})

    progress(0)
    with sessions() as session:
        users = {u.plex_account_id: u for u in session.query(User)}
        choice = names.row_choice(session)
        before = {u.id: names.name_for(u, choice) for u in users.values()}
        _save_roster(session, users, roster, friendly_names, profiles_known, progress, changes)
        # A Tautulli rename changes what `{user}` renders to, exactly like a nickname edit — and the
        # rows already on Plex still carry the old title. Without the same reconcile `patch_user`
        # does, a multi-row user keeps the stale copy alongside the new one forever: `remove_row`
        # matches by rendered title, so no sweep ever collects it.
        changes.renamed = _row_names_drifted(session, before, choice)
        changes.departed = _sweep_departed(session, roster, owner_account_id)
        session.commit()

    # The owner gets their OWN transaction, deliberately. The roster above is the point of this
    # endpoint and is now safely committed; anything the owner upsert hits — a plex.tv payload that
    # isn't shaped how we expect, a slug collision — must not roll back everybody else's update.
    with sessions() as session:
        try:
            owner = _sync_owner(session, owner_account, owner_account_id, friendly_names)
            session.commit()
        except Exception as e:
            # redact: a plex.tv/DB error can carry a tokened URL (rule 9), like every other handler here.
            logger.warning("could not sync the server owner ({}: {})", type(e).__name__, redact(str(e)))
            owner = None
    if owner == "added":
        changes.added += 1
        changes.refilter.append("the server owner")
    elif owner == "updated":
        changes.updated += 1
    changes.total = len(roster) + (1 if owner else 0)
    progress(total)
    with sessions() as session:  # the owner's own name can drift on the same sync
        changes.renamed.update(_row_names_drifted(session, before, choice))
    return changes


async def sync_users_from_state(state: Any) -> dict:
    """The roster sync itself, taking `app.state` rather than a Request.

    Takes `app.state` so the scheduled sync can run it as a durable job, with no `Request` to hand.

    Streams ``sync.progress``/``sync.finished`` (``kind="users"``) over the SSE bus so the Jobs page
    can show a live bar: an indeterminate ``fetch`` phase for the one opaque plex.tv round-trip, then
    a determinate ``save`` bar over the roster upsert.

    Args:
        state: The app state (sessions, secrets, bus, client id).

    Returns:
        ``{"added": n, "updated": n, "total": n}``.

    Raises:
        PlexNotConnected: there is no Plex token or server yet.
    """
    bus = state.bus
    loop = asyncio.get_running_loop()

    def emit(event: str, data: dict) -> None:
        # Also called from the executor thread, so hop back to the loop rather than publishing directly.
        loop.call_soon_threadsafe(bus.publish, event, {"kind": "users", **data})

    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        token = store.get("plex.token")
        server = linked_server(session)
    if not token or server is None:
        raise PlexNotConnected("Plex is not connected yet")
    machine_id = server.machine_id
    owner_account_id = server.owner_account_id
    client_id = state.client_id
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        tautulli_url, tautulli_key = store.get("tautulli.url"), store.get("tautulli.apikey")

    def fetch() -> tuple[list, dict | None, dict[int, str], set[int]]:
        # machine_id comes from the server table — no PMS round-trip needed to talk to plex.tv.
        plextv = PlexTvClient(token, machine_id)
        users = plextv.list_users()
        # Which accounts the `/api/home/users` read actually covered. A blip there leaves every
        # `restriction_profile` blank, and blindly saving that WIPES correct values for everyone:
        # the UI badge disappears and rows get built for parental-controlled kids until the next
        # sync heals it. Absent from this set means "unknown", not "no profile".
        profiled_known = {u.id for u in users if plextv.home_profile_known(u.id)}
        try:
            account = plextv_account(token, client_id)
        except Exception as e:
            # The owner is a bonus here; the shared users we already fetched are the point. Failing
            # the whole sync over it would leave the roster stale for everybody.
            log_failure("could not read the owner account from plex.tv", e, "WARNING")
            account = None
        friendly: dict[int, str] = {}
        if tautulli_url:
            try:
                friendly = TautulliClient(tautulli_url, tautulli_key or "").friendly_names()
            except Exception as e:
                # Nicer row titles are a bonus too — never fail a roster sync for them.
                log_failure("could not read friendly names from Tautulli", e, "WARNING")
        return users, account, friendly, profiled_known

    emit("sync.progress", {"phase": "fetch"})  # indeterminate: one opaque plex.tv + Tautulli round-trip
    remote, owner_account, friendly_names, profiles_known = await loop.run_in_executor(None, fetch)
    # if plex.tv ever does list the owner, `_sync_owner` is the one that writes them — not both
    roster = [r for r in remote if r.id != owner_account_id]
    changes = await loop.run_in_executor(
        None,
        _save_users,
        state.sessions,
        roster,
        owner_account,
        owner_account_id,
        friendly_names,
        profiles_known,
        emit,
    )
    # Inside the `sync.users` job, which holds the Plex writer lock for the whole pass. A failed rename is
    # audited where it happens; the people who left or joined are handled whatever it did.
    await rename_after_nickname(state, changes.renamed)
    # Everyone who lost access: rows off Plex, then filters. The cleanups are queued first so the one pass
    # below computes the filters after every collection change.
    await remove_users_rows(state, changes.departed)
    reasons = []
    if len(changes.departed) == 1:
        reasons.append(f"'{changes.departed[0]}' was turned off")
    elif changes.departed:
        reasons.append(f"{len(changes.departed)} people were turned off")
    if changes.refilter:
        await _hide_existing_rows_from_new_accounts(state, len(changes.refilter), reasons)
    elif reasons:
        await jobs.queue_privacy_sync(state, reasons[0])
    result = {"added": changes.added, "updated": changes.updated, "total": changes.total}
    emit("sync.finished", {"ok": True, **result})
    return result


async def _hide_existing_rows_from_new_accounts(state: Any, accounts: int, also: list[str]) -> None:
    """Write share filters at once for accounts whose filter nobody has been writing.

    A new account, one that came back and a previous owner lack the `label!=` excludes for rows made in the
    meantime, and those rows are already on shared Home, so until a pass writes their filter they can see other
    people's private rows. The scheduled privacy sync would close that too, but only at its next run.

    Queued as a `privacy.sync` job rather than run inline: the queue holds the Plex writer lock, defers to a run
    in progress and retries, so two passes never merge the same accounts' filters from separate roster reads.

    Args:
        state: The app state.
        accounts: How many accounts need their filter written.
        also: Anything else this one pass covers, for its reason on the Jobs page.
    """
    what = "1 account" if accounts == 1 else f"{accounts} accounts"
    await jobs.queue_privacy_sync(state, " and ".join([*also, f"{what} joined or came back"]))
