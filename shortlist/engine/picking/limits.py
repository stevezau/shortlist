"""Per-row limits on length, release year and rating (#138 phase 2).

Pure: takes candidates and a TMDB client, returns what survives. A title whose year, rating or runtime
cannot be determined is KEPT and counted as unknown — a limit must not silently empty a row because TMDB
hiccuped.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from loguru import logger

from shortlist.engine.breaker import TRIP_AFTER, Breaker
from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.models import Candidate, MediaType, RowLimits
from shortlist.engine.threads import map_in_context

__all__ = [
    "LimitResult",
    "LookupGuard",
    "RowLimits",
    "apply_limits",
    "apply_runtime_limit",
    "passes_year_and_rating",
    "runtime_minutes",
]


#: Details lookups in flight at once for a pool of titles; the TMDB client's own retry/backoff still applies.
DETAILS_WORKERS = 8


@dataclass
class LimitResult:
    kept: list[Candidate]
    dropped: int = 0
    unknown: int = 0
    dropped_candidates: list[Candidate] = field(default_factory=list)


def runtime_minutes(details: dict, media_type: str) -> int | None:
    """A title's length in minutes from a TMDB details payload, or None when it carries none.

    A movie reads ``runtime``. A show reads the first ``episode_run_time``, else the last aired
    episode's ``runtime``. 0 and missing both mean unknown, never "zero minutes".
    """
    if media_type == MediaType.MOVIE:
        minutes = details.get("runtime")
    else:
        episode_times = details.get("episode_run_time") or []
        minutes = episode_times[0] if episode_times else (details.get("last_episode_to_air") or {}).get("runtime")
    return minutes if isinstance(minutes, int) and minutes > 0 else None


class LookupGuard:
    """Network lookups that may each fail alone. After ``breaker.TRIP_AFTER`` in a row, stop asking.

    Failures are not cached and a stalled service can take ~90s each, so without the stop an outage would
    cost every remaining lookup its full retry time.
    """

    def __init__(self) -> None:
        self._breaker = Breaker()
        self._lock = threading.Lock()  # `apply_runtime_limit` looks titles up from several threads
        self.succeeded = 0
        self.failures = 0
        self.skipped = 0
        self.failed: list[str] = []  # the labels of the lookups that failed
        self.error: Exception | None = None  # the latest failure

    @property
    def reason(self) -> str:
        """The latest failure as ``Type: message``, safe to log."""
        return describe_error(self.error) if self.error else ""

    @property
    def open(self) -> bool:
        return self._breaker.open

    def call[T](self, label: str, lookup: Callable[[], T]) -> tuple[T] | None:
        """``(lookup(),)``, or None when it failed or was not tried. The tuple keeps a lookup's own None apart."""
        if self.open:
            with self._lock:
                self.skipped += 1
            return None
        try:
            value = lookup()
        except Exception as e:
            with self._lock:
                self._breaker.failed()
                self.failures += 1
                self.failed.append(label)
                self.error = e
            logger.debug("lookup failed for {} ({})", label, self.reason)
            return None
        with self._lock:
            self._breaker.succeeded()
            self.succeeded += 1
        return (value,)


class _DetailsFetcher(LookupGuard):
    """TMDB details behind a `LookupGuard`. Titles that would have needed them count as unknown (kept)."""

    def __init__(self, tmdb: TmdbClient) -> None:
        super().__init__()
        self._tmdb = tmdb

    def get(self, c: Candidate) -> dict | None:
        got = self.call(f"{c.media_type} {c.tmdb_id}", lambda: self._tmdb.details(c.tmdb_id, c.media_type))
        return got[0] if got else None

    def warn_failures(self, unknown: int) -> None:
        """One warning for every details lookup that failed, after which ``unknown`` titles were kept."""
        if not self.failures:
            return
        logger.warning(
            "limits: {} TMDB details lookups failed{}; {} titles kept as unknown (last failure: {})",
            self.failures,
            f", then stopped asking after {TRIP_AFTER} in a row" if self.open else "",
            unknown,
            self.reason,
        )


def _too_long(details: dict | None, media_type: str, max_runtime: int) -> bool | None:
    """Whether a title runs over ``max_runtime`` minutes, or None when its length is unknown."""
    return runs_over(runtime_minutes(details, media_type) if details is not None else None, max_runtime)


