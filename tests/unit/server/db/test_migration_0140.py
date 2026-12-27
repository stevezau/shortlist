"""0140 stops a request id being issued twice, including one only a send still names."""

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


@pytest.mark.parametrize(("sent", "following"), [(None, 4), (7, 8)])
def test_0140_keeps_every_request_and_never_issues_an_id_again(tmp_path, sent, following):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0139")
    db = tmp_path / "shortlist.db"
    with closing(sqlite3.connect(db)) as conn:
        for tmdb_id in (11, 12, 13):
            _insert(conn, "request_candidates", tmdb_id=tmdb_id, media_type="movie", title=f"Film {tmdb_id}")
        if sent:
            _insert(conn, "assistant_request_dispatches", candidate_id=sent)
        before = conn.execute("select * from request_candidates order by id").fetchall()
        indexes = conn.execute("select name from sqlite_master where tbl_name = 'request_candidates'").fetchall()
        conn.commit()

    command.upgrade(cfg, "0140")

    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("select * from request_candidates order by id").fetchall() == before
        kept = conn.execute("select name from sqlite_master where tbl_name = 'request_candidates'").fetchall()
        assert set(indexes) <= set(kept)
        conn.execute("delete from request_candidates where id = 3")
        assert _insert(conn, "request_candidates", tmdb_id=14, media_type="movie") == following
