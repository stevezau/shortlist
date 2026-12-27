"""`GET /api/collections/wizard-facts`."""

from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from tests.integration.api.api_collections_support import add_people


def test_the_owner_reads_the_facts(client: TestClient, monkeypatch):
    monkeypatch.setattr(client.app.state.run_service, "build_plex_reader", lambda: None)
    before = client.get("/api/collections/wizard-facts").json()["people"]
    add_people(client, "alex", "sam")

    response = client.get("/api/collections/wizard-facts")

    assert response.status_code == 200, response.text
    facts = response.json()
    assert set(facts) == {
        "people",
        "home_people",
        "films",
        "shows",
        "watched_by_two",
        "watched_by_three",
        "watchlists",
        "next_season",
        "ai",
    }
    assert facts["people"] == before + 2
    assert set(facts["next_season"]) == {"name", "emoji", "starts", "day"}
    assert date.fromisoformat(facts["next_season"]["starts"]) <= date.fromisoformat(facts["next_season"]["day"])


def test_signed_out_is_refused(client: TestClient):
    client.cookies.clear()

    assert client.get("/api/collections/wizard-facts").status_code == 401
