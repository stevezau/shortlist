"""People's Plex Watchlists, read with the server owner's token. Read-only: no Watchlist is ever written.

- The owner's friends and their ids come from ``community.plex.tv`` GraphQL (``allFriendsV2``; ``idRaw`` is the
  plex.tv account id). A managed Home account is not a friend and cannot be read.
- A friend's list is ``userV2.watchlist``. A list hidden by their privacy setting reads as empty or as nothing.
- The owner's own list is Discover's ``/library/sections/watchlist/all``.
- Both give Discover ratingKeys; ``/library/metadata/{keys}`` turns them into TMDB ids.

The shapes are in ``tests/fixtures/plex_community_*.json`` and ``plex_discover_watchlist*.json``.
The token goes in a header only, so no URL, log line or exception here can carry it.
"""

from __future__ import annotations

import contextvars
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import httpx
from loguru import logger

from shortlist.engine.clients import http_retry
from shortlist.engine.clients.guids import parse_tmdb_guid
from shortlist.engine.models import MediaType

COMMUNITY = "https://community.plex.tv/api"
DISCOVER = "https://discover.provider.plex.tv"

_METADATA_BATCH = 20
_CONCURRENCY = 3
_PAGE = 100
#: Pages of one person's list; past this the read is reported as partial, so nothing is taken as removed.
_MAX_PAGES = 30
_429_TRIES = 5
#: Reads in a row that plex.tv throttled to the end before the whole pass gives up.
_THROTTLED_IN_A_ROW = 3
_MAX_PACE_S = 30.0

_MEDIA = {"movie": MediaType.MOVIE, "show": MediaType.SHOW}

_FRIENDS = "query GetAllFriends { allFriendsV2 { user { id idRaw } } }"
_WATCHLIST = (
    "query Watchlist($user: UserInput!, $first: PaginationInt!, $after: String) "
    "{ userV2(user: $user) { ... on User { watchlist(first: $first, after: $after) "
    "{ nodes { id type } pageInfo { hasNextPage endCursor } } } } }"
)

#: Why a person's list could not be read.
NOT_FRIEND = "not_friend"
PRIVATE = "private"
FAILED = "failed"


class PlexWatchlistError(RuntimeError):
    """A read that did not finish. The message holds no address and no token."""


class _Throttled(PlexWatchlistError):
    """plex.tv answered 429 to every try."""


@dataclass(frozen=True)
class WatchlistEntry:
    """One title on a Watchlist, matched to TMDB."""

    tmdb_id: int
    media_type: MediaType
    title: str = ""
    year: int | None = None


#: Discover key -> the title it is. Pass it as ``known`` to look each one up once in the life of the process.
KNOWN: dict[str, WatchlistEntry] = {}


@dataclass
class PersonRead:
    """One person's list. ``complete`` is False whenever a title might be missing from ``titles``.

    ``answered`` is True when plex.tv answered every question about the list, even if it did not know some title.
    """

    titles: list[WatchlistEntry] = field(default_factory=list)
    complete: bool = False
    answered: bool = False
    why: str = ""  # NOT_FRIEND | PRIVATE | FAILED, "" when titles were read


@dataclass(frozen=True)
class _Listing:
    """The Discover keys on one person's list. ``unnamed`` counts entries plex.tv listed as null."""

    keys: list[tuple[str, MediaType]]
    whole: bool
    unnamed: int = 0


class _Pace:
    """Spacing between requests: none until plex.tv answers 429, then doubling, easing back on success."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pace = 0.0
        self._last = 0.0

    def wait(self) -> None:
        with self._lock:
            self._last = http_retry.throttle(self._last, self._pace)

    def slow_down(self) -> None:
        with self._lock:
            self._pace = min(_MAX_PACE_S, max(1.0, self._pace * 2))

    def speed_up(self) -> None:
        with self._lock:
            self._pace = self._pace / 2 if self._pace > 0.1 else 0.0


class _Breaker:
    """Stops a pass once plex.tv throttles read after read, so one pass can't hold a run for hours."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._in_a_row = 0
        self.open = False

    def throttled(self) -> None:
        with self._lock:
            self._in_a_row += 1
            if self._in_a_row >= _THROTTLED_IN_A_ROW and not self.open:
                self.open = True
                logger.warning("watchlists: plex.tv keeps throttling, so the rest of this pass is not read")

    def answered(self) -> None:
        with self._lock:
            self._in_a_row = 0


