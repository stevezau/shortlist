"""Saving someone Shortlist has not seen before: whether they start switched on, and who hears about it."""

from __future__ import annotations

from sqlalchemy.orm import Session

from shortlist.server.db.adapters import unique_slug
from shortlist.server.db.models import User
from shortlist.server.services.audit import add_audit
from shortlist.server.settings_store import PEOPLE_JOINED_KEY, SettingsStore


def add_new_person(session: Session, *, plex_account_id: int, username: str, can_have_rows: bool, **fields) -> User:
    """Save someone Shortlist has not seen before, switched on if `users.auto_enable` says so.

    Every path that can be first to see a new account goes through here: the privacy pass records an account to
    snapshot it seconds after it joins, usually before the people sync does. The server's owner does not.

    Args:
        session: An open session; the caller owns the commit.
        plex_account_id: The new account.
        username: Its Plex username.
        can_have_rows: `plextv.can_have_rows` for it. False saves them off, and they do not count as having joined.
        **fields: Any other ``User`` columns, except ``slug`` and ``enabled``.

    Returns:
        The added and flushed user.
    """
    store = SettingsStore(session)
    enabled = can_have_rows and bool(store.get("users.auto_enable"))
    user = User(
        plex_account_id=plex_account_id,
        username=username,
        slug=unique_slug(session, username),
        enabled=enabled,
        **fields,
    )
    session.add(user)
    session.flush()
    if can_have_rows:
        joined = dict(store.get(PEOPLE_JOINED_KEY) or {})
        state = "on" if enabled else "off"
        joined[state] = joined.get(state, 0) + 1
        store.set_in_transaction(PEOPLE_JOINED_KEY, joined)
    if enabled:
        # The row a hand switch writes, so the audit log says why they are on.
        add_audit(
            session,
            "users.update",
            "info",
            user_id=user.id,
            slug=user.slug,
            field="enabled",
            before=False,
            after=True,
            actor={"via": "users.auto_enable"},
        )
    return user
