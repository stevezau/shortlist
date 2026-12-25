"""The order a row's picks are shown in."""

from __future__ import annotations

import hashlib

from loguru import logger

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.mdblist import MdbListRateLimitError, MdbListUnavailableError
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    MediaType,
    Pick,
    TitleKey,
)


def rated_by_source(picks: list[Pick], ctx: EngineContext) -> dict[tuple[int, MediaType], float] | None:
    """The configured service's score for each pick, for a row about to be ordered by rating — or
    None to order on the TMDB score every pick already carries.

    Returns an OVERRIDE MAP rather than rewriting `Pick.rating`. The rating on a Pick is TMDB's, is
    persisted as such, and comes back on every carried-forward pick next run; overwriting it made a
    fallback impossible to honour, because a refresh night mixes carried picks (holding last run's
    MDBList score) with newcomers (holding TMDB's) and nothing could tell them apart. Sorting one row
    on two services' scales is worse than sorting it on either.

    One MDBList lookup per title, cached for a week and shared across every row and user, so a warm
    cache costs nothing and a cold one costs one call per distinct title. Only the picks that survived
    into a row are looked up — never the whole candidate pool.

    Degrades rather than fails, because an order is cosmetic and a run is not:

    * no MDBList key configured -> None (TMDB), the setting's own documented fallback;
    * quota spent (429) or MDBList down -> None for this row AND every later row this run
      (`mdblist_off_for_run` latches), so it costs one failed call rather than one per row per user;
    * one failed lookup -> None for this row: a title scored 0.0 for it would sink as if it were unrated;
    * a title that service has no score for -> 0.0, which `apply_order` already sorts last.
    """
    source = ctx.config.rating_source
    if source == "tmdb" or ctx.mdblist is None or not picks or ctx.mdblist_off_for_run:
        return None
    overrides: dict[tuple[int, MediaType], float] = {}
    for pick in picks:
        try:
            found = ctx.mdblist.rating(pick.tmdb_id, pick.media_type, source)
        except (MdbListRateLimitError, MdbListUnavailableError) as e:
            # Latched for the whole run: without this every remaining rating-ordered row for every user
            # asks again, for an answer that is discarded.
            ctx.mdblist_off_for_run = True
            ctx.mdblist_quota_spent |= isinstance(e, MdbListRateLimitError)
            logger.warning("{}; ordering rows by TMDB score instead of {} for the rest of this run", e, source)
            return None
        except Exception as e:  # an order is cosmetic: this row goes by TMDB, and the run carries on
            logger.debug(
                "MDBList lookup failed for {} ({}); ordering this row by TMDB score", pick.title, redact(str(e))
            )
            return None
        overrides[pick.key] = found[0] if found else 0.0
    return overrides


ROW_ORDERS = ("best", "rating", "newest", "shuffle", "new_first", "rotate")


def apply_order(
    picks: list[Pick],
    order: str,
    *,
    row_slug: str,
    user_slug: str,
    run_day: int,
    ratings: dict[tuple[int, MediaType], float] | None = None,
    new_keys: set[TitleKey] | None = None,
) -> list[Pick]:
    """Order a row's picks for delivery. ``best`` (the default) leaves the ranking alone.

    Applied to EVERY path — carried-forward, refreshed, freshly built and cold-start — so changing a
    row's order takes effect on the next run without rebuilding it. Ordering is presentation, not selection: it
    decides how the same picks are arranged, so it never needs a re-curate.

    ``shuffle`` is deliberately NOT random: it is a stable hash of (row, user, day), so a row shifts
    day to day but a re-run on the same night reproduces the same order. A genuinely random order
    would rewrite the collection on every retry and could never be asserted in a test.

    ``new_first`` leads with the titles that arrived THIS run (in their own rank order), then the
    survivors in theirs — issue #63's "push new recommendations to the front". `new_keys` is what
    makes a pick "new"; an empty/None set means nothing arrived, so the order is a no-op. That is the
    correct answer on the two paths where it happens: a carried-forward night has no newcomers, and a
    bootstrap build is ALL newcomers, which leaves the ranking's order either way.

    ``rotate`` answers the same issue's "cycle the ones at the top off" — but as a cyclic shift of the
    display order, NOT as eviction. Eviction belongs to the refresh branch (weakest third out, every
    refresh nights); expressing it here instead would need a second, persisted notion of position
    and would collide with `rank`, which means match quality and is what `render_row_name` and
    `has_seed_moved` read. Rotating gives what the request was actually after — every title gets a turn
    at the front, in the ranking's relative order — and gives it EVERY night rather than once per
    refresh cycle, because this function runs on the carried-forward path too.

    Picks missing the value being sorted on (``rating``/``year`` are None or 0 on rows delivered
    before those were recorded) sort last but keep their relative order, so such a row degrades to
    its existing ranking for one cycle rather than scrambling.

    ``ratings`` replaces the score used by the ``rating`` order — see ``rated_by_source``. It is all
    or nothing on purpose: a partial map would mix two services' scales inside one row.
    """
    if order == "rating":
        # `ratings` overrides the TMDB score a Pick carries when the owner chose another service; it
        # covers every pick or none, so a row is never sorted on two services' scales (see
        # `rated_by_source`).
        def score(pick: Pick) -> float:
            if ratings is not None:
                return ratings.get(pick.key, 0.0)
            return pick.rating or 0.0

        return sorted(picks, key=lambda p: -score(p))
    if order == "newest":
        return sorted(picks, key=lambda p: -(p.year or 0))
    if order == "shuffle":
        return sorted(picks, key=lambda p: _shuffle_key(row_slug, user_slug, run_day, p.tmdb_id))
    if order == "new_first":
        # Stable, so both groups keep the ranking's relative order inside themselves.
        arrived = new_keys or set()
        return sorted(picks, key=lambda p: 0 if p.key in arrived else 1)
    if order == "rotate":
        if not picks:
            return picks
        # `run_day` and not a stored cursor: the front advances by the calendar, so a night that is
        # skipped (a failed run, a paused server) never leaves the row stuck on one title, and a
        # re-run on the same night reproduces the same order — the same property `shuffle` needs.
        offset = run_day % len(picks)
        return picks[offset:] + picks[:offset]
    return picks


def _shuffle_key(row_slug: str, user_slug: str, run_day: int, tmdb_id: int) -> int:
    """A stable per-(row, user, day, title) sort key for the ``shuffle`` order.

    blake2b, NOT the ``zlib.crc32`` used for the refresh phase, and not Python's ``hash`` (salted per
    process). CRC32 is LINEAR: every key here differs only in the day field, at the same offset, so
    incrementing the day XORs one identical constant into all of a row's checksums — which frequently
    leaves their relative order untouched. Measured before this was fixed: day 5 and day 6 shuffled a
    five-title row into the exact same sequence, i.e. the row would not have moved at all.
    """
    digest = hashlib.blake2b(f"{row_slug}|{user_slug}|{run_day}|{tmdb_id}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big")
