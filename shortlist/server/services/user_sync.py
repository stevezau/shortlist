"""Roster reconciliation: pull shared + Home users — and the owner — from plex.tv into `users`.

Lifted out of ``api/users.py``. It was the only thing anywhere outside ``api/`` importing FROM
``api/`` (``services/jobs.py`` reached in for ``sync_users_from_state``), so the layering ran
backwards for the one piece of roster logic that runs UNATTENDED on the nightly job. There is no HTTP
in any of it — it takes ``app.state``, reads plex.tv and Tautulli, and writes users.

The follow-up Plex work lives here too, because it is decided by what the sync found: rows come down
for anyone who left the share, share filters are written for accounts we have never seen before, and
titles are re-rendered for anyone whose display name drifted.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from loguru import logger
from sqlalchemy.orm import Session

from shortlist.engine import placeholders
from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plextv import PlexTvClient
from shortlist.engine.clients.tautulli import TautulliClient
from shortlist.engine.models import UserType
from shortlist.server.db.adapters import unique_slug
from shortlist.server.db.models import Event, Server, User
from shortlist.server.services import jobs
from shortlist.server.services.setup_probe import plextv_account
from shortlist.server.settings_store import SettingsStore


def _refusal_event(session: Session, half: str, slugs: list[str], population: int) -> None:
    """Record a departure sweep declining to act on what looks like a truncated plex.tv read.

    Recorded rather than silently dropped, so a genuine mass removal is still visible to the owner
    (plex-safety rule 10). ``half`` says WHICH decision was declined — "mark" (badge them gone) or
    "disable" (take their rows down); they are guarded independently, so a run can refuse one and
    perform the other, and an event that did not say which would be unreadable.
    """
    session.add(
        Event(
            scope="user.departed.refused",
            level="error",
            message={"half": half, "users": slugs, "population": population, "at": datetime.now(UTC).isoformat()},
        )
    )


async def remove_users_rows(state: Any, user_slugs: list[str]) -> None:
    """Remove ALL of every just-disabled user's Shortlist collections (their whole label).

    Queued as a durable job rather than done inline. This path used to be fire-and-forget: if Plex
    was down at the moment of disabling, the removal was lost and NOTHING ever retried it, because
    no run revisits a disabled user — so their rows stayed on Plex indefinitely. As a job it is
    retried with backoff, survives a container restart, and raises a notification if it finally
    gives up. Removal only, so still gate-exempt (it can only make the server more private).

    Deleting their collections is only half of "disabled". The other half is their OWN share filter:
    with `privacy.hide_shared_from_disabled`, an opted-out account must stop seeing even the PUBLIC
    shared rows, and only a filter write does that. Without the second job, disabling someone removed
    their row from everyone else's Home and left every shared row on theirs.

    Everything is queued before anything drains, so it runs in that order out of one FIFO queue:
    every cleanup deletes its collections, then ONE privacy pass computes excludes from what is
    actually left. Taking the whole list at once is what keeps "disable all" to a single pass rather
    than one full share-filter sweep per user.

    Args:
        state: The app state (sessions, bus, run service).
        user_slugs: The slugs whose collections must come down. Empty is a no-op.
    """
    if not user_slugs:
        return
    for slug in user_slugs:
        jobs.enqueue(state.sessions, "user.cleanup", {"slug": slug})
    # Drains straight away so the operator sees it happen now — the queue is the SAFETY NET, not a
    # delay. If this attempt fails (Plex down, container killed mid-write) the jobs are still there
    # and the worker retries them; before, that work was simply lost.
    reason = (
        f"'{user_slugs[0]}' was turned off" if len(user_slugs) == 1 else f"{len(user_slugs)} people were turned off"
    )
    await jobs.queue_privacy_sync(state, reason)


async def rename_after_nickname(state: Any, was_called: dict[str, str], *, holds_writer_lock: bool = False) -> None:
    """Re-render every per-person row's titles so a name change lands on Plex now, not next run.

    Reuses the row-rename reconcile with each row's UNCHANGED template. What moved is not the template
    but what `{user}` renders to, so `was_called` ({user slug -> their PREVIOUS display name}) is how
    the collection already on Plex is recognised: rendering the CURRENT name on both sides would match
    nothing, leave the old-titled collection in place, and let the next run build a second one beside
    it. Best-effort and privacy-neutral — titles move, the label (and every filter excluding it) doesn't.

    Args:
        state: The app state.
        was_called: {user slug -> the display name their collections are still titled with}.
    """
    from shortlist.server.db.models import Collection
    from shortlist.server.services.collection_reconcile import row_template, run_row_rename_from_plex

    if not was_called:
        return
    with state.sessions() as session:
        # `row_template`, not `c.name_template`: the DEFAULT row deliberately has no per-collection
        # template — its title IS the global `row.name_template`. Reading the column left it blank, so
        # the `{user}` test below always failed and a nickname change never touched the one row nearly
        # every server actually has.
        rows = [
            (c.slug, row_template(session, c.slug, state.secrets))
            for c in session.query(Collection).filter_by(enabled=True, build="per_person").all()
        ]
    for slug, template in rows:
        if placeholders.USER not in (template or ""):
            continue  # this row's title doesn't mention them, so a name change can't have moved it
        await run_row_rename_from_plex(
            state,
            slug=slug,
            new_template=template,
            old_template=template,
            scope="user.nickname",
            old_display_names=was_called,
            holds_writer_lock=holds_writer_lock,
        )


def _display_names_drifted(session: Session, before: dict[int, str]) -> dict[str, str]:
    """{slug -> their PREVIOUS display name} for every EXISTING user whose `{user}` name just changed.

    The previous name, not merely the fact that one changed: it is what their collections on Plex are
    still titled with, and therefore the only way to find them. New users are excluded deliberately —
    they have no rows on Plex yet, so there is nothing to rename and no reason to make a sync do Plex I/O.
    """
    return {
        user.slug: before[user.id]
        for user in session.query(User)
        if user.id in before and user.display_name != before[user.id]
    }


def _sync_owner(
    session: Session,
    account: dict | None,
    owner_account_id: int | None,
    friendly_names: dict[int, str] | None = None,
    demoted: list[str] | None = None,
) -> str | None:
    """Add (or refresh) the server owner as a user. Returns "added", "updated", or None if skipped.

    ``demoted`` collects the usernames of accounts that LOST the owner badge. That is a privacy event,
    not a cosmetic one: an owner is never restricted (rule 5), so while typed owner an account has no
    `label!=` excludes at all. The moment it becomes a shared user it needs the full set, and nothing
    else would notice — the caller queues a share-filter pass when this list is non-empty.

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
    # SHARED is the safe landing type (it is simply "restrictable"); anyone still on the share was
    # already re-typed correctly by the roster loop, which commits before this runs.
    for stale in session.query(User).filter(
        User.user_type == UserType.OWNER.value, User.plex_account_id != owner_account_id
    ):
        logger.warning("{} is no longer this server's owner — demoting to a shared user", stale.username)
        stale.user_type = UserType.SHARED.value
        if demoted is not None:
            demoted.append(stale.username)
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
    return "updated"


