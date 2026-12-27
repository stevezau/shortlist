"""What the database stops believing when the linked Plex server is replaced by another one.

A reinstalled Plex numbers its items and libraries afresh and has nothing of ours on it. Everything that names an
item, a library or a proof on the old server is retired here, in one transaction the caller owns. Settings, people,
rows and history stay. Nothing here talks to Plex or plex.tv, and `restriction_snapshots` is never touched
(plex-safety rule 2).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from itertools import batched

from sqlalchemy import case, delete, literal, select, update
from sqlalchemy.orm import Session

from shortlist.engine.models import is_human_rating
from shortlist.server.db.models import (
    TRAILER_ON_DISK,
    AgentRun,
    CacheRow,
    Collection,
    Delivery,
    Job,
    PickRow,
    RowDeliverySnapshot,
    RunSharedRow,
    RunUser,
    SeasonDef,
    Setting,
    Theme,
    TrailerFile,
    User,
    WatchedTitle,
    WatchEvent,
    WatchSession,
    WatchStateSnapshot,
    WatchSyncState,
)
from shortlist.server.settings_store import TRAILERS_STATE_KEY, SettingsStore

#: Far below any negated key, so a second replacement cannot move a key onto one the first retired.
_RETIRED_STEP = 10**9
#: The names a Plex ratingKey is stored under inside the run records' JSON.
_ITEM_KEY_FIELDS = frozenset({"rating_key", "added_keys", "delivered_keys", "rating_keys"})
#: Progress through the old server's log, and what was last seen of its connection.
_OLD_SERVER_SETTINGS = (
    "sync.history_cursor",
    "report.watch_full_at",
    "report.watch_synced_at",
    "watch.stream_connected_at",
    "watch.stream_down_since",
)
#: Queued work that names an item, a collection or a library of the old server.
_OLD_SERVER_JOBS = (
    "row.reconcile",
    "rows.watch_refresh",
    "run.promote",
    "trailers.unwatch",
    "watching_account.transfer",
    "watching_account.undo",
)
_CANCELLED = "Cancelled: the Plex server was replaced"
_BATCH = 500


def retired(key: int | None) -> int | None:
    """An old server's ratingKey, moved where no key of a new server can be.

    Retired rather than deleted, so history still matches itself. Zero or below is already "no key" to the report
    and the artwork route.
    """
    if not key:
        return key
    return -key if key > 0 else key - _RETIRED_STEP


def retire_old_server(
    session: Session,
    old_machine_id: str,
    libraries: Mapping[str, str],
    *,
    trailer_libraries: Mapping[str, str] | None = None,
) -> None:
    """Stop believing anything only the old server could vouch for. The caller owns the transaction.

    Args:
        session: The database session.
        old_machine_id: The server being replaced.
        libraries: Old section key -> the new server's section key, for every library matched by name.
        trailer_libraries: ``movie``/``show`` -> the new server's accepted trailer library.
    """
    now = datetime.now(UTC)
    _forget_proofs(session)
    _delete_old_server_state(session)
    _retire_key_columns(session)
    _retire_delivery_snapshots(session, now)
    _retire_run_records(session)
    _close_watch_records(session, old_machine_id)
    _keep_watched_titles(session)
    _map_row_libraries(session, libraries)
    _map_named_collections(session, libraries)
    _reset_trailers(session, trailer_libraries or {})
    _cancel_old_jobs(session, now)


def configured_library_keys(session: Session) -> set[str]:
    """Every library key the owner's rows, seasons and themes refer to."""
    keys: set[str] = set()
    for row in session.query(Collection):
        keys.update(map(str, row.library_keys or []))
        keys.update(map(str, row.hub_anchor or {}))
        keys.update(map(str, row.req_skip_library_keys or []))
        for trigger in row.triggers or []:
            keys.update(map(str, trigger.get("libraries") or []))
    for entry in _named_collections(session):
        keys.add(str(entry.get("section_key") or ""))
    return keys - {""}


def rows_switched_off(session: Session, libraries: Mapping[str, str]) -> list[str]:
    """The names of the rows that are on now and whose libraries are all missing from the new server."""
    rows = session.query(Collection).filter(Collection.enabled).order_by(Collection.sort_order, Collection.id)
    return [row.name for row in rows if row.library_keys and not _mapped(row.library_keys, libraries)]


def _named_collections(session: Session) -> Iterator[dict]:
    for model in (SeasonDef, Theme):
        for record in session.query(model):
            yield from record.collections or []


