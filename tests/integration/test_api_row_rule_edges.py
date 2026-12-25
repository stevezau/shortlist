"""Row edits where the check must read a row the way the engine will."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration


def _create(client: TestClient, name: str, **body) -> dict:
    created = client.post("/api/collections", json={"name": name, **body})
    assert created.status_code in (200, 201), created.text
    return created.json()


class TestAShelfEntryThatIsOffOrTop:
    """The engine ignores the `row` such an entry still carries, so a save must too."""

    @pytest.mark.parametrize("ignored", [{"enabled": False}, {"top": True}], ids=["off", "top"])
    def test_a_leftover_row_that_no_longer_exists_does_not_block_the_save(self, client: TestClient, ignored: dict):
        body = {"hub_anchor": {"2": {**ignored, "row": "no-such-row"}}}

        saved = client.post("/api/collections", json={"name": "Shelf Row", **body})

        assert saved.status_code in (200, 201), saved.text

    @pytest.mark.parametrize("ignored", [{"enabled": False}, {"top": True}], ids=["off", "top"])
    def test_a_leftover_row_on_another_row_closes_no_loop(self, client: TestClient, ignored: dict):
        first = _create(client, "Row One")
        second = _create(client, "Row Two", hub_anchor={"2": {**ignored, "row": first["slug"]}})

        saved = client.patch(
            f"/api/collections/{first['id']}",
            json={"name": "Row One", "hub_anchor": {"2": {"row": second["slug"]}}},
        )

        assert saved.status_code == 200, saved.text


class TestResendingRequestsRow:
    def test_early_refresh_the_owner_switched_off_stays_off(self, client: TestClient):
        row = _create(client, "Asked For", build="per_person", requests_row=True)
        url = f"/api/collections/{row['id']}"
        client.patch(url, json={"name": "Asked For", "requests_early_refresh": False})

        resent = client.patch(url, json={"name": "Asked For", "requests_row": True})

        assert resent.status_code == 200, resent.text
        assert resent.json()["requests_early_refresh"] is False
