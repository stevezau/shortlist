"""Sonarr/Radarr ("Arr") clients: add a title the library is missing so it gets downloaded.

Shortlist never manages what these apps already hold — it only ADDS a title the curator's pool
surfaced that no delivery library has yet, and only when the owner has explicitly turned requests
on. Every add takes ``dry_run`` (logging the would-be request instead of writing), a title already
present is skipped rather than re-added, and writes are throttled so a big run can't hammer the app.

The add path deliberately POSTs the app's own lookup resource back to it (enriched with the target
quality profile / root folder), rather than hand-building the body: that keeps Shortlist correct across
Sonarr/Radarr versions instead of guessing at required metadata fields.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
from loguru import logger

from shortlist.engine.clients import http_retry
from shortlist.engine.models import SONARR_MONITOR_MODES, ArrTarget
from shortlist.engine.show_seasons import aired_sonarr_seasons, describe_seasons, pick_season_numbers


def _sanitize_tag(label: str | None) -> str:
    """Normalise a tag to Radarr/Sonarr's allowed charset: lowercase ``a-z``, ``0-9`` and ``-``.

    A tag with anything else (a capital, space, dot, or ``+`` — e.g. from a username or a row name)
    is rejected by the Arr with ``HTTP 400: Allowed characters a-z, 0-9 and -``, which fails the whole
    add. Collapses each run of disallowed characters to a single hyphen and trims stray hyphens;
    returns ``""`` for a label that reduces to nothing (the caller drops those).
    """
    if not label:
        return ""
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")


def _status_for(*, has_all: bool, has_some: bool, in_queue: bool, monitored: bool) -> str:
    """One title's download state, in the vocabulary the request inbox shows.

    Ordered most-certain first: what's on disk beats what a queue claims, because a finished title
    can linger in the queue as an import. ``queued`` means Sonarr/Radarr is monitoring and hunting
    but has nothing yet; ``unmonitored`` means it isn't even looking, which is the one state that
    needs the owner to do something.
    """
    if has_all:
        return "downloaded"
    if in_queue or has_some:
        return "downloading"
    return "queued" if monitored else "unmonitored"


class ArrError(RuntimeError):
    """A Sonarr/Radarr call failed — connection, auth, or a rejected add.

    Never carries the URL or api key: the message is surfaced in the UI and written to events, and
    an Arr api key is a secret like any other (plex-safety rule 9).
    """


class ArrNotSentError(ArrError):
    """An add failed before the add itself was posted, so the title certainly was not sent.

    The distinction is what the request claim needs: a failure after the POST may have landed and is
    never retried, while one before it can safely be tried again next run.
    """


@contextmanager
def _nothing_sent_yet() -> Iterator[None]:
    """Mark any ``ArrError`` raised inside as one that happened before the add was posted."""
    try:
        yield
    except ArrNotSentError:
        raise
    except ArrError as e:
        raise ArrNotSentError(str(e)) from e


_JSON_TYPES = {dict: "an object", list: "a list", str: "a string", int: "a number", float: "a number"}


def json_shape(value: object) -> str:
    """What a decoded JSON body is, by type alone: ``an object``, ``null``, ``a list holding a string``.

    Never its contents: the result lands in an error message shown in the UI and written to events,
    and a proxy's error page can echo the request back.
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, list):
        stray = [v for v in value if not isinstance(v, dict)]
        return f"a list holding {json_shape(stray[0])}" if stray else "a list"
    return _JSON_TYPES.get(type(value), "an unknown type")


