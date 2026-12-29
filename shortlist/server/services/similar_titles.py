"""What the engine reads from the database about other titles: the AI matches' saved lists, and what several
people here watched lately."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from loguru import logger
from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.models import MediaType
from shortlist.engine.picking.ai_similar import LIST_MAX_AGE_DAYS
from shortlist.engine.picking.just_finished import Popular
from shortlist.server.db.models import AiSimilarList, User, WatchedTitle
from shortlist.server.db.scopes import BUILT_FOR, people_with_rows

POPULAR_DAYS = 30
#: A title is popular only when this many people watched it, so no one person's viewing can name it.
_MIN_WATCHERS = 2
_POPULAR_LIMIT = 100
_watcher_count = func.count(func.distinct(WatchedTitle.user_id))


class DbSimilarStore:
    """`engine.picking.ai_similar.SimilarStore` on `ai_similar_lists`. Safe to call from worker threads."""

    def __init__(self, sessions: sessionmaker[Session]):
        self._sessions = sessions

    def get(self, tmdb_id: int, media: MediaType) -> list[dict] | None:
        cutoff = datetime.now(UTC) - timedelta(days=LIST_MAX_AGE_DAYS)
        with self._sessions() as session:
            return session.scalar(
                select(AiSimilarList.titles).where(
                    AiSimilarList.tmdb_id == tmdb_id, AiSimilarList.media == media.value, AiSimilarList.made_at > cutoff
                )
            )

    def save(self, tmdb_id: int, media: MediaType, model: str, titles: list[dict], tokens: int) -> None:
        with self._sessions() as session:
            row = session.scalar(
                select(AiSimilarList).where(AiSimilarList.tmdb_id == tmdb_id, AiSimilarList.media == media.value)
            )
            if row is None:
                row = AiSimilarList(tmdb_id=tmdb_id, media=media.value)
                session.add(row)
            row.model, row.titles, row.tokens, row.made_at = model[:128], titles, tokens, datetime.now(UTC)
            try:
                session.commit()
            except IntegrityError:  # another run saved this title first; its list serves as well
                logger.debug("ai_similar: a list for {} was saved by another run", tmdb_id)


def watched_recently(min_watchers: int, *columns: Any) -> Select:
    """One row of ``columns`` per title at least ``min_watchers`` enabled people watched in the last 30 days."""
    cutoff = datetime.now(UTC) - timedelta(days=POPULAR_DAYS)
    watched_at = func.coalesce(WatchedTitle.source_viewed_at, WatchedTitle.viewed_at)
    return (
        select(*columns)
        .select_from(WatchedTitle)
        .join(User, User.id == WatchedTitle.user_id)
        .where(*BUILT_FOR, WatchedTitle.tmdb_id.is_not(None), watched_at > cutoff)
        .group_by(WatchedTitle.tmdb_id, WatchedTitle.media_type)
        .having(_watcher_count >= min_watchers)
    )


def watcher_counts(sessions: sessionmaker[Session], fewest: int = _MIN_WATCHERS) -> dict[tuple[MediaType, int], int]:
    """How many of the people who get rows have ever watched each title, for the titles ``fewest`` or more have."""
    with sessions() as session:
        query = (
            select(WatchedTitle.media_type, WatchedTitle.tmdb_id, _watcher_count)
            .where(
                WatchedTitle.user_id.in_([user.id for user in people_with_rows(session)]),
                WatchedTitle.tmdb_id.is_not(None),
            )
            .group_by(WatchedTitle.media_type, WatchedTitle.tmdb_id)
            .having(_watcher_count >= fewest)
        )
        return {(MediaType(media), tmdb_id): people for media, tmdb_id, people in session.execute(query)}


def popular_recent(sessions: sessionmaker[Session]) -> list[Popular]:
    """Titles two or more of the people who get rows watched in the last 30 days, most watchers first."""
    query = (
        watched_recently(
            _MIN_WATCHERS,
            WatchedTitle.tmdb_id,
            WatchedTitle.media_type,
            func.max(WatchedTitle.title),
            func.max(WatchedTitle.year),
        )
        .order_by(_watcher_count.desc(), func.max(WatchedTitle.title))
        .limit(_POPULAR_LIMIT)
    )
    with sessions() as session:
        theirs = query.where(WatchedTitle.user_id.in_([user.id for user in people_with_rows(session)]))
        return [
            Popular(tmdb_id, MediaType(media), title, year) for tmdb_id, media, title, year in session.execute(theirs)
        ]
