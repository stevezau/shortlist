"""Each person's pool of missing titles, as their last runs found them.

One person's pool is never read for another. Only the name of the row that found a title is (`finding_rows`), to
send a request where that row's requests go.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from shortlist.engine.models import MediaType, PickPool, PoolTitle
from shortlist.engine.rows.demand import POOL_SIZE
from shortlist.server.db.models import Collection as Row
from shortlist.server.db.models import MissingPick, User
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.services.requests.title_state import Key

#: How long a title stays in a pool that only partial runs have touched since.
_STALE_AFTER = timedelta(days=30)


def save_pool(session: Session, user_id: int, pool: PickPool) -> None:
    """Store what a run found for one person. The caller owns the transaction."""
    now = datetime.now(UTC)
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
        if key not in found and (not pool.partial or row.seen_at < now - _STALE_AFTER):
            session.delete(row)
        else:
            kept.append(row)
    for row in sorted(kept, key=lambda r: -r.score)[POOL_SIZE:]:
        if row in session.new:
            session.expunge(row)
        else:
            session.delete(row)


def pool_of(session: Session, user_id: int) -> list[PoolTitle]:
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
        for r in session.query(MissingPick).filter_by(user_id=user_id)
    ]


def finding_rows(session: Session, tmdb_ids: Collection[int]) -> dict[Key, dict[int, str]]:
    """Which row of whose found each of these titles: per title, user id to row slug.

    Only rows that are on, and people rows are built for: a request must not go to the folder of a row the owner
    switched off.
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
