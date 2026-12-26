"""The Requests page's Watchlist facts: who has a title, the filter, and who can't be read."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from shortlist.server.db.models import PickOffer, RequestCandidate, User, WatchlistTitle
from shortlist.server.settings_store import WATCHLIST_STATE_KEY, SettingsStore


def _seed(client: TestClient) -> None:
    now = datetime(2026, 1, 2, tzinfo=UTC)
    with client.app.state.sessions() as session:
        sarah = session.query(User).filter_by(username="sarah").one()
        mike = session.query(User).filter_by(username="mike").one()  # switched off
        for tmdb_id in (1, 2):
            session.add(RequestCandidate(tmdb_id=tmdb_id, media_type="movie", title=f"Film {tmdb_id}"))
        session.add(WatchlistTitle(user_id=sarah.id, tmdb_id=1, media="movie", first_seen_at=now))
        session.add(WatchlistTitle(user_id=mike.id, tmdb_id=2, media="movie", first_seen_at=now))
        session.add(PickOffer(user_id=sarah.id, tmdb_id=1, media="movie", channel="email"))
        SettingsStore(session, client.app.state.secrets).set_in_transaction(
            WATCHLIST_STATE_KEY, {"people": {str(sarah.id): "private", str(mike.id): "failed"}, "read_at": None}
        )
        session.commit()


def test_a_title_says_whose_watchlist_it_is_on_and_the_filter_keeps_it(client: TestClient):
    _seed(client)

    page = client.get("/api/requests").json()
    filtered = client.get("/api/requests", params={"watchlist": True}).json()

    by_title = {item["title"]: item["watchlist"] for item in page["items"]}
    assert [(w["name"], w["offered"]) for w in by_title["Film 1"]] == [("sarah", "email")]
    assert by_title["Film 2"] == []
    assert page["on_watchlist"] == 1
    assert [item["title"] for item in filtered["items"]] == ["Film 1"]
    assert filtered["total"] == 1 and filtered["on_watchlist"] == 1


def test_the_status_names_only_people_switched_on(client: TestClient):
    _seed(client)

    status = client.get("/api/requests/watchlists").json()

    assert status["active"] is False
    assert [(p["name"], p["why"]) for p in status["unread"]] == [("sarah", "private")]
