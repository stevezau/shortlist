"""0142 lets `collections.min_titles` be dropped without copying the table (#333)."""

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


class TestKeepRowIdsUnique0142:
    def test_going_back_drops_the_column_and_never_reuses_an_id(self, tmp_path: Path):
        run_migrations(tmp_path)
        assert "AUTOINCREMENT" in _table_sql(tmp_path)

        command.downgrade(alembic_config(tmp_path), "0140")

        assert "min_titles" not in columns(tmp_path, "collections")
        assert "AUTOINCREMENT" in _table_sql(tmp_path)

    def test_a_database_that_went_back_one_step_gets_the_column_again(self, tmp_path: Path):
        upgrade_to(alembic_config(tmp_path), "0141")
        assert "min_titles" in columns(tmp_path, "collections")
        run_migrations(tmp_path)
        command.downgrade(alembic_config(tmp_path), "0141")
        assert "min_titles" not in columns(tmp_path, "collections")

        run_migrations(tmp_path)

        assert columns(tmp_path, "collections")["min_titles"] == (False, None)
        assert "AUTOINCREMENT" in _table_sql(tmp_path)
