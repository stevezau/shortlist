"""API contract tests: the owner's backup, API-token and job actions, and who the audit says did them."""

from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration


class TestAManualBackup:
    def test_it_keeps_as_many_as_the_owner_chose(self, client: TestClient):
        assert client.put("/api/settings", json={"values": {"backup.max_keep": 20}}).status_code == 200
        backups = client.app.state.config_dir / "backups"
        backups.mkdir(exist_ok=True)
        for day in range(1, 13):
            old = backups / f"shortlist_202001{day:02d}_000000_scheduled.db"
            old.write_bytes(b"x")
            stamp = datetime(2020, 1, day, tzinfo=UTC).timestamp()
            os.utime(old, (stamp, stamp))

        r = client.post("/api/system/backups")

        assert r.status_code == 200, r.text
        assert len(list(backups.glob("shortlist_*.db"))) == 13
