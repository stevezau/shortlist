"""Pure person change projection and transaction-owned writes shared by REST and MCP."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from fastapi import HTTPException
from loguru import logger
from pydantic import BaseModel
from sqlalchemy.orm import Session

from shortlist.server.db.models import User
from shortlist.server.db.scopes import ON_SERVER
from shortlist.server.services.audit import add_audit
from shortlist.server.services.email.transport import MAX_ADDRESSES, joined_addresses, split_addresses
from shortlist.server.services.people import names


def merged_prefs(stored: dict, sent: BaseModel) -> dict:
    """``stored`` with the fields ``sent`` actually mentioned applied, and nothing else touched.

    Read with ``model_fields_set``, never with an ``is not None`` filter. "The client did not mention
    this field" and "the client set it to null" are different instructions, and only the first means
    "leave it alone" — the None filter collapsed them, so a pref could be set but never CLEARED. It
    would also have started silently clobbering the day a ``UserPrefs`` field gained a non-``None``
    default, because ``model_dump()`` renders that default whether or not the client sent it, writing
    it into every user on every unrelated PATCH. ``PATCH /collections`` and ``PUT …/rows`` already
    read the request this way; this was the last partial write that did not.

    ``model_dump`` rather than ``getattr``, and that is not a style choice: ``prefs`` is a JSON
    column and ``blocked_seeds`` accepts objects, so reading the field off the model would hand
    SQLAlchemy ``BlockSeedBody`` instances instead of dicts. ``exclude_unset`` gives exactly the
    fields ``model_fields_set`` names, with the nested models already converted.

    Args:
        stored: The prefs mapping as it is on the user right now. Never mutated.
        sent: The parsed request body's prefs model.

    Returns:
        A new mapping. Keys the model knows nothing about (an install's accrued ``history_depth``,
        say) pass through untouched.
    """
    merged = dict(stored)
    for key, value in sent.model_dump(exclude_unset=True).items():
        if value is None:
            merged.pop(key, None)  # an explicit null clears the override
        else:
            merged[key] = value
    return merged


def reject_display_name_clash(session: Session, user: User, nickname: str) -> None:
    """Refuse a nickname that renders to the same row title as somebody else's.

    `{user}` renders `display_name`, and two people with one display name are indistinguishable in
    Shortlist's lists and in `{user}` row names. Nothing breaks on Plex: each per-person title ends in
    an invisible per-account marker. Departed and removed people don't count, so their names are free.
    """
    wanted = nickname.casefold()
    for other in session.query(User).filter(User.id != user.id, *ON_SERVER):
        if other.display_name.casefold() == wanted:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{other.username} already shows up as “{other.display_name}”. "
                    "Pick a different name so their rows stay apart"
                ),
            )


def departed_seerr_holders(session: Session, user: User, seerr_user_id: int) -> list[User]:
    """Who ``user`` would take an Overseerr account from, refusing one a current person holds. Writes nothing.

    Returns:
        The departed or removed people still pointing at the account; applying the change releases them.

    Raises:
        HTTPException: 409 naming the person who holds the account.
    """
    if not seerr_user_id:
        return []
    holders = session.query(User).filter(User.id != user.id, User.seerr_user_id == seerr_user_id).all()
    for other in holders:
        if other.departed_at is None and other.removed_at is None:
            raise HTTPException(
                status_code=409,
                detail=f"That Overseerr account is already linked to {other.display_name}.",
            )
    return holders


@dataclass(frozen=True)
class PersonMutation:
    user_id: int
    values: dict
    changed: dict
    steps: tuple[dict, ...]
    slug: str = ""
    # Departed people whose Overseerr account was released to this person: (user_id, slug, account id).
    released: tuple[tuple[int, str, int], ...] = ()
    # What identifies the chosen Overseerr account; set whenever ``seerr_user_id`` changes (None when cleared).
    # Not logged as a field of its own: the account id change is the event.
    seerr_identity: dict | None = None
    identity_changed: bool = False


def prepare_person_in_session(
    session: Session, user_id: int, patch, *, seerr_identity: dict | None = None
) -> PersonMutation:
    """Validate first, retaining the old names needed by durable Plex reconciliation.

    Args:
        seerr_identity: What Overseerr reports for ``patch.seerr_user_id``, read by the caller before the
            transaction opened. Stored with the choice, replacing the stored one even when the same account is
            chosen again; ignored when the choice is cleared or absent. A change to an account needs it.

    Raises:
        HTTPException: 404 for an unknown person, 409 when the account changes with no identity supplied, or
            when someone who has left the server or been removed is being switched on.
    """
    from shortlist.server.services.convergence import (
        cleanup_step,
        hide_step,
        nickname_rename_step,
        privacy_sync_step,
        restore_step,
    )

    user = session.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    values = {}
    steps = []
    released: list[User] = []
    privacy = False
    # Asked even when they are already on: a departed person can be, after the sync refused a mass switch-off.
    if patch.enabled and (user.departed_at is not None or user.removed_at is not None):
        raise HTTPException(
            status_code=409,
            detail=f"{user.display_name} is no longer on this Plex server, so they can't be switched on.",
        )
    if patch.enabled is not None and patch.enabled != user.enabled:
        values["enabled"] = patch.enabled
        if not patch.enabled:
            steps.append(cleanup_step(user.slug))
        privacy = True
    if patch.manage_sharing is not None and user.user_type != "owner" and patch.manage_sharing != user.manage_sharing:
        values["manage_sharing"] = patch.manage_sharing
        privacy = True
    email_picks = getattr(patch, "email_picks", None)
    if email_picks is not None and email_picks != user.email_picks:
        values["email_picks"] = email_picks
        if user.email_stopped_at is not None:
            values["email_stopped_at"] = None
    email_address = getattr(patch, "email_address", None)
    if email_address is not None:
        email_address = email_address.strip()
        if email_address:
            # Each part is checked as one plain address, so nothing typed between them reaches a header.
            kept = joined_addresses(email_address)
            if kept is None:
                several = len(split_addresses(email_address)) > 1
                detail = (
                    f"One of those doesn't look like an email address. Use up to {MAX_ADDRESSES}, with ; between them."
                    if several
                    else "That doesn't look like an email address."
                )
                raise HTTPException(status_code=422, detail=detail)
            email_address = kept
        if email_address != (user.email_address or ""):
            values["email_address"] = email_address or None
    shown_name = getattr(patch, "shown_name", None)
    if shown_name is not None:
        shown_name = shown_name.strip()
        # It goes into a Plex title and a mail header.
        if not shown_name.isprintable():
            raise HTTPException(
                status_code=422,
                detail="The name has a line break or another hidden character. Type it again on one line.",
            )
        if shown_name != (user.shown_name or ""):
            values["shown_name"] = shown_name or None
    if privacy:
        steps.append(privacy_sync_step("person visibility or sharing preferences changed"))
    if patch.nickname is not None:
        nickname = patch.nickname.strip()
        proposed = SimpleNamespace(nickname=nickname, friendly_name=user.friendly_name, username=user.username)
        reject_display_name_clash(session, user, names.first_name(proposed, names.OWNER_ORDER)[0])
        if nickname != (user.nickname or ""):
            values["nickname"] = nickname
    for key in ("request_tag", "requested_by_tag"):
        value = getattr(patch, key)
        if value is not None and value.strip() != (getattr(user, key) or ""):
            values[key] = value.strip()
    if patch.seerr_user_id is not None and patch.seerr_user_id != user.seerr_user_id:
        if patch.seerr_user_id and seerr_identity is None:
            raise HTTPException(
                status_code=409, detail="Overseerr wasn't read for this choice, so nothing was saved. Try again."
            )
        released = departed_seerr_holders(session, user, patch.seerr_user_id)
        values["seerr_user_id"] = patch.seerr_user_id
    if patch.prefs is not None:
        prefs = merged_prefs(user.prefs or {}, patch.prefs)
        if prefs != (user.prefs or {}):
            values["prefs"] = prefs
        was_paused = bool((user.prefs or {}).get("paused"))
        now_paused = bool(prefs.get("paused"))
        if was_paused != now_paused:
            steps.append(hide_step(user.slug) if now_paused else restore_step(user.slug))
    if "nickname" in values or "shown_name" in values:
        choice = names.row_choice(session)
        was = names.name_for(user, choice)
        after = SimpleNamespace(
            shown_name=values.get("shown_name", user.shown_name),
            nickname=values.get("nickname", user.nickname),
            friendly_name=user.friendly_name,
            username=user.username,
        )
        if names.name_for(after, choice) != was:
            steps.append(nickname_rename_step({user.slug: was}))
    changed = {
        key: {"before": getattr(user, key), "after": value}
        for key, value in values.items()
        if key != "email_stopped_at"  # follows from the switch, and a datetime is no JSON
    }
    # The audit trail says only whether one was set: it is exported with the support report.
    for key in ("email_address", "shown_name"):
        if key in changed:
            changed[key] = {side: bool(value) for side, value in changed[key].items()}
    return PersonMutation(
        user_id,
        values,
        changed,
        tuple(steps),
        slug=user.slug,
        released=tuple((other.id, other.slug, patch.seerr_user_id) for other in released),
        seerr_identity=seerr_identity if patch.seerr_user_id else None,
        identity_changed="seerr_user_id" in values or bool(patch.seerr_user_id and seerr_identity is not None),
    )


def apply_person_in_session(session: Session, mutation: PersonMutation, *, actor: dict | None = None) -> User:
    """Apply under the caller's transaction; the caller also saves all owed effects.

    ``actor`` is what `actor_of` says about the person making the change, for the audit rows.
    """
    user = session.get(User, mutation.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="user not found")
    for user_id, _, account_id in mutation.released:
        other = session.get(User, user_id)
        logger.info("Overseerr account {} released from departed {} for {}", account_id, other.slug, mutation.slug)
        other.seerr_user_id = 0
        other.seerr_identity = None
    # The unique index on `users.seerr_user_id` allows one holder, so the release must reach the database first.
    session.flush()
    for key, value in mutation.values.items():
        setattr(user, key, value)
    if mutation.values.get("manage_sharing") is False:
        # The pass this queues takes the group excludes off their filter, so the record vouching for them is void.
        user.group_verified_code = None
    if mutation.identity_changed:
        user.seerr_identity = mutation.seerr_identity
    _log_person_changes(session, mutation, actor)
    return user


def _log_person_changes(session: Session, mutation: PersonMutation, actor: dict | None) -> None:
    """One ``users.update`` event per changed field, and one per account released from a departed person."""

    def log(user_id: int, slug: str, field: str, before, after, **extra) -> None:
        message = {"user_id": user_id, "slug": slug, "field": field, "before": before, "after": after, **extra}
        add_audit(session, "users.update", "info", actor=actor, **message)

    for user_id, slug, account_id in mutation.released:
        log(user_id, slug, "seerr_user_id", account_id, 0, released_for=mutation.slug)
    for field, change in mutation.changed.items():
        if field != "prefs":
            log(mutation.user_id, mutation.slug, field, change["before"], change["after"])
            continue
        before, after = change["before"] or {}, change["after"]
        for key in sorted(before.keys() | after.keys()):
            if before.get(key) != after.get(key):
                log(mutation.user_id, mutation.slug, f"prefs.{key}", before.get(key), after.get(key))
