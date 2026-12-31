"""MDBList client: one title's ratings (IMDb, Trakt, Rotten Tomatoes, Metacritic, TMDB) by TMDB id.

Used when the owner picks a non-TMDB rating source for Sonarr/Radarr requests. A single lookup
returns EVERY source's score at once, so we cache the whole set per title (persistent, cross-run):
a title re-scored on a later night — or the same title under a different chosen source — is a cache
hit, not another API call. That matters because MDBList's free tier is ~1000 requests/day; see
``rating`` and the ``MdbListRateLimitError`` the caller turns into a user-facing alert.
"""

from __future__ import annotations

import json

import httpx
from loguru import logger

from shortlist.engine.breaker import TRIP_AFTER, Breaker
from shortlist.engine.clients import http_retry
from shortlist.engine.clients.tmdb import Cache, NullCache
from shortlist.engine.models import MediaType

API = "https://api.mdblist.com"
RATING_CACHE_TTL_S = 7 * 24 * 3600  # ratings barely move in a week; long TTL keeps us under the daily cap

# The MDBList `ratings[].source` names we surface, mapped to the app's rating_source values. RT is
# "tomatoes" in MDBList. TMDB is included so a title fetched for one source also warms the TMDB score.
KNOWN_SOURCES = ("imdb", "trakt", "tmdb", "tomatoes", "metacritic")
# Sources whose `votes` is a real audience-vote count worth enforcing a floor on. Rotten Tomatoes and
# Metacritic are CRITIC scores (a handful of reviews), so a large min_votes must not filter them out.
VOTE_SOURCES = frozenset({"imdb", "trakt", "tmdb"})
# Sources MDBList reports out of 100 (tests/fixtures/mdblist_ratings.json); IMDb is already out of 10. Scaled
# per source, not by size, so a genuinely low score such as RT 8% becomes 0.8 and not 8.0.
SCALE_100 = frozenset({"trakt", "tmdb", "tomatoes", "metacritic"})


class MdbListError(RuntimeError):
    """An MDBList call failed. Never carries the api key (plex-safety rule 9)."""


class MdbListNoAnswerError(MdbListError):
    """MDBList could not say. Not the same as having no score for a title, which is ``rating``'s None."""


class MdbListRateLimitError(MdbListNoAnswerError):
    """MDBList returned 429 — the daily request quota is spent. The caller stops looking up further
    titles this run, falls back to TMDB ratings, and alerts the owner."""


class MdbListUnavailableError(MdbListNoAnswerError):
    """MDBList has stopped answering, so nothing more is asked of it for the rest of the run."""


