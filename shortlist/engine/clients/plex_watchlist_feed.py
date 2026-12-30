"""Plex's feeds of what people just added to their Watchlists: one for the owner, one for all their friends.

A feed holds the 50 newest titles and who added each, and changes about a second after a Watchlist does. Only an
account with Plex Pass gets one. Its address opens without signing in, so it is as secret as a token: it is asked for
again by each process, never stored, and never part of a log line or an error.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from shortlist.engine.clients.plex_watchlist import DISCOVER

OWN = "watchlist"
FRIENDS = "friendsWatchlist"

_TIMEOUT_S = 20.0


class FeedError(RuntimeError):
    """A feed that could not be read. The message holds no address and no token."""


class NoFeedError(FeedError):
    """Plex refused this account a feed, as it does without Plex Pass."""


@dataclass(frozen=True)
class Added:
    """One title somebody put on their Watchlist."""

    who: str  # Plex's community id of the person
    title: str  # what Plex knows the title by, as one string
    at: datetime


class WatchlistFeed:
    """Reads one feed, over and over."""

    def __init__(self, token: str, kind: str):
        self._token = token
        self._kind = kind
        self._address = ""
        self._etag = ""
        self._client = httpx.Client(timeout=_TIMEOUT_S)

    def close(self) -> None:
        self._client.close()

    def read(self) -> frozenset[Added] | None:
        """What is on the feed, or None when nothing changed since the last read.

        Raises:
            NoFeedError: Plex gives this account no feed.
            FeedError: Plex didn't answer, or not with a feed.
        """
        address = self._address or self._open()
        headers = {"If-None-Match": self._etag} if self._etag else {}
        # Followed here only: this request carries no token.
        response = self._ask("GET", address, params={"format": "json"}, headers=headers, follow_redirects=True)
        if response.status_code == 304:
            return None
        if response.status_code != 200:
            self._address = self._etag = ""  # the address may have been withdrawn, so ask for one again
            raise FeedError(f"the Watchlist feed answered HTTP {response.status_code}")
        items = self._body(response).get("items")
        if not isinstance(items, list):
            raise FeedError("the Watchlist feed has an unexpected shape")
        found = frozenset(item for row in items if (item := _added(row)) is not None)
        self._address, self._etag = address, response.headers.get("etag", "")
        return found

    def _open(self) -> str:
        """Ask Plex for the feed's address. It answers with the same one each time."""
        headers = {
            "X-Plex-Token": self._token,
            "X-Plex-Client-Identifier": "shortlist",
            "Accept": "application/json",
        }
        response = self._ask(
            "POST", f"{DISCOVER}/rss", params={"format": "json"}, json={"feedType": self._kind}, headers=headers
        )
        if 400 <= response.status_code < 500 and response.status_code != 429:
            raise NoFeedError(f"Plex gives this account no Watchlist feed (HTTP {response.status_code})")
        if response.status_code >= 300:
            raise FeedError(f"plex.tv answered HTTP {response.status_code} when asked for the Watchlist feed")
        found = self._body(response).get("RSSInfo")
        address = found[0].get("url") if isinstance(found, list) and found and isinstance(found[0], dict) else None
        if not isinstance(address, str) or not address.startswith("https://"):
            raise FeedError("plex.tv named no Watchlist feed")
        return address

    def _ask(self, method: str, url: str, **kwargs) -> httpx.Response:
        try:
            return self._client.request(method, url, **kwargs)
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise FeedError(f"plex.tv unreachable ({type(e).__name__})") from None  # its text can hold the address

    @staticmethod
    def _body(response: httpx.Response) -> dict:
        try:
            body = response.json()
        except ValueError:
            raise FeedError("plex.tv returned a non-JSON body") from None
        if not isinstance(body, dict):
            raise FeedError("plex.tv returned an unexpected body")
        return body


def _added(row: object) -> Added | None:
    if not isinstance(row, dict) or not row.get("author"):
        return None
    try:
        at = parsedate_to_datetime(str(row.get("pubDate")))
    except ValueError:
        return None
    guids = row.get("guids")
    title = " ".join(sorted(map(str, guids))) if isinstance(guids, list) and guids else str(row.get("title") or "")
    return Added(str(row["author"]), title, at if at.tzinfo else at.replace(tzinfo=UTC))
