"""The minimum number of titles of an Explore or trailer row (#333): the API field and what reaches a run."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.integration.api.api_collections_context_support import row_spec
from tests.integration.api.api_collections_support import ai_row, make_theme, plain_row


def _patch(client: TestClient, row: dict, **fields):
    return client.patch(f"/api/collections/{row['id']}", json={"name": row["name"], **fields})


class TestMinTitles:
    def test_it_is_off_on_a_new_row_and_round_trips(self, client: TestClient):
        off = ai_row(client, make_theme(client), "Off")
        row = ai_row(client, make_theme(client, "Heists"), theme_mode="explore", min_titles=5)

        listed = next(r for r in client.get("/api/collections").json() if r["id"] == row["id"])
        patched = _patch(client, row, min_titles=40)

        assert off["min_titles"] is None
        assert (row["min_titles"], listed["min_titles"]) == (5, 5)
        assert patched.status_code == 200, patched.text
        assert patched.json()["min_titles"] == 40
        assert _patch(client, row, min_titles=None).json()["min_titles"] is None

    @pytest.mark.parametrize("value", [1, 41])
    def test_out_of_range_is_refused(self, client: TestClient, value):
        body = {"name": "x", "theme_id": make_theme(client), "theme_mode": "explore", "min_titles": value}
        row = ai_row(client, make_theme(client, "Heists"), theme_mode="explore", min_titles=5)

        assert client.post("/api/collections", json=body).status_code == 422
        assert _patch(client, row, min_titles=value).status_code == 422

    def test_a_row_with_no_theme_refuses_it(self, client: TestClient):
        row = plain_row(client)

        assert client.post("/api/collections", json={"name": "y", "min_titles": 5}).status_code == 422
        assert _patch(client, row, min_titles=5).status_code == 422

    def test_a_trailer_row_takes_it_and_passes_it_to_a_run(self, client: TestClient):
        off = plain_row(client, "Soon", trailer_row=True)
        row = plain_row(client, "Sooner", trailer_row=True, enabled=True)

        patched = _patch(client, row, min_titles=4)

        assert off["min_titles"] is None
        assert patched.status_code == 200, patched.text
        assert patched.json()["min_titles"] == 4
        assert row_spec(client, row["slug"]).min_titles == 4

    def test_clearing_the_theme_clears_it(self, client: TestClient):
        row = ai_row(client, make_theme(client), theme_mode="explore", min_titles=5)

        patched = _patch(client, row, theme_id=None)

        assert patched.status_code == 200, patched.text
        assert patched.json()["min_titles"] is None

    @pytest.mark.parametrize(("mode", "expected"), [("explore", 5), ("fixed", None)])
    def test_only_an_explore_row_passes_it_to_a_run(self, client: TestClient, mode, expected):
        row = ai_row(client, make_theme(client), theme_mode=mode, min_titles=5, enabled=True)

        assert row_spec(client, row["slug"]).min_titles == expected
