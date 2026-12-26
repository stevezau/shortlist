"""Fakes and builders the request-pass tests share."""

from __future__ import annotations

from shortlist.engine.clients.arr import ArrError
from shortlist.engine.clients.mdblist import MdbListRateLimitError, MdbListUnavailableError
from shortlist.engine.clients.tmdb import CardText, TmdbError
from shortlist.engine.models import (
    ArrTarget,
    Candidate,
    MediaType,
    MissingTitle,
    RequestConfig,
    RequestOutcome,
    RequestStatus,
)
from shortlist.engine.requests import missing as requests_mod

RADARR = ArrTarget(url="http://radarr.test", api_key="rk", quality_profile_id=1, root_folder="/movies")
SONARR = ArrTarget(url="http://sonarr.test", api_key="sk", quality_profile_id=1, root_folder="/tv")


def request_outcome(status: RequestStatus, detail: str) -> RequestOutcome:
    """What a send reported, for a test that records it against a claim."""
    return RequestOutcome(101, "Wanted", MediaType.MOVIE, status, detail)


def _cand(
    tmdb_id: int,
    media: MediaType,
    *,
    rating: float = 8.0,
    votes: int = 500,
    poster: str = "",
    overview: str = "",
) -> Candidate:
    return Candidate(
        tmdb_id=tmdb_id,
        title=f"t{tmdb_id}",
        media_type=media,
        rating=rating,
        vote_count=votes,
        poster_path=poster,
        overview=overview,
    )


def _cfg(**kw) -> RequestConfig:
    """A config whose auto-send bar sits on the floor, so every title clearing the base floors is
    auto-sent (never queued). Lets the routing/gating tests below exercise the send path unchanged;
    the hybrid auto-vs-queue split has its own tests in TestHybridSplit.
    """
    defaults = dict(enabled=True, min_rating=7.0, min_votes=100, max_per_run=10, auto_min_demand=1, auto_min_rating=0.0)
    defaults.update(kw)
    return RequestConfig(**defaults)


def demand_of(*titles: MissingTitle) -> requests_mod.DemandMap:
    """The demand map a row hands the request pass, keyed as the engine keys it."""
    return {(t.tmdb_id, t.media_type): t for t in titles}


class FakeArr:
    """A stand-in Radarr/Sonarr client that records adds and can be told to fail."""

    def __init__(
        self,
        *,
        raise_on: int | None = None,
        skip_present: set[int] | None = None,
        present: set[int] | None = None,
        excluded: set[int] | None = None,
        present_tmdb: set[int] | None = None,
        not_found: set[int] | None = None,
    ):
        self.not_found = not_found or set()
        self.movie_calls: list[tuple[int, bool]] = []
        self.series_calls: list[tuple[int, bool]] = []
        self.monitor_calls: list[str] = []  # the Sonarr monitor mode each add was sent with
        self.season_count_calls: list[int] = []  # and the season count
        self.tmdb_seasons_calls: list[dict[int, bool] | None] = []  # and TMDB's seasons, aired or not
        self.tag_calls: list[set[str]] = []  # extra_tags passed on each add, in call order
        self.raise_on = raise_on
        self.skip_present = skip_present or set()
        # Ids the Arr already tracks / has excluded — drives the arr-state reconcile (empty = no-op).
        self._present = present or set()
        self._excluded = excluded or set()
        # As Sonarr: the tracked shows' OWN tmdbIds (v4 payload; empty = v3) for `library_ids`.
        self._present_tmdb = present_tmdb or set()

    # Movies key on tmdbId, shows on tvdbId — the FakeArr just returns whatever id-set it was given,
    # regardless of which accessor, since a test uses one FakeArr per app.
    def library_tmdb_ids(self) -> set[int]:
        return set(self._present)

    def excluded_tmdb_ids(self) -> set[int]:
        return set(self._excluded)

    def library_ids(self) -> tuple[set[int], set[int]]:
        return set(self._present), set(self._present_tmdb)

    def excluded_tvdb_ids(self) -> set[int]:
        return set(self._excluded)

    def add_movie(
        self, tmdb_id: int, *, dry_run: bool, extra_tags: set[str] | None = None
    ) -> tuple[str, str, str | None]:
        self.movie_calls.append((tmdb_id, dry_run))
        self.tag_calls.append(set(extra_tags or set()))
        if self.raise_on == tmdb_id:
            raise ArrError("boom")
        if tmdb_id in self.not_found:
            return ("skipped_not_found", "Radarr could not find this title", None)
        if tmdb_id in self.skip_present:
            return ("skipped_present", "already in Radarr", f"movie-{tmdb_id}")
        return ("would_request" if dry_run else "requested", "ok", f"movie-{tmdb_id}")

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
        self.season_count_calls.append(season_count)
        self.tmdb_seasons_calls.append(tmdb_seasons)
        self.series_calls.append((tvdb_id, dry_run))
        self.tag_calls.append(set(extra_tags or set()))
        self.monitor_calls.append(monitor)
        return ("would_request" if dry_run else "requested", "ok", f"series-{tvdb_id}")