def _mapped(keys: Sequence, libraries: Mapping[str, str]) -> list[str]:
    # Two old libraries of one name share the new one.
    return list(dict.fromkeys(libraries[str(key)] for key in keys if str(key) in libraries))


def _forget_proofs(session: Session) -> None:
    # Proof that the OLD server hid these labels from that account (plex-safety rule 3). `group_code` stays.
    session.execute(update(User).values(group_verified_code=None))


def _delete_old_server_state(session: Session) -> None:
    session.execute(delete(Delivery))
    session.execute(delete(WatchSyncState))
    # An undo would write the old server's item keys onto the new one.
    session.execute(delete(WatchStateSnapshot))
    session.execute(delete(CacheRow).where(CacheRow.kind == "library_index"))
    session.execute(delete(Setting).where(Setting.key.in_(_OLD_SERVER_SETTINGS)))


def _retired_column(column):
    return case((column > 0, -column), (column < 0, column - _RETIRED_STEP), else_=column)


def _retire_key_columns(session: Session) -> None:
    session.execute(update(PickRow).values(rating_key=_retired_column(PickRow.rating_key)))
    for model in (WatchEvent, WatchSession):
        session.execute(
            update(model).values(
                rating_key=_retired_column(model.rating_key),
                show_rating_key=_retired_column(model.show_rating_key),
            )
        )


