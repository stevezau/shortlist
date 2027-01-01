"""Each person's pool of missing titles: what their last runs found, and what an AI found for them.

One person's pool is never read for another. Only the name of the row that found a title is (`finding_rows`), to
send a request where that row's requests go.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, and_, or_
from sqlalchemy.orm import Session

from shortlist.engine.models import MediaType, PickPool, PoolTitle
from shortlist.engine.rows.demand import POOL_SIZE
from shortlist.server.db.models import Collection as Row
from shortlist.server.db.models import MissingPick, User
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.services.requests.title_state import Key

#: How long a title stays in a pool that only partial runs have touched since.
_STALE_AFTER = timedelta(days=30)
#: How long a title an AI found stays, when no run finds it too.
AI_FINDS_KEPT_FOR = timedelta(days=60)


def save_pool(session: Session, user_id: int, pool: PickPool) -> None:
    """Store what a run found for one person, beside what an AI found. The caller owns the transaction."""
    now = datetime.now(UTC)
    ai_since = now - AI_FINDS_KEPT_FOR
    held = {(r.tmdb_id, r.media): r for r in session.query(MissingPick).filter_by(user_id=user_id)}
    found: set[tuple[int, str]] = set()
    for title in pool.titles:
        key = (title.tmdb_id, title.media_type.value)
        found.add(key)
        row = held.get(key)
        if row is None:
            row = MissingPick(user_id=user_id, tmdb_id=title.tmdb_id, media=key[1])
            session.add(row)
            held[key] = row
        row.title, row.year = title.title[:512], title.year
        row.rating, row.votes, row.score = title.rating, title.votes, title.score
        row.poster_path, row.overview = title.poster_path[:255], title.overview
        row.genres, row.seed_title, row.row_slug = list(title.genres), title.seed_title[:512], title.row_slug
        row.seen_at = now
    kept = []
    for key, row in held.items():
        if key not in found and row.ai_found_at is not None and row.ai_found_at > ai_since:
            if not pool.partial or row.seen_at < now - _STALE_AFTER:
                row.row_slug = ""
            continue
        if key not in found and (not pool.partial or row.seen_at < now - _STALE_AFTER):
            session.delete(row)
        else:
            kept.append(row)
    for row in sorted(kept, key=lambda r: -r.score)[POOL_SIZE:]:
        if row in session.new:
            session.expunge(row)
        else:
            session.delete(row)


def save_finds(session: Session, user_id: int, row: Row, titles: Iterable[PoolTitle]) -> None:
    """Store what an AI found for one person's Titles to ask for row. The caller owns the transaction."""
    now = datetime.now(UTC)
    held = {(r.tmdb_id, r.media): r for r in session.query(MissingPick).filter_by(user_id=user_id)}
    for title in titles:
        key = (title.tmdb_id, title.media_type.value)
        if (pick := held.get(key)) is None:
            pick = held[key] = MissingPick(user_id=user_id, tmdb_id=title.tmdb_id, media=key[1])
            pick.title, pick.year = title.title[:512], title.year
            pick.rating, pick.votes = title.rating, title.votes
            # What a title that one watched title pointed to scores, so neither kind crowds out the other.
            pick.score = 2 * title.rating
            pick.poster_path, pick.overview = title.poster_path[:255], title.overview
            pick.genres, pick.seed_title = list(title.genres), title.seed_title[:512]
            session.add(pick)
        pick.ai_row_slug, pick.ai_found_at, pick.language = row.slug, now, title.language[:8]


def forget_finds(session: Session, row: Row) -> None:
    """Drop what an AI found for ``row``, so that it looks again. The caller owns the transaction."""
    finds = session.query(MissingPick).filter_by(ai_row_slug=row.slug)
    finds.filter_by(row_slug="").delete(synchronize_session=False)
    finds.update({"ai_row_slug": "", "ai_found_at": None}, synchronize_session=False)


def drop_finds(session: Session, *, unless: Callable[[str], bool]) -> None:
    """Drop what only an AI found in a language that `unless` no longer allows. The caller owns the transaction.

    A run drops its own titles by itself: it looks again every time.
    """
    for pick in session.query(MissingPick).filter(MissingPick.ai_found_at.isnot(None), MissingPick.row_slug == ""):
        if not unless(pick.language):
            session.delete(pick)


def found_for_others(session: Session, user_id: int, row: Row) -> set[Key]:
    """What an AI found for this person in another Titles to ask for row. A title is kept for one row only."""
    theirs = session.query(MissingPick.media, MissingPick.tmdb_id).filter(
        MissingPick.user_id == user_id, MissingPick.ai_row_slug != row.slug, _still_kept()
    )
    return {(media, tmdb_id) for media, tmdb_id in theirs}


def only_ai_found(pick: MissingPick) -> bool:
    """Whether no run finds the title. Such a pick has no `row_slug`; `_by_rows` is the same test in a query."""
    return pick.ai_found_at is not None and not pick.row_slug


def _by_rows() -> ColumnElement[bool]:
    return or_(MissingPick.ai_found_at.is_(None), MissingPick.row_slug != "")


def _still_kept() -> ColumnElement[bool]:
    """Whether an AI found the title, lately enough for it to count."""
    return MissingPick.ai_found_at > datetime.now(UTC) - AI_FINDS_KEPT_FOR


def _part_for(row: Row | None) -> ColumnElement[bool]:
    """The part of a pool a Titles to ask for row takes its titles from, or all of it without a row."""
    if row is None:
        return or_(_by_rows(), _still_kept())
    by_ai = and_(MissingPick.ai_row_slug == row.slug, _still_kept())
    return {"rows": _by_rows(), "ai": by_ai}.get(row.titles_from, or_(_by_rows(), by_ai))


def pool_of(session: Session, user_id: int, row: Row | None = None) -> list[PoolTitle]:
    """One person's pool, or only the part ``row`` takes its titles from."""
    return [
        PoolTitle(
            tmdb_id=r.tmdb_id,
            media_type=MediaType(r.media),
            title=r.title,
            year=r.year,
            rating=r.rating,
            votes=r.votes,
            poster_path=r.poster_path,
            overview=r.overview,
            genres=tuple(r.genres or ()),
            seed_title=r.seed_title,
            score=r.score,
            row_slug=r.row_slug,
        )
        for r in session.query(MissingPick).filter(MissingPick.user_id == user_id, _part_for(row))
    ]


def finding_rows(session: Session, tmdb_ids: Collection[int]) -> dict[Key, dict[int, str]]:
    """Which row of whose found each of these titles: per title, user id to row slug.

    Only rows that are on now, and people rows are built for: no request is filed under a row the owner switched off.
    """
    rows = (
        session.query(MissingPick.media, MissingPick.tmdb_id, MissingPick.user_id, MissingPick.row_slug)
        .join(Row, Row.slug == MissingPick.row_slug)
        .join(User, User.id == MissingPick.user_id)
        .filter(MissingPick.tmdb_id.in_(tmdb_ids), Row.enabled, *BUILT_FOR)
        .order_by(MissingPick.id)
    )
    found: dict[Key, dict[int, str]] = {}
    for media, tmdb_id, user_id, slug in rows:
        found.setdefault((media, tmdb_id), {})[user_id] = slug
    return found


def row_for(found: dict[int, str], user_ids: Iterable[int]) -> str | None:
    """The row of the first of ``user_ids`` that found the title, else anybody's. ``found`` as `finding_rows` has it."""
    return next((found[user_id] for user_id in (*user_ids, *found) if user_id in found), None)
