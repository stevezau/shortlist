"""The reads behind the Rows page, a row's results and "days to watch" come from an index alone.

`picks` is never pruned. A filter on a column the index lacks still returns the right answer, only by reading every
row behind it, so nothing but the query plan shows the mistake. The plans are of the SQL the code really sends.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from shortlist.server.db.models import PickRow, User, WatchEvent, WatchSession
from shortlist.server.services import report_service
from tests.db_helpers import disposing_engine
from tests.migration_helpers import db_url, run_migrations

NOW = datetime(2026, 12, 27, tzinfo=UTC)


def _pick(slug: str, *, tmdb_id: int, when: datetime) -> PickRow:
    return PickRow(
        user_id=1,
        collection_slug=slug,
        tmdb_id=tmdb_id,
        media_type="movie",
        rating_key=1,
        rank=1,
        created_at=when,
        watched_at=when,
    )


@pytest.fixture
def session(tmp_path):
    run_migrations(tmp_path)
    with disposing_engine(create_engine(db_url(tmp_path))) as engine, Session(engine) as session:
        session.add(User(id=1, plex_account_id=1, username="Ada", slug="ada"))
        # Old enough that the per-library split runs too: it is skipped while no pick has had its chance.
        for days_ago in (90, 60):
            when = NOW - timedelta(days=days_ago)
            session.add(_pick("picked", tmdb_id=days_ago, when=when))
        session.commit()
        yield session


def _sent(session: Session, read) -> list[tuple[str, tuple]]:
    """Every statement ``read`` sends, with its values."""
    sent: list[tuple[str, tuple]] = []

    def note(_conn, _cursor, statement, parameters, _context, _many):
        sent.append((statement, parameters))

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", note)
    try:
        read(session)
    finally:
        event.remove(engine, "before_cursor_execute", note)
    return sent


def _table_reads(session: Session, read) -> list[str]:
    """How SQLite reaches `picks` and the delivery snapshots in everything ``read`` asks."""
    connection = session.connection()
    plans = (connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}", values) for sql, values in _sent(session, read))
    steps = [row[3] for plan in plans for row in plan]
    return [step for step in steps if step.startswith(("SEARCH picks", "SCAN picks", "SEARCH row_del", "SCAN row_del"))]


@pytest.mark.parametrize(
    "read",
    [
        pytest.param(lambda s: report_service.last_delivered(s, ["picked", "popular"]), id="the Rows page"),
        pytest.param(lambda s: report_service.row_effectiveness(s, "picked", now=NOW), id="a row's results"),
        pytest.param(lambda s: report_service._median_days_to_watch(s, NOW - timedelta(days=365)), id="days to watch"),
    ],
)
def test_no_read_goes_to_the_table(session, read):
    steps = _table_reads(session, read)

    assert steps
    assert [step for step in steps if "COVERING INDEX" not in step] == []


def test_the_dashboards_outcomes_find_the_started_picks_through_indexes(session):
    """Two IS NOT NULLs joined by OR read every pick, whatever indexes exist."""
    steps = _table_reads(session, lambda s: report_service.resolve_outcomes(s, NOW - timedelta(days=30)))

    assert any("ix_picks_max_percent" in step for step in steps)
    assert [step for step in steps if step.startswith("SCAN")] == []


@pytest.mark.parametrize("count", [report_service._watched_count, report_service._finished_count])
def test_counting_every_watch_on_record_goes_straight_to_the_watched_picks(session, count):
    """Nearly every pick is never watched, and a lone IS NOT NULL reads them all."""
    steps = _table_reads(session, lambda s: count(s, None))

    assert steps
    assert [step for step in steps if step.startswith("SCAN")] == []


def test_one_report_reads_the_delivery_records_once(session):
    """The recent watches and the gave-up count each ask which title a play was of, about different plays."""
    session.add(WatchEvent(plex_account_id=1, rating_key=11, media_type="movie", viewed_at=NOW, source="history"))
    session.add(User(id=2, plex_account_id=2, username="Sam", slug="sam"))
    sitting = {"session_key": "1", "media_type": "movie", "started_at": NOW, "last_seen_at": NOW}
    session.add(WatchSession(plex_account_id=2, rating_key=22, **sitting))
    session.flush()

    sent = _sent(session, lambda s: report_service.effectiveness(s, "all"))

    records = [(sql, values) for sql, values in sent if "json_each(row_delivery_snapshots.picks)" in sql]
    assert len(records) == 1
    assert "[11, 22]" in records[0][1], "one read has to answer for both"


def test_a_rows_first_and_last_pick_are_asked_for_apart(session):
    """Asked for together, SQLite reads every pick of the row. The plan looks the same either way."""
    picks = [sql.lower() for sql, _values in _sent(session, lambda s: report_service.last_delivered(s, ["picked"]))]
    picks = [sql for sql in picks if "from picks" in " ".join(sql.split())]

    assert len(picks) == 2
    assert [sql for sql in picks if "min(" in sql and "max(" in sql] == []


def test_first_and_last_delivery_are_each_rows_own(session):
    session.add(_pick("popular", tmdb_id=5, when=NOW))
    session.flush()

    span = report_service._delivery_span(session, ["picked", "popular", "never_ran"])

    assert span == {"picked": (NOW - timedelta(days=90), NOW - timedelta(days=60)), "popular": (NOW, NOW)}
