"""A row's own panel counts one person and title once, whichever build type the row had when they watched it."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import sessionmaker

from shortlist.server.db.models import Collection, PickRow, SharedRowWatch, User
from shortlist.server.services.report_service import row_effectiveness

WATCHED = datetime(2026, 8, 4, 10, 0, tzinfo=UTC)


def _pick(user_id: int, tmdb_id: int, slug: str = "switched") -> PickRow:
    return PickRow(
        user_id=user_id,
        collection_slug=slug,
        tmdb_id=tmdb_id,
        media_type="movie",
        rating_key=1,
        rank=1,
        watched_at=WATCHED,
        finished_at=WATCHED,
        created_at=WATCHED,
    )


def _shared_watch(user_id: int, tmdb_id: int, slug: str = "switched") -> SharedRowWatch:
    return SharedRowWatch(
        user_id=user_id,
        collection_slug=slug,
        tmdb_id=tmdb_id,
        media_type="movie",
        watched_at=WATCHED,
        finished_at=WATCHED,
    )


def test_a_title_credited_under_both_build_types_counts_once(sessions: sessionmaker):
    with sessions() as session:
        session.add(Collection(slug="switched", name="Switched", enabled=True, build="shared"))
        session.add(User(id=1, plex_account_id=1, username="sarah", slug="sarah", user_type="shared"))
        session.add(_pick(1, 100))  # both histories
        session.add(_shared_watch(1, 100))
        session.add(_shared_watch(1, 200))  # shared only
        session.add(_pick(1, 300))  # per-person only
        session.add(_shared_watch(1, 400, slug="other"))
        session.commit()

        panel = row_effectiveness(session, "switched", now=WATCHED)

    assert (panel["watched"], panel["finished"]) == (3, 3)
    assert panel["delivered"] == 2, "a shared row has no per-person delivery"
