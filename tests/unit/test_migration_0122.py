"""0122 puts back the indexes an interrupted upgrade left out."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from alembic import command

from tests.migration_helpers import alembic_config, database_at, db_file


def _indexes(config_dir: Path) -> dict[str, str]:
    with closing(sqlite3.connect(db_file(config_dir))) as con:
        return dict(con.execute("SELECT name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL"))


def _database_without_indexes(config_dir: Path) -> dict[str, str]:
    """A database at 0121 with every index dropped; returns the indexes it had."""
    db_file(config_dir).write_bytes(database_at("0121"))
    before = _indexes(config_dir)
    with closing(sqlite3.connect(db_file(config_dir))) as con, con:
        for name in before:
            con.execute(f"DROP INDEX {name}")
    return before


def test_every_missing_index_comes_back_as_it_was(tmp_path: Path):
    before = _database_without_indexes(tmp_path)

    command.upgrade(alembic_config(tmp_path), "0122")

    after = _indexes(tmp_path)
    assert set(after) == set(before)
    assert {name: _normalised(sql) for name, sql in after.items()} == {
        name: _normalised(sql) for name, sql in before.items()
    }


def test_duplicates_leave_the_unique_index_out_instead_of_stopping_the_boot(tmp_path: Path):
    _database_without_indexes(tmp_path)
    with closing(sqlite3.connect(db_file(tmp_path))) as con, con:
        con.execute("INSERT INTO themes (slug, name) VALUES ('twice', 'a'), ('twice', 'b')")

    command.upgrade(alembic_config(tmp_path), "0122")

    indexes = _indexes(tmp_path)
    assert "ix_themes_slug" not in indexes
    assert "ix_users_slug" in indexes


def _normalised(sql: str) -> str:
    return " ".join(sql.replace('"', "").split())
