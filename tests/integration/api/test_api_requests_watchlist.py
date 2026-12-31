"""The Requests page's Watchlist facts: what people asked for, what they are shown, and who can't be read."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.assistant_models import AssistantRequestDispatch
from shortlist.server.db.models import (
    Collection,
    PickOffer,
    RequestCandidate,
    TrailerFile,
    TrailerPick,
    User,
    WatchlistTitle,
)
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


def _page(client: TestClient, status: str) -> dict:
    return client.get("/api/requests", params={"status": status}).json()


def test_a_title_says_whose_watchlist_it_is_on(client: TestClient):
    _seed(client)

    by_title = {item["title"]: item["watchlist"] for item in _page(client, "pending")["items"]}

    assert [(w["name"], w["offered"]) for w in by_title["Film 1"]] == [("sarah", "email")]
    assert by_title["Film 2"] == []


def test_what_people_asked_for_is_apart_from_what_was_only_found_or_shown(client: TestClient):
    _seed(client)
    with client.app.state.sessions() as session:
        session.add(RequestCandidate(tmdb_id=3, media_type="movie", title="Film 3", status="suggested"))
        session.commit()

    asked, suggested = _page(client, "asked"), _page(client, "suggested")

    assert [item["title"] for item in asked["items"]] == ["Film 1"]
    assert {item["title"] for item in suggested["items"]} == {"Film 2", "Film 3"}
    assert {item["title"] for item in _page(client, "pending")["items"]} == {"Film 1", "Film 2"}
    counts = {"pending": 2, "asked": 1, "suggested": 2, "sent": 0, "rejected": 0, "needs_you": 2}
    assert asked["counts"] == suggested["counts"] == counts


def test_only_what_people_asked_for_needs_the_owner_once_they_can_ask(client: TestClient):
    _seed(client)
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("requests.enabled", True)
        store.set("requests.watchlist_mode", "wait")

    assert _page(client, "asked")["counts"]["needs_you"] == 1


@pytest.mark.parametrize(("mode", "names"), [("wait", ["sarah"]), ("off", [])])
def test_a_title_says_who_is_shown_it_while_people_can_ask(client: TestClient, mode, names):
    _seed(client)
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("requests.enabled", True)
        store.set("requests.watchlist_mode", mode)
        sarah = session.query(User).filter_by(username="sarah").one()
        row = Collection(slug="get_more", name="Get More", media="both", enabled=True, trailer_row=True)
        in_plex = {"section_key": "1", "folder": "f", "state": "ready", "rating_key": 1}
        session.add_all([row, TrailerFile(tmdb_id=2, media="movie", **in_plex)])
        session.flush()
        session.add(TrailerPick(collection_id=row.id, user_id=sarah.id, tmdb_id=2, media="movie"))
        session.query(PickOffer).update({"offered_at": datetime.now(UTC)})
        session.commit()

    shown = {item["title"]: (item["in_rows"], item["emailed"]) for item in _page(client, "pending")["items"]}

    assert shown == {"Film 1": ([], names), "Film 2": (names, [])}


@pytest.mark.parametrize(("already_there", "since"), [(False, "2026-01-02"), (True, None)])
def test_a_date_is_given_only_for_a_title_shortlist_saw_being_added(client: TestClient, already_there, since):
    _seed(client)
    with client.app.state.sessions() as session:
        session.query(WatchlistTitle).update({"already_listed": already_there})
        session.commit()

    [entry] = _page(client, "asked")["items"][0]["watchlist"]

    assert (entry["since"] or "")[:10] == (since or "")


def test_the_status_names_only_people_switched_on(client: TestClient):
    _seed(client)

    status = client.get("/api/requests/watchlists").json()

    assert status["active"] is False
    assert [(p["name"], p["why"]) for p in status["unread"]] == [("sarah", "private")]


def test_nothing_is_said_about_the_feeds_while_they_are_not_watched(client: TestClient):
    status = client.get("/api/requests/watchlists").json()

    assert (status["feed_checked_at"], status["on_schedule_only"]) == (None, [])


def test_the_status_says_when_the_feeds_answered_and_who_is_on_neither(client: TestClient):
    """Nobody covered, paused or switched off is named."""
    with client.app.state.sessions() as session:
        session.query(User).filter_by(username="sarah").one().nickname = "Sarah"
        session.add(User(plex_account_id=9001, username="zed", slug="zed", enabled=True))
        session.add(User(plex_account_id=9002, username="amy", slug="amy", enabled=True, prefs={"paused": True}))
        session.add(User(plex_account_id=9003, username="Bo", slug="bo", enabled=True))
        session.commit()
    checked = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    client.app.state.watchlist_feed = SimpleNamespace(checked_at=checked, covers=lambda account: account == 9001)

    status = client.get("/api/requests/watchlists").json()

    assert status["feed_checked_at"].startswith("2026-01-02T03:04:05")
    assert status["on_schedule_only"] == ["Bo", "Sarah"]


def _weekly(client: TestClient, *, mode: str, sent: int, unread: dict | None = None) -> None:
    """Watchlist requests in ``mode`` with a weekly limit of 2, ``sent`` of which sarah has used."""
    _seed(client)
    with client.app.state.sessions() as session:
        sarah = session.query(User).filter_by(username="sarah").one()
        store = SettingsStore(session, client.app.state.secrets)
        for key, value in {
            "requests.enabled": True,
            "requests.watchlist_mode": mode,
            "requests.watchlist_weekly": 2,
        }.items():
            store.set_in_transaction(key, value)
        people = {str(sarah.id): why for why in (unread or {}).values()}
        store.set_in_transaction(WATCHLIST_STATE_KEY, {"people": people, "read_at": None})
        for n in range(sent):
            session.add(
                AssistantRequestDispatch(
                    destination="radarr",
                    status="succeeded",
                    request_body={"watchlist_user_id": sarah.id, "title": {"media_type": "movie", "tmdb_id": 50 + n}},
                )
            )
        session.commit()


@pytest.mark.parametrize(
    ("mode", "sent", "reason"),
    [
        ("send_all", 2, "Waiting: sarah has had 2 sent this week."),
        ("send_suggested", 2, "Waiting: sarah has had 2 sent this week."),
        ("send_all", 1, ""),
        ("wait", 2, ""),
    ],
)
def test_a_title_held_only_by_the_weekly_limit_says_so(client: TestClient, mode, sent, reason):
    _weekly(client, mode=mode, sent=sent)

    items = client.get("/api/requests").json()["items"]

    assert {item["title"]: item["waiting_reason"] for item in items} == {"Film 1": reason, "Film 2": ""}


@pytest.mark.parametrize("sent", [0, 2])
@pytest.mark.parametrize(
    ("why", "found"),
    [("private", "was hidden or empty"), ("failed", "couldn't be read"), ("not_friend", "couldn't be read")],
)
def test_a_title_whose_list_showed_nothing_last_time_says_so(client: TestClient, sent, why, found):
    _weekly(client, mode="send_all", sent=sent, unread={"sarah": why})

    items = {item["title"]: item["waiting_reason"] for item in client.get("/api/requests").json()["items"]}

    assert items["Film 1"] == f"Waiting: sarah's Watchlist {found} at the last check."


@pytest.mark.parametrize("why", ["its own reason", "refused lately"])
def test_a_title_held_for_another_reason_does_not_blame_the_weekly_limit(client: TestClient, why):
    _weekly(client, mode="send_all", sent=2)
    with client.app.state.sessions() as session:
        film = session.query(RequestCandidate).filter_by(title="Film 1").one()
        if why == "its own reason":
            film.detail = "Rated 5.1, below your 6.0."
        else:
            sarah = session.query(User).filter_by(username="sarah").one()
            title = {"media_type": film.media_type, "tmdb_id": film.tmdb_id}
            session.add(
                AssistantRequestDispatch(
                    destination="radarr", status="refused", request_body={"watchlist_user_id": sarah.id, "title": title}
                )
            )
        session.commit()

    items = client.get("/api/requests").json()["items"]

    assert {item["waiting_reason"] for item in items} == {""}


@pytest.mark.parametrize(("mode", "reason"), [("send_all", True), ("wait", False)])
def test_a_title_listed_before_the_setting_was_turned_on_says_why_it_waits(client: TestClient, mode, reason):
    _weekly(client, mode=mode, sent=0)
    with client.app.state.sessions() as session:
        film = session.query(RequestCandidate).filter_by(title="Film 1").one()
        session.query(WatchlistTitle).filter_by(tmdb_id=film.tmdb_id).update({WatchlistTitle.before_switch: True})
        session.commit()

    items = {item["title"]: item["waiting_reason"] for item in client.get("/api/requests").json()["items"]}

    assert items["Film 1"] == (
        "Waiting: it may already have been on a Watchlist when you last changed this." if reason else ""
    )
