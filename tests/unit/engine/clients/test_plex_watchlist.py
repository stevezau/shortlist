"""Watchlists read with the owner's token: what counts as a whole list, and why one can't be read."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from shortlist.engine.clients import plex_watchlist
from shortlist.engine.clients.plex_watchlist import COMMUNITY, DISCOVER, PlexWatchlistClient, WatchlistEntry
from shortlist.engine.models import MediaType

FIXTURES = Path(__file__).parents[3] / "fixtures"
FRIEND, HIDDEN, STRANGER, OWNER = 1001, 1002, 1003, 1


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture
def plex():
    def graphql(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "allFriendsV2" in body["query"]:
            return httpx.Response(200, json=_fixture("plex_community_friends.json"))
        if body["variables"]["user"]["id"] == "cccc3333dddd4444":
            return httpx.Response(200, json={"data": {"userV2": {"watchlist": None}}})
        return httpx.Response(200, json=_fixture("plex_community_watchlist.json"))

    def metadata(request: httpx.Request) -> httpx.Response:
        wanted = request.url.path.rsplit("/", 1)[1].split(",")
        items = _fixture("plex_discover_watchlist_metadata.json")["MediaContainer"]["Metadata"]
        return httpx.Response(
            200, json={"MediaContainer": {"Metadata": [i for i in items if i["ratingKey"] in wanted]}}
        )

    with respx.mock(assert_all_called=False) as router:
        router.post(COMMUNITY).mock(side_effect=graphql)
        router.get(f"{DISCOVER}/library/sections/watchlist/all").mock(
            return_value=httpx.Response(200, json=_fixture("plex_discover_watchlist.json"))
        )
        router.get(url__startswith=f"{DISCOVER}/library/metadata/").mock(side_effect=metadata)
        yield router


def test_each_list_is_matched_to_tmdb_and_the_others_say_why(plex):
    reads = PlexWatchlistClient("secret-token").read(
        [(FRIEND, False), (HIDDEN, False), (STRANGER, False), (OWNER, True)]
    )

    assert reads[FRIEND].titles == [
        WatchlistEntry(9001, MediaType.MOVIE, "Made-up Film", 2001),
        WatchlistEntry(9002, MediaType.SHOW, "Made-up Show", 2002),
    ]
    assert (reads[FRIEND].complete, reads[FRIEND].why) == (True, "")
    assert (reads[HIDDEN].titles, reads[HIDDEN].why, reads[HIDDEN].complete) == ([], "private", False)
    assert (reads[STRANGER].why, reads[STRANGER].complete) == ("not_friend", False)
    assert [t.tmdb_id for t in reads[OWNER].titles] == [9003]


def test_the_token_travels_in_a_header_only(plex):
    PlexWatchlistClient("secret-token").read([(FRIEND, False), (OWNER, True)])

    assert plex.calls
    for call in plex.calls:
        assert "secret-token" not in str(call.request.url)
        assert b"secret-token" not in call.request.content
        assert call.request.headers["X-Plex-Token"] == "secret-token"


def test_an_empty_list_is_never_a_complete_read(plex):
    empty = {"data": {"userV2": {"watchlist": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}}
    plex.post(COMMUNITY).mock(
        side_effect=[
            httpx.Response(200, json=_fixture("plex_community_friends.json")),
            httpx.Response(200, json=empty),
        ]
    )

    read = PlexWatchlistClient("t").read([(FRIEND, False)])[FRIEND]

    assert (read.titles, read.complete, read.why) == ([], False, "private")


def test_a_title_discover_does_not_answer_makes_the_read_partial(plex):
    items = _fixture("plex_discover_watchlist_metadata.json")["MediaContainer"]["Metadata"][:1]
    plex.get(url__startswith=f"{DISCOVER}/library/metadata/").mock(
        return_value=httpx.Response(200, json={"MediaContainer": {"Metadata": items}})
    )

    read = PlexWatchlistClient("t").read([(FRIEND, False)])[FRIEND]

    assert [t.tmdb_id for t in read.titles] == [9001]
    assert read.complete is False


def test_a_refused_query_is_a_failed_read(plex):
    plex.post(COMMUNITY).mock(return_value=httpx.Response(200, json={"errors": [{"message": "no"}]}))

    read = PlexWatchlistClient("t").read([(FRIEND, False)])[FRIEND]

    assert (read.titles, read.why, read.complete) == ([], "failed", False)


def test_throttling_slows_down_and_tries_again(plex, monkeypatch):
    monkeypatch.setattr(plex_watchlist.time, "sleep", lambda _s: None)
    monkeypatch.setattr(plex_watchlist.http_retry, "throttle", lambda *_a: 0.0)
    plex.get(f"{DISCOVER}/library/sections/watchlist/all").mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json=_fixture("plex_discover_watchlist.json"))]
    )

    read = PlexWatchlistClient("t").read([(OWNER, True)])[OWNER]

    assert [t.tmdb_id for t in read.titles] == [9003]


def test_a_second_read_of_the_same_lists_asks_for_no_title_again(plex):
    known: dict[str, WatchlistEntry] = {}
    people = [(FRIEND, False), (OWNER, True)]
    first = PlexWatchlistClient("secret-token", known=known).read(people)
    lookups = sum("/library/metadata/" in str(call.request.url) for call in plex.calls)

    second = PlexWatchlistClient("secret-token", known=known).read(people)

    assert lookups > 0
    assert sum("/library/metadata/" in str(call.request.url) for call in plex.calls) == lookups
    assert second == first