def runs_over(minutes: int | None, max_runtime: int) -> bool | None:
    """Whether ``minutes`` is over ``max_runtime``, or None when the length is unknown."""
    return None if minutes is None else minutes > max_runtime


def apply_limits(candidates: list[Candidate], limits: RowLimits, tmdb: TmdbClient) -> LimitResult:
    """Drop candidates outside ``limits``. Returns ``candidates`` itself, untouched, when none are set.

    Year comes from data the candidate already carries. Rating does too, except for a title with no votes
    (Trakt candidates arrive 0.0/0): those look up TMDB details, and stay unknown if that fails. Runtime
    needs details whenever ``max_runtime`` is set. Details are cached by the client, and one title is
    fetched once per call even when both rating and runtime need it.
    """
    if not limits.active:
        return LimitResult(kept=candidates)
    result = LimitResult(kept=[])
    fetcher = _DetailsFetcher(tmdb)
    for c in candidates:
        unknown = c.year is None and (limits.min_year is not None or limits.max_year is not None)
        dropped = _outside_year(c, limits)
        details: dict | None = None
        fetched = False
        if not dropped and limits.rating_limited and limits.min_rating is not None:
            rating = c.rating
            if c.vote_count == 0:
                details, fetched = fetcher.get(c), True
                if details is None:
                    rating = None
                else:
                    voted = bool(details.get("vote_count"))
                    rating = float(details.get("vote_average") or 0.0) if voted else 0.0
            if rating is None:
                unknown = True
            elif not rated_enough(rating, limits.min_rating):
                dropped = True
        if not dropped and limits.max_runtime is not None:
            if not fetched:
                details = fetcher.get(c)
            too_long = _too_long(details, c.media_type, limits.max_runtime)
            if too_long is None:
                unknown = True
            elif too_long:
                dropped = True
        if dropped:
            result.dropped += 1
            result.dropped_candidates.append(c)
            continue
        result.unknown += unknown
        result.kept.append(c)
    fetcher.warn_failures(result.unknown)
    return result


def apply_runtime_limit(
    candidates: list[Candidate], max_runtime: int, tmdb: TmdbClient, *, workers: int = DETAILS_WORKERS
) -> LimitResult:
    """Drop candidates longer than ``max_runtime`` minutes, looking titles up ``workers`` at a time.

    The same rule as ``apply_limits``' runtime check, for a pool of hundreds: results keep ``candidates``'
    order whatever order the lookups finish in, and the circuit breaker is shared, so after repeated
    failures the remaining titles are kept as unknown without being asked for.
    """
    fetcher = _DetailsFetcher(tmdb)
    with ThreadPoolExecutor(max_workers=max(1, workers), thread_name_prefix="runtime-check") as pool:
        fetched = map_in_context(pool, fetcher.get, candidates)
    result = LimitResult(kept=[])
    for c, details in zip(candidates, fetched, strict=True):
        too_long = _too_long(details, c.media_type, max_runtime)
        if too_long:
            result.dropped += 1
            result.dropped_candidates.append(c)
            continue
        result.unknown += too_long is None
        result.kept.append(c)
    fetcher.warn_failures(result.unknown)
    return result


def rated_enough(rating: float, lowest: float) -> bool:
    """Whether a rating passes, also when only the one decimal every page shows does: a 6.96 reads 7.0."""
    return rating >= lowest or round(rating, 1) >= lowest


def passes_year_and_rating(c: Candidate, limits: RowLimits) -> bool:
    """Whether ``c`` is inside the year and rating limits, judged only from what it already carries.

    The free half of ``apply_limits``, with the same unknown-is-kept rule: no year, no rating, or a title
    with no votes (rating 0.0, which ``apply_limits`` would look up) passes. Runtime is not judged: it
    needs a TMDB lookup per title, and a missing title is not worth one.
    """
    if _outside_year(c, limits):
        return False
    if limits.rating_limited and limits.min_rating is not None and c.vote_count != 0:
        return rated_enough(c.rating, limits.min_rating)
    return True


def _outside_year(c: Candidate, limits: RowLimits) -> bool:
    return outside_year(c.year, limits)


def outside_year(year: int | None, limits: RowLimits) -> bool:
    """Whether ``year`` is outside the year limits. An unknown year is inside them."""
    if year is None:
        return False
    if limits.min_year is not None and year < limits.min_year:
        return True
    return limits.max_year is not None and year > limits.max_year
