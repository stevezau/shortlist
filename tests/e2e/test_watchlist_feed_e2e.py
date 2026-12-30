"""E2E: a title a friend adds to their Watchlist is in Requests seconds later, with no wait for the half-hourly read."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from playwright.sync_api import Page, expect

from shortlist.engine.clients.plex_watchlist import PersonRead, PlexWatchlistClient, WatchlistEntry
from shortlist.engine.clients.plex_watchlist_feed import FRIENDS, Added, WatchlistFeed
from shortlist.engine.models import MediaType
from shortlist.server.services.requests import watchlist_feed
from tests.e2e.conftest import ShortlistApp

pytestmark = pytest.mark.e2e

LOAD = 20_000
SARAH = 201
BEFORE = WatchlistEntry(990001, MediaType.MOVIE, "Listed Before", 2024)
ADDED = WatchlistEntry(990002, MediaType.MOVIE, "Far Away", 2024)


@pytest.fixture
def lists(monkeypatch) -> dict[int, list[WatchlistEntry]]:
    """Everyone's Watchlist by account. The feed and the lists answer from it, in place of plex.tv."""
    lists = {SARAH: [BEFORE]}
    since = {BEFORE: datetime.now(UTC)}

    def feed(self, *_):
        if self._kind != FRIENDS:
            return frozenset()
        return frozenset(Added("c-sarah", t.title, since.setdefault(t, datetime.now(UTC))) for t in lists[SARAH])

    def read(self, people):
        return {account: PersonRead(list(lists.get(account, [])), True, True) for account, _owner in people}

    monkeypatch.setattr(WatchlistFeed, "read", feed)
    monkeypatch.setattr(PlexWatchlistClient, "read", read)
    monkeypatch.setattr(PlexWatchlistClient, "friends", lambda self: {SARAH: "c-sarah"})
    for wait in ("CHECK_EVERY_S", "RETRY_S"):
        monkeypatch.setattr(watchlist_feed, wait, 1)
    return lists


def test_a_title_a_friend_adds_reaches_requests_within_seconds(lists, page: Page, app: ShortlistApp):
    app.put_settings({"requests.enabled": True, "requests.watchlist_mode": "wait"})
    page.goto("/settings/requests")
    expect(page.get_by_text("Watchlists checked").first).to_be_visible(timeout=LOAD)

    lists[SARAH].append(ADDED)

    page.goto("/requests")
    app.wait_for(
        lambda: "Far Away" in app.api_ok("GET", "/api/requests").text, "the new title never reached Requests", 20
    )
    page.reload()
    expect(page.get_by_text("Far Away").first).to_be_visible(timeout=LOAD)
