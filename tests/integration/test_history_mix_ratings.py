"""The history-mix preview judges whether to trust a person's ratings over the same titles a run does."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.models import MediaType, UserProfile, UserType, WatchedItem

pytestmark = pytest.mark.integration

NOW = datetime.now(UTC)


def _watch(title: str, days_ago: int, tmdb_id: int, *, rating: float) -> WatchedItem:
    return WatchedItem(
        title=title,
        media_type=MediaType.MOVIE,
        watched_at=NOW - timedelta(days=days_ago),
        tmdb_id=tmdb_id,
        user_rating=rating,
    )


def test_ratings_on_shows_only_played_earlier_count_towards_trust(client: TestClient, monkeypatch):
    """Alone, one low rating is too few to judge and is believed. The fractional ratings on titles played
    earlier make the account look tool-written, so a run ignores the low one; the preview must too."""
    history = [_watch("Rated Low", 1, 101, rating=2.0)]
    earlier = [_watch(f"Earlier {n}", 500 + n, 200 + n, rating=6.3) for n in range(5)]

    def profile_for(session, user_id):
        return UserProfile(
            username="sarah", plex_account_id=1, user_type=UserType.SHARED, history=history, played_earlier=earlier
        )

    monkeypatch.setattr(client.app.state.run_service, "profile_with_history", profile_for)
    client.put("/api/settings", json={"values": {"recommendations.use_plex_ratings": True}})
    uid = next(u["id"] for u in client.get("/api/users").json() if u["slug"] == "sarah")
    cid = client.get(f"/api/users/{uid}/rows").json()[0]["collection_id"]

    response = client.get(f"/api/users/{uid}/history-mix", params={"collection_id": cid})

    assert response.status_code == 200, response.text
    assert [t["title"] for t in response.json()["recent"]] == ["Rated Low"]
