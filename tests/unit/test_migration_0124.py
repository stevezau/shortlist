"""0124 stops a run id being issued twice, including ids only the ledgers still remember."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.migration_helpers import alembic_config

pytestmark = pytest.mark.real_migrations


def _insert(conn: sqlite3.Connection, table: str, **given: object) -> int:
    """A raw insert with every other required column filled, at the schema of the revision under test."""
    row = dict(given)
    for _, name, kind, notnull, default, pk in conn.execute(f"pragma table_info({table})").fetchall():
        if notnull and default is None and not pk and name not in row:
            row[name] = 0 if "INT" in kind.upper() or "BOOL" in kind.upper() else "{}"
    names = ", ".join(row)
    cursor = conn.execute(f"insert into {table} ({names}) values ({', '.join('?' * len(row))})", list(row.values()))
    return cursor.lastrowid


@pytest.mark.parametrize(
    ("table", "values"),
    [
        ("assistant_run_calls", {"run_id": 7}),
        ("events", {"message": '{"run_id": 7}'}),
    ],
)
def test_0124_issues_ids_above_every_one_still_on_record(tmp_path, table, values):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0123")
    db = tmp_path / "shortlist.db"
    with closing(sqlite3.connect(db)) as conn:
        kept = _insert(conn, "runs")
        _insert(conn, "run_log_lines", run_id=kept, seq=1)
        _insert(conn, table, **values)
        conn.commit()

    command.upgrade(cfg, "0124")

    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("select count(*) from run_log_lines where run_id = ?", (kept,)).fetchone() == (1,)
        conn.execute("delete from run_log_lines")
        conn.execute("delete from runs")
        assert _insert(conn, "runs") == 8


def test_0124_keeps_ids_unique_across_a_downgrade_and_a_second_upgrade(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0124")
    db = tmp_path / "shortlist.db"
    with closing(sqlite3.connect(db)) as conn:
        first = _insert(conn, "runs")
        conn.execute("delete from runs")
        conn.commit()

    command.downgrade(cfg, "0123")
    command.upgrade(cfg, "0124")

    with closing(sqlite3.connect(db)) as conn:
        assert _insert(conn, "runs") == first + 1