def _retire_in(value):
    """`value`, a JSON blob, with every item key in it retired."""
    if isinstance(value, dict):
        return {k: _retire_keys(v) if k in _ITEM_KEY_FIELDS else _retire_in(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_retire_in(item) for item in value]
    return value


def _retire_keys(value):
    """The value of an item key field: one key, a list of them, or nothing."""
    if isinstance(value, list):
        return [_retire_keys(item) for item in value]
    return retired(value) if isinstance(value, int) else value


def _retire_json(session: Session, model, batch_column, key_columns: tuple, json_columns: tuple) -> None:
    """Retire the keys inside ``json_columns``, a batch of rows at a time, writing only rows that change.

    Columns are named so a run's large deferred `trace` is never loaded.
    """
    ids = session.scalars(select(batch_column).distinct()).all()
    for some in batched(ids, _BATCH):
        rows = session.execute(select(*key_columns, *json_columns).where(batch_column.in_(some))).all()
        for row in rows:
            keys, blobs = row[: len(key_columns)], row[len(key_columns) :]
            changed = {
                column.key: new
                for column, old in zip(json_columns, blobs, strict=True)
                if (new := _retire_in(old)) != old
            }
            if not changed:
                continue
            match = [column == value for column, value in zip(key_columns, keys, strict=True)]
            session.execute(update(model).where(*match).values(**changed))


def _retire_delivery_snapshots(session: Session, now: datetime) -> None:
    session.execute(update(RowDeliverySnapshot).values(rating_key=_retired_column(RowDeliverySnapshot.rating_key)))
    # Nothing is on the new server yet, so no delivery is current.
    session.execute(update(RowDeliverySnapshot).where(RowDeliverySnapshot.ended_at.is_(None)).values(ended_at=now))
    _retire_json(
        session,
        RowDeliverySnapshot,
        RowDeliverySnapshot.id,
        (RowDeliverySnapshot.id,),
        (RowDeliverySnapshot.picks,),
    )


def _retire_run_records(session: Session) -> None:
    _retire_json(session, RunUser, RunUser.run_id, (RunUser.run_id, RunUser.user_id), (RunUser.breakdown, RunUser.diff))
    _retire_json(
        session,
        RunSharedRow,
        RunSharedRow.run_id,
        (RunSharedRow.run_id, RunSharedRow.collection_slug),
        (RunSharedRow.breakdown, RunSharedRow.diff, RunSharedRow.picks),
    )
    # An AI row's stored list carries each title's key for its poster.
    _retire_json(session, AgentRun, AgentRun.id, (AgentRun.id,), (AgentRun.steps,))


def _close_watch_records(session: Session, old_machine_id: str) -> None:
    # A new server's play log starts again from low numbers, and a key already stored is skipped.
    session.execute(
        update(WatchEvent)
        .where(WatchEvent.history_key.is_not(None))
        .values(history_key=literal(f"{old_machine_id}:") + WatchEvent.history_key)
    )
    session.execute(
        update(WatchSession)
        .where(WatchSession.ended_at.is_(None))
        .values(ended_at=WatchSession.last_seen_at, end_reason="orphaned")
    )


def _watched_on(row: WatchedTitle) -> datetime:
    return row.source_viewed_at or row.viewed_at


def _keep_watched_titles(session: Session) -> None:
    """One record per person and title, in the shape a sync never deletes.

    A fresh server says nobody watched anything, and a sync drops a watch the server holds the title for but does
    not return. It keeps a row whose two dates are equal (`watching.cache._from_plex`). The key is the cache's own
    "no key" one (`watching.cache._cache_key`), under a section no server has.
    """
    session.execute(delete(WatchedTitle).where(WatchedTitle.tmdb_id.is_(None)))
    copies: dict[tuple[int, str, int], list[WatchedTitle]] = defaultdict(list)
    for row in session.query(WatchedTitle).order_by(WatchedTitle.id):
        copies[(row.user_id, row.media_type, row.tmdb_id)].append(row)
    kept: list[tuple[WatchedTitle, float | None]] = []
    extra: list[int] = []
    for rows in copies.values():
        newest = max(rows, key=_watched_on)
        # The lowest rating a person could have typed, as `context_builder` shows it.
        human = [r.user_rating for r in rows if r.user_rating is not None and is_human_rating(r.user_rating)]
        kept.append((newest, min(human) if human else newest.user_rating))
        extra += [r.id for r in rows if r is not newest]
    # The extras go first: a kept row is about to take the identity one of them may hold.
    for some in batched(extra, _BATCH):
        session.execute(delete(WatchedTitle).where(WatchedTitle.id.in_(some)))
    for row, rating in kept:
        row.source_viewed_at = row.viewed_at = _watched_on(row)
        row.section_key = f"previous-{row.media_type}"
        row.rating_key = -row.tmdb_id
        row.user_rating = rating
    session.flush()


def _map_row_libraries(session: Session, libraries: Mapping[str, str]) -> None:
    for row in session.query(Collection):
        if row.library_keys:
            mapped = _mapped(row.library_keys, libraries)
            # An empty list means EVERY library, so a row left with none is switched off.
            if not mapped:
                row.enabled = False
            row.library_keys = mapped
        if row.hub_anchor:
            row.hub_anchor = _mapped_anchors(row.hub_anchor, libraries)
        if row.req_skip_library_keys is not None:
            row.req_skip_library_keys = _mapped(row.req_skip_library_keys, libraries)
        if row.triggers:
            row.triggers = _mapped_triggers(row.triggers, libraries)


def _mapped_anchors(anchors: dict, libraries: Mapping[str, str]) -> dict:
    # `custom.collection.*` names a collection by its item key on the old server.
    return {
        libraries[str(key)]: entry
        for key, entry in anchors.items()
        if str(key) in libraries and not str((entry or {}).get("anchor") or "").startswith("custom.collection.")
    }


def _mapped_triggers(triggers: list[dict], libraries: Mapping[str, str]) -> list[dict]:
    kept = []
    for trigger in triggers:
        if trigger.get("libraries"):
            mapped = _mapped(trigger["libraries"], libraries)
            if not mapped:
                continue
            trigger = {**trigger, "libraries": mapped}
        kept.append(trigger)
    return kept


def _map_named_collections(session: Session, libraries: Mapping[str, str]) -> None:
    for model in (SeasonDef, Theme):
        for record in session.query(model):
            if record.collections:
                record.collections = [
                    {**entry, "section_key": libraries[str(entry.get("section_key"))]}
                    for entry in record.collections
                    if str(entry.get("section_key")) in libraries
                ]


def _reset_trailers(session: Session, accepted: Mapping[str, str]) -> None:
    """The clips are still on disk; the new server has to scan and match them again."""
    for clip in session.query(TrailerFile):
        clip.rating_key = None
        clip.section_key = accepted.get(clip.media, "")
        if clip.state in TRAILER_ON_DISK:
            clip.state = "new"
    store = SettingsStore(session)
    saved = store.get(TRAILERS_STATE_KEY)
    if saved:
        # `folders` records where clips were in the old libraries, keyed by their old section keys.
        store.set_in_transaction(
            TRAILERS_STATE_KEY, {**saved, "libraries": dict(accepted), "leaving": [], "folders": {}}
        )


def _cancel_old_jobs(session: Session, now: datetime) -> None:
    session.execute(
        update(Job)
        .where(Job.status == "queued", Job.kind.in_(_OLD_SERVER_JOBS))
        .values(status="done", finished_at=now, detail=_CANCELLED)
    )
