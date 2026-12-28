"""Looking for a slug no row has used never reads the traces kept beside `rows_considered`.

The answer is right either way, only seconds later on a long run history and with the write lock held, so nothing but
the query plan shows the mistake. The plans are of the SQL the code really sends.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from shortlist.server.db.models import Run, RunUser, User
from shortlist.server.services.rows.editing import unique_slug
from tests.db_helpers import disposing_engine
from tests.migration_helpers import db_url, run_migrations


@pytest.fixture
def session(tmp_path):
    run_migrations(tmp_path)
    with disposing_engine(create_engine(db_url(tmp_path))) as engine, Session(engine) as session:
        session.add(User(id=1, plex_account_id=1, username="Ada", slug="ada"))
        session.add(Run(id=1, trigger="manual", status="ok", started_at=datetime(2026, 12, 28, tzinfo=UTC)))
        session.flush()
        session.add(RunUser(run_id=1, user_id=1, status="skipped", rows_considered={"slow_burn": "not_due"}))
        session.commit()
        yield session


def test_run_history_is_read_from_the_index_alone(session):
    sent: list[tuple[str, tuple]] = []

    def note(_conn, _cursor, statement, parameters, _context, _many):
        sent.append((statement, parameters))

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", note)
    try:
        assert unique_slug(session, "movie_night") == "movie_night"
    finally:
        event.remove(engine, "before_cursor_execute", note)

    connection = session.connection()
    plans = (connection.exec_driver_sql(f"EXPLAIN QUERY PLAN {sql}", values) for sql, values in sent)
    steps = [row[3] for plan in plans for row in plan if "run_users" in row[3]]
    assert steps
    assert [step for step in steps if "COVERING INDEX" not in step] == []


def test_a_slug_only_run_history_names_is_still_taken(session):
    assert unique_slug(session, "slow_burn") == "slow_burn_2"
