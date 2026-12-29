"""DB-backed implementations of the engine's storage protocols (SnapshotStore, TMDB cache).

These are the narrow seam between the pure engine (which knows only the protocols) and the
server's SQLAlchemy schema. Keeping them here — not in the run service — lets the run service be
about orchestration and nothing else.
"""

from __future__ import annotations

import json
import time

from loguru import logger
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.models import SHARED_SLUG_PREFIX, FilterSnapshot, UserType, dedupe_slug, slugify
from shortlist.server.db.models import CacheRow, RestrictionSnapshotRow, User
from shortlist.server.services.audit import add_audit
from shortlist.server.settings_store import FILTER_FLUSH_OWED_KEY, PEOPLE_JOINED_KEY, SettingsStore


def unique_slug(session: Session, username: str) -> str:
    """A slug no other user already holds. Slugs are UNIQUE in the DB and are what row labels are
    built from, so two Plex display names that slugify alike (a real possibility — Plex names are
    free text) must not collide: the second user would fail to save, and their share filter would
    then never be written.

    A shared row is keyed `shared_<row slug>` in the run report, the stored labels and the delivery
    ledger, beside people's slugs. So no person's slug starts with `shared_`: a "Shared Movies" would
    otherwise take the key of the shared row "movies", and its report, picks and label with it.
    """
    base = slugify(username)
    if base.startswith(f"{SHARED_SLUG_PREFIX}_"):
        base = f"user_{base}"
    return dedupe_slug(base, lambda slug: session.query(User).filter_by(slug=slug).first() is not None)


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


class DbSnapshotStore:
    """Engine SnapshotStore over the restriction_snapshots table."""

    def __init__(self, session_factory: sessionmaker[Session]):
        self._sessions = session_factory

    def get(self, plex_account_id: int) -> FilterSnapshot | None:
        with self._sessions() as session:
            user = session.query(User).filter_by(plex_account_id=plex_account_id).one_or_none()
            if user is None:
                return None
            row = (
                session.query(RestrictionSnapshotRow)
                .filter_by(user_id=user.id, reason="initial")
                .order_by(RestrictionSnapshotRow.id)
                .first()
            )
            if row is None:
                return None
            return FilterSnapshot(
                plex_account_id=plex_account_id,
                username=user.username,
                taken_at=row.taken_at,
                filters=row.filters_before,
            )

    def save(self, snapshot: FilterSnapshot) -> None:
        with self._sessions() as session:
            user = session.query(User).filter_by(plex_account_id=snapshot.plex_account_id).one_or_none()
            if user is None:
                # An account that shares the server but that Shortlist has never seen — someone the
                # owner invited to Plex since the last time the Users page was opened. We still
                # have to write their share filter (a row is visible to anyone whose filter does
                # not exclude it), and rule 2 says we cannot write it without a snapshot first.
                # So record them, switched on or off as `users.auto_enable` says, and restorable, because
                # uninstall reaches snapshots through this table.
                user = add_new_person(
                    session,
                    plex_account_id=snapshot.plex_account_id,
                    username=snapshot.username,
                    can_have_rows=snapshot.can_have_rows,
                    user_type=UserType.SHARED.value,
                )
                logger.info("{}: first seen during a run — recorded so their filters can be restored", user.username)
            session.add(
                RestrictionSnapshotRow(
                    user_id=user.id,
                    taken_at=snapshot.taken_at,
                    reason="initial",
                    filters_before=snapshot.filters,
                    filters_after={},
                )
            )
            session.commit()


class DbFlushDebt:
    """Engine FlushDebt over one private setting, so a flush still owed outlives the pass and the process."""

    def __init__(self, session_factory: sessionmaker[Session]):
        self._sessions = session_factory

    def owed(self) -> bool:
        with self._sessions() as session:
            return bool(SettingsStore(session).stored(FILTER_FLUSH_OWED_KEY))

    def owe(self) -> None:
        self._record(True)

    def settle(self) -> None:
        self._record(False)

    def _record(self, owed: bool) -> None:
        if self.owed() != owed:
            with self._sessions() as session:
                SettingsStore(session).set(FILTER_FLUSH_OWED_KEY, owed)


def forget_group_verification(session_factory: sessionmaker[Session], plex_account_id: int) -> None:
    """Delete the account's stored group verification, committed at once."""
    with session_factory() as session:
        session.query(User).filter_by(plex_account_id=plex_account_id).update({User.group_verified_code: None})
        session.commit()


class DbCache:
    """Engine TMDB cache over the caches table."""

    def __init__(self, session_factory: sessionmaker[Session], kind: str = "tmdb"):
        self._sessions = session_factory
        self._kind = kind

    def get(self, key: str) -> str | None:
        with self._sessions() as session:
            row = session.get(CacheRow, (self._kind, key))
            if row and row.expires_at > time.time():
                return json.dumps(row.value)
            return None

    def set(self, key: str, value: str, ttl_s: int) -> None:
        # Atomic upsert, not check-then-insert: parallel candidate fetches for two users who share a
        # seed both cold-miss and write the same (kind, key) at once — a plain add()+commit() would
        # raise IntegrityError on the second and fail that user's pool. ON CONFLICT DO UPDATE lets the
        # later writer win harmlessly (the value is identical anyway).
        payload = json.loads(value)
        expires = time.time() + ttl_s
        stmt = sqlite_insert(CacheRow).values(kind=self._kind, key=key, value=payload, expires_at=expires)
        stmt = stmt.on_conflict_do_update(
            index_elements=["kind", "key"], set_={"value": payload, "expires_at": expires}
        )
        with self._sessions() as session:
            session.execute(stmt)
            session.commit()
