"""0118 adds users.seerr_identity: nullable JSON, so an account chosen before it is "unverified", not lost."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, columns, insert_user

pytestmark = pytest.mark.real_migrations


def test_0118_adds_seerr_identity_nullable(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0117")
    db = tmp_path / "shortlist.db"
    with closing(sqlite3.connect(db)) as conn:
        insert_user(conn, 1001, seerr_user_id=12)
        conn.commit()
    assert "seerr_identity" not in columns(tmp_path, "users")

    command.upgrade(cfg, "0118")

    required, _default = columns(tmp_path, "users")["seerr_identity"]
    assert not required
    with closing(sqlite3.connect(db)) as conn:
        # The chosen account survives with no identity: it behaves as before until a run records one.
        assert conn.execute("select seerr_user_id, seerr_identity from users").fetchone() == (12, None)

    command.downgrade(cfg, "0117")
    assert "seerr_identity" not in columns(tmp_path, "users")
    command.upgrade(cfg, "0118")
    assert "seerr_identity" in columns(tmp_path, "users")


def test_0118_upgrade_is_idempotent_after_a_crash(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0118")
    command.stamp(cfg, "0117")  # the column landed, the version write did not

    command.upgrade(cfg, "0118")

    assert "seerr_identity" in columns(tmp_path, "users")
