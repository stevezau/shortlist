"""0142 adds `collections.min_titles` (#333): nullable, so every existing row stays off."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, columns, run_migrations, upgrade_to

pytestmark = pytest.mark.real_migrations


def _table_sql(tmp_path: Path) -> str:
    with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
        return con.execute("SELECT sql FROM sqlite_master WHERE name = 'collections'").fetchone()[0]


class TestRowMinTitles0142:
    def test_existing_rows_are_off_and_keep_their_data(self, tmp_path: Path):
        upgrade_to(alembic_config(tmp_path), "0141")
        with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
            before = con.execute("SELECT id, slug, name FROM collections").fetchall()
        assert before
        assert "min_titles" not in columns(tmp_path, "collections")

        run_migrations(tmp_path)

        assert columns(tmp_path, "collections")["min_titles"] == (False, None)
        with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
            after = con.execute("SELECT id, slug, name, min_titles FROM collections").fetchall()
        assert [row[:3] for row in after] == before
        assert all(row[3] is None for row in after)

    def test_going_back_drops_the_column_and_never_reuses_an_id(self, tmp_path: Path):
        run_migrations(tmp_path)
        assert "AUTOINCREMENT" in _table_sql(tmp_path)

        command.downgrade(alembic_config(tmp_path), "0141")

        assert "min_titles" not in columns(tmp_path, "collections")
        assert "AUTOINCREMENT" in _table_sql(tmp_path)

        run_migrations(tmp_path)

        assert columns(tmp_path, "collections")["min_titles"] == (False, None)
        assert "AUTOINCREMENT" in _table_sql(tmp_path)
