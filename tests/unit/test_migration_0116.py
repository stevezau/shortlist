"""0116 adds collections.requests_early_refresh, switched ON for every existing row."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, columns, insert

pytestmark = pytest.mark.real_migrations


def test_0116_adds_the_column_on_for_existing_rows_and_downgrade_removes_it(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0115")
    db = tmp_path / "shortlist.db"
    with closing(sqlite3.connect(db)) as conn:
        insert(conn, "collections")
        conn.commit()
    assert "requests_early_refresh" not in columns(tmp_path, "collections")

    command.upgrade(cfg, "0116")

    assert "requests_early_refresh" in columns(tmp_path, "collections")
    with closing(sqlite3.connect(db)) as conn:
        flags = conn.execute("select requests_early_refresh from collections").fetchall()
    assert flags
    assert set(flags) == {(1,)}

    command.downgrade(cfg, "0115")
    assert "requests_early_refresh" not in columns(tmp_path, "collections")
    command.upgrade(cfg, "0116")
    assert "requests_early_refresh" in columns(tmp_path, "collections")
