"""Who asked: what people added to their Watchlist, counted per person against what they were shown."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import PickOffer, RequestCandidate, User, WatchedTitle, WatchlistTitle
from shortlist.server.settings_store import WATCHLIST_STATE_KEY, SettingsStore

NOW = datetime.now(UTC)


def _ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


@pytest.fixture
def owned(monkeypatch: pytest.MonkeyPatch) -> set:
    """What the libraries hold: add ``(media, tmdb id)`` pairs to it."""
    held: set = set()

    def owned_titles(_state, keys, *, refresh):
        assert not refresh, "listing the libraries takes a minute on a big server, too long for a page"
        return held & set(keys)

    monkeypatch.setattr("shortlist.server.services.requests.asked.owned_titles", owned_titles)
    return held


@pytest.fixture
def people(client: TestClient) -> dict[str, int]:
    with client.app.state.sessions() as session:
        session.add(User(username="jess", slug="jess", plex_account_id=555000300))
        session.flush()
        users = {u.username: u for u in session.query(User)}
        for name, user in users.items():
            user.nickname = name.title()
        session.commit()
        return {name: user.id for name, user in users.items()}


def _add(client: TestClient, *rows: object) -> None:
    with client.app.state.sessions() as session:
        session.add_all(rows)
        session.commit()


def _listed(user_id: int, tmdb_id: int, days_ago: float, **kw: object) -> WatchlistTitle:
    fields = {"media": "movie", "title": f"Title {tmdb_id}", "year": 2024, **kw}
    return WatchlistTitle(user_id=user_id, tmdb_id=tmdb_id, first_seen_at=_ago(days_ago), **fields)


def _offer(user_id: int, tmdb_id: int, days_ago: float, channel: str = "email") -> PickOffer:
    return PickOffer(user_id=user_id, tmdb_id=tmdb_id, media="movie", channel=channel, offered_at=_ago(days_ago))


def _watch(user_id: int, tmdb_id: int, days_ago: float) -> WatchedTitle:
    return WatchedTitle(
        user_id=user_id,
        section_key="1",
        rating_key=tmdb_id,
        tmdb_id=tmdb_id,
        media_type="movie",
        viewed_at=_ago(days_ago),
    )


def _get(client: TestClient, **params: object) -> dict:
    response = client.get("/api/requests/asked", params=params)
    assert response.status_code == 200, response.text
    return response.json()


class TestWhatCounts:
    def test_a_title_listed_before_the_switch_is_left_out(self, client, people, owned):
        _add(client, _listed(people["sarah"], 1, 3, already_listed=True), _listed(people["sarah"], 2, 3))

        page = _get(client)

        assert page["totals"]["added"] == 1
        assert [t["tmdb_id"] for t in page["latest"]] == [2]

    def test_only_an_offer_to_that_person_before_the_add_counts_as_after(self, client, people, owned):
        sarah, mike = people["sarah"], people["mike"]
        _add(
            client,
            _listed(sarah, 1, 5),
            _offer(sarah, 1, 8, "email"),
            _offer(sarah, 1, 6, "trailer"),
            _offer(sarah, 1, 1, "email"),
            _listed(sarah, 2, 5),
            _offer(sarah, 2, 1),
            _listed(sarah, 3, 5),
            _offer(mike, 3, 8),
        )

        page = _get(client)

        assert {t["tmdb_id"]: t["after"] for t in page["latest"]} == {1: "trailer", 2: None, 3: None}
        assert page["totals"]["added_after_shown"] == 1
        assert page["totals"]["shown"] == 3  # sarah's two titles and mike's one

    def test_watched_counts_only_their_own_watch_after_the_add(self, client, people, owned):
        sarah, mike = people["sarah"], people["mike"]
        _add(
            client,
            _listed(sarah, 1, 5),
            _watch(sarah, 1, 2),
            _listed(sarah, 2, 5),
            _watch(sarah, 2, 9),
            _listed(sarah, 3, 5),
            _watch(mike, 3, 2),
        )

        page = _get(client)

        assert page["totals"]["watched"] == 1
        assert {t["tmdb_id"]: t["watched"] for t in page["latest"]} == {1: True, 2: False, 3: False}

    def test_the_window_limits_what_was_shown_and_added(self, client, people, owned):
        sarah = people["sarah"]
        _add(client, _listed(sarah, 1, 10), _offer(sarah, 1, 40), _listed(sarah, 2, 60), _listed(sarah, 3, 200))

        month, quarter, ever = (_get(client, **p)["totals"] for p in ({"days": 30}, {"days": 90}, {}))

        assert (month["added"], quarter["added"], ever["added"]) == (1, 2, 3)
        assert (month["shown"], quarter["shown"]) == (0, 1)
        # An offer from before the window still explains an add inside it.
        assert month["added_after_shown"] == 1

    @pytest.mark.parametrize("days", [7, 0, "all"])
    def test_another_window_is_refused(self, client, days):
        assert client.get("/api/requests/asked", params={"days": days}).status_code == 422


class TestPeopleAndStates:
    def test_people_are_listed_most_added_first_with_their_own_figures(self, client, people, owned):
        sarah, mike, jess = people["sarah"], people["mike"], people["jess"]
        owned.add(("movie", 2))
        _add(
            client,
            _listed(mike, 1, 3),
            _listed(sarah, 2, 2),
            _listed(sarah, 3, 1),
            _offer(jess, 9, 2),
            _watch(sarah, 2, 0.5),
        )

        page = _get(client)

        assert page["people"] == [
            {"user_id": sarah, "name": "Sarah", "shown": 0, "added": 2, "in_library": 1, "watched": 1},
            {"user_id": mike, "name": "Mike", "shown": 0, "added": 1, "in_library": 0, "watched": 0},
            {"user_id": jess, "name": "Jess", "shown": 1, "added": 0, "in_library": 0, "watched": 0},
        ]
        assert [t["tmdb_id"] for t in page["latest"]] == [3, 2, 1]

    def test_each_add_says_where_the_title_is(self, client, people, owned):
        sarah = people["sarah"]
        owned.add(("movie", 1))
        _add(
            client,
            *(_listed(sarah, n, n, gone_at=_ago(0) if n in (2, 5) else None) for n in range(1, 7)),
            *(
                RequestCandidate(tmdb_id=n, media_type="movie", title=f"Title {n}", status=status)
                for n, status in ((1, "sent"), (2, "sent"), (3, "rejected"), (4, "pending"))
            ),
        )

        page = _get(client)

        assert [t["state"] for t in page["latest"]] == ["in_library", "sent", "rejected", "waiting", "removed", ""]
        assert page["totals"]["in_library"] == 1

    def test_a_title_an_app_had_already_says_so(self, client, people, owned):
        with client.app.state.sessions() as session:
            SettingsStore(session).set(WATCHLIST_STATE_KEY, {"in_apps": [["movie", 2], ["movie", 3]]})
        _add(client, *(_listed(people["sarah"], n, n, gone_at=_ago(0) if n == 3 else None) for n in range(1, 4)))

        assert [t["state"] for t in _get(client)["latest"]] == ["", "in_app", "removed"]

    def test_unreadable_libraries_leave_the_figure_unknown(self, client, people, monkeypatch):
        monkeypatch.setattr(
            "shortlist.server.services.requests.asked.owned_titles", lambda _state, _keys, *, refresh: None
        )
        _add(client, _listed(people["sarah"], 1, 3))

        page = _get(client)

        assert page["totals"]["in_library"] is None
        assert page["people"][0]["in_library"] is None
        assert page["latest"][0]["state"] == ""

    def test_only_the_newest_fifty_adds_are_listed(self, client, people, owned):
        _add(client, *(_listed(people["sarah"], n, n / 100) for n in range(1, 61)))

        page = _get(client)

        assert page["totals"]["added"] == 60
        assert [t["tmdb_id"] for t in page["latest"]] == list(range(1, 51))
