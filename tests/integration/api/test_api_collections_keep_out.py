"""Keeping other rows' titles out of a row without a theme: which kinds of row take it."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.integration.api.api_collections_context_support import row_spec
from tests.integration.api.api_collections_support import plain_row

#: Rows that do not pick from a pool for one person.
REFUSED = {
    "requests": {"requests_row": True},
    "watchlist": {"watchlist_row": True},
    "trailer": {"trailer_row": True},
    "rewatch": {"rewatch": True},
    "shared": {"build": "shared"},
}


def _patch(client: TestClient, row: dict, **fields):
    return client.patch(f"/api/collections/{row['id']}", json={"name": row["name"], **fields})


def _because(client: TestClient, **extra) -> dict:
    return plain_row(client, "Because", name_template="Because you watched {top_seed}", max_seeds=1, **extra)


class TestKeepOut:
    def test_a_because_you_watched_row_takes_it_on_create_and_patch(self, client: TestClient):
        other = plain_row(client, "Other")
        row = _because(client, avoid_rows=[other["slug"]], enabled=True)

        assert row["avoid_rows"] == [other["slug"]]
        assert row_spec(client, row["slug"]).over_time.avoid_rows == (other["slug"],)
        assert _patch(client, row, avoid_rows=[]).json()["avoid_rows"] is None
        patched = _patch(client, row, avoid_rows=[other["slug"]])
        assert patched.status_code == 200, patched.text
        assert patched.json()["avoid_rows"] == [other["slug"]]

    @pytest.mark.parametrize("kind", REFUSED.values(), ids=REFUSED)
    def test_other_kinds_refuse_it(self, client: TestClient, kind):
        other = plain_row(client, "Other")

        created = client.post("/api/collections", json={"name": "x", "avoid_rows": [other["slug"]], **kind})

        assert created.status_code == 422, created.text
        assert "keep other rows' titles out" in created.text

    @pytest.mark.parametrize("kind", ["rewatch", "shared"])
    def test_a_row_switched_to_a_kind_without_it_has_it_cleared(self, client: TestClient, kind):
        other = plain_row(client, "Other")
        row = plain_row(client, "Mine", avoid_rows=[other["slug"]])

        # The editor re-sends every field, the old value included.
        patched = _patch(client, row, avoid_rows=[other["slug"]], **REFUSED[kind])

        assert patched.status_code == 200, patched.text
        assert patched.json()["avoid_rows"] is None

    def test_a_switch_that_does_not_send_it_clears_it_too(self, client: TestClient):
        other = plain_row(client, "Other")
        row = plain_row(client, "Mine", avoid_rows=[other["slug"]])

        assert _patch(client, row, rewatch=True).json()["avoid_rows"] is None
