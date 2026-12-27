"""The reads behind the Rows page, a row's results and "days to watch" come from an index alone.

`picks` is never pruned. A filter on a column the index lacks still returns the right answer, only by reading every
row behind it, so nothing but the query plan shows the mistake. The plans are of the SQL the code really sends.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from shortlist.server.db.models import PickRow, User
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
        pytest.param(lambda s: report_service._avg_days_to_watch(s, NOW - timedelta(days=365)), id="days to watch"),
        pytest.param(
            lambda s: report_service._grouped_union(
                s,
                [report_service.PickRow.user_id],
                report_service._TITLE,
                report_service._finished_in(NOW - timedelta(days=365)),
                [report_service.SharedRowWatch.user_id],
                report_service._SHARED_TITLE,
                report_service._shared_finished_in(NOW - timedelta(days=365)),
            ),
            id="what each person finished",
        ),
    ],
)
def test_no_read_goes_to_the_table(session, read):
    steps = _table_reads(session, read)

    assert steps
    assert [step for step in steps if "COVERING INDEX" not in step] == []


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
