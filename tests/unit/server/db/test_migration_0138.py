"""0138 adds the address the owner may type for a person, and when they stopped the emails."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, columns, db_file, insert_user

pytestmark = pytest.mark.real_migrations


def test_0138_adds_an_empty_address_and_can_be_undone_and_run_again(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0137")
    with closing(sqlite3.connect(db_file(tmp_path))) as conn, conn:
        insert_user(conn, 42)

    command.upgrade(cfg, "0138")
    with closing(sqlite3.connect(db_file(tmp_path))) as conn:
        assert list(conn.execute("SELECT email_address, email_stopped_at FROM users")) == [(None, None)]

    command.downgrade(cfg, "0137")
    assert not {"email_address", "email_stopped_at"} & set(columns(tmp_path, "users"))

    command.upgrade(cfg, "0138")
    assert {"email_address", "email_stopped_at"} <= set(columns(tmp_path, "users"))
