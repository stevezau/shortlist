"""Hashes of the saved state a plan was based on, so applying it is refused once that state has changed.

Only the hashes are stored or compared. The rows behind them can hold private fields and never reach the assistant.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection as Names
from collections.abc import Iterable
from datetime import date, datetime

from sqlalchemy import select

from shortlist.server.db.models import (
    Collection,
    CollectionAudience,
    CollectionUserOverride,
    SeasonDef,
    Setting,
    User,
)
from shortlist.server.settings_store import DEFAULTS, PRIVATE_KEYS, SEASON_NAMES_KEY, SECRET_KEYS

# The settings table also holds what the server notes for itself (stream health, sync times, what it last notified
# about), which changes in the background and never changes what a plan does. An allow list keeps the next such key
# out by itself. These are catalogued as settings, yet only record where the owner is in the app.
_NAVIGATION_KEYS = frozenset({"dashboard.guide_hidden", "notifications.dismissed", "setup.state", "setup.step"})
CONFIGURATION_KEYS = (frozenset(DEFAULTS) | SECRET_KEYS) - PRIVATE_KEYS - _NAVIGATION_KEYS


# Person columns a run writes for itself. A change to one is not the owner's, so it must neither stale a plan nor
# stop a run part-way. `prefs.history_depth` is the same kind of value inside a column the owner also edits.
DERIVED_USER_COLUMNS = frozenset({"cold_start", "group_code", "group_verified_code", "seerr_identity"})


def snapshot(records: Iterable[object]) -> str:
    """Hash JSON records one at a time, so the size of a table never limits what can be pinned."""
    digest = hashlib.sha256()
    for record in records:
        digest.update(json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
        # JSON escapes line breaks inside strings, so this cannot make two different lists look the same.
        digest.update(b"\n")
    return digest.hexdigest()


def column_values(row, *, exclude: Names[str] = ()) -> dict:
    """Every stored column of one row as JSON data, so a new column is covered without a change here."""
    values = {}
    for column in row.__table__.columns:
        if column.name not in exclude:
            value = getattr(row, column.name)
            values[column.name] = value.isoformat() if isinstance(value, (date, datetime)) else value
    return values


def table_snapshot(session, model, *, where=None, exclude: Names[str] = ()) -> str:
    """Hash a table, or the rows of it that `where` selects, in primary key order."""
    query = select(model).order_by(*model.__table__.primary_key.columns)
    if where is not None:
        query = query.where(where)
    return snapshot(column_values(row, exclude=exclude) for row in session.scalars(query))


def people_snapshot(session) -> str:
    """Hash every person, leaving out what a run records about them."""
    people = []
    for person in session.scalars(select(User).order_by(User.id)):
        record = column_values(person, exclude=DERIVED_USER_COLUMNS)
        record["prefs"] = {key: value for key, value in (person.prefs or {}).items() if key != "history_depth"}
        people.append(record)
    return snapshot(people)


def settings_revision(session) -> str:
    """Hash the settings an owner can change, and none of the server's own bookkeeping."""
    rows = session.execute(
        select(Setting.key, Setting.value).where(Setting.key.in_(CONFIGURATION_KEYS)).order_by(Setting.key)
    )
    return snapshot([key, value] for key, value in rows)


def configuration_dependencies(session) -> dict[str, str]:
    """The rows, people, seasons and settings that decide what almost any change touches."""
    return {
        **{
            model.__tablename__: table_snapshot(session, model)
            for model in (Collection, CollectionAudience, CollectionUserOverride, SeasonDef)
        },
        # The owner's names for the built-in seasons, which have no row in the seasons table.
        "season_names": table_snapshot(session, Setting, where=Setting.key == SEASON_NAMES_KEY),
        User.__tablename__: people_snapshot(session),
        Setting.__tablename__: settings_revision(session),
    }


def audience_ids(session, row: Collection) -> tuple[int, ...]:
    """The people a saved row is for: everyone still on the server, or the ones picked for it."""
    if row.audience == "everyone":
        return tuple(session.scalars(select(User.id).where(User.removed_at.is_(None)).order_by(User.id)))
    return tuple(
        session.scalars(
            select(CollectionAudience.user_id)
            .where(CollectionAudience.collection_id == row.id)
            .order_by(CollectionAudience.user_id)
        )
    )
