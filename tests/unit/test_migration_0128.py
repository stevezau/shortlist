"""0128 drops the two shared-row columns nothing reads and keeps every stored run."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from alembic import command

from tests.migration_helpers import alembic_config


def _state(path) -> tuple[set[str], list[tuple]]:
    with closing(sqlite3.connect(path)) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(run_shared_rows)")}
        rows = db.execute("SELECT run_id, collection_slug, row_title FROM run_shared_rows").fetchall()
    return columns, rows


def test_the_columns_go_and_the_stored_runs_stay(tmp_path):
    config = alembic_config(tmp_path)
    command.upgrade(config, "0127")
    path = tmp_path / "shortlist.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO runs (id, trigger, status, stats, dry_run, started_at) "
            "VALUES (1, 'manual', 'ok', '{}', 0, '2026-01-01 00:00:00')"
        )
        db.execute(
            "INSERT INTO run_shared_rows (run_id, collection_slug, row_title, audience, muted) "
            "VALUES (1, 'popular', 'Popular', '[7]', NULL)"
        )

    command.upgrade(config, "0128")

    columns, rows = _state(path)
    assert not {"audience", "muted"} & columns
    assert rows == [(1, "popular", "Popular")]


def test_a_downgrade_adds_the_columns_back_empty(tmp_path):
    config = alembic_config(tmp_path)
    command.upgrade(config, "0128")

    command.downgrade(config, "0127")

    assert {"audience", "muted"} <= _state(tmp_path / "shortlist.db")[0]