async def sync_users_from_state(state: Any) -> dict:
    """The roster sync itself, taking `app.state` rather than a Request.

    Split out so the scheduled sync can run as a durable JOB. It used to build a fake `Request` just
    to hand this function something to read `app.state` off — which meant the only caller that runs
    unattended was also the one going through the most contrived path.

    Streams ``sync.progress``/``sync.finished`` (``kind="users"``) over the SSE bus so the Jobs page
    can show a live bar: an indeterminate ``fetch`` phase for the one opaque plex.tv round-trip, then
    a determinate ``save`` bar over the roster upsert.

    Args:
        state: The app state (sessions, secrets, bus, client id).

    Returns:
        ``{"added": n, "updated": n, "total": n}``.

    Raises:
        HTTPException: 409 when Plex is not connected yet — this is also reached from
            ``POST /users/sync``, so the refusal stays an HTTP-shaped one.
    """
    bus = state.bus

    def emit(event: str, data: dict) -> None:
        # This handler runs on the event loop, so publish directly — no thread hop needed.
        bus.publish(event, {"kind": "users", **data})

    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        token = store.get("plex.token")
        server = session.query(Server).first()
    if not token or server is None:
        raise HTTPException(status_code=409, detail="Plex is not connected yet")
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
            logger.warning("could not read the owner account from plex.tv ({})", type(e).__name__)
            account = None
        friendly: dict[int, str] = {}
        if tautulli_url:
            try:
                friendly = TautulliClient(tautulli_url, tautulli_key or "").friendly_names()
            except Exception as e:
                # Nicer row titles are a bonus too — never fail a roster sync for them.
                logger.warning("could not read friendly names from Tautulli ({})", type(e).__name__)
        return users, account, friendly, profiled_known

    emit("sync.progress", {"phase": "fetch"})  # indeterminate: one opaque plex.tv + Tautulli round-trip
    remote, owner_account, friendly_names, profiles_known = await asyncio.get_running_loop().run_in_executor(
        None, fetch
    )
    added = updated = 0
    # if plex.tv ever does list the owner, `_sync_owner` is the one that writes them — not both
    roster = [r for r in remote if r.id != owner_account_id]
    total = len(roster) + 1  # + the owner's own transaction below
    emit("sync.progress", {"phase": "save", "done": 0, "total": total})
    with state.sessions() as session:
        before = {u.id: u.nickname or u.friendly_name or u.username for u in session.query(User)}
        for i, r in enumerate(roster, start=1):
            user = session.query(User).filter_by(plex_account_id=r.id).one_or_none()
            if user is None:
                session.add(
                    User(
                        plex_account_id=r.id,
                        username=r.username,
                        slug=unique_slug(session, r.username),
                        avatar_url=r.avatar_url,
                        user_type=r.user_type.value,
                        restricted=r.restricted,
                        restriction_profile=r.restriction_profile,
                        friendly_name=friendly_names.get(r.id, ""),
                    )
                )
                added += 1
            else:
                user.username = r.username
                user.avatar_url = r.avatar_url
                user.user_type = r.user_type.value
                user.restricted = r.restricted
                # Only when we actually found out — see `profiled_known` above.
                if r.id in profiles_known:
                    user.restriction_profile = r.restriction_profile
                # Refreshed every sync so a rename in Tautulli follows through — but `nickname`
                # (the owner's own choice) is never touched, so an override always survives.
                user.friendly_name = friendly_names.get(r.id, user.friendly_name)
                # Re-DERIVED every sync, never latched: plex.tv lists them, so they have not left.
                # A re-invite (or a roster blip that slipped past the guards below) therefore heals
                # itself here instead of leaving a permanent "gone" badge on a present account.
                user.departed_at = None
                # `removed_at` too. It is the owner's INTENT, so it is not re-derived lightly — but the
                # intent was "file away someone who is gone", and they are not gone. Left latched, a
                # re-invited person is absent from `/api/users` for ever with no field able to restore
                # them: the list filters on it, and DELETE now 409s because they are no longer departed.
                user.removed_at = None
                updated += 1
            emit("sync.progress", {"phase": "save", "done": i, "total": total})
        # A Tautulli rename changes what `{user}` renders to, exactly like a nickname edit — and the
        # rows already on Plex still carry the old title. Without the same reconcile `patch_user`
        # does, a multi-row user keeps the stale copy alongside the new one forever: `remove_row`
        # matches by rendered title, so no sweep ever collects it.
        display_changed = _display_names_drifted(session, before)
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
        enabled = session.query(User).filter(User.enabled).all()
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
            session.add(
                Event(
                    scope="user.departed",
                    level="warning",
                    message={
                        "users": [u.slug for u in to_mark],
                        "rows_removed": departed,
                        "at": datetime.now(UTC).isoformat(),
                    },
                )
            )
        session.commit()

    # The owner gets their OWN transaction, deliberately. The roster above is the point of this
    # endpoint and is now safely committed; anything the owner upsert hits — a plex.tv payload that
    # isn't shaped how we expect, a slug collision — must not roll back everybody else's update.
    ex_owners: list[str] = []
    with state.sessions() as session:
        try:
            owner = _sync_owner(session, owner_account, owner_account_id, friendly_names, demoted=ex_owners)
            session.commit()
        except Exception as e:
            # redact: a plex.tv/DB error can carry a tokened URL (rule 9), like every other handler here.
            logger.warning("could not sync the server owner ({}: {})", type(e).__name__, redact(str(e)))
            owner = None
    if owner == "added":
        added += 1
    elif owner == "updated":
        updated += 1
    emit("sync.progress", {"phase": "save", "done": total, "total": total})
    with state.sessions() as session:  # the owner's own name can drift on the same sync
        display_changed = {**display_changed, **_display_names_drifted(session, before)}
    # Inside the `sync.users` job, which holds the Plex writer lock for the whole pass.
    await rename_after_nickname(state, display_changed, holds_writer_lock=True)
    with state.sessions() as session:
        SettingsStore(session, state.secrets).set("report.users_synced_at", datetime.now(UTC).isoformat())
        session.commit()
    # Everyone who lost access: rows off Plex, then filters. Queued before the new-account pass so one
    # drain covers both — and so the filters are computed once, after every collection change.
    await remove_users_rows(state, departed)
    if added:
        await _hide_existing_rows_from_new_accounts(state, added)
    elif ex_owners:
        # An account demoted out of `owner` had NO excludes while it held the badge, because the owner
        # is the one account Plex will not restrict. It needs the full set now. Skipped when `added`
        # already queued a pass — it is the same work.
        await jobs.queue_privacy_sync(state, f"{', '.join(ex_owners)} is no longer the server owner")
    result = {"added": added, "updated": updated, "total": len(roster) + (1 if owner else 0)}
    emit("sync.finished", {"ok": True, **result})
    return result


