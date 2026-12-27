"""0137 marks the titles on file whose real date can no longer be told."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, columns, db_file, insert, insert_user

pytestmark = pytest.mark.real_migrations


def test_0137_marks_held_titles_and_each_first_read_and_can_be_undone_and_run_again(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0136")
    with closing(sqlite3.connect(db_file(tmp_path))) as conn, conn:
        insert_user(conn, 42)
        insert_user(conn, 43)
        one, other = (row[0] for row in conn.execute("SELECT id FROM users ORDER BY plex_account_id"))
        for user_id, tmdb_id, held, day in (
            (one, 1, 1, 9),  # held back by a switch, whatever its date
            (one, 2, 0, 5),  # there at the first read, with requests off
            (one, 3, 0, 5),
            (one, 4, 0, 7),  # added since
            (other, 5, 0, 8),  # the other person's own first read
            (other, 6, 0, 9),
        ):
            seen = f"2026-12-0{day} 10:00:00.000000"
            title = {"user_id": user_id, "tmdb_id": tmdb_id, "media": "movie", "first_seen_at": seen}
            insert(conn, "watchlist_titles", **title, before_switch=held)

    def marked() -> list[int]:
        with closing(sqlite3.connect(db_file(tmp_path))) as conn:
            query = "SELECT tmdb_id FROM watchlist_titles WHERE already_listed ORDER BY tmdb_id"
            return [tmdb_id for (tmdb_id,) in conn.execute(query)]

    command.upgrade(cfg, "0137")
    assert marked() == [1, 2, 3, 5]

    command.downgrade(cfg, "0136")
    assert "already_listed" not in columns(tmp_path, "watchlist_titles")

    command.upgrade(cfg, "0137")
    assert marked() == [1, 2, 3, 5]
