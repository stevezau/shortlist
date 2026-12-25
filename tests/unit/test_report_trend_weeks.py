"""The weekly trend, the engagement cut, and which row names a tied watch."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from shortlist.server.db.models import PickRow, SharedRowWatch, User, WatchSession
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services import report_service
from shortlist.server.services.report_service import engagement, resolve_outcomes
from tests.db_helpers import disposing_engine


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[sessionmaker]:
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        factory = make_session_factory(engine)
        with factory() as session:
            session.add(User(id=1, plex_account_id=100, username="sarah", slug="sarah", user_type="shared"))
            session.commit()
        yield factory


def _pick(tmdb_id: int, *, created: datetime, **fields) -> PickRow:
    return PickRow(
        user_id=1,
        tmdb_id=tmdb_id,
        media_type="movie",
        rating_key=tmdb_id,
        rank=1,
        collection_slug="picked",
        section_key="1",
        library="Movies",
        title=f"Film {tmdb_id}",
        created_at=created,
        **fields,
    )


def test_a_week_with_no_watches_is_a_zero_column_not_a_missing_one():
    weeks = report_service._trend_weeks(date(2026, 9, 23), date(2026, 9, 2), {"2026-08-31": 1, "2026-09-21": 1})

    assert weeks == [date(2026, 8, 31), date(2026, 9, 7), date(2026, 9, 14), date(2026, 9, 21)]


def test_the_chart_starts_sixteen_weeks_back_on_an_old_install():
    weeks = report_service._trend_weeks(date(2026, 9, 23), date(2025, 1, 1), {})

    assert len(weeks) == report_service.TREND_WEEKS
    assert weeks[-1] == date(2026, 9, 21)


def test_nothing_delivered_and_nothing_watched_draws_no_weeks():
    assert report_service._trend_weeks(date(2026, 9, 23), None, {}) == []


def test_the_week_spanning_new_year_is_one_column(sessions):
    with sessions() as session:
        session.add(_pick(1, created=datetime(2026, 12, 28), watched_at=datetime(2026, 12, 31, 12)))
        session.add(_pick(2, created=datetime(2026, 12, 28), watched_at=datetime(2027, 1, 1, 12)))
        session.commit()
        by_week = report_service._grouped_union(
            session,
            [report_service._monday_of(PickRow.watched_at).label("week")],
            report_service._PERSON_TITLE,
            [PickRow.watched_at.isnot(None)],
            [report_service._monday_of(SharedRowWatch.watched_at).label("week")],
            report_service._SHARED_PERSON_TITLE,
            [SharedRowWatch.watched_at.isnot(None)],
        )

    assert by_week == {"2026-12-28": 2}


def test_the_report_draws_the_quiet_weeks(sessions):
    now = datetime.now(UTC)
    with sessions() as session:
        session.add(_pick(1, created=now - timedelta(weeks=3), watched_at=now - timedelta(weeks=3)))
        session.commit()
        trend = report_service.effectiveness(session, "all")["trend"]

    assert [week["watched"] for week in trend] == [1, 0, 0, 0]


@pytest.mark.parametrize("shared_slug", ["a_shared", "z_shared"], ids=["sorts-before", "sorts-after"])
def test_a_personal_row_keeps_a_watch_tied_with_a_shared_row(sessions, shared_slug):
    at = datetime.now(UTC) - timedelta(days=1)
    with sessions() as session:
        session.add(_pick(550, created=at - timedelta(days=3), watched_at=at))
        session.add(
            SharedRowWatch(
                user_id=1, collection_slug=shared_slug, tmdb_id=550, media_type="movie", title="Film", watched_at=at
            )
        )
        session.commit()
        entry = resolve_outcomes(session, None)[(1, 550, "movie")]

    assert (entry["row"], entry["library"]) == ("picked", "Movies")


def test_the_forty_pick_cut_keeps_the_newest(sessions):
    now = datetime.now(UTC)
    with sessions() as session:
        for days_ago in range(1, 46):
            at = now - timedelta(days=days_ago)
            session.add(_pick(days_ago, created=at, watched_at=at, finished_at=at))
        session.commit()
        picks = engagement(session, "all")["people"][0]["picks"]

    assert [p["title"] for p in picks] == [f"Film {n}" for n in range(1, 41)]


def test_one_persons_outcomes_match_their_share_of_everyones(sessions):
    """The person's page resolves their titles alone. A play resolves through a rating key that only
    somebody else's pick records, so the key map must not be narrowed to the person."""
    now = datetime.now(UTC)
    with sessions() as session:
        session.add(User(id=2, plex_account_id=200, username="mike", slug="mike", user_type="shared"))
        session.add(_pick(550, created=now - timedelta(days=9), max_percent=40))
        session.flush()
        mine = session.query(PickRow).one()
        mine.rating_key, mine.watched_at = 0, now - timedelta(days=8)
        theirs = _pick(550, created=now - timedelta(days=9), watched_at=now - timedelta(days=8))
        theirs.user_id = 2
        session.add(theirs)
        session.add(
            WatchSession(
                plex_account_id=100,
                session_key="1",
                rating_key=550,
                media_type="movie",
                started_at=now,
                last_seen_at=now,
            )
        )
        session.commit()
        everyone = resolve_outcomes(session, None)
        alone = resolve_outcomes(session, None, user_id=1)

    assert alone == {key: entry for key, entry in everyone.items() if key[0] == 1}
    assert alone[(1, 550, "movie")]["outcome"] == "watching", "the open play was resolved to the title"
