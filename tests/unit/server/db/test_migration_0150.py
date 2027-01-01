"""0150 adds where a Titles to ask for row's titles come from, and when an AI found one."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, columns, db_file, insert_user

pytestmark = pytest.mark.real_migrations


def test_0150_leaves_every_title_as_one_a_row_found_and_can_be_undone_and_run_again(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0149")
    with closing(sqlite3.connect(db_file(tmp_path))) as conn, conn:
        insert_user(conn, 42)
        conn.execute(
            "INSERT INTO missing_picks (user_id, tmdb_id, media, seen_at) VALUES (1, 11, 'movie', '2026-12-31')"
        )
        rows = conn.execute("SELECT count(*) FROM collections").fetchone()[0]
        assert rows

    command.upgrade(cfg, "0150")
    with closing(sqlite3.connect(db_file(tmp_path))) as conn:
        assert [source for (source,) in conn.execute("SELECT titles_from FROM collections")] == ["rows"] * rows
        assert list(conn.execute("SELECT ai_row_slug, ai_found_at, language FROM missing_picks")) == [("", None, "")]

    command.downgrade(cfg, "0149")
    assert "titles_from" not in set(columns(tmp_path, "collections"))
    assert not {"ai_row_slug", "ai_found_at", "language"} & set(columns(tmp_path, "missing_picks"))

    command.upgrade(cfg, "0150")
    assert "titles_from" in set(columns(tmp_path, "collections"))
