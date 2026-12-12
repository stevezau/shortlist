"""`sorted_by` on `/api/collections`: who sorts a row, Shortlist or Plex."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.server.services.context_builder import ContextBuilder
from shortlist.server.services.season_catalogue import load_catalogue
from shortlist.server.services.sse import EventBus
from shortlist.server.settings_store import SettingsStore

pytestmark = pytest.mark.integration

REFUSAL = (
    "Plex can only sort a row by rating, release date or shuffle. Choose one of those orders, or let Shortlist sort it."
)


def _spec(client: TestClient, slug: str):
    builder = ContextBuilder(client.app.state.sessions, client.app.state.secrets, EventBus())
    with client.app.state.sessions() as session:
        specs = builder._build_rows(
            session, SettingsStore(session, client.app.state.secrets), catalogue=load_catalogue(session)
        )
    return next(s for s in specs if s.slug == slug)


class TestSortedBy:
    def test_a_new_row_is_sorted_by_shortlist(self, client: TestClient):
        created = client.post("/api/collections", json={"name": "Fresh"})

        assert created.status_code == 201
        assert created.json()["sorted_by"] == "shortlist"
        assert _spec(client, created.json()["slug"]).sorted_by == "shortlist"

    @pytest.mark.parametrize("order", ["rating", "newest", "shuffle"])
    def test_plex_sorting_round_trips_and_reaches_the_engine(self, client: TestClient, order: str):
        created = client.post(
            "/api/collections", json={"name": f"Plex {order}", "sorted_by": "plex", "pick_order": order}
        )

        assert created.status_code == 201, created.json()
        assert created.json()["sorted_by"] == "plex"
        assert client.get("/api/collections").json()[-1]["sorted_by"] == "plex"
        spec = _spec(client, created.json()["slug"])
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

    @pytest.mark.parametrize("kind", ["requests_row", "watchlist_row"])
    def test_a_requests_or_watchlist_row_stays_with_shortlist(self, client: TestClient, kind: str):
        body = {"name": "n", "build": "per_person", kind: True, "size": 20, "sorted_by": "plex", "pick_order": "newest"}

        refused = client.post("/api/collections", json=body)

        assert refused.status_code == 422
        assert refused.json()["detail"] == (
            "Plex can't sort a requests or watchlist row. Set Who sorts this row to Shortlist."
        )
        assert client.post("/api/collections", json={**body, "sorted_by": "shortlist"}).status_code == 201
