"""API contract tests: the owner's backup, API-token and job actions, and who the audit says did them."""

from __future__ import annotations

import io
import os
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from shortlist.server.db.models import Collection, Event

pytestmark = pytest.mark.integration


def _actor(client: TestClient, scope: str) -> dict:
    with client.app.state.sessions() as session:
        event = session.query(Event).filter_by(scope=scope).order_by(Event.id.desc()).first()
        return event.message["actor"]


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


class TestOwnerActionsRecordWhoDidThem:
    def test_the_api_token_from_a_browser_and_from_the_token_itself(self, client: TestClient):
        token = client.post("/api/system/api-token").json()["token"]
        assert _actor(client, "api_token.create")["via"] == "browser"

        client.delete("/api/system/api-token", headers={"Authorization": f"Bearer {token}"})
        assert _actor(client, "api_token.revoke")["via"] == "api_token"

    def test_switching_support_mode_on_and_off(self, client: TestClient):
        client.post("/api/support/enable")
        client.post("/api/support/disable")

        assert _actor(client, "support.enable")["via"] == "browser"
        assert _actor(client, "support.disable")["via"] == "browser"

    def test_queueing_and_cancelling_a_restore(self, client: TestClient):
        name = client.post("/api/system/backups").json()["name"]

        client.post("/api/system/backups/restore", json={"name": name})
        client.delete("/api/system/backups/restore")

        assert _actor(client, "backup.restore_requested")["via"] == "browser"
        assert _actor(client, "backup.restore_cancelled")["via"] == "browser"

    @pytest.mark.parametrize("action", ["reject", "restore", "delete", "clear"])
    def test_an_inbox_action(self, client: TestClient, action: str):
        client.post(f"/api/requests/{action}", json={"ids": [999], "dry_run": True})

        assert _actor(client, f"requests.{action}")["via"] == "browser"

    def test_a_poster_upload(self, client: TestClient):
        with client.app.state.sessions() as session:
            row_id = session.query(Collection.id).first()[0]
        image = io.BytesIO()
        Image.new("RGB", (20, 30)).save(image, "PNG")

        r = client.post(
            f"/api/collections/{row_id}/poster/upload", files={"file": ("p.png", image.getvalue(), "image/png")}
        )

        assert r.status_code == 200, r.text
        assert _actor(client, "collection.poster")["via"] == "browser"


class TestAJobStartedInTheBackground:
    def test_it_uses_the_shared_background_drain(self, client: TestClient, monkeypatch):
        reasons: list[str] = []
        monkeypatch.setattr(
            "shortlist.server.services.jobs.drain_in_background", lambda state, reason: reasons.append(reason)
        )

        r = client.post("/api/system/jobs", json={"kind": "sync.check", "background": True})

        assert r.json()["status"] == "queued", r.text
        assert reasons == ["sync.check was started by hand"]
