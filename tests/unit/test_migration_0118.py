"""0118 adds users.seerr_identity: nullable JSON, so an account chosen before it is "unverified", not lost."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.migration_helpers import alembic_config
from tests.unit.test_migration_0115 import _insert_user

pytestmark = pytest.mark.real_migrations


def _columns(db_path) -> dict[str, tuple]:
    with closing(sqlite3.connect(db_path)) as conn:
        return {row[1]: row for row in conn.execute("pragma table_info(users)")}


def test_0118_adds_seerr_identity_nullable(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0117")
    db = tmp_path / "shortlist.db"
    with closing(sqlite3.connect(db)) as conn:
        _insert_user(conn, 1001, seerr_user_id=12)
        conn.commit()
    assert "seerr_identity" not in _columns(db)

    command.upgrade(cfg, "0118")

    column = _columns(db)["seerr_identity"]
    assert column[3] == 0  # not NOT NULL
    with closing(sqlite3.connect(db)) as conn:
        # The chosen account survives with no identity: it behaves as before until a run records one.
        assert conn.execute("select seerr_user_id, seerr_identity from users").fetchone() == (12, None)

    command.downgrade(cfg, "0117")
    assert "seerr_identity" not in _columns(db)
    command.upgrade(cfg, "0118")
    assert "seerr_identity" in _columns(db)


def test_0118_upgrade_is_idempotent_after_a_crash(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0118")
    command.stamp(cfg, "0117")  # the column landed, the version write did not

    command.upgrade(cfg, "0118")

    assert "seerr_identity" in _columns(tmp_path / "shortlist.db")
