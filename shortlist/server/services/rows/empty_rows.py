"""Why a person's row has nothing in it, read from what runs already recorded. Display only."""

from __future__ import annotations

import json
from typing import Any, Literal, NamedTuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from shortlist.server.db.models import Collection, CollectionAudience, Run, RunUser, User

EmptyReason = Literal["no_movies", "no_shows", "new_person", "too_few", "unknown"]

#: The reasons in words, for the copied report. The app's own sentences are in `web/src/lib/people/empty-row.ts`.
REASON_WORDS: dict[EmptyReason, str] = {
    "no_movies": "they have watched no films, and it is built from them",
    "no_shows": "they have watched no shows, and it is built from them",
    "new_person": "they have not watched enough for it",
    "too_few": "fewer titles fit than the row's minimum",
    "unknown": "the last run found nothing to put in it",
}

#: How many of a person's newest runs are searched for the last one that tried a row.
_LOOK_BACK = 50

_NO_WATCHES: dict[str, EmptyReason] = {"movie": "no_movies", "show": "no_shows"}


class Recorded(NamedTuple):
    """What one run recorded about one person, as far as an empty row needs."""

    status: str
    breakdown: list
    #: `trace.history.watched_by_library`; None where the run recorded no history.
    watched: dict | None
    #: `trace.selection`, one entry per row and library the run picked for.
    selection: list


def _json(value: str | None) -> Any:
    return json.loads(value) if value else None


def _columns():
    """The two parts of the trace this needs, without loading the whole of it (about 100 KB a person)."""
    return (
        func.json_extract(RunUser.trace, "$.history.watched_by_library"),
        func.json_extract(RunUser.trace, "$.selection"),
    )


def recorded_in_run(session: Session, run_id: int, user_ids: list[int]) -> dict[int, Recorded]:
    """user id -> what this run recorded about them."""
    query = session.query(RunUser.user_id, RunUser.status, RunUser.breakdown, *_columns()).filter(
        RunUser.run_id == run_id, RunUser.user_id.in_(user_ids)
    )
    return {
        user_id: Recorded(status, breakdown or [], _json(watched), _json(selection) or [])
        for user_id, status, breakdown, watched, selection in query
    }


def latest_tries(session: Session, user_id: int, slugs: set[str]) -> dict[str, Recorded]:
    """Row slug -> what the newest finished, real run that tried to build it for this person recorded.

    A dry run writes no row, an aborted run may have stopped before reaching it, and a person who failed or
    was skipped had nothing tried.
    """
    runs = (
        session.query(RunUser.run_id, RunUser.rows_considered)
        .join(Run, Run.id == RunUser.run_id)
        .filter(
            RunUser.user_id == user_id,
            RunUser.status.in_(("ok", "cold_start")),
            Run.finished_at.isnot(None),
            Run.dry_run.is_(False),
            Run.status != "aborted",
        )
        .order_by(RunUser.run_id.desc())
        .limit(_LOOK_BACK)
    )
    found: dict[str, int] = {}
    for run_id, considered in runs:
        for slug in slugs - found.keys():
            if (considered or {}).get(slug) in ("due", "sources_unusable"):
                found[slug] = run_id
        if len(found) == len(slugs):
            break
    read = {run_id: recorded_in_run(session, run_id, [user_id])[user_id] for run_id in set(found.values())}
    return {slug: read[run_id] for slug, run_id in found.items()}


def applicable_rows(session, user: User) -> list[Collection]:
    """Enabled per-person collections this user is in the audience of (everyone, or a subset they're in)."""
    subset_ids = {row.collection_id for row in session.query(CollectionAudience).filter_by(user_id=user.id).all()}
    rows = (
        session.query(Collection)
        .filter_by(enabled=True, build="per_person")
        .order_by(Collection.sort_order, Collection.id)
        .all()
    )
    return [c for c in rows if c.audience == "everyone" or c.id in subset_ids]


def built_from_watches(collection: Collection) -> bool:
    """Whether a row's titles come from what the person watched: not a list, a season or a theme."""
    return not (
        collection.requests_row
        or collection.watchlist_row
        or collection.trailer_row
        or collection.seasons
        or collection.theme_id is not None
    )


def delivered(recorded: Recorded, slug: str) -> bool:
    return any(entry.get("row_slug") == slug and entry.get("picks") for entry in recorded.breakdown)


def watched_none(recorded: Recorded, media: str) -> bool:
    """Whether the run read their history and found no title of this kind in it."""
    if recorded.watched is None:
        return False
    return not any(library.get(media) for library in recorded.watched.values())


def empty_reason(collection: Collection, recorded: Recorded) -> EmptyReason:
    """Why a run that tried this row for this person put nothing in it, or "unknown"."""
    if any(entry.get("row") == collection.slug and entry.get("below_min") for entry in recorded.selection):
        return "too_few"
    if (
        recorded.status == "cold_start"
        and built_from_watches(collection)
        and not any(entry.get("row") == collection.slug for entry in recorded.selection)
    ):
        # Skipped for a new person: a cold row that was built files a selection entry.
        return "new_person"
    if collection.media in _NO_WATCHES and built_from_watches(collection) and watched_none(recorded, collection.media):
        return _NO_WATCHES[collection.media]
    return "unknown"


def empty_reasons(rows: list[Collection], held: set[str], tries: dict[str, Recorded]) -> dict[str, EmptyReason]:
    """Row slug -> why it holds nothing for a person, for each row a run tried.

    Args:
        rows: The rows the person should have.
        held: The slugs of the rows that hold a title for them now.
        tries: What `latest_tries` found for them.
    """
    return {
        row.slug: empty_reason(row, tries[row.slug])
        for row in rows
        if row.slug in tries and row.slug not in held and not delivered(tries[row.slug], row.slug)
    }
