"""Shared transaction projections for one person's settings on one per-person row."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from shortlist.engine.models import (
    MAX_LIST_ROW_SIZE,
    MAX_PAST_COUNT,
    MAX_RECENT_COUNT,
    MIN_PAST_COUNT,
    MIN_RECENT_COUNT,
    MIN_ROW_SIZE,
    max_row_size,
)
from shortlist.server.db.models import DEFAULT_SLUG, Collection, CollectionAudience, CollectionUserOverride, User
from shortlist.server.services.rows.models import size_refusal
from shortlist.server.settings_store import SettingsStore

#: The numbers one person may set for one row. Each inherits when unset; `muted` is the one field that does not.
OVERRIDE_COUNT_FIELDS = ("row_size", "recent_count", "favourite_count", "older_count")


class RowOverridePatch(BaseModel):
    """PATCH-shaped stored preference values shared by REST and assistant planning."""

    model_config = ConfigDict(extra="forbid")

    muted: bool | None = None
    row_size: int | None = Field(default=None, ge=MIN_ROW_SIZE, le=MAX_LIST_ROW_SIZE)
    recent_count: int | None = Field(default=None, ge=MIN_RECENT_COUNT, le=MAX_RECENT_COUNT)
    favourite_count: int | None = Field(default=None, ge=MIN_PAST_COUNT, le=MAX_PAST_COUNT)
    older_count: int | None = Field(default=None, ge=MIN_PAST_COUNT, le=MAX_PAST_COUNT)


@dataclass(frozen=True)
class PersonRowOverrideMutation:
    user_id: int
    collection_id: int
    legacy_shared: bool
    values: dict[str, object]
    changed: dict[str, dict[str, object]]
    steps: tuple[dict, ...]


def stored_override_values(override: CollectionUserOverride | None) -> dict[str, bool | int | None]:
    """What one person has saved for one row; None means they inherit."""
    return {
        "muted": bool(override and override.muted),
        **{field: getattr(override, field) if override else None for field in OVERRIDE_COUNT_FIELDS},
    }


def usable_override_values(override: CollectionUserOverride | None, row: Collection) -> dict[str, bool | int | None]:
    """`stored_override_values` as this row can use them.

    A size saved while the row was a watchlist or requests row reads as the most the row can hold now. The saved
    number stays, so switching the row back gives it back.
    """
    values = stored_override_values(override)
    if values["row_size"] is not None:
        values["row_size"] = min(values["row_size"], max_row_size(row))
    return values


def base_row_values(row: Collection, store: SettingsStore) -> dict[str, int]:
    """What a person gets on this row without an override: the row's own numbers, else the server's."""
    values = {}
    for field in OVERRIDE_COUNT_FIELDS:
        if field == "row_size":
            # The default row has no size of its own: it is the global `row.size`.
            value = store.get("row.size") if row.slug == DEFAULT_SLUG else row.size
        else:
            value = getattr(row, field)
            if value is None:
                value = store.get(f"recommendations.{field}")
        values[field] = int(value)
    return values


def effective_row_values(base: dict[str, int], stored: dict[str, bool | int | None]) -> dict[str, int]:
    """The numbers one person's row runs with: their own where saved, else ``base_row_values``."""
    return {field: base[field] if stored[field] is None else int(stored[field]) for field in OVERRIDE_COUNT_FIELDS}


class RowOverrideNotFound(ValueError):
    """The person or the row does not exist. A ValueError, which is what the assistant turns into a refusal."""


def _person_and_row(session: Session, user_id: int, collection_id: int) -> tuple[User, Collection]:
    user = session.get(User, user_id)
    if user is None:
        raise RowOverrideNotFound("row override requires an existing person")
    row = session.get(Collection, collection_id)
    if row is None:
        raise RowOverrideNotFound("row override requires an existing row")
    return user, row