async def _hide_existing_rows_from_new_accounts(state, added: int) -> None:
    """Write share filters immediately when accounts we have never seen appear on the roster.

    A brand-new account has NO ``label!=`` excludes, and every existing row is already promoted to
    Shared Home — so until something writes their filter they can see EVERY user's private row on
    their own Home screen. Waiting for the nightly run leaves that open for up to a day, which is
    precisely the leak the label system exists to prevent.

    Queued as a ``privacy.sync`` JOB rather than run inline. The work is a full engine pass (sweep +
    merge every share filter), and ``RunService`` holds a lock precisely so a nightly and a manual
    run can never overlap — firing it straight from this handler would bypass that lock and let two
    passes merge the same accounts' filters from independent roster snapshots, where a lost update
    silently drops an exclude. Going through the queue picks up the run-in-progress check, retries
    and durability across a restart, and keeps a multi-minute pass off the request path.
    """
    jobs.enqueue(state.sessions, "privacy.sync", {})
    try:
        # Drain now when nothing else is writing to Plex; if something is, the worker picks it up.
        await jobs.run_pending(state)
        logger.info("{} new account(s) synced — share-filter pass queued so they cannot see other rows", added)
    except Exception as e:
        # Named loudly: until this succeeds the new accounts CAN see everyone's rows. The job stays
        # queued regardless, so the worker retries it with backoff.
        logger.warning(
            "{} new account(s) synced but the share-filter pass could not run now ({}: {}) — queued for retry",
            added,
            type(e).__name__,
            redact(str(e)),
        )
