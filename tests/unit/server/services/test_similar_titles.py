"""The database behind the AI matches and the "popular here this month" filler."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from shortlist.engine.models import MediaType
from shortlist.server.db.models import AiSimilarList, User, WatchedTitle
from shortlist.server.services.similar_titles import DbSimilarStore, popular_recent, watcher_counts


def _user(session, n: int, **values) -> User:
    user = User(plex_account_id=n, username=f"person{n}", slug=f"person{n}", **{"enabled": True, **values})
    session.add(user)
    session.flush()
    return user


def _watch(session, user: User, tmdb_id: int, days_ago: int) -> None:
    session.add(
        WatchedTitle(
            user_id=user.id,
            section_key="1",
            rating_key=tmdb_id,
            tmdb_id=tmdb_id,
            media_type="movie",
            title=f"Film {tmdb_id}",
            viewed_at=datetime.now(UTC) - timedelta(days=days_ago),
        )
    )


def test_popular_needs_two_people_in_the_last_30_days(sessions):
    with sessions() as session:
        one, two = _user(session, 1), _user(session, 2)
        _watch(session, one, 10, 2)
        _watch(session, two, 10, 2)
        _watch(session, one, 11, 2)
        _watch(session, one, 12, 40)
        _watch(session, two, 12, 40)
        session.commit()

    assert [p.tmdb_id for p in popular_recent(sessions)] == [10]


def test_watchers_are_counted_over_all_time_and_only_where_there_are_two(sessions):
    with sessions() as session:
        one, two = _user(session, 1), _user(session, 2)
        # None of these gets rows.
        others = [
            _user(session, 3, enabled=False),
            _user(session, 4, prefs={"paused": True}),
            _user(session, 5, restricted=True, restriction_profile="little_kid"),
        ]
        _watch(session, one, 10, 400)
        _watch(session, two, 10, 2)
        _watch(session, one, 11, 2)
        for other in others:
            _watch(session, other, 10, 2)
            _watch(session, other, 11, 2)
        session.commit()

    assert [p.tmdb_id for p in popular_recent(sessions)] == []
    assert watcher_counts(sessions) == {(MediaType.MOVIE, 10): 2}
    assert watcher_counts(sessions, fewest=1) == {(MediaType.MOVIE, 10): 2, (MediaType.MOVIE, 11): 1}


def test_a_saved_list_is_used_for_90_days(sessions):
    store = DbSimilarStore(sessions)
    store.save(1, MediaType.MOVIE, "model", [{"tmdb_id": 2}], 100)
    assert store.get(1, MediaType.MOVIE) == [{"tmdb_id": 2}]
    assert store.get(1, MediaType.SHOW) is None

    with sessions() as session:
        session.query(AiSimilarList).one().made_at = datetime.now(UTC) - timedelta(days=91)
        session.commit()
    assert store.get(1, MediaType.MOVIE) is None
