"""`sorted_by` on `/api/collections`: who sorts a row, Shortlist or Plex."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.models import plex_sort
from tests.integration.api.api_collections_context_support import row_spec

REFUSAL = (
    "Plex can only sort by rating, release date or shuffle. Pick one of those orders, or let Shortlist sort the row."
)


class TestSortedBy:
    def test_a_new_row_is_sorted_by_shortlist(self, client: TestClient):
        created = client.post("/api/collections", json={"name": "Fresh"})

        assert created.status_code == 201
        assert created.json()["sorted_by"] == "shortlist"
        assert row_spec(client, created.json()["slug"]).sorted_by == "shortlist"

    @pytest.mark.parametrize("order", ["rating", "newest", "shuffle"])
    def test_plex_sorting_round_trips_and_reaches_the_engine(self, client: TestClient, order: str):
        created = client.post(
            "/api/collections", json={"name": f"Plex {order}", "sorted_by": "plex", "pick_order": order}
        )

        assert created.status_code == 201, created.json()
        assert created.json()["sorted_by"] == "plex"
        assert client.get("/api/collections").json()[-1]["sorted_by"] == "plex"
        spec = row_spec(client, created.json()["slug"])
        assert (spec.sorted_by, spec.pick_order) == ("plex", order)

    @pytest.mark.parametrize("order", ["best", "new_first", "rotate"])
    def test_plex_cannot_sort_by_an_order_only_shortlist_applies(self, client: TestClient, order: str):
        response = client.post("/api/collections", json={"name": "Nope", "sorted_by": "plex", "pick_order": order})

        assert response.status_code == 422
        assert response.json()["detail"] == REFUSAL

    def test_a_patch_is_judged_on_the_merged_row(self, client: TestClient):
        created = client.post("/api/collections", json={"name": "Merge", "pick_order": "best"}).json()

        refused = client.patch(f"/api/collections/{created['id']}", json={"name": "Merge", "sorted_by": "plex"})
        accepted = client.patch(
            f"/api/collections/{created['id']}", json={"name": "Merge", "sorted_by": "plex", "pick_order": "rating"}
        )
        back = client.patch(
            f"/api/collections/{created['id']}", json={"name": "Merge", "sorted_by": "shortlist", "pick_order": "best"}
        )

        assert refused.status_code == 422
        assert accepted.status_code == 200 and accepted.json()["sorted_by"] == "plex"
        assert back.status_code == 200 and back.json()["sorted_by"] == "shortlist"

    def test_an_unknown_value_is_refused(self, client: TestClient):
        assert client.post("/api/collections", json={"name": "X", "sorted_by": "bogus"}).status_code == 422

    def test_a_requests_row_stays_with_shortlist(self, client: TestClient):
        body = {
            "name": "n",
            "build": "per_person",
            "requests_row": True,
            "size": 20,
            "sorted_by": "plex",
            "pick_order": "newest",
        }

        refused = client.post("/api/collections", json=body)

        assert refused.status_code == 422
        assert refused.json()["detail"] == "Plex can't sort a requests row. Set Who sorts this row to Shortlist."
        assert client.post("/api/collections", json={**body, "sorted_by": "shortlist"}).status_code == 201

    @pytest.mark.parametrize("kind", ["watchlist_row", "trailer_row"])
    def test_plex_can_sort_a_watchlist_or_trailer_row(self, client: TestClient, kind: str):
        created = client.post("/api/collections", json={"name": "n", "build": "per_person", kind: True}).json()

        no_order = client.patch(f"/api/collections/{created['id']}", json={"name": "n", "sorted_by": "plex"})
        saved = client.patch(
            f"/api/collections/{created['id']}", json={"name": "n", "sorted_by": "plex", "pick_order": "shuffle"}
        )

        assert no_order.status_code == 422
        assert saved.status_code == 200, saved.json()
        assert plex_sort(row_spec(client, created["slug"])) == "random"

    @pytest.mark.parametrize("order", ["rating", "newest"])
    def test_plex_can_only_shuffle_a_trailer_row(self, client: TestClient, order: str):
        body = {"name": "n", "build": "per_person", "trailer_row": True, "sorted_by": "plex", "pick_order": order}

        refused = client.post("/api/collections", json=body)

        assert refused.status_code == 422
        assert refused.json()["detail"] == "Plex can only shuffle a Titles to ask for row. Set its order to shuffle."

    def test_a_trailer_row_cannot_hide_watched_titles(self, client: TestClient):
        body = {"name": "n", "build": "per_person", "trailer_row": True, "sorted_by": "plex", "pick_order": "shuffle"}

        refused = client.post("/api/collections", json={**body, "hide_watched": True})

        assert refused.status_code == 422
        assert "Titles to ask for row" in refused.json()["detail"]
