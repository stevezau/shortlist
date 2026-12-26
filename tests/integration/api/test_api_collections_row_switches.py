"""`hide_watched` and `popular_days` on `/api/collections`, and on to the engine's row."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.server.catalogs.templates import get_template_definition
from tests.integration.api.api_collections_context_support import row_spec

PLEX_ROW = {"sorted_by": "plex", "pick_order": "rating"}


def test_a_new_row_has_both_off(client: TestClient):
    created = client.post("/api/collections", json={"name": "Fresh"}).json()

    assert (created["hide_watched"], created["popular_days"]) == (False, None)
    spec = row_spec(client, created["slug"])
    assert (spec.hide_watched, spec.popular_days) == (False, None)


def test_both_round_trip_through_a_patch_to_the_engine(client: TestClient):
    created = client.post("/api/collections", json={"name": "Popular", "build": "shared", **PLEX_ROW}).json()

    patched = client.patch(
        f"/api/collections/{created['id']}", json={"name": "Popular", "hide_watched": True, "popular_days": 90}
    )

    assert patched.status_code == 200, patched.json()
    assert (patched.json()["hide_watched"], patched.json()["popular_days"]) == (True, 90)
    spec = row_spec(client, created["slug"])
    assert (spec.hide_watched, spec.popular_days) == (True, 90)


@pytest.mark.parametrize("body", [{}, {**PLEX_ROW, "rewatch": True}])
def test_hiding_watched_needs_a_plex_sorted_row_that_is_not_watch_it_again(client: TestClient, body: dict):
    response = client.post("/api/collections", json={"name": "Nope", "hide_watched": True, **body})

    assert response.status_code == 422
    assert "Hide titles each person has watched" in response.json()["detail"]


def test_only_the_two_windows_are_accepted(client: TestClient):
    assert client.post("/api/collections", json={"name": "X", "popular_days": 7}).status_code == 422


def test_the_popular_template_starts_at_thirty_days():
    assert get_template_definition("popular-here").values["popular_days"] == 30