class PlexWatchlistClient:
    """Reads Watchlists with the owner's token."""

    def __init__(
        self,
        token: str,
        *,
        timeout: float = http_retry.DEFAULT_TIMEOUT_S,
        known: dict[str, WatchlistEntry] | None = None,
    ):
        """Set up the reader.

        Args:
            token: The server owner's Plex token.
            timeout: Seconds to wait for each answer.
            known: Matched titles by Discover key. A key in it is not looked up again, and new matches are
                added. A key's TMDB id does not change.
        """
        self._known = {} if known is None else known
        self._token = token
        self._timeout = timeout
        self._pace = _Pace()
        self._breaker = _Breaker()

    def read(self, people: Iterable[tuple[int, bool]]) -> dict[int, PersonRead]:
        """Read each person's Watchlist. Never raises.

        Args:
            people: ``(plex account id, is the server owner)`` pairs.

        Returns:
            One `PersonRead` per account id asked for.
        """
        self._breaker = _Breaker()
        people = list(people)
        out = {account: PersonRead(why=FAILED) for account, _ in people}
        friends: dict[int, str] | None = None
        if any(not owner for _, owner in people):
            try:
                friends = self._friends()
            except PlexWatchlistError as e:
                logger.warning("watchlists: the friend list could not be read ({})", e)
            except Exception as e:
                logger.warning("watchlists: the friend list could not be read ({})", type(e).__name__)

        listed: dict[int, _Listing] = {}

        def one(person: tuple[int, bool]) -> None:
            account, owner = person
            try:
                if owner:
                    listed[account] = self._owner_keys()
                    self._breaker.answered()
                elif friends is None:
                    return
                elif account not in friends:
                    out[account] = PersonRead(why=NOT_FRIEND)
                else:
                    found = self._friend_keys(friends[account])
                    if found is None:
                        out[account] = PersonRead(why=PRIVATE)
                    else:
                        listed[account] = found
                    self._breaker.answered()
            except _Throttled as e:
                logger.warning("watchlists: account {} could not be read ({})", account, e)
                self._breaker.throttled()
            except PlexWatchlistError as e:
                logger.warning("watchlists: account {} could not be read ({})", account, e)
            except Exception as e:
                # The type only: an unexpected error's message is not known to be free of the token.
                logger.warning("watchlists: account {} could not be read ({})", account, type(e).__name__)

        self._each(one, people)
        self._resolve(listed, out)
        return out

    def _resolve(self, listed: dict[int, _Listing], out: dict[int, PersonRead]) -> None:
        """Turn everyone's Discover keys into TMDB ids, each key asked for once."""
        wanted = list(dict.fromkeys(key for one in listed.values() for key, _ in one.keys if key not in self._known))
        answers: dict[str, dict] = {}
        asked: set[str] = set()

        def batch(start: int) -> None:
            chunk = wanted[start : start + _METADATA_BATCH]
            try:
                answers.update(self._metadata(chunk))
                asked.update(chunk)
                self._breaker.answered()
            except _Throttled as e:
                logger.warning("watchlists: {} titles could not be looked up ({})", len(chunk), e)
                self._breaker.throttled()
            except PlexWatchlistError as e:
                logger.warning("watchlists: {} titles could not be looked up ({})", len(chunk), e)
            except Exception as e:
                logger.warning("watchlists: {} titles could not be looked up ({})", len(chunk), type(e).__name__)

        self._each(batch, range(0, len(wanted), _METADATA_BATCH))

        for account, found in listed.items():
            try:
                out[account] = self._matched(account, found, answers, asked)
            except Exception as e:
                logger.warning("watchlists: account {} could not be matched ({})", account, type(e).__name__)

    def _matched(
        self,
        account: int,
        listing: _Listing,
        answers: dict[str, dict],
        asked: set[str],
    ) -> PersonRead:
        titles: dict[tuple[int, MediaType], WatchlistEntry] = {}
        unanswered = unmatched = 0
        answered = listing.whole
        for key, media_type in listing.keys:
            if entry := self._known.get(key):
                titles.setdefault((entry.tmdb_id, entry.media_type), entry)
                continue
            item = answers.get(key)
            if item is None:
                unanswered += 1
                answered = answered and key in asked
                continue
            guids = (parse_tmdb_guid(g.get("id", "")) for g in item.get("Guid") or [])
            tmdb_id = next((found for found in guids if found is not None), None)
            if tmdb_id is None:
                unmatched += 1
                continue
            entry = WatchlistEntry(tmdb_id, media_type, str(item.get("title") or ""), item.get("year"))
            self._known[key] = entry
            titles.setdefault((tmdb_id, media_type), entry)
        if unanswered or unmatched:
            logger.info(
                "watchlists: account {}: {} titles not answered, {} with no TMDB id, left out",
                account,
                unanswered,
                unmatched,
            )
        every_key = listing.whole and not unanswered
        why = "" if titles else (PRIVATE if every_key else FAILED)
        complete = every_key and not listing.unnamed and bool(titles)
        return PersonRead(list(titles.values()), complete=complete, answered=answered, why=why)

    def _each(self, work: Callable, items: Iterable) -> None:
        with ThreadPoolExecutor(max_workers=_CONCURRENCY, thread_name_prefix="watchlists") as pool:
            # A copy of this thread's context each, or loguru's run key is lost on the pool threads.
            futures = [pool.submit(contextvars.copy_context().run, work, item) for item in items]
            for future in futures:
                future.result()

    def _headers(self) -> dict[str, str]:
        return {
            "X-Plex-Token": self._token,
            "X-Plex-Client-Identifier": "shortlist",
            "Accept": "application/json",
        }

    def _send(self, send: Callable[..., httpx.Response], url: str, **kwargs) -> dict:
        kwargs["headers"] = {**self._headers(), **kwargs.pop("extra_headers", {})}
        for attempt in range(_429_TRIES):
            if self._breaker.open:
                raise PlexWatchlistError("not asked: plex.tv keeps throttling")
            self._pace.wait()
            try:
                # One status attempt: a 429 is handled here, so it slows every thread down.
                response = send(url, status_attempts=1, timeout=self._timeout, **kwargs)
            except httpx.HTTPError as e:
                raise PlexWatchlistError(f"plex.tv unreachable ({type(e).__name__})") from None
            if response.status_code == 429:
                if attempt == _429_TRIES - 1:
                    raise _Throttled("plex.tv is still throttling")
                self._pace.slow_down()
                time.sleep(2**attempt)
                continue
            if response.status_code != 200:
                raise PlexWatchlistError(f"plex.tv answered HTTP {response.status_code}")
            self._pace.speed_up()
            try:
                body = response.json()
            except ValueError:
                raise PlexWatchlistError("plex.tv returned a non-JSON body") from None
            if not isinstance(body, dict):
                raise PlexWatchlistError("plex.tv returned an unexpected body")
            return body
        raise PlexWatchlistError("plex.tv is still throttling")  # pragma: no cover

    def _graphql(self, query: str, variables: dict) -> dict:
        body = self._send(http_retry.idempotent_post, COMMUNITY, json={"query": query, "variables": variables})
        if body.get("errors"):
            raise PlexWatchlistError("plex.tv refused the query")
        return body.get("data") or {}

    def _friends(self) -> dict[int, str]:
        """Plex account id -> community id, for every friend of the owner."""
        rows = self._graphql(_FRIENDS, {}).get("allFriendsV2")
        if not isinstance(rows, list):
            raise PlexWatchlistError("plex.tv returned no friend list")
        out: dict[int, str] = {}
        for row in rows:
            user = (row or {}).get("user") or {}
            if user.get("id") and str(user.get("idRaw") or "").isdigit():
                out[int(user["idRaw"])] = str(user["id"])
        return out

    def _friend_keys(self, community_id: str) -> _Listing | None:
        """None when the list is not shown to the owner."""
        keys: list[tuple[str, MediaType]] = []
        after: str | None = None
        nulls = 0
        whole = False
        for _ in range(_MAX_PAGES):
            data = self._graphql(_WATCHLIST, {"user": {"id": community_id}, "first": _PAGE, "after": after})
            listing = (data.get("userV2") or {}).get("watchlist")
            if listing is None:
                return None
            for node in listing.get("nodes") or []:
                if not node:
                    nulls += 1
                    continue
                media_type = _MEDIA.get(str(node.get("type") or "").lower())
                if node.get("id") and media_type is not None:
                    keys.append((str(node["id"]), media_type))
            page = listing.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                whole = True
                break
            after = page.get("endCursor")
            if not after:
                break
        if nulls:
            logger.info("watchlists: {} empty entries in a list, left out", nulls)
        return _Listing(keys, whole, unnamed=nulls)

    def _owner_keys(self) -> _Listing:
        keys: dict[str, MediaType] = {}
        # Distinct keys, not rows: a server that ignored the paging headers would repeat its first page.
        distinct: set[str] = set()
        start = 0
        for _ in range(_MAX_PAGES):
            body = self._send(
                http_retry.get,
                f"{DISCOVER}/library/sections/watchlist/all",
                extra_headers={"X-Plex-Container-Start": str(start), "X-Plex-Container-Size": str(_PAGE)},
            )
            container = body.get("MediaContainer") or {}
            page = container.get("Metadata") or []
            start += len(page)
            before = len(distinct)
            for item in page:
                if not item or not item.get("ratingKey"):
                    continue
                distinct.add(str(item["ratingKey"]))
                media_type = _MEDIA.get(str(item.get("type") or "").lower())
                if media_type is not None:
                    keys[str(item["ratingKey"])] = media_type
            total = container.get("totalSize")
            if total is not None and len(distinct) >= total:
                return _Listing(list(keys.items()), True)
            if len(distinct) == before:
                return _Listing(list(keys.items()), total is None and not page)
        return _Listing(list(keys.items()), False)

    def _metadata(self, keys: list[str]) -> dict[str, dict]:
        body = self._send(
            http_retry.get,
            f"{DISCOVER}/library/metadata/{','.join(keys)}",
            extra_headers={"X-Plex-Container-Size": str(_METADATA_BATCH)},
        )
        items = (body.get("MediaContainer") or {}).get("Metadata") or []
        return {str(item["ratingKey"]): item for item in items if item.get("ratingKey")}