class _ArrClient:
    """Shared HTTP plumbing for the two apps; subclasses add the movie/series specifics."""

    app_name = "Arr"

    def __init__(
        self,
        target: ArrTarget,
        *,
        # Radarr/Sonarr run on the same LAN as Plex, not across the internet — the shared default is
        # already generous for a local call, so no override is needed.
        timeout: float = http_retry.DEFAULT_TIMEOUT_S,
        min_write_interval: float = 1.0,
        write_clock: list[float] | None = None,
    ):
        self._target = target
        self._base = target.url.rstrip("/")
        self._timeout = timeout
        self._min_write_interval = min_write_interval
        # The write clock belongs to the SERVER, not to this client. Per-row request settings mean
        # several clients can point at ONE Radarr with different root folders, and a clock each would
        # multiply the write rate to that server by the number of rows — exactly what rule 6 exists to
        # prevent. Callers building more than one client for the same URL pass a shared list; a lone
        # client owns its own, so nothing else has to change.
        self._write_clock = write_clock if write_clock is not None else [0.0]
        self._existing_tags: dict[str, int] | None = None  # lowercased label -> id, fetched once per run
        self._resolved: dict[str, int] = {}  # lowercased label -> id, memoised across titles

    def _headers(self) -> dict[str, str]:
        return {"X-Api-Key": self._target.api_key}

    def _get(self, path: str, **params: object) -> object:
        # `params or None`, never a bare `{}`: httpx ≥0.28 REPLACES a URL's existing query string with
        # the params arg, so passing an empty dict alongside a path that carries its own query (e.g.
        # `/movie/lookup/tmdb?tmdbId=…`) silently DROPS the query — Radarr then 500s (no tmdbId) and
        # Sonarr 503s (no term), failing every request. None leaves the in-path query intact.
        try:
            r = http_retry.get(
                f"{self._base}{path}", headers=self._headers(), params=params or None, timeout=self._timeout
            )
        except httpx.HTTPError as e:
            # str(e) can embed the request URL but never the api key (that's a header) — still, keep
            # the message generic so no target detail leaks into events.
            raise ArrError(f"{self.app_name} unreachable ({type(e).__name__})") from e
        if r.status_code == 401:
            raise ArrError(f"{self.app_name} rejected the API key")
        if r.status_code != 200:
            raise ArrError(f"{self.app_name} GET {path} returned HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError as e:
            # A proxy's HTML page or a truncated body. Left as ValueError it escaped every caller that
            # catches ArrError, which is how the send pass would have crashed instead of recording an error.
            raise ArrError(f"{self.app_name} GET {path} answered with a body that is not JSON") from e

    def _post(self, path: str, body: dict) -> dict:
        self._throttle()
        try:
            # A POST adds a movie/series — retry only when it provably never landed (connect error) or
            # was rate-limited (429), never on a read timeout, so we can't double-add a title.
            r = http_retry.request(
                "POST", f"{self._base}{path}", headers=self._headers(), json=body, timeout=self._timeout
            )
        except httpx.HTTPError as e:
            raise ArrError(f"{self.app_name} unreachable ({type(e).__name__})") from e
        if r.status_code == 401:
            raise ArrError(f"{self.app_name} rejected the API key")
        # Radarr/Sonarr answer a duplicate add with 400 and a validation body; treat every non-2xx
        # as an error the caller records, but keep the app's own message (it never contains secrets).
        if r.status_code >= 300:
            raise ArrError(f"{self.app_name} refused the add (HTTP {r.status_code}): {_first_error(r)}")
        try:
            return r.json()
        except ValueError as e:
            # The write succeeded; a non-JSON 2xx body (a proxy's page) must not escape as a bare ValueError
            # and lose the pass's recorded outcomes.
            raise ArrError(f"{self.app_name} answered with a body that is not JSON") from e

    def _throttle(self) -> None:
        """At most one write per ``min_write_interval`` seconds — be a polite client (rule 6 spirit)."""
        self._write_clock[0] = http_retry.throttle(self._write_clock[0], self._min_write_interval)

    def ping(self) -> str:
        """A tiny authenticated call for the settings 'Test' button; returns a friendly version line."""
        status = self._get("/api/v3/system/status")
        version = status.get("version", "?") if isinstance(status, dict) else "?"
        return f"Connected to {self.app_name} {version}"

    def quality_profiles(self) -> list[dict]:
        """[{id, name}] so the UI can offer a dropdown instead of asking for a raw profile id."""
        data = self._get("/api/v3/qualityprofile")
        return [{"id": p["id"], "name": p["name"]} for p in data] if isinstance(data, list) else []

    def root_folders(self) -> list[dict]:
        """[{id, path}] so the UI can offer a dropdown instead of asking for a raw path."""
        data = self._get("/api/v3/rootfolder")
        return [{"id": f["id"], "path": f["path"]} for f in data] if isinstance(data, list) else []

    def _id_set(self, path: str, key: str) -> set[int]:
        """The set of integer ``key`` values across a list endpoint (e.g. every tmdbId in /movie).

        Used to answer "does the Arr already have / has it excluded this title?" without a per-title
        call. Tolerant of missing/oddly-typed ids so one bad row can't poison the whole set.
        """
        return self._ids_from(self._get(path), key)

    @staticmethod
    def _ids_from(data: object, key: str) -> set[int]:
        """Extract the integer ``key`` values from an already-fetched list payload (see ``_id_set``)."""
        out: set[int] = set()
        for item in data if isinstance(data, list) else []:
            if isinstance(item, dict) and item.get(key) not in (None, 0):
                try:
                    out.add(int(item[key]))
                except (TypeError, ValueError):
                    continue
        return out

    _QUEUE_PAGE_SIZE = 1000
    # A hard stop if the app ignores `page` and keeps answering with a full page forever — 50k
    # records is far past any real download queue, so hitting this means paging itself is broken,
    # not that the queue is genuinely that large.
    _MAX_QUEUE_PAGES = 50

    def _queued_ids(self, key: str) -> set[int]:
        """The movieIds/seriesIds currently in the app's download queue.

        The queue is paginated and defaults to 20 records, so a busy server would otherwise report
        older downloads as merely "queued". This pages through the whole queue rather than trusting
        one 1000-record page — a server with more active downloads than that used to have its tail
        silently missed, with no signal that the read was short. Fails OPEN — a queue the app won't
        serve costs us the downloading/queued distinction, never the whole status fetch.
        """
        ids: set[int] = set()
        fetched = 0
        for page in range(1, self._MAX_QUEUE_PAGES + 1):
            try:
                queue = self._get("/api/v3/queue", page=page, pageSize=self._QUEUE_PAGE_SIZE)
            except ArrError as e:
                logger.debug("{}: queue unavailable ({}) — treating nothing as downloading", self.app_name, e)
                return set()
            records = queue.get("records") if isinstance(queue, dict) else None
            record_list = records if isinstance(records, list) else []
            ids |= self._ids_from(record_list, key)
            fetched += len(record_list)
            total = queue.get("totalRecords") if isinstance(queue, dict) else None
            if len(record_list) < self._QUEUE_PAGE_SIZE:
                if isinstance(total, int) and fetched < total:
                    logger.warning(
                        "{}: queue paging stopped on a short page having read only {} of {} records",
                        self.app_name,
                        fetched,
                        total,
                    )
                return ids
            if isinstance(total, int) and fetched >= total:
                return ids
        logger.warning(
            "{}: queue paging hit the {}-page safety cap — reporting a partial queue",
            self.app_name,
            self._MAX_QUEUE_PAGES,
        )
        return ids

    def _tag_ids(self, extra: set[str] | None = None) -> list[int]:
        """Resolve the labels to apply for one add: the target's global tag unioned with ``extra``
        (per-user + per-row tags carried on the title). Each distinct label is created in the app if
        it doesn't exist, then referenced by id. Only ever called on a real add, so a dry-run never
        creates a tag. Label lookups and creations are memoised, so N titles never re-query the tag list.
        """
        # Sanitize to the Arr's tag charset (a-z 0-9 -) BEFORE resolving, or a tag with a capital/
        # space/dot (from a username or row name) 400s the whole add — the Evangelion send that failed.
        labels = {tag for label in ({self._target.tag} | (extra or set())) if (tag := _sanitize_tag(label))}
        ids = {self._resolve_tag(label) for label in labels}
        return sorted(i for i in ids if i is not None)

    def _resolve_tag(self, label: str) -> int | None:
        """One label → its Sonarr/Radarr tag id (created if new). Memoised by lowercased label."""
        key = label.lower()
        if key in self._resolved:
            return self._resolved[key]
        if self._existing_tags is None:
            # A malformed reply raises (via `tags`) rather than reading as "no tags yet": that would
            # POST a duplicate of every tag the app already has.
            self._existing_tags = {label.lower(): tag_id for tag_id, label in self.tags().items()}
        if key in self._existing_tags:
            self._resolved[key] = self._existing_tags[key]
            return self._resolved[key]
        created = self._post("/api/v3/tag", {"label": label})
        tag_id = int(created["id"]) if isinstance(created, dict) and created.get("id") is not None else None
        if tag_id is not None:
            self._resolved[key] = tag_id
            self._existing_tags[key] = tag_id
            # A real write into the operator's arr — leave a trail.
            logger.debug("{}: created tag {!r} (id {})", self.app_name, label, tag_id)
        return tag_id

    def _records(self, path: str) -> list[dict]:
        """A list endpoint a requests row is built from. A 200 that is not a list of objects raises.

        Coerced to an empty list, a ``{}``, ``null`` or a proxy's bare string read as "nobody asked
        for anything" on a COMPLETE ledger, and that removes the person's requests row. A real ``[]``
        is a complete read and passes.

        Raises:
            ArrError: The body is not a list of objects; names the endpoint and the JSON type only.
        """
        payload = self._get(path)
        if isinstance(payload, list) and all(isinstance(r, dict) for r in payload):
            return payload
        raise ArrError(
            f"{self.app_name} GET {path} answered with {json_shape(payload)} where a list of records was expected"
        )

    def tags(self) -> dict[int, str]:
        """Every tag the app has, id -> label. A READ: `_resolve_tag` is the one that may create."""
        return {
            int(t["id"]): str(t["label"])
            for t in self._records("/api/v3/tag")
            if t.get("id") is not None and t.get("label")
        }


class RadarrClient(_ArrClient):
    app_name = "Radarr"

    def movies(self) -> list[dict]:
        """Every movie Radarr tracks, raw — `tags`, `hasFile`, `movieFile.dateAdded` are what a requests row reads."""
        return self._records("/api/v3/movie")

    def library_tmdb_ids(self) -> set[int]:
        """Every tmdbId Radarr already tracks — so a title it has (or is still downloading) isn't
        re-surfaced as 'missing' just because it isn't in Plex yet."""
        return self._ids_from(self._records("/api/v3/movie"), "tmdbId")

    def excluded_tmdb_ids(self) -> set[int]:
        """tmdbIds on Radarr's import-exclusion list (usually left by a past delete)."""
        return self._id_set("/api/v3/exclusions", "tmdbId")

    def status_by_tmdb(self) -> dict[int, str]:
        """Every movie Radarr tracks, as ``{tmdbId: status}``.

        Status is one of ``downloaded`` | ``downloading`` | ``queued`` | ``unmonitored``. Two calls
        for the whole library, not three per title: the inbox asks about every row it shows at once,
        and the per-title form (lookup + fetch + queue, each round-tripped) made that cost scale with
        the number of rows on screen.
        """
        movies = self._records("/api/v3/movie")
        downloading = self._queued_ids("movieId")
        statuses: dict[int, str] = {}
        for movie in movies:
            if not movie.get("tmdbId"):
                continue
            statuses[int(movie["tmdbId"])] = _status_for(
                has_all=bool(movie.get("hasFile")),
                has_some=bool(movie.get("hasFile")),
                in_queue=movie.get("id") in downloading,
                monitored=bool(movie.get("monitored")),
            )
        return statuses

    def add_movie(
        self, tmdb_id: int, *, dry_run: bool, extra_tags: set[str] | None = None
    ) -> tuple[str, str, str | None]:
        """Request one movie by TMDB id. Returns (status, detail, slug); never raises for a normal skip.

        ``extra_tags`` are per-user/per-row labels layered onto the target's global tag. ``slug`` is
        Radarr's titleSlug for the inbox deep-link (None if the title didn't resolve).
        status is one of: would_request (dry-run), requested, skipped_present, skipped_not_found,
        skipped_not_sent, error.
        """
        with _nothing_sent_yet():
            resource = self._get(f"/api/v3/movie/lookup/tmdb?tmdbId={tmdb_id}")
        if not isinstance(resource, dict) or not resource.get("tmdbId"):
            return "skipped_not_found", "Radarr could not find this title", None
        slug = resource.get("titleSlug") or None
        if resource.get("id"):  # a non-zero id means Radarr already tracks it
            return "skipped_present", "already in Radarr", slug
        if dry_run:
            logger.info("[dry-run] Radarr: would add tmdb {}", tmdb_id)
            return "would_request", "would add to Radarr", slug
        with _nothing_sent_yet():
            tags = self._tag_ids(extra_tags)
        body = {
            **resource,
            "qualityProfileId": self._target.quality_profile_id,
            "rootFolderPath": self._target.root_folder,
            "monitored": True,
            "minimumAvailability": "released",
            "tags": tags,
            "addOptions": {"searchForMovie": True},
        }
        self._post("/api/v3/movie", body)
        return "requested", "added to Radarr and searching", slug


class SonarrClient(_ArrClient):
    app_name = "Sonarr"

    def series(self) -> list[dict]:
        """Every series Sonarr tracks, raw.

        `tags`, `tmdbId`, `added`, `statistics.episodeFileCount` are what a requests row reads.
        """
        return self._records("/api/v3/series")

    def library_ids(self) -> tuple[set[int], set[int]]:
        """(tvdbIds, tmdbIds) Sonarr already tracks, from ONE /series fetch.

        TVDB is Sonarr's native key — what presence/exclusion matching uses. The TMDB set (Sonarr v4
        puts ``tmdbId`` on every series; empty on v3) lets callers reconcile tmdb-keyed records —
        the request inbox — against Sonarr without a per-title TVDB lookup.
        """
        data = self._records("/api/v3/series")
        return self._ids_from(data, "tvdbId"), self._ids_from(data, "tmdbId")

    def excluded_tvdb_ids(self) -> set[int]:
        """tvdbIds on Sonarr's import-exclusion list (usually left by a past delete)."""
        return self._id_set("/api/v3/importlistexclusion", "tvdbId")

    def status_by_ids(self) -> tuple[dict[int, str], dict[int, str]]:
        """Every series Sonarr tracks, as ``({tvdbId: status}, {tmdbId: status})``.

        Two calls for the whole library (see ``RadarrClient.status_by_tmdb``). Both keyings come from
        the one ``/series`` fetch: TVDB is Sonarr's native key, and the TMDB map — populated on v4,
        empty on v3 — lets the tmdb-keyed request inbox answer without a per-title TVDB lookup.
        A show counts as ``downloaded`` only when every aired episode is on disk; some-but-not-all is
        ``downloading``, which is what a part-way season looks like to the person waiting on it.
        """
        series_list = self._records("/api/v3/series")
        downloading = self._queued_ids("seriesId")
        by_tvdb: dict[int, str] = {}
        by_tmdb: dict[int, str] = {}
        for series in series_list:
            stats = series.get("statistics") or {}
            episodes = stats.get("episodeCount") or 0
            on_disk = stats.get("episodeFileCount") or 0
            status = _status_for(
                has_all=episodes > 0 and on_disk >= episodes,
                has_some=on_disk > 0,
                in_queue=series.get("id") in downloading,
                monitored=bool(series.get("monitored")),
            )
            if series.get("tvdbId"):
                by_tvdb[int(series["tvdbId"])] = status
            if series.get("tmdbId"):
                by_tmdb[int(series["tmdbId"])] = status
        return by_tvdb, by_tmdb

    def add_series(
        self,
        tvdb_id: int,
        *,
        dry_run: bool,
        extra_tags: set[str] | None = None,
        monitor: str = "all",
        season_count: int = 1,
        tmdb_seasons: dict[int, bool] | None = None,
    ) -> tuple[str, str, str | None]:
        """Request one series by TVDB id. Returns (status, detail, slug); never raises for a normal skip.

        ``extra_tags`` are per-user/per-row labels layered onto the target's global tag. ``slug`` is
        Sonarr's titleSlug — the ONLY way to deep-link its series page (Sonarr has no id-based URL).
        status is one of: would_request (dry-run), requested, skipped_present, skipped_not_found,
        skipped_not_sent, error.

        ``monitor`` is one of ``SONARR_MONITOR_MODES`` and decides how much of the show Sonarr
        monitors, and therefore downloads: "all" takes the whole back catalogue, "firstSeason" a
        taster, "none" files it unmonitored for later. ``season_count`` widens "firstSeason" and
        "lastSeason" to that many seasons; Sonarr has no mode for that, so it is sent as per-season flags.
        ``tmdb_seasons`` maps TMDB's season numbers to whether each has started airing: "lastSeason" passes
        over an announced one, as the Overseerr route does (see `aired_sonarr_seasons`).
        """
        with _nothing_sent_yet():
            results = self._get(f"/api/v3/series/lookup?term=tvdb:{tvdb_id}")
        resource = _match_tvdb(results, tvdb_id)
        if resource is None:
            return "skipped_not_found", "Sonarr could not find this title", None
        slug = resource.get("titleSlug") or None
        if resource.get("id"):  # a non-zero id means Sonarr already tracks it
            return "skipped_present", "already in Sonarr", slug
        mode = _monitor_mode(monitor)
        picked: list[int] = []
        numbers = [s["seasonNumber"] for s in resource.get("seasons") or []]
        aired = aired_sonarr_seasons(numbers, tmdb_seasons) if mode == "lastSeason" else None
        if mode in ("firstSeason", "lastSeason") and (season_count > 1 or aired):
            picked = pick_season_numbers(aired or numbers, mode, season_count)
        scope = describe_seasons(picked) if picked else _MONITOR_DETAIL[mode]
        if dry_run:
            logger.info("[dry-run] Sonarr: would add tvdb {} monitoring {}", tvdb_id, picked or mode)
            return "would_request", f"would add to Sonarr ({scope})", slug
        wanted = mode != "none"
        with _nothing_sent_yet():
            tags = self._tag_ids(extra_tags)
        body = {
            **resource,
            "qualityProfileId": self._target.quality_profile_id,
            "rootFolderPath": self._target.root_folder,
            # Sonarr's own AddSeriesService forces this false for `monitor: none`; setting it here
            # says so at the one place a reader can see it, instead of relying on that.
            "monitored": wanted,
            "seasonFolder": True,
            # Sonarr's SEPARATE "Monitor New Seasons" control, and it has to be set here because the
            # lookup resource carries `monitorNewItems: "all"` and this body forwards that resource
            # wholesale. Left alone, a restricted mode holds only until the next season airs: measured
            # on Sonarr 4.0.19 against a continuing series, a `firstSeason` add stored
            # `monitorNewItems: all`, so season 39 of a 38-season show would monitor itself on air —
            # issue #100 again in slow motion, and it would make "season 1 only" a lie in the UI.
            # Only "all" keeps taking new seasons, because that is the one choice that asked for them.
            "monitorNewItems": "all" if mode == "all" else "none",
            "tags": tags,
            # Searching is what the mode is FOR: a search with nothing monitored finds nothing, so
            # asking for one on `none` only queues a command that reports zero results.
            "addOptions": {"searchForMissingEpisodes": wanted, "monitor": mode},
        }
        if picked:
            # No native mode takes N seasons, so say "skip" and flag the seasons ourselves. Measured
            # 2026-10-11 on a real Sonarr 4.0.20: `monitor: skip` with per-season flags monitored exactly
            # seasons 1-2 of Breaking Bad (7/7 and 13/13 episodes, the rest 0) and 36-38 of The Simpsons,
            # and `monitorNewItems` stayed "none". Sonarr's EpisodeMonitoredService returns early for
            # MonitorTypes.Skip ("use season information when series was added"). The native modes above
            # stay on the path measured on 4.0.19 — this one is for N > 1, or "last" past an announced season.
            body["addOptions"]["monitor"] = "skip"
            body["seasons"] = [{**s, "monitored": s["seasonNumber"] in picked} for s in resource.get("seasons") or []]
        self._post("/api/v3/series", body)
        if not wanted:
            return "requested", "added to Sonarr, unmonitored. Nothing downloads until you monitor it", slug
        return "requested", f"added to Sonarr and searching ({scope})", slug


# What each monitor mode does, in the words the owner reads in the Requests inbox. Sonarr's own
# labels ("First Season") name the setting; these name the outcome, which is the part someone reading
# a request wants.
_MONITOR_DETAIL = {
    "all": "every season",
    "firstSeason": "season 1 only",
    "lastSeason": "the latest season only",
    "pilot": "the pilot episode only",
    "none": "unmonitored",
}


def _monitor_mode(monitor: str) -> str:
    """``monitor`` if it is one of the offered modes, else "all" with a warning.

    Two different failures land here. A value outside Sonarr's OWN enum 400s the whole add, so
    passing it through would turn a setting into a failed request; a value inside Sonarr's enum but
    outside ``SONARR_MONITOR_MODES`` would work on the wire while no screen could show or undo it.
    The API validates what is SAVED — this covers the stored value, which can come from a newer
    build, a mode later withdrawn, or a hand-edited database.
    """
    if monitor in SONARR_MONITOR_MODES:
        return monitor
    logger.warning("Sonarr monitor mode {!r} is not one Shortlist offers — adding with 'all' instead", monitor)
    return "all"


def make_arr_client(service: str, target: ArrTarget) -> _ArrClient:
    """Radarr for ``"radarr"``, Sonarr for ``"sonarr"`` — the one place that maps the name to a client.

    Raises ``ValueError`` on anything else — a typo here used to fall through to Sonarr silently,
    talking to the wrong app with the wrong app's api key.
    """
    if service == "radarr":
        return RadarrClient(target)
    if service == "sonarr":
        return SonarrClient(target)
    raise ValueError(f"unknown Arr service {service!r}, expected 'radarr' or 'sonarr'")


def _match_tvdb(results: object, tvdb_id: int) -> dict | None:
    """The lookup result whose tvdbId matches — a term search can return near-matches too."""
    if not isinstance(results, list):
        return None
    for item in results:
        if isinstance(item, dict) and item.get("tvdbId") == tvdb_id:
            return item
    return None


def _first_error(response: httpx.Response) -> str:
    """Pull the app's own human message out of a validation-error body, if there is one.

    Passed through ``redact()`` on every return path: this text lands straight in an ``ArrError``
    message, and ``ArrError``'s own docstring promises the URL/api key never appear in it — a
    non-JSON body (a proxy or error page) is the one case that isn't the app's own well-formed
    validation JSON, so it gets no special trust.
    """
    try:
        payload = response.json()
    except ValueError:
        return http_retry.redact(response.text[:200])
    if isinstance(payload, list) and payload:
        first = payload[0]
        if isinstance(first, dict):
            return http_retry.redact(str(first.get("errorMessage") or first.get("message") or first))
    if isinstance(payload, dict):
        return http_retry.redact(str(payload.get("message") or payload))
    return http_retry.redact(str(payload)[:200])