class FakeTmdb:
    def __init__(
        self,
        tvdb: dict[int, int | None] | None = None,
        *,
        raise_on: int | None = None,
        imdb: dict[int, str | None] | None = None,
        posters: dict[int, str] | None = None,
        poster_raises: bool = False,
        overviews: dict[int, str] | None = None,
        overview_raises: bool = False,
        details: dict | Exception | None = None,
        card_texts: dict[int, CardText] | None = None,
        card_text_raises: bool | set[int] = False,
    ):
        self._details = details
        self._card_texts = card_texts or {}
        self._card_text_raises = card_text_raises
        self.card_text_calls: list[tuple[int, str]] = []
        self._tvdb = tvdb or {}
        self._raise_on = raise_on
        self._imdb = imdb or {}
        self._posters = posters or {}
        self._poster_raises = poster_raises
        self._overviews = overviews or {}
        self._overview_raises = overview_raises
        self.poster_calls: list[int] = []  # every tmdb_id a poster was actually looked up for
        self.overview_calls: list[int] = []  # and every one a synopsis was looked up for

    def card_text(self, tmdb_id: int, media_type: MediaType, language: str) -> CardText | None:
        self.card_text_calls.append((tmdb_id, language))
        raises = self._card_text_raises
        if raises is True or (raises and tmdb_id in raises):
            raise TmdbError("TMDB API error HTTP 503")
        return self._card_texts.get(tmdb_id)

    def tvdb_id(self, tmdb_id: int, media_type: MediaType) -> int | None:
        if self._raise_on == tmdb_id:
            raise RuntimeError("TMDB API error HTTP 503")  # a non-ArrError, like the real client raises
        return self._tvdb.get(tmdb_id)

    def details(self, tmdb_id: int, media_type: MediaType) -> dict:
        if isinstance(self._details, Exception):
            raise self._details
        return self._details or {}

    def imdb_id(self, tmdb_id: int, media_type: MediaType) -> str | None:
        return self._imdb.get(tmdb_id, f"tt{tmdb_id:07d}")  # default: every title has a synthetic IMDb id

    def poster_path(self, tmdb_id: int, media_type: MediaType) -> str:
        # This stub MUST exist: the engine backfills a missing poster here inside a bare `except
        # Exception`, so an absent attribute is an AttributeError that gets silently swallowed —
        # every request test passed while the backfill did nothing at all.
        self.poster_calls.append(tmdb_id)
        if self._poster_raises:
            raise RuntimeError("TMDB API error HTTP 503")
        return self._posters.get(tmdb_id, f"/poster-{tmdb_id}.jpg")

    def overview(self, tmdb_id: int, media_type: MediaType) -> str:
        # Must exist for the same reason poster_path must, and it is the same trap: the synopsis
        # backfill sits inside a bare `except Exception`, so a fake without this method swallows an
        # AttributeError and every assertion below passes against a backfill that never ran.
        self.overview_calls.append(tmdb_id)
        if self._overview_raises:
            raise RuntimeError("TMDB API error HTTP 503")
        return self._overviews.get(tmdb_id, f"synopsis for {tmdb_id}")


class FakeMdbList:
    """Stand-in MDBList client returning preset (rating, votes) by TMDB id, counting lookups.

    ``error_on`` raises a generic error for one title (drops just that title); ``rate_limit_after``
    raises MdbListRateLimitError once that many LIVE lookups have happened (drives the TMDB fallback).
    ``down`` raises MdbListUnavailableError for every title that is not cached, without a live lookup.

    ``cached`` are the ids whose rating is already in the persistent cache. Modelling it is not
    optional detail: the real client answers a cached title from SQLite and never calls the API, so a
    fake that bills every lookup as a request is EASIER than the real thing in the one dimension the
    budget is spent in — and that is precisely how a five-day production outage passed a green suite
    (see TestACachedHeadOfTheListMustNotStarveTheGate).
    """

    def __init__(
        self,
        ratings: dict[int, tuple[float, int] | None],
        *,
        error_on: int | None = None,
        rate_limit_after: int | None = None,
        down: bool = False,
        cached: set[int] | None = None,
    ):
        self._ratings = ratings
        self._error_on = error_on
        self._rate_limit_after = rate_limit_after
        self._down = down  # the breaker is open: only cached titles still answer
        self._cached = set(cached or ())
        self.calls = 0  # every lookup asked for, cached or not
        self.live_lookups = 0  # only those that cost an API call — what the daily quota actually sees
        self.deferred: dict[int, int] = {}  # tmdb_id -> the TTL the gate asked to hold its score for

    def rating(self, tmdb_id: int, media_type: MediaType, source: str) -> tuple[float, int] | None:
        self.calls += 1
        if tmdb_id not in self._cached:
            if self._down:
                raise MdbListUnavailableError("MDBList has stopped answering")
            self.live_lookups += 1
            # The real client caches the whole rating set on first fetch, so a second read of the
            # same title — by another row, or another source — is free. A fake that re-bills it is
            # HARDER than the real thing, and would make the cross-row overlap contract untestable.
            self._cached.add(tmdb_id)
            if self._rate_limit_after is not None and self.live_lookups > self._rate_limit_after:
                raise MdbListRateLimitError("quota spent")
        if tmdb_id == self._error_on:
            raise RuntimeError("MDBList hiccup")
        return self._ratings.get(tmdb_id, (8.0, 500))  # default: a passing score

    def defer_recheck(self, tmdb_id: int, media_type: MediaType, ttl_s: int) -> None:
        self.deferred[tmdb_id] = ttl_s
        self._cached.add(tmdb_id)  # as the real cache does: it stays readable, and readable is free


def _request_missing(cfg: RequestConfig, tmdb, demand, **kw):
    """A single-row `request_missing` call — the shape the single-row tests use.

    The per-row split has its own module (test_per_row_requests.py). What its callers exercise —
    floors, the rating gate, the Arr reconcile, the hybrid auto-vs-queue split, routing and failure
    handling — are all per-ROW concerns, which one row expresses exactly. Passing the same config as
    both the run's base and the row's own reproduces the pre-per-row behaviour byte for byte.
    """
    return requests_mod.request_missing(cfg, tmdb, [requests_mod.RowRequest("picked", cfg, demand)], **kw)
