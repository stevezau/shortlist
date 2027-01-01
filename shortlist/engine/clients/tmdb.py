"""TMDB client: similar + recommendations pooling with a pluggable cache."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from itertools import zip_longest
from typing import ClassVar, Literal, Protocol
from urllib.parse import urlencode

from loguru import logger

from shortlist.engine.clients import http_retry
from shortlist.engine.models import DEFAULT_DISPLAY_LANGUAGE, MediaType
from shortlist.engine.picking.title_match import release_year, title_words
from shortlist.engine.threads import map_in_context

API = "https://api.themoviedb.org/3"
CACHE_TTL_S = 7 * 24 * 3600  # design: (tmdb_id, endpoint) cached 7 days
TRENDING_TTL_S = 6 * 3600
#: The vote floor for a whole-genre discover query. A genre holds tens of thousands of titles; this keeps
#: to ones enough people have rated for a score to mean something.
DISCOVER_MIN_VOTES = 200
#: TMDB serves at most this many pages of a list: page 501 answers HTTP 400
#: (tests/fixtures/tmdb_discover_paged.json).
MAX_DISCOVER_PAGES = 500
_PAGE_SIZE = 20  # titles on one page of a TMDB list
#: Pages of one list read at once. Each read is its own `httpx.request`, so they share no client state.
_LIST_PAGE_WORKERS = 4
#: What `discover_all` keeps of each title: the fields `candidates.gather_candidates` builds a candidate
#: from. A Christmas list is ~3,700 titles, and overviews alone would make its cache entry megabytes.
_LIST_FIELDS = (
    "id",
    "title",
    "name",
    "release_date",
    "first_air_date",
    "genre_ids",
    "vote_average",
    "vote_count",
    "poster_path",
    "original_language",
)
#: What `list_item` keeps of a detail payload: a list item's fields (``genre_ids`` is built from ``genres``),
#: plus the synopsis, which a detail read carries anyway.
_ITEM_FIELDS = (*(field for field in _LIST_FIELDS if field != "genre_ids"), "overview")
#: Companies one studio search returns, from TMDB's first two pages (20 a page) re-ranked.
COMPANY_SEARCH_LIMIT = 20
#: Tags whose film counts `search_keywords` reads at once.
_KEYWORD_COUNT_WORKERS = 6


_KINDS = {MediaType.MOVIE: "movie", MediaType.SHOW: "tv"}


def _kind(media_type: MediaType) -> str:
    """TMDB's path segment for a media type.

    A lookup, not an identity test: ``MediaType`` is a StrEnum, so the plain string "movie" finds the movie
    index, and an unknown value raises instead of reading the TV one.
    """
    return _KINDS[media_type]


class TmdbError(RuntimeError):
    """A TMDB call failed (connection, status, or an unusable reply). Never carries the API key."""


class Cache(Protocol):
    """Minimal cache the adapter provides (a DB table for the server)."""

    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str, ttl_s: int) -> None: ...


class NullCache:
    def get(self, key: str) -> str | None:
        return None

    def set(self, key: str, value: str, ttl_s: int) -> None:
        return None


@dataclass(frozen=True)
class CardText:
    """What a request card shows of a title, in one language. A field TMDB has nothing for is empty."""

    title: str
    overview: str
    poster_path: str


def _written_in_latin(text: str) -> bool:
    return all(unicodedata.name(ch, "").startswith("LATIN") for ch in text if ch.isalpha())


def _card_title(data: dict, language: str, english: str) -> str:
    """The title to show for ``language`` from a title read with its translations.

    TMDB's own ``title`` in another language is the original title when nobody translated it, whatever script
    that is in, and a translation's title is blank both then and when it equals the original
    (tests/fixtures/tmdb_card_text.json). A blank one is read as "equals the original" when the original is in
    Latin letters: "La casa de papel" is the Brazilian title too. TMDB does not fall back between regions.
    """
    code, _, region = language.partition("-")
    translations = [t for t in (data.get("translations") or {}).get("translations") or [] if t.get("iso_639_1") == code]
    exact = [t for t in translations if t.get("iso_3166_1") == region]

    def translated(entries: list[dict]) -> str:
        names = ((t.get("data") or {}).get("title") or (t.get("data") or {}).get("name") for t in entries)
        return next((name for name in names if name), "")

    original = data.get("original_title") or data.get("original_name") or ""
    if title := translated(exact):
        return title
    if original and (data.get("original_language") == code or (exact and _written_in_latin(original))):
        return original
    return translated(translations) or english


class TmdbClient:
    def __init__(
        self,
        api_key: str,
        *,
        cache: Cache | None = None,
        # TMDB is fast and well-provisioned; the shared ceiling needs no override.
        timeout: float = http_retry.DEFAULT_TIMEOUT_S,
    ):
        self._api_key = api_key
        self._cache = cache or NullCache()
        self._timeout = timeout

    def _get(self, path: str, *, params: dict | None = None, ttl_s: int = CACHE_TTL_S) -> dict:
        extra = params or {}
        # The cache keys on path + query (never the api_key): two discover queries that differ only
        # in their genres must cache separately, and the secret must not sit in a cache key.
        cache_key = "tmdb:" + path + (("?" + urlencode(sorted(extra.items()))) if extra else "")
        if cached := self._cache.get(cache_key):
            logger.trace("tmdb cache hit · {}", path)
            return json.loads(cached)
        data = self._fetch(path, extra)
        # Cache the miss too (like trakt.py's `related()` deliberately does): without this, a title TMDB
        # doesn't have is re-fetched every run for every user who has it as a seed. A 404 reads as {}.
        self._cache.set(cache_key, json.dumps(data), ttl_s)
        return data

    def _fetch(self, path: str, params: dict) -> dict:
        """One uncached read. {} for a 404; raises for any other failure."""
        r = http_retry.get_reply(
            f"{API}{path}",
            app="TMDB",
            error=TmdbError,
            params={"api_key": self._api_key, **params},
            timeout=self._timeout,
        )
        if r.status_code == 404:
            return {}
        if r.status_code == 401:
            raise TmdbError("TMDB rejected the API key")
        if r.status_code != 200:
            # Never raise_for_status(): its message embeds the full URL, api_key included
            # (plex-safety rule 9 — secrets never in exception messages).
            raise TmdbError(f"TMDB API error HTTP {r.status_code} for {path}")
        return http_retry.json_body(r, app="TMDB", error=TmdbError)

    def ping(self) -> str:
        """The settings Test button's probe.

        Raises:
            TmdbError: the key was refused, TMDB did not answer, or the address answered with nothing.
        """
        if not self._get("/configuration"):
            raise TmdbError("TMDB returned nothing for /configuration. Check any proxy")
        return "TMDB key works"

    # How much each endpoint's vouching is worth, and how fast that decays down its list.
    #
    # `/recommendations` is built from what people actually watch together and is reliably good at
    # the top; `/similar` is genre+keyword matching and gets noisy fast — for "The Pitt" (a medical
    # drama) it returns Torchwood and The Sandman partway down. Pooling the two and forgetting where
    # each title sat cost us the whole signal: position IS the similarity claim, and without it the
    # only thing left to rank on was TMDB's average rating, which is how a well-rated but unrelated
    # show beat an obviously-similar one.
    _ENDPOINT_WEIGHT: ClassVar[dict[str, float]] = {"recommendations": 1.0, "similar": 0.6}
    #: The bottom of a ranked list is worth half its top.
    _POSITION_DECAY = 0.5

    def suggestions(self, tmdb_id: int, media_type: MediaType) -> list[tuple[dict, float]]:
        """Pooled /recommendations + /similar for one seed, each with an affinity in (0, 1].

        Affinity is "how strongly TMDB vouched for this title for this seed": which endpoint it came
        from, and how near the top of that endpoint's list it sat. A title both endpoints return
        keeps the better of the two.

        Returns:
            ``(item, affinity)`` pairs, best first.
        """
        kind = _kind(media_type)
        pooled: dict[int, tuple[dict, float]] = {}
        for endpoint, weight in self._ENDPOINT_WEIGHT.items():
            results = self._get(f"/{kind}/{tmdb_id}/{endpoint}").get("results", [])
            last = max(len(results) - 1, 1)
            for position, item in enumerate(results):
                affinity = weight * (1 - self._POSITION_DECAY * position / last)
                previous = pooled.get(item["id"])
                if previous is None or affinity > previous[1]:
                    pooled[item["id"]] = (item, affinity)
        logger.debug("TMDB suggestions for {} {}: {} pooled", kind, tmdb_id, len(pooled))
        return sorted(pooled.values(), key=lambda pair: -pair[1])

    def search(self, title: str, media_type: MediaType, *, year: int | None = None) -> dict | None:
        """Resolve a free-text title to its best TMDB match, or None if nothing matches.

        For the owner's own title picker, where a person checks the answer. A title a model proposed goes through
        ``search_all`` and ``title_match.best_match`` instead. Returns one result in the same shape as
        ``suggestions`` items (``id``, ``title``/``name``, ``genre_ids``, ``vote_average``, dates).

        The year is used to RANK, never to filter. Filtering server-side looks tidier and is worse in
        both directions: a proposal whose year is off by one — common, because sources date a series
        by its premiere and a film by its festival run — returns nothing at all and the title is lost,
        while a proposal with no year (about half of what web extraction produces, since articles
        often don't print one) gets no help whatever. Ranking keeps the near-misses and still puts
        the right release first.

        Args:
            title: The proposed title, as written by a model or extracted from an article.
            media_type: Which TMDB index to search.
            year: Release year, if known. Used to break ties, not to exclude.

        Returns:
            The best match, or None when the search returned nothing at all.
        """
        query = (title or "").strip()
        results = self.search_all(query, media_type)
        if not results:
            return None
        # `max` keeps the first of equal scores, so a tie falls back to TMDB's own popularity order.
        return max(results, key=lambda r: _match_score(r, query, year))

    def search_all(self, title: str, media_type: MediaType) -> list[dict]:
        """Every result TMDB gives for a free-text title, in its own popularity order; empty for a blank title.

        For a caller that must check a hit really is the title it asked for: ``search`` returns its best-ranked
        result even when nothing resembles the query, and the right one may not be first.
        """
        query = (title or "").strip()
        if not query:
            return []
        kind = _kind(media_type)
        return self._get(f"/search/{kind}", params={"query": query}).get("results", [])

    def trending(self, media_type: MediaType, window: Literal["day", "week"] = "week") -> list[dict]:
        """TMDB's trending list for the last day or week, its first page, cached for six hours.

        Args:
            media_type: Films or shows.
            window: "day" or "week".

        Returns:
            Items in the shape ``suggestions`` items have, most trending first.

        Raises:
            ValueError: ``window`` is neither.
            TmdbError: TMDB did not answer.
        """
        if window not in ("day", "week"):
            raise ValueError(f"trending window must be 'day' or 'week', not {window!r}")
        return self._get(f"/trending/{_kind(media_type)}/{window}", ttl_s=TRENDING_TTL_S).get("results", [])

    def genre_names(self, media_type: MediaType) -> dict[int, str]:
        kind = _kind(media_type)
        data = self._get(f"/genre/{kind}/list")
        return {g["id"]: g["name"] for g in data.get("genres", [])}

    def details(self, tmdb_id: int, media_type: MediaType) -> dict:
        """One title's genres, franchise collection and top-billed cast, from a SINGLE cached call.

        `append_to_response=credits` folds in the `/credits` sub-resource TMDB would otherwise need a
        second round trip for, and `belongs_to_collection` already rides on the bare detail payload.
        One method and one cache entry serve the genre, franchise and cast lookups alike — three
        separate per-title fetches would each carry their own cache-key shape and triple the requests
        for data that arrives together anyway.

        Adding the parameter changes the cache key (`_get` keys on path + query), so entries written
        before this existed simply age out on the normal TTL rather than colliding.
        """
        kind = _kind(media_type)
        return self._get(f"/{kind}/{tmdb_id}", params={"append_to_response": "credits"})

    def card_text(self, tmdb_id: int, media_type: MediaType, language: str) -> CardText | None:
        """A title's name, synopsis and poster as a request card shows them in ``language`` (``"de-DE"``).

        Each field falls back to English on its own. Only the three resolved fields are cached: the raw reply
        with every translation runs to tens of kilobytes.

        Returns:
            None when TMDB no longer has the title.

        Raises:
            TmdbError: TMDB did not answer, so nothing is known.
        """
        data = self.details(tmdb_id, media_type)
        if not data:
            return None
        english = CardText(
            data.get("title") or data.get("name") or "", data.get("overview") or "", data.get("poster_path") or ""
        )
        if language == DEFAULT_DISPLAY_LANGUAGE:
            return english
        kind = _kind(media_type)
        key = f"tmdb:card_text:{kind}/{tmdb_id}?language={language}"
        if cached := self._cache.get(key):
            return CardText(**json.loads(cached))
        code = language.partition("-")[0]
        params = {"language": language, "append_to_response": "translations,images", "include_image_language": code}
        localized = self._fetch(f"/{kind}/{tmdb_id}", params)
        text = english
        if localized:
            # The reply's own synopsis, else one from another region of the language.
            overview = localized.get("overview") or next(
                (
                    t["data"]["overview"]
                    for t in (localized.get("translations") or {}).get("translations") or []
                    if t.get("iso_639_1") == code and (t.get("data") or {}).get("overview")
                ),
                "",
            )
            # With no poster in the language, `poster_path` is one in some other language.
            has_poster = bool((localized.get("images") or {}).get("posters"))
            text = CardText(
                _card_title(localized, language, english.title),
                overview or english.overview,
                (has_poster and localized.get("poster_path")) or english.poster_path,
            )
        self._cache.set(key, json.dumps(asdict(text)), CACHE_TTL_S)
        return text

    def list_item(self, tmdb_id: int, media_type: MediaType) -> dict | None:
        """One title in the shape a TMDB list gives it, or None when TMDB no longer has it.

        For the titles a season names by id — hand picks and Plex collection members (#137) — which the pool
        reads exactly as it reads a discover result. Built from the cached `details` read, so a title the
        run already looked up costs nothing.
        """
        data = self.details(tmdb_id, media_type)
        if not data:
            return None
        item = {field: data[field] for field in _ITEM_FIELDS if field in data}
        item["genre_ids"] = [g["id"] for g in data.get("genres") or [] if isinstance(g, dict) and "id" in g]
        return item

    def movie_keywords(self, tmdb_id: int) -> dict[int, str]:
        """A movie's TMDB tags, ``{id: name}``, from one cached call.

        Raises:
            ValueError: the payload has no keyword list. A 404 reads as ``{}`` here, and "TMDB didn't
                answer" must not pass for "this movie has no tags".
        """
        return _keyword_map(self._get(f"/movie/{tmdb_id}/keywords").get("keywords"))

    def show_keywords(self, tmdb_id: int) -> dict[int, str]:
        """A show's TMDB tags, ``{id: name}``, from one cached call.

        Tags are one id space for films and shows, but the TV endpoint lists them under ``results`` where
        the movie one says ``keywords`` (TMDB API v3 `GET /tv/{id}/keywords`).

        Raises:
            ValueError: the payload has no keyword list, as for :meth:`movie_keywords`.
        """
        return _keyword_map(self._get(f"/tv/{tmdb_id}/keywords").get("results"))

    def match_keywords(self, query: str, limit: int = 10) -> list[dict]:
        """TMDB tags whose name matches ``query``, from one cached call: ``{"id", "name"}`` per tag, in TMDB's
        order, at most ``limit`` of them.
        """
        query = query.strip()
        if not query:
            return []
        tags = (self._get("/search/keyword", params={"query": query}).get("results") or [])[:limit]
        return [{"id": tag["id"], "name": tag["name"]} for tag in tags]

    def search_keywords(self, query: str, limit: int = 10, media_type: MediaType = MediaType.MOVIE) -> list[dict]:
        """:meth:`match_keywords`, each tag with how many titles of ``media_type`` carry it — the season editor's
        and the request holds' tag search.

        A tag's count is ``total_results`` from page 1 of discover, read for every tag at once. Both reads
        are cached like any other.

        Returns:
            ``{"id", "name", "movies"}`` per tag (``"shows"`` for a show search), in TMDB's order, at most
            ``limit`` of them.
        """
        tags = self.match_keywords(query, limit)
        kind = _kind(media_type)
        counted = "movies" if kind == "movie" else "shows"

        def titles(tag: dict) -> int:
            page = self._get(f"/discover/{kind}", params={"with_keywords": str(tag["id"]), "include_adult": "false"})
            return int(page.get("total_results") or 0)

        with ThreadPoolExecutor(max_workers=_KEYWORD_COUNT_WORKERS) as pool:
            counts = map_in_context(pool, titles, tags)
        return [{**tag, counted: n} for tag, n in zip(tags, counts, strict=True)]

    def search_companies(self, query: str, limit: int = COMPANY_SEARCH_LIMIT) -> list[dict]:
        """TMDB production companies whose name matches ``query`` — the request holds' studio exceptions.

        TMDB's own order buries the studios an owner means: "disney" leads with Disney Türkiye and Disney
        Research, and DreamWorks Animation is ninth for "dreamworks". So two pages are read and re-ranked
        (:func:`rank_companies`). Each company carries its country and logo, because TMDB has many of one
        name (a Warner Bros. per country and decade) and a logo is how the real studio stands out. TMDB has
        no search for TV networks at all.

        Returns:
            ``{"id", "name", "country", "logo_path"}`` per company, best first, at most ``limit`` of them.
            ``logo_path`` is TMDB's ("/abc.png"), or "" when it has none.
        """
        query = query.strip()
        if not query:
            return []
        first = self._get("/search/company", params={"query": query})
        found = list(first.get("results") or [])
        if int(first.get("total_pages") or 1) > 1:
            found += self._get("/search/company", params={"query": query, "page": 2}).get("results") or []
        companies: dict[int, dict] = {}
        for c in found:
            if isinstance(c, dict) and isinstance(c.get("id"), int) and c["id"] not in companies:
                companies[c["id"]] = {
                    "id": c["id"],
                    "name": str(c.get("name") or c["id"]),
                    "country": str(c.get("origin_country") or ""),
                    "logo_path": str(c.get("logo_path") or ""),
                }
        return rank_companies(list(companies.values()), query)[:limit]

    def genre_ids_for(self, tmdb_id: int, media_type: MediaType) -> list[int]:
        """A title's own genre ids — used to derive a person's dominant genres for discover."""
        data = self.details(tmdb_id, media_type)
        return [g["id"] for g in data.get("genres", []) if isinstance(g, dict) and "id" in g]

    def collection_members(self, collection_id: int) -> set[int]:
        """Every movie tmdb_id in a TMDB collection (a "franchise"), from ONE cached call.

        Movie-only by TMDB's own schema — `belongs_to_collection` does not exist for TV, so the
        franchise signal is inert for shows by construction rather than by choice.
        """
        data = self._get(f"/collection/{collection_id}")
        return {p["id"] for p in data.get("parts", []) if isinstance(p, dict) and "id" in p}

    def collection_parts(self, collection_id: int) -> list[dict]:
        """The films of a TMDB collection as TMDB lists them (``id``, ``title``, ``release_date``)."""
        data = self._get(f"/collection/{collection_id}")
        return [p for p in data.get("parts", []) if isinstance(p, dict) and "id" in p]

    def top_cast(self, tmdb_id: int, media_type: MediaType, limit: int = 5) -> list[str]:
        """The top-billed cast names, in TMDB's billing order.

        Billing order, not popularity: the leads are what make two titles feel related, and an
        ensemble's twentieth credit is noise that would dilute every overlap it touches.
        """
        credits = self.details(tmdb_id, media_type).get("credits") or {}
        cast = credits.get("cast") or []
        return [c["name"] for c in cast[:limit] if isinstance(c, dict) and c.get("name")]

    def discover(self, media_type: MediaType, genre_ids: list[int]) -> list[dict]:
        """Popular, well-reviewed titles in any of the given genres — the 'discover by taste' source.

        One query per genre, taking one title from each in turn: a comma-joined ``with_genres`` means "all of
        them" to TMDB, and a single "any of them" query sorted by popularity gives everyone with a common genre
        the same page. At most one page's worth comes back, as from a single query.

        Params go through ``_get(params=…)``, which keys the cache on path + query — so each genre is cached
        once for everyone who leans toward it, and the api_key never lands in a key.
        """
        kind = _kind(media_type)
        pages = [
            self._get(
                f"/discover/{kind}",
                params={
                    "with_genres": str(genre_id),
                    "sort_by": "popularity.desc",
                    "vote_count.gte": DISCOVER_MIN_VOTES,
                    "page": 1,
                },
            ).get("results", [])
            for genre_id in genre_ids
        ]
        titles: dict[int, dict] = {}
        for turn in zip_longest(*pages):
            for item in turn:
                if item is not None:
                    titles.setdefault(item["id"], item)
        return list(titles.values())[:_PAGE_SIZE]

    def discover_pages(self, media_type: MediaType, params: dict, *, pages: int) -> Iterator[list[dict]]:
        """A discover query's titles, a page of 20 at a time and at most ``pages`` of them.

        For a caller that stops once it has enough: after the first page they are read a few at once and only as far
        as they are asked for. Cached for six hours, as ``trending`` is.
        """

        def read(page: int) -> dict:
            query = {"include_adult": "false", **params, "page": page}
            return self._get(f"/discover/{_kind(media_type)}", params=query, ttl_s=TRENDING_TTL_S)

        first = read(1)
        yield first.get("results") or []
        last = min(int(first.get("total_pages") or 1), pages)
        with ThreadPoolExecutor(max_workers=_LIST_PAGE_WORKERS) as pool:
            for start in range(2, last + 1, _LIST_PAGE_WORKERS):
                for data in map_in_context(pool, read, range(start, min(start + _LIST_PAGE_WORKERS, last + 1))):
                    yield data.get("results") or []

    def discover_all(self, media_type: MediaType, params: dict, *, workers: int = _LIST_PAGE_WORKERS) -> list[dict]:
        """Every title a discover query matches, read to its last page and cached as ONE entry.

        What a season's list is read with (discussion #124). Three things about it are measured, not
        chosen (tests/fixtures/tmdb_discover_paged.json):

        * the order is RELEASE DATE. Paged by popularity, a list loses titles between page reads because
          popularity moves while it is being read — 3,133 unique titles out of 3,370 for Christmas;
        * pages stop at 500, because TMDB answers HTTP 400 past that;
        * the result is cached whole, never per page: pages cached at different moments expire at
          different moments and would be re-read against a list that has shifted since.

        Raises if any page fails, so a partial list is never returned or cached.

        Args:
            media_type: Films or shows.
            params: The query itself, e.g. ``{"with_keywords": "3335|9694"}``. Sort order and the adult
                filter are added here.
            workers: How many pages after the first are read at once; 1 reads them one by one, in order.
                The list and its cache entry are the same either way.

        Returns:
            The matching titles, de-duplicated by id, each reduced to ``_LIST_FIELDS``.

        Raises:
            ValueError: ``params`` holds no ``with_*`` filter with a value. TMDB reads no filter as "every
                title", which is 500 pages read and then cached for a week.
        """
        if not any(key.startswith("with_") and str(value).strip(" |,") for key, value in params.items()):
            raise ValueError(f"discover_all needs a with_* filter with a value, got {sorted(params)}")
        kind = _kind(media_type)
        path = f"/discover/{kind}"
        query = {
            **params,
            "sort_by": "primary_release_date.asc" if kind == "movie" else "first_air_date.asc",
            "include_adult": "false",
        }
        cache_key = "tmdb:all:" + path + "?" + urlencode(sorted((k, str(v)) for k, v in query.items()))
        if cached := self._cache.get(cache_key):
            return json.loads(cached)

        def read(page: int) -> dict:
            # `_fetch` answers a 404 with {}, which is right for a title TMDB lacks and wrong here: taken as
            # an empty page it would cache a short list for a week.
            data = self._fetch(path, {**query, "page": page})
            if "results" not in data:
                raise RuntimeError(f"TMDB list {path} returned no page {page}")
            return data

        first = read(1)
        total_pages = int(first.get("total_pages") or 1)
        if total_pages > MAX_DISCOVER_PAGES:
            logger.warning(
                "tmdb list {} has {} pages; TMDB serves {}, so the rest of it is not read",
                path,
                total_pages,
                MAX_DISCOVER_PAGES,
            )
        last = min(total_pages, MAX_DISCOVER_PAGES)
        pages = [first]
        numbers = range(2, last + 1)
        if workers > 1 and numbers:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                pages += map_in_context(pool, read, numbers)
        else:
            pages += [read(page) for page in numbers]
        titles: dict[int, dict] = {}
        for page in pages:
            for item in page.get("results") or []:
                titles.setdefault(item["id"], {field: item[field] for field in _LIST_FIELDS if field in item})
        result = list(titles.values())
        logger.debug("tmdb list {} · {} titles over {} pages", path, len(result), last)
        self._cache.set(cache_key, json.dumps(result), CACHE_TTL_S)
        return result

    def external_ids(self, tmdb_id: int, media_type: MediaType) -> dict:
        """A title's ids in other databases (``tvdb_id``, ``imdb_id``, …); {} if TMDB has none."""
        kind = _kind(media_type)
        return self._get(f"/{kind}/{tmdb_id}/external_ids") or {}

    def tvdb_id(self, tmdb_id: int, media_type: MediaType) -> int | None:
        """The TheTVDB id for a title, or None if TMDB doesn't have one.

        Sonarr keys every show on its TVDB id, but Shortlist only ever knows the TMDB id — so a show
        request has to cross that namespace here first. Movies never need this (Radarr keys on
        tmdbId directly), and a show with no TVDB mapping simply can't be requested from Sonarr.
        """
        raw = self.external_ids(tmdb_id, media_type).get("tvdb_id")
        return int(raw) if raw else None

    def imdb_id(self, tmdb_id: int, media_type: MediaType) -> str | None:
        """The IMDb id (``tt…``) for a title, or None — used for the inbox's IMDb deep-link."""
        raw = self.external_ids(tmdb_id, media_type).get("imdb_id")
        return raw or None

    def poster_path(self, tmdb_id: int, media_type: MediaType) -> str:
        """A title's poster path (``/abc.jpg``), or ``""`` when TMDB has no artwork for it.

        Only needed for a title a NON-TMDB source surfaced: every TMDB list response already carries
        ``poster_path``, so the candidate normally arrives with one and this is never called.
        """
        return self.details(tmdb_id, media_type).get("poster_path") or ""

    def overview(self, tmdb_id: int, media_type: MediaType) -> str:
        """A title's synopsis, or ``""`` when TMDB has none for it.

        Same terms as :meth:`poster_path` — every TMDB list response already carries ``overview``, so
        this is only reached for a title a non-TMDB source surfaced. Both read the cached :meth:`details`.
        """
        return self.details(tmdb_id, media_type).get("overview") or ""


def rank_companies(companies: list[dict], query: str) -> list[dict]:
    """``companies`` best first for ``query``: an exact name, then names starting with it, then ones with a
    logo, then the rest — each group in TMDB's order.

    A logo is the cheapest sign of a company someone curates on TMDB: the studios people mean have one,
    and the near-empty entries (a regional office, an archive) mostly don't.
    """
    needle = query.strip().casefold()

    def group(company: dict) -> int:
        name = company["name"].casefold()
        if name == needle:
            return 0
        if name.startswith(needle):
            return 1
        return 2 if company.get("logo_path") else 3

    return sorted(companies, key=group)


def _keyword_map(keywords: object) -> dict[int, str]:
    """``{id: name}`` from a keywords payload's list. A 404 reads as ``{}``, so the list missing raises:
    "TMDB didn't answer" must not pass for "this title has no tags"."""
    if not isinstance(keywords, list) or not all(
        isinstance(k, dict) and isinstance(k.get("id"), int) for k in keywords
    ):
        raise ValueError("TMDB returned no keyword list")
    return {k["id"]: str(k.get("name") or k["id"]) for k in keywords}


def _match_score(result: dict, query: str, year: int | None) -> tuple[int, int]:
    """Rank one TMDB search result against the title (and year) that was asked for.

    Returns a (title, year) score pair, compared left to right — an exact title match always beats a
    better year, because the year is the less reliable half of a proposal. Sources routinely date a
    series by its premiere and a film by its festival showing, so a year that is one out is a normal
    near-miss, while a title that doesn't match is usually a different work.

    Without this the caller took ``results[0]``, TMDB's popularity order, which is right most of the
    time and quietly wrong for remakes and shared titles — searching "Poor Things (2023)" ahead of
    an unrelated more-popular entry is exactly the case that produced a wrong row.
    """
    # Words run together, so "Marvel's", the same with a curly apostrophe and "marvels" compare equal. Deliberately
    # crude: this decides which of TMDB's own results to prefer, not whether two titles are the same work.
    name = title_words(str(result.get("title") or result.get("name") or "")).replace(" ", "")
    wanted = title_words(query).replace(" ", "")
    if name == wanted:
        title_score = 2
    elif wanted and (wanted in name or name in wanted):
        title_score = 1
    else:
        title_score = 0

    if year is None:
        return (title_score, 0)
    found = release_year(result)
    if found is None:
        return (title_score, 0)
    gap = abs(found - year)
    # One year out is the common honest disagreement, so it still scores — just below an exact hit.
    year_score = 2 if gap == 0 else 1 if gap <= 1 else 0
    return (title_score, year_score)
