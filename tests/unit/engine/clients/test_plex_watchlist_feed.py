"""Plex's Watchlist feeds: what is read off one, and what is never said about its address."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx

from shortlist.engine.clients.plex_watchlist_feed import (
    DISCOVER,
    FRIENDS,
    Added,
    FeedError,
    NoFeedError,
    WatchlistFeed,
)
from tests.log_support import captured_messages

FIXTURES = Path(__file__).parents[3] / "fixtures"
TOKEN = "secret-token"
ADDRESS = "https://rss.plex.tv/11111111-2222-3333-4444-555555555555"


def _page() -> dict:
    return json.loads((FIXTURES / "plextv_watchlist_feed.json").read_text())


def _named() -> httpx.Response:
    return httpx.Response(200, json={"RSSInfo": [{"url": ADDRESS}]})


@pytest.fixture
def plex():
    with respx.mock(assert_all_called=False) as router:
        router.post(f"{DISCOVER}/rss", name="address").mock(return_value=_named())
        router.get(url__startswith=ADDRESS, name="feed").mock(
            return_value=httpx.Response(200, json=_page(), headers={"etag": '"v1"'})
        )
        yield router


def test_the_address_is_asked_for_with_the_token_and_the_feed_read_as_json(plex):
    WatchlistFeed(TOKEN, FRIENDS).read()

    asked = plex["address"].calls.last.request
    assert json.loads(asked.content) == {"feedType": "friendsWatchlist"}
    assert asked.url.params["format"] == "json"
    assert asked.headers["X-Plex-Token"] == TOKEN
    assert TOKEN not in str(asked.url)
    fetched = plex["feed"].calls.last.request
    assert fetched.url.params["format"] == "json"
    assert "X-Plex-Token" not in fetched.headers


def test_the_token_is_sent_nowhere_plex_redirects_to(plex):
    elsewhere = plex.post("https://elsewhere.test/rss").mock(return_value=_named())
    plex["address"].mock(return_value=httpx.Response(307, headers={"location": "https://elsewhere.test/rss"}))

    with pytest.raises(FeedError):
        WatchlistFeed(TOKEN, FRIENDS).read()

    assert not elsewhere.called


def test_each_item_says_who_added_what_and_when(plex):
    items = sorted(WatchlistFeed(TOKEN, FRIENDS).read(), key=lambda added: added.at, reverse=True)

    assert items[0] == Added(
        "11a111111a1a111a", "imdb://tt0113277 tmdb://949 tvdb://1090", datetime(2026, 12, 30, 20, 15, 42, tzinfo=UTC)
    )
    assert [added.who for added in items] == ["11a111111a1a111a", "22b222222b2b222b", "22b222222b2b222b"]


@pytest.mark.parametrize("broken", [{"author": ""}, {"pubDate": "yesterday"}])
def test_an_item_with_no_author_or_date_is_left_out(plex, broken):
    page = _page()
    page["items"][0].update(broken)
    plex["feed"].mock(return_value=httpx.Response(200, json=page))

    assert {added.who for added in WatchlistFeed(TOKEN, FRIENDS).read()} == {"22b222222b2b222b"}


def test_an_unchanged_feed_answers_nothing_to_the_tag_of_the_last_read(plex):
    feed = WatchlistFeed(TOKEN, FRIENDS)
    feed.read()
    plex["feed"].mock(return_value=httpx.Response(304))

    assert feed.read() is None
    assert plex["feed"].calls.last.request.headers["If-None-Match"] == '"v1"'
    assert plex["address"].call_count == 1


def test_a_withdrawn_address_is_asked_for_again(plex):
    feed = WatchlistFeed(TOKEN, FRIENDS)
    feed.read()
    plex["feed"].mock(return_value=httpx.Response(401))

    with pytest.raises(FeedError, match="401"):
        feed.read()
    plex["feed"].mock(return_value=httpx.Response(200, json=_page()))
    feed.read()

    assert plex["address"].call_count == 2
    assert "If-None-Match" not in plex["feed"].calls.last.request.headers


@pytest.mark.parametrize("status", [401, 403, 404])
def test_a_refused_address_is_no_feed_at_all(plex, status):
    plex["address"].mock(return_value=httpx.Response(status))

    with pytest.raises(NoFeedError):
        WatchlistFeed(TOKEN, FRIENDS).read()


@pytest.mark.parametrize(
    "answer", [httpx.Response(429), httpx.Response(502), httpx.Response(200, json={"RSSInfo": []})]
)
def test_an_address_that_did_not_come_is_tried_again_later_not_given_up_on(plex, answer):
    plex["address"].mock(return_value=answer)

    with pytest.raises(FeedError) as failed:
        WatchlistFeed(TOKEN, FRIENDS).read()

    assert not isinstance(failed.value, NoFeedError)


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ConnectError(f"no route to {ADDRESS}?token={TOKEN}"),
        httpx.Response(200, text=f"<html>{ADDRESS} {TOKEN}"),
        httpx.Response(500, text=f"{ADDRESS} {TOKEN}"),
        httpx.Response(200, json={"items": None, "self": ADDRESS}),
    ],
    ids=["offline", "not json", "http error", "no items"],
)
def test_no_error_holds_the_address_or_the_token(plex, answer):
    kind = "side_effect" if isinstance(answer, Exception) else "return_value"
    plex["feed"].mock(**{kind: answer})

    with captured_messages("DEBUG") as logged, pytest.raises(FeedError) as failed:
        WatchlistFeed(TOKEN, FRIENDS).read()

    said = f"{failed.value} {failed.value.__cause__} {logged}"
    assert ADDRESS not in said and TOKEN not in said
    assert failed.value.__suppress_context__ or failed.value.__context__ is None