def _applicable_person_row(
    session: Session, user_id: int, collection_id: int, *, allow_legacy_shared: bool = False
) -> tuple[User, Collection, bool]:
    user, row = _person_and_row(session, user_id, collection_id)
    legacy_shared = row.build == "shared" and session.get(CollectionUserOverride, (collection_id, user_id)) is not None
    if row.build != "per_person" and not (allow_legacy_shared and legacy_shared):
        raise ValueError("row override requires a per-person row")
    if (
        row.build == "per_person"
        and row.audience == "subset"
        and session.get(CollectionAudience, (collection_id, user_id)) is None
    ):
        raise ValueError("row override requires a row in this person's audience")
    return user, row, legacy_shared


def prepare_person_row_override_in_session(
    session: Session,
    user_id: int,
    collection_id: int,
    patch: RowOverridePatch,
    *,
    allow_legacy_shared: bool = False,
) -> PersonRowOverrideMutation:
    """Validate and project a sparse override without writing it.

    A mute is a privacy/visibility change: it owes a narrow durable reconcile so
    existing Plex collections disappear rather than waiting for the next run.
    """
    _user, row, legacy_shared = _applicable_person_row(
        session, user_id, collection_id, allow_legacy_shared=allow_legacy_shared
    )
    existing = session.get(CollectionUserOverride, (collection_id, user_id))
    before = stored_override_values(existing)
    values: dict[str, object] = {}
    for field in patch.model_fields_set:
        value = getattr(patch, field)
        # `muted` has no inheritance state. REST has always treated an explicit
        # null as an unmute; numeric nulls intentionally restore inheritance.
        values[field] = bool(value) if field == "muted" else value
    if legacy_shared and any(
        (field == "muted" and value is True) or (field in OVERRIDE_COUNT_FIELDS and value is not None)
        for field, value in values.items()
    ):
        raise ValueError("legacy shared row overrides can only be cleared in the owner API")
    if patch.row_size is not None and patch.row_size > max_row_size(row):
        raise ValueError(size_refusal(row))
    changed = {
        field: {"before": before[field], "after": value} for field, value in values.items() if before[field] != value
    }
    steps: tuple[dict, ...] = ()
    if not legacy_shared and changed.get("muted", {}).get("after") is True:
        from shortlist.server.services.convergence import reconcile_step

        steps = (
            reconcile_step(
                row.slug,
                build="per_person",
                only_user_ids=[user_id],
                scope="user.row_override.mute",
            ),
        )
    return PersonRowOverrideMutation(
        user_id=user_id,
        collection_id=collection_id,
        legacy_shared=legacy_shared,
        values=values,
        changed=changed,
        steps=steps,
    )


def apply_person_row_override_in_session(
    session: Session, mutation: PersonRowOverrideMutation
) -> CollectionUserOverride | None:
    """Apply a prepared override under the caller's transaction boundary."""
    if not mutation.changed:
        return session.get(CollectionUserOverride, (mutation.collection_id, mutation.user_id))
    override = session.get(CollectionUserOverride, (mutation.collection_id, mutation.user_id))
    if override is None:
        override = CollectionUserOverride(collection_id=mutation.collection_id, user_id=mutation.user_id)
        session.add(override)
    for field, value in mutation.values.items():
        setattr(override, field, value)
    return override


def read_person_row_override_in_session(
    session: Session, user_id: int, collection_id: int, *, secrets
) -> dict[str, object]:
    """Return stored and engine-effective values for one personal row.

    A legacy shared-row record remains visible so the owner can clear it through
    the original API, but it is deliberately not described as an MCP-supported
    effective preference and new plans cannot create or strengthen it.
    """
    _user, row = _person_and_row(session, user_id, collection_id)
    stored = usable_override_values(session.get(CollectionUserOverride, (collection_id, user_id)), row)
    if row.build != "per_person":
        return {
            "supported": False,
            "stored": stored,
            "effective": None,
            "warning": "A legacy shared-row override is read-only here; new assistant plans cannot modify it.",
        }
    if row.audience == "subset" and session.get(CollectionAudience, (collection_id, user_id)) is None:
        raise ValueError("row override requires a row in this person's audience")
    base = base_row_values(row, SettingsStore(session, secrets))
    effective: dict[str, bool | int] = {
        "muted": bool(stored["muted"]),
        **effective_row_values(base, stored),
        **{f"base_{field}": value for field, value in base.items()},
    }
    return {"supported": True, "stored": stored, "effective": effective}
