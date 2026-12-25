"""0115 adds users.seerr_user_id (0 = automatic) with a unique index over the non-zero values."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, columns, indexes, insert_user

pytestmark = pytest.mark.real_migrations


def test_0115_adds_the_column_defaulting_to_automatic_and_downgrade_removes_it(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0114")
    db = tmp_path / "shortlist.db"
    with closing(sqlite3.connect(db)) as conn:
        insert_user(conn, 1001)
        conn.commit()
    assert "seerr_user_id" not in columns(tmp_path, "users")

    command.upgrade(cfg, "0115")

    assert "seerr_user_id" in columns(tmp_path, "users")
    assert "ux_users_seerr_user_id" in indexes(tmp_path, "users")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("select seerr_user_id from users where plex_account_id = 1001").fetchone() == (0,)

    command.downgrade(cfg, "0114")
    assert "seerr_user_id" not in columns(tmp_path, "users")
    assert "ux_users_seerr_user_id" not in indexes(tmp_path, "users")
    command.upgrade(cfg, "0115")
    assert "seerr_user_id" in columns(tmp_path, "users")


def test_the_unique_index_covers_chosen_accounts_only(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0115")
    db = tmp_path / "shortlist.db"
    with closing(sqlite3.connect(db)) as conn:
        insert_user(conn, 1)
        insert_user(conn, 2)  # two people on "automatic" are fine
        insert_user(conn, 3, seerr_user_id=12)
        with pytest.raises(sqlite3.IntegrityError):
            insert_user(conn, 4, seerr_user_id=12)
