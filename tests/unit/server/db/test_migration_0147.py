"""0147 adds the name a person sees for themselves."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, columns, db_file, insert_user

pytestmark = pytest.mark.real_migrations


def test_0147_adds_an_empty_name_and_can_be_undone_and_run_again(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0146")
    with closing(sqlite3.connect(db_file(tmp_path))) as conn, conn:
        insert_user(conn, 42)

    command.upgrade(cfg, "0147")
    with closing(sqlite3.connect(db_file(tmp_path))) as conn:
        assert list(conn.execute("SELECT shown_name FROM users")) == [(None,)]

    command.downgrade(cfg, "0146")
    assert "shown_name" not in set(columns(tmp_path, "users"))

    command.upgrade(cfg, "0147")
    assert "shown_name" in set(columns(tmp_path, "users"))
