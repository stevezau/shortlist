"""0113 adds the nullable per-row season count and keeps every existing row."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command
from sqlalchemy.orm import Session

from shortlist.server.db.models import Collection
from shortlist.server.db.session import make_engine
from tests.db_helpers import disposing_engine, insert_legacy
from tests.migration_helpers import alembic_config, columns

pytestmark = pytest.mark.real_migrations


def test_0113_adds_a_nullable_column_and_downgrade_removes_it(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0112")
    db = tmp_path / "shortlist.db"
    with disposing_engine(make_engine(tmp_path)) as engine, Session(engine) as session:
        # A core insert: the ORM would also write the column this migration adds.
        insert_legacy(session, Collection, [{"id": 500, "slug": "s", "name": "S"}])
        for cid, mode in ((501, "firstSeason"), (502, "lastSeason"), (503, "pilot")):
            insert_legacy(
                session, Collection, [{"id": cid, "slug": f"s{cid}", "name": f"S{cid}", "req_sonarr_monitor": mode}]
            )
        session.commit()
    assert "req_season_count" not in columns(tmp_path, "collections")

    command.upgrade(cfg, "0113")

    assert "req_season_count" in columns(tmp_path, "collections")
    with closing(sqlite3.connect(db)) as conn:
        counts = dict(conn.execute("select id, req_season_count from collections where id >= 500").fetchall())
    # A row that chose First/Last Season chose ONE season — the only thing those meant before the count
    # existed — so it is pinned at 1 rather than left to follow a global count raised later.
    assert counts == {500: None, 501: 1, 502: 1, 503: None}

    command.downgrade(cfg, "0112")
    assert "req_season_count" not in columns(tmp_path, "collections")
    command.upgrade(cfg, "0113")
    assert "req_season_count" in columns(tmp_path, "collections")