class MdbListClient:
    def __init__(
        self,
        api_key: str,
        *,
        cache: Cache | None = None,
        # Shorter than the shared default: a rating is optional enrichment, not required, so a slow
        # MDBList response should fail fast rather than eat run time other sources need.
        timeout: float = 15.0,
    ):
        self._api_key = api_key
        self._cache = cache or NullCache()
        self._timeout = timeout
        # Lookups that actually cost an API call. The daily quota is spent here and NOWHERE else — a
        # cached title is answered from SQLite — so this, not the number of titles inspected, is what
        # a caller rationing the free tier has to budget against. See `requests.missing._gate_by_source`.
        self.live_lookups = 0
        # Counts transport, HTTP and unreadable-reply failures. Once open the client stops calling MDBList for
        # the rest of its life, which is one run. Measured: MDBList went down mid-run on 2026-09-04, every
        # lookup burned ~43s of retries, and a 100-lookup budget spent over an hour getting nothing.
        self._breaker = Breaker()
        # Sources already warned about for scoring above 10, so a run says it once rather than per title.
        self._off_scale: set[str] = set()

    def rating(
        self, tmdb_id: int, media_type: MediaType, source: str, *, cached_only: bool = False
    ) -> tuple[float, int] | None:
        """(rating 0..10, votes) for ``source`` on this title, or None if that source has no score.

        Every source is fetched and cached together, so this is one API call per title regardless of
        which source is asked for, and zero calls once cached. With ``cached_only`` it makes none: a title
        not in the cache has no score.

        Raises:
            MdbListRateLimitError: The daily quota is spent (so the caller can alert).
            MdbListUnavailableError: MDBList has failed too many times in a row, and is no longer asked.
            MdbListNoAnswerError: This one lookup failed.

        A score still above 10 after scaling is also None, so a source on an unexpected scale cannot pass
        every title through the request gate.
        """
        key = _cache_key(tmdb_id, media_type)
        cached = self._cache.get(key)
        if cached is not None:
            by_source = json.loads(cached)
        elif cached_only:
            return None
        elif self._breaker.open:  # no request is made, so nothing is counted
            raise MdbListUnavailableError("MDBList has stopped answering")
        else:
            # Counted BEFORE the call, and regardless of how it turns out: a request that 404s or
            # times out has still been billed against the daily allowance.
            self.live_lookups += 1
            by_source = self._fetch_all(tmdb_id, media_type)
            if by_source is None:
                return None
            self._cache.set(key, json.dumps(by_source), RATING_CACHE_TTL_S)
        entry = by_source.get(source)
        if not entry:
            return None
        # Checked here rather than on the reply, so a value cached before this check existed is refused too.
        if entry[0] > 10:
            if source not in self._off_scale:
                self._off_scale.add(source)
                logger.warning(
                    "MDBList returned a {} score above 10 ({}), so it is not on the scale Shortlist reads. "
                    "Titles are left unrated by {}.",
                    source,
                    float(entry[0]),
                    source,
                )
            return None
        return entry[0], entry[1]

    def defer_recheck(self, tmdb_id: int, media_type: MediaType, ttl_s: int) -> None:
        """Keep this title's already-cached ratings for ``ttl_s`` instead of the usual week.

        Re-stamps the TTL on what is already stored; it never fetches, so it costs no quota and
        cannot change a stored score. For a caller that has just judged a title far short of its bar
        and does not want to pay to re-ask soon — see ``requests.missing._gate_by_source``. A title with
        nothing cached is left alone (there is no verdict to hold on to).
        """
        key = _cache_key(tmdb_id, media_type)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.set(key, cached, ttl_s)

    def _failed(self, reason: str) -> MdbListNoAnswerError:
        """Count a failed lookup and return the error to raise for it, saying once when MDBList is given up on."""
        if self._breaker.failed():
            # WARNING, and said once: this changes what the run produces, and an owner seeing thin
            # requests needs the reason without reading a hundred identical timeout lines.
            logger.warning(
                "MDBList has failed {} times in a row ({}); giving up on it for the rest of this run. "
                "Ratings resume automatically on the next run.",
                TRIP_AFTER,
                reason,
            )
        if self._breaker.open:
            return MdbListUnavailableError(f"MDBList has stopped answering ({reason})")
        return MdbListNoAnswerError(f"MDBList lookup failed ({reason})")

    def _fetch_all(self, tmdb_id: int, media_type: MediaType) -> dict[str, list] | None:
        """Fetch every source's (rating, votes) for one title, normalised to a 0..10 scale.

        Returns ``{source: [rating, votes]}`` for each source with a numeric score, empty when MDBList
        does not carry the title (a complete answer, cached like any other), or None for a reply about this
        title that holds no ratings list, which is not cached.

        Raises:
            MdbListRateLimitError: On 429.
            MdbListNoAnswerError: The lookup failed; ``MdbListUnavailableError`` once the breaker is open.
        """
        kind = "movie" if media_type is MediaType.MOVIE else "show"
        try:
            # A 429 here is the daily quota: waiting and asking again only stalls the run.
            r = http_retry.get(
                f"{API}/tmdb/{kind}/{tmdb_id}",
                params={"apikey": self._api_key},
                timeout=self._timeout,
                retry_status=http_retry.SERVER_ERROR_STATUS,
            )
        except httpx.HTTPError as e:
            logger.warning("MDBList unreachable for {} {}: {}", kind, tmdb_id, type(e).__name__)
            raise self._failed("unreachable") from e
        if r.status_code == 429:
            # A quota verdict, not an outage — it has its own handling and must not trip the breaker,
            # or a rate-limited run would look like a dead provider to the next caller.
            raise MdbListRateLimitError("MDBList daily request limit reached")
        if r.status_code == 404:
            # "We don't carry this title", not "we are down" — MDBList 404s per title and its
            # catalogue is thinner than TMDB's, so obscure seeds miss routinely. This is a real
            # answer from a live server (a dead path or bad key answers 401), so it CLEARS the
            # failure run rather than counting toward it. Counting 404s cost a full night of
            # ratings on 2026-09-05: five unstocked titles in a row opened the breaker at 03:37
            # and every remaining title in the run went unrated, silently dropping request
            # ordering back to TMDB.
            logger.debug("MDBList has no entry for {} {}", kind, tmdb_id)
            self._breaker.succeeded()
            return {}
        if r.status_code != 200:
            logger.warning("MDBList returned HTTP {} for {} {}", r.status_code, kind, tmdb_id)
            raise self._failed(f"HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):  # a proxy or error page, not MDBList answering
            logger.warning("MDBList sent an unreadable reply for {} {}", kind, tmdb_id)
            raise self._failed("unreadable reply")
        ratings = data.get("ratings")
        if not isinstance(ratings, list):
            # Possibly an answer about this one title, so it does not count toward the breaker.
            logger.warning("MDBList reply for {} {} has no list of ratings", kind, tmdb_id)
            return None
        self._breaker.succeeded()  # a real answer clears the run of failures behind it
        out: dict[str, list] = {}
        for entry in ratings:
            if not isinstance(entry, dict):
                continue
            source = str(entry.get("source", ""))
            if source not in KNOWN_SOURCES:
                continue
            rating = _normalise(entry.get("value"), source)
            if rating is None:
                continue
            votes = _parse_int(entry.get("votes")) if source in VOTE_SOURCES else 0
            out[source] = [rating, votes or 0]
        return out

    def ping(self) -> str:
        """A tiny authenticated call for the settings 'Test' button; raises on a bad key.

        One ``/user`` call: the quota line is parsed from the same response, never a second request.
        (The Test button auto-fires when the settings page opens, so a wasted extra call was billing
        two requests against the daily cap per page view.)
        """
        try:
            r = http_retry.get(f"{API}/user", params={"apikey": self._api_key}, timeout=self._timeout)
        except httpx.HTTPError as e:
            raise MdbListError(f"MDBList unreachable ({type(e).__name__})") from e
        if r.status_code in (401, 403):
            raise MdbListError("MDBList refused the API key. Check it, then press Test.")
        if r.status_code != 200:
            raise MdbListError(f"MDBList returned HTTP {r.status_code}")
        usage = self._parse_usage(r)
        return f"Connected: {usage[0]} of {usage[1]} requests used today" if usage else "Connected to MDBList"

    @staticmethod
    def _parse_usage(response: httpx.Response) -> tuple[int, int] | None:
        """(requests used today, daily allowance) from a ``/user`` response body, or None if unreadable."""
        try:
            data = response.json()
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        used = _parse_int(data.get("api_requests_count"))
        limit = _parse_int(data.get("api_requests"))
        return (used or 0, limit) if limit is not None else None


def _cache_key(tmdb_id: int, media_type: MediaType) -> str:
    """The `v2` leaves behind scores cached while Trakt and TMDB were read as out of 10."""
    return f"v2:{media_type.value}:{tmdb_id}"


def _normalise(value: object, source: str) -> float | None:
    """A rating out of 10, scaled by source: a real RT 8% must land at 0.8, or a panned title clears the floor."""
    try:
        rating = float(str(value))
    except (TypeError, ValueError):
        return None
    if rating <= 0:
        return None
    return round(rating / 10, 1) if source in SCALE_100 else rating


def _parse_int(value: object) -> int | None:
    """Vote counts arrive as ints or thousands-separated strings; None/'N/A' when absent."""
    try:
        return int(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
