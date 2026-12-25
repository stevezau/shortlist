"""Row construction: turn one user's (or the audience's) history into ranked, delivered picks.

Everything here is the "what goes in the row" half of the engine. The ordering that keeps a row
private — deliver unpromoted, merge filters, promote last — lives in ``pipeline.py``; this module
only builds and delivers collections, always UNPROMOTED.
"""

from __future__ import annotations

import copy
import hashlib
import time
import zlib
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from functools import cached_property
from statistics import median
from typing import Any

from loguru import logger

from shortlist.engine import candidates as candidates_mod
from shortlist.engine import limits as limits_mod
from shortlist.engine import picker, placeholders, ranking
from shortlist.engine import requests as requests_mod
from shortlist.engine import seasons as seasons_mod
from shortlist.engine.clients.http_retry import describe_error, redact
from shortlist.engine.clients.mdblist import MdbListRateLimitError, MdbListUnavailableError
from shortlist.engine.clients.plex_pms import UNDATED, is_undated, retry_idempotent
from shortlist.engine.clients.poster import PosterArtist
from shortlist.engine.clients.tmdb import release_year
from shortlist.engine.context import EngineContext, emit
from shortlist.engine.delivery import (
    RowDeliveryRetry,
    deliver_rows,
    draw_posters,
    named_seed_pick,
    remove_row,
    render_row_name,
    resolve_row_template,
    row_marker,
    section_kind,
    sections_for_keys,
    seed_source,
    target_sections,
)
from shortlist.engine.discover_watched import DiscoverWatched
from shortlist.engine.history import (
    FAVOURITE_RATING,
    RatingsPolicy,
    derive_seeds,
    group_watches,
    ratings_policy,
)
from shortlist.engine.ledger_rows import record_selection
from shortlist.engine.models import (
    SHARED_SLUG_PREFIX,
    BlockedSeed,
    Candidate,
    CollectionDiff,
    EngineConfig,
    MediaType,
    Pick,
    RequestWhy,
    RowLimits,
    RowSpec,
    Seed,
    SkipReason,
    TitleKey,
    UserProfile,
    UserRunReport,
    UserType,
    WatchedItem,
    WrittenDetails,
    plex_sort,
)
from shortlist.engine.over_time import apply_exclusions, excluded_titles
from shortlist.engine.placeholders import fill_season, fill_theme, names_a_seed
from shortlist.engine.requests_row import build_requests_picks
from shortlist.engine.taste import HistoryMix, TastePrompt, history_mix, recent_taste
from shortlist.engine.themes import theme_content_hash
from shortlist.engine.timestamps import as_utc
from shortlist.engine.watchlist_row import build_watchlist_picks
from shortlist.engine.web_guidance import BUILTIN, Guidance, resolve_guidance

#: Ends a pool's label when the only rows ranking it have limits.
_LIMITED_LABEL = " · limits"

#: Why a shared row with a theme is skipped. Stored on the run; the assistant matches it by text.
SHARED_AI_ROW_REASON = "An AI row has to be built per person. Make it a per-person row."


def effective_row_sources(spec: RowSpec, default_sources: list[str]) -> tuple[str, ...]:
    """The candidate sources a row actually gathers from, sorted (so identical sets share one pool).

    A row uses its own ``candidate_sources`` or the global default — the setting is the single source
    of truth for every row, shared or per-person. ``llm_web`` (a live web search + an LLM call) finds
    taste matches TMDB-similar misses. It is gated by ``_web_search_capable`` (needs a curator + a search
    backend), and is OFF unless it's in the sources list — remove it there to control the per-person
    Exa/LLM cost.
    """
    sources = spec.candidate_sources or default_sources
    if spec.seasons or spec.theme is not None:
        # An AI row (#138) is filled from its theme in code, so it never pays for a web search either.
        # Not on a seasonal row (discussion #124). Web search asks "what to watch if you liked X" per
        # watched title, which is not seasonal, so nearly everything it proposed — and was paid for —
        # would be filtered out of the season. The row editor says so beside the sources.
        sources = [source for source in sources if source != "llm_web"]
    return tuple(sorted(sources))


def effective_max_seeds(spec: RowSpec, default_max_seeds: int) -> int:
    """How many watched titles seed this row: its own budget, else the run's.

    Module-level so every caller resolves it the same way: the same expression inlined twice is how two
    "identical" fallbacks drift apart. (A shared row has no seed budget: it is built from watch counts.)
    """
    return spec.max_seeds if spec.max_seeds is not None else default_max_seeds


def wide_taste_applies(
    spec: RowSpec, *, favourite_count: int, older_count: int, default_sources: list[str], default_max_seeds: int
) -> bool:
    """Whether a per-person row's AI web search is told the person's whole viewing profile (#152).

    Pure, so a run (`RowPolicy.uses_wide_taste`) and the history-mix endpoint decide it identically.
    """
    return (
        (favourite_count > 0 or older_count > 0)
        and "llm_web" in effective_row_sources(spec, default_sources)
        and effective_max_seeds(spec, default_max_seeds) != 1
    )


def effective_cold_start(spec: RowSpec, cfg: EngineConfig) -> str:
    """What this row does for a cold-start user: ``"popular"`` (top-rated fallback) or ``"skip"``.

    Row first, then the run's default — the same direction every other inheritable row setting
    resolves in. Anything unrecognised reads as ``"popular"``, so a bad value can only ever leave the
    pre-existing behaviour in place; it can never silently delete somebody's row.
    """
    value = spec.cold_start if spec.cold_start is not None else cfg.cold_start
    return "skip" if value == "skip" else "popular"


def row_is_shown(show_days: list[int] | None, now: datetime) -> bool:
    """Is a row carrying this day schedule shown on ``now``'s date? (issue #102)

    The whole of "When it appears" reduces to this one answer, and it is deliberately the ONLY place
    a weekday is interpreted. Takes ``now`` rather than reading the clock so it stays pure — the
    engine never looks at a clock, and the server evaluates this once when it builds each row's spec.

    Args:
        show_days: ISO weekdays (1=Monday .. 7=Sunday) the row is shown on. Empty/None -> every day,
            which is what every row carries after the upgrade migration, so an upgrade changes
            nothing.
        now: The moment to judge, in the server's local time — the same clock every other Shortlist
            schedule runs on.

    Returns:
        True if the row should be on its configured surfaces today.
    """
    # `not show_days` rather than `is None`: an empty list and a missing value mean the same thing,
    # and the safe reading of "no schedule" is the one that SHOWS the row. There is deliberately no
    # way to spell "never" here — that is what switching the row off is for.
    return not show_days or now.isoweekday() in show_days


def row_shown_today(
    show_days: list[int] | None,
    season_slugs: list[str] | None,
    lead_days: int,
    after_days: int,
    now: datetime,
    *,
    catalogue: seasons_mod.Catalogue,
) -> bool:
    """Is a row on its surfaces on ``now``'s date, by its day schedule AND its seasons? (#102, #124)

    The one place the two combine. A seasonal row is hidden outside its seasons whatever its days say,
    and inside a season its days narrow it further. A row with no seasons answers exactly as
    ``row_is_shown``, so every existing row is unchanged.
    """
    if not row_is_shown(show_days, now):
        return False
    return (
        not season_slugs
        or seasons_mod.shown_on(season_slugs, lead_days, after_days, now.date(), catalogue=catalogue) is not None
    )


def effective_seed_window(spec: RowSpec) -> int:
    """How many recent watches this row may cycle between. 1 = always the most recent.

    No global to inherit, unlike `max_seeds`: whether a row rotates is part of what that row is.
    """
    return max(1, spec.seed_window or 1)


def follows_a_watch(spec: RowSpec, template: str) -> bool:
    """Whether this row is about one watch: its title names it (``{top_seed}``), or it cycles between
    several. ``template`` is the title template the row resolves to."""
    return names_a_seed(template) or effective_seed_window(spec) > 1


def effective_refresh_days(spec: RowSpec, template: str, cfg: EngineConfig) -> int:
    """How often this row re-selects its titles, in days — forced to nightly for a row that follows a watch.

    Such a row is ABOUT recency: at the default of 8 days it re-checks its seed barely once a week, so it goes
    on claiming "Because you watched X" long after the person moved on, and a cycling row advances a step a
    fortnight instead of a day.

    Forced rather than merely defaulted, and forced over an explicit stored value too, because the row editor
    HIDES the cadence control for these rows — honouring a slow value someone saved before that would leave a
    row stuck with nothing in the UI to explain it or undo it.
    """
    if follows_a_watch(spec, template):
        return 1
    return spec.refresh_days if spec.refresh_days is not None else cfg.refresh_days


def effective_idle_hold_days(spec: RowSpec, cfg: EngineConfig) -> int:
    """How long this row may wait out an idle owner, in days: its own ceiling, else the run's.

    Forced to 0 — never held — for a row that CYCLES its seed (``seed_window > 1``). That rotation
    advances one step per refresh night by design and is driven by the cadence, not by new watches,
    so holding it does not delay a rebuild, it stops the feature. ``effective_refresh_days`` forces
    the same row to nightly for the mirror-image reason.

    A ``{top_seed}`` row is deliberately NOT forced off, though it is forced to a nightly cadence.
    That forcing exists so the row keeps answering to the watch its title names — and ADDING a watch
    is the only way to move the seed forward, so someone who has watched nothing cannot have done it.
    This is also the row the wizard creates on every install, so excluding it would leave the setting
    with almost nothing to act on.

    An UN-watch is the exception, and it is handled where the hold is decided rather than here: it
    moves ``last_watch_at`` backwards, which reads as idle, so ``_seed_moved`` is checked alongside
    ``recipe_changed`` and outranks the hold.

    ``is not None``, not truthiness: a stored 0 means "always rebuild this row on cadence", which a
    truthiness test would silently replace with a high global.

    Shared rows need no guard here: ``_shared_row`` is a separate builder that never reaches this
    function, and "has their owner watched anything" is not a question a row with no single owner can
    answer. The row editor hides the control for them to match, not to enforce.
    """
    if effective_seed_window(spec) > 1:
        return 0
    return spec.idle_hold_days if spec.idle_hold_days is not None else cfg.idle_hold_days


def _run_year(run_day: int) -> int:
    """The calendar year this run belongs to — what "how old is this title" is measured against.

    Derived from ``run_day`` rather than read from the clock so ranking stays reproducible and the
    whole run agrees with itself: a run that starts at 23:59 on 31 December must not age half the
    roster's candidates against one year and half against the next.

    ``run_day`` is 0 for a direct engine call (the server always sets it). Falling back to today
    rather than to 0 keeps the setting working for CLI and library callers — `recency_factor` reads
    a 0 as "no opinion", which would have made this silently do nothing there.
    """
    return date.fromordinal(run_day).year if run_day > 0 else date.today().year


def seed_cycle_offset(row_slug: str, owner_slug: str, run_day: int) -> int:
    """Which step of the cycle a row is on tonight.

    A STABLE crc32 phase, never Python's per-process-salted ``hash`` — the same reasoning as
    ``is_refresh_night``: a phase that moved every restart would re-pick the seed on every run and
    rebuild the row each time. Adding the phase to the day staggers people, so a server does not
    re-derive every cycling row on the same night.
    """
    return run_day + zlib.crc32(f"{row_slug}|{owner_slug}".encode())


def effective_recency(spec: RowSpec, cfg: EngineConfig) -> float:
    """How much this row weights a title's release date: its own value, else the run's.

    Module-level for exactly the reason ``effective_max_seeds`` is.

    ``is not None``, not truthiness: a stored 0.0 is a choice ("ignore release date on THIS row"),
    not an absent one, and collapsing the two is what makes a high global silently win.
    """
    return spec.recency if spec.recency is not None else cfg.recency


def effective_recent_count(spec: RowSpec, cfg: EngineConfig) -> int:
    """How many recent watched titles the web-search source searches for this row: its own budget,
    else the run's. Module-level for the same reason as ``effective_max_seeds``; a per-person override
    is layered on top of it by ``RowPolicy.effective_recent_count``.
    """
    return spec.recent_count if spec.recent_count is not None else cfg.recent_count


def effective_favourite_count(spec: RowSpec, cfg: EngineConfig) -> int:
    """How many long-time favourites the web-search source searches for this row: its own, else the run's."""
    return spec.favourite_count if spec.favourite_count is not None else cfg.favourite_count


def effective_older_count(spec: RowSpec, cfg: EngineConfig) -> int:
    """How many older watches the web-search source searches for this row: its own, else the run's."""
    return spec.older_count if spec.older_count is not None else cfg.older_count


def _sections_of(ctx: EngineContext, library_keys: list) -> dict[int, str]:
    """ratingKey -> section key, for the given libraries (all of them when none are pinned).

    Built by inverting the per-section tmdb->ratingKey index the run already holds, so it costs no
    extra Plex reads. Lets a WATCHED title be traced back to the library it lives in.
    """
    wanted = {str(k) for k in library_keys}
    out: dict[int, str] = {}
    for section_key, index in ctx.section_index.items():
        if wanted and section_key not in wanted:
            continue
        for rating_key in index.values():
            out[rating_key] = section_key
    return out


def _history_for_row(ctx: EngineContext, history: list[WatchedItem], spec: RowSpec) -> list[WatchedItem]:
    """The watches that should SEED this row: the ones from the libraries it delivers into.

    Filtering BEFORE `derive_seeds` fills the seed budget from watches the row can deliver, looking as
    far back through the history as it needs to. Narrowing only the delivery spends the budget on titles
    from other libraries, and the row comes back thin yet reports "ok".

    Falls back to the unfiltered history when nothing survives — a weak row beats no row, and that
    is exactly what this person would have got before.
    """
    by_media = media_filter(history, spec.media)
    if not spec.library_keys:
        return by_media
    sections = _sections_of(ctx, spec.library_keys)
    in_library = [w for w in by_media if w.rating_key is not None and w.rating_key in sections]
    if in_library:
        return in_library
    logger.debug(
        "row '{}': nothing in this person's history comes from its libraries — seeding from all of it",
        spec.slug,
    )
    return by_media


def media_filter(items: list, media: str) -> list:
    """Keep only items of the row's media type ('both' keeps everything)."""
    if media == "both":
        return list(items)
    kind = MediaType(media)
    return [item for item in items if item.media_type is kind]


# How many episodes watched = the person is clearly watching this show, not discovering it: max(3, 15% of
# its episodes), capped at all of them. The share of the whole is small on purpose, because a returning series
# keeps adding episodes and someone far in has plainly seen it, not sampled it. The count SCALES with length:
# 3 episodes of a limited series is a real try, 3 of a 200-episode run is still a discovery. The counts are
# Plex's own per-user ``viewedLeafCount`` (marks included), so no over-count makes up for invisible marks.
_ENGAGED_EPISODES = 3
_ENGAGED_FRACTION = 0.15


def _engaged_floor(total: int) -> float:
    """Episodes watched at which a show counts as 'engaged, not a fresh pick', scaled to its length."""
    return max(_ENGAGED_EPISODES, total * _ENGAGED_FRACTION)


def watched_titles(
    watched_movies: set[int],
    watched_shows: Mapping[int, tuple[int, int | None]],
) -> set[tuple[int, MediaType]]:
    """The (tmdb_id, media_type) titles this person has already watched — the ones a watched-cap counts.

    Every watched movie, plus every show they've clearly watched: a length-scaled "engaged" number of its
    episodes (``_engaged_floor``), or all of them when it has fewer than that. A share of the whole would
    never be reached by a returning series that keeps airing; scaling with length stops 3 episodes of a
    200-episode run counting as finished.

    Args:
        watched_movies: tmdb_ids of watched movies (each is finished on its own).
        watched_shows: ``tmdb_id -> (viewed_leaf_count, leaf_count)`` — the user's own watched-episode
            count and the show's total, straight from Plex. A show whose total is unknown (None/0) is
            counted as watched rather than risk re-surfacing one they've worked through.
    """
    finished: set[tuple[int, MediaType]] = {(tid, MediaType.MOVIE) for tid in watched_movies}
    for tid, (viewed, total) in watched_shows.items():
        if not total or viewed >= min(total, _engaged_floor(total)):
            finished.add((tid, MediaType.SHOW))
    return finished


def _apply_watched_cap(
    picks: list[Pick],
    candidates: list[Candidate],
    watched: set[tuple[int, MediaType]],
    k: int,
    pct: float,
    *,
    then: list[Candidate] | None = None,
    theme_name: str | None = None,
    theme_reasons: dict[TitleKey, str] | None = None,
    theme_named: frozenset[TitleKey] = frozenset(),
) -> list[Pick]:
    """Keep at most ``floor(k * pct)`` already-finished picks; backfill freed slots with fresh ones.

    The row shows unwatched titles first, however high a finished one ranked, and lets at most ``pct`` of it
    be things the person has already finished. Only used when ``pct`` > 0 — at 0 the pool already excludes
    finished titles. Backfill prefers candidates not already in the row; it re-admits finished ones only
    if the row still can't reach ``k`` and the cap has room. ``then`` is used only once ``candidates``
    runs out, under the same rule.
    """
    max_watched = int(k * pct)  # floor: 20% of a 15-row is 3
    kept: list[Pick] = []
    watched_kept = 0
    for pick in picks:
        if (pick.tmdb_id, pick.media_type) in watched:
            if watched_kept >= max_watched:
                continue  # over the cap — drop, backfill below
            watched_kept += 1
        kept.append(pick)
    for pool in (candidates, then or []):
        if len(kept) >= k:
            break
        room = max_watched - sum((p.tmdb_id, p.media_type) in watched for p in kept)
        fresh = [c for c in pool if (c.tmdb_id, c.media_type) not in watched]
        spare_watched = [c for c in pool if (c.tmdb_id, c.media_type) in watched][: max(0, room)]
        kept = _pad_picks(
            kept,
            [*fresh, *spare_watched],
            k,
            theme_name=theme_name,
            theme_reasons=theme_reasons,
            theme_named=theme_named,
        )
    kept.sort(key=lambda p: (p.tmdb_id, p.media_type) in watched)  # stable: ranking order within each half
    return [replace(p, rank=i + 1) for i, p in enumerate(kept)]


def _prefer_watched(
    picks: list[Pick],
    candidates: list[Candidate],
    watched: set[tuple[int, MediaType]],
    k: int,
    *,
    reselect: bool = True,
) -> list[Pick]:
    """Order already-finished picks FIRST, then fill the rest with unwatched ones — a rewatch row.

    The inverse of ``_apply_watched_cap``, which treats finished titles as a regrettable ceiling. Here
    they are the point, so a person who has finished too few titles degrades to a row topped up with
    fresh ones rather than a short row: a half-full shelf reads as broken.

    ``reselect`` (the default) lets a finished candidate take a slot a FRESH pick already holds. The
    picks arrive from `build_picks`, which round-robins one title per seed — so a full row of k came
    back part-fresh even with finished titles to spare, and cutting ``[*seen, *fresh]`` to k then kept
    those fresh titles and never looked at the spares (measured: 3 finished candidates for 4 slots
    delivered 1). Off only on a carry-forward night, where evicting a title nobody asked to change
    would re-write the row to Plex on a night it is meant to stay put.
    """
    seen = [p for p in picks if (p.tmdb_id, p.media_type) in watched]
    fresh = [p for p in picks if (p.tmdb_id, p.media_type) not in watched]
    if reselect and len(seen) < k:
        chosen = {(p.tmdb_id, p.media_type) for p in picks}
        seen = _pad_picks(
            seen,
            [c for c in candidates if (c.tmdb_id, c.media_type) in watched and (c.tmdb_id, c.media_type) not in chosen],
            k,
        )
    kept = [*seen, *fresh][:k]
    if len(kept) < k:
        # TWO passes, not one combined list. `_pad_picks` -> `build_picks` -> `diversify_by_seed`
        # round-robins one candidate per seed queue, so concatenating [watched, fresh] and padding once
        # does NOT prefer the watched ones: rewatches tend to share a seed while fresh titles spread
        # across many, and the interleave then fills most slots with fresh titles. Exhausting the
        # watched spares in their own call is the only way the preference survives.
        chosen = {(p.tmdb_id, p.media_type) for p in kept}
        spare_watched = [
            c for c in candidates if (c.tmdb_id, c.media_type) in watched and (c.tmdb_id, c.media_type) not in chosen
        ]
        kept = _pad_picks(kept, spare_watched, k)
        if len(kept) < k:
            chosen = {(p.tmdb_id, p.media_type) for p in kept}
            spare_fresh = [
                c
                for c in candidates
                if (c.tmdb_id, c.media_type) not in watched and (c.tmdb_id, c.media_type) not in chosen
            ]
            kept = _pad_picks(kept, spare_fresh, k)
    return [replace(p, rank=i + 1) for i, p in enumerate(kept)]


#: The share of a series' episodes someone must have watched before a rewatch row calls it finished. Far
#: stricter than the engaged bar (`watched_titles`), which only says "don't recommend this as new".
REWATCH_FINISHED_FRACTION = 0.8


def rewatchable_titles(
    watched_movies: set[int], watched_shows: Mapping[int, tuple[int, int | None]]
) -> set[tuple[int, MediaType]]:
    """The titles a rewatch row may offer: every watched movie, and each show watched to
    ``REWATCH_FINISHED_FRACTION``. A show with no known episode total is left out, since nothing shows they
    finished it (`WatchedItem.is_finished` reads it the same way).
    """
    return {(tid, MediaType.MOVIE) for tid in watched_movies} | {
        (tid, MediaType.SHOW)
        for tid, (viewed, total) in watched_shows.items()
        if total and viewed / total >= REWATCH_FINISHED_FRACTION
    }


#: How many finished titles a rewatch row carries per library slot: the row itself, the spares a
#: refresh night swaps in (it may not reuse what it carried), and room for a carried pick to leave.
_REWATCH_SPARES_PER_SLOT = 3


@dataclass
class _Finished:
    """One finished title in this person's history, collapsed across every library holding it."""

    title: str
    year: int | None
    last_watched: datetime
    rating: float | None  # their highest rating of it — None when ratings are off, untrusted or absent
    disliked: bool = False


def _finished_titles(policy: RowPolicy) -> dict[tuple[int, MediaType], _Finished]:
    """Every title this person has finished, with the latest watch and what they thought of it.

    "Finished" is `rewatchable_titles`, not the engaged bar the watched cap draws. A title held in two libraries
    arrives twice, so the newest watch wins, and a low rating on EITHER copy counts as a dislike.

    Ratings count only when the owner has Plex ratings switched on (`ratings.enabled`) and the account
    is trusted — a Kometa-written IMDb score is not an opinion. The dislike is judged here, off the
    RESOLVED id, rather than read from `policy.disliked`: that set keys on `item.tmdb_id` alone, so a
    watch known only by its ratingKey could be rated one star and still lead a "happy to see again" row.
    """
    ratings = policy.ratings
    use_ratings = ratings.enabled and ratings.trusted
    out: dict[tuple[int, MediaType], _Finished] = {}
    finished = rewatchable_titles(policy.watched_movies, policy.watched_shows)
    for item in policy.user.history:
        tid = item.tmdb_id if item.tmdb_id is not None else policy.resolve(item)
        if tid is None or (tid, item.media_type) not in finished:
            continue
        rating = item.user_rating if use_ratings and item.is_human_rating else None
        disliked = rating is not None and ratings.threshold is not None and rating <= ratings.threshold
        watched_at = as_utc(item.watched_at) or UNDATED
        seen = out.get((tid, item.media_type))
        if seen is None:
            out[(tid, item.media_type)] = _Finished(item.title, item.year, watched_at, rating, disliked)
            continue
        seen.last_watched = max(seen.last_watched, watched_at)
        seen.disliked = seen.disliked or disliked
        if rating is not None and (seen.rating is None or rating > seen.rating):
            seen.rating = rating
    return out


def _recently_finished(
    finished: dict[tuple[int, MediaType], _Finished], cooldown_days: int, now: datetime
) -> set[tuple[int, MediaType]]:
    """The finished titles a rewatch row's cooldown keeps out tonight."""
    if cooldown_days <= 0:
        return set()
    return {key for key, f in finished.items() if (now - f.last_watched).days < cooldown_days}


def _in_excluded_genre(policy: RowPolicy, tmdb_id: int, kind: MediaType, genre_ids: list[int] | None = None) -> bool:
    """Whether a title that never passed through the candidate pool falls in a genre this person excluded.

    Pool candidates carry their genres from the search that found them; a title from history or a
    top-rated list has none, so it is looked up (one cached TMDB detail call) unless ``genre_ids`` gives
    them. Only paid when they excluded something.

    A lookup that fails keeps the title OUT, and so does every later one this run without asking:
    an exclusion is often a parent's, so "we couldn't check" is not a reason to show a child the horror
    film — and a TMDB that is down would otherwise be retried once per finished title, per person.
    """
    excluded = {g.lower() for g in policy.user.excluded_genres}
    if not excluded:
        return False
    if policy.genres_unreadable:
        return True
    try:
        names = policy.ctx.tmdb.genre_names(kind)
        if genre_ids is None:
            genre_ids = policy.ctx.tmdb.genre_ids_for(tmdb_id, kind)
        genres = {names.get(gid, "").lower() for gid in genre_ids}
    except Exception as e:
        policy.genres_unreadable = True
        logger.warning(
            "{}: couldn't read genres from TMDB ({}) — leaving titles it can't check out of their rows "
            "tonight rather than risk an excluded genre",
            policy.user.username,
            type(e).__name__,
        )
        return True
    return bool(genres & excluded)


def _rewatch_reason(f: _Finished, taste: bool) -> str:
    if f.rating is not None and f.rating >= FAVOURITE_RATING:
        return f"You rated it {f.rating / 2:g} stars"
    if taste:
        return "Close to what you've been watching lately"
    if is_undated(f.last_watched):
        return "You've watched this before"
    return f"Last watched {f.last_watched:%B %Y}"


def _rewatch_candidates(
    policy: RowPolicy,
    finished: dict[tuple[int, MediaType], _Finished],
    cooling: frozenset[tuple[int, MediaType]],
    kind: MediaType,
    sec_idx: dict[int, int],
    *,
    taste: set[tuple[int, MediaType]],
    limit: int,
    season: seasons_mod.SeasonTitles | None = None,
    limits: RowLimits | None = None,
) -> tuple[list[Candidate], dict[tuple[int, MediaType], str]]:
    """What a rewatch row is made of: this library's finished titles, best first, plus each one's reason.

    On a seasonal row, only the finished titles in its ``season``: Christmas films they have seen.

    Order: their favourites (by their own rating), then titles tonight's search turned up (``taste`` —
    the raw gather, which still holds finished titles before the pool drops them), then whatever they
    have gone longest without seeing. Watch COUNT is deliberately not a signal, for the reason
    `derive_seeds` gives: an old film rewatched 18 times years ago would crowd out everything else.

    Out: titles finished inside the row's cooldown (``cooling``), titles they rated low, their excluded
    genres, and anything this library does not hold. Sorted BEFORE the genre check and stopped at
    ``limit``, because that check costs a TMDB call per title and a row only ever uses a few.

    The row's ``limits`` (#138) apply here too, because these titles never pass through the candidate pool
    that applies them to everything else. They are judged in batches as ``out`` fills, so a title outside
    them makes room for the next one down rather than leaving the row short.

    Each candidate is its own seed, for two reasons. It is a title they watched, so "Because you watched
    {top_seed}" stays true on a rewatch row — a seedless pick renders no name for that template, which
    drops the row for the person without a word (`render_row_name`). And padding round-robins one title
    per SEED (`diversify_by_seed`): seedless, every finished title shared one queue and alternated with
    the unseen titles' many, so a carried row that lost a pick refilled the gap with an unseen title.
    One queue each, and they lead in their own order.

    The cost, on a row named after `{top_seed}` only: the name follows whichever finished title leads,
    and "taste" moves with tonight's gather, so such a row can rename and fully rebuild when its lead
    changes. That row refreshes nightly anyway (`effective_refresh_days`), and a title claiming a watch
    the row no longer leads with is exactly what `_seed_moved` exists to prevent.
    """
    eligible: list[tuple[tuple, tuple[int, MediaType], _Finished]] = []
    for key, f in finished.items():
        tid, media = key
        if media is not kind or tid not in sec_idx or key in cooling or f.disliked or key in policy.disliked:
            continue
        if season is not None and not season.contains(tid, media):
            continue
        favourite = f.rating is not None and f.rating >= FAVOURITE_RATING
        order = (0 if favourite else 1, -(f.rating or 0.0) if favourite else 0.0, key not in taste, f.last_watched)
        eligible.append((order, key, f))
    eligible.sort(key=lambda e: e[0])

    out: list[Candidate] = []
    reasons: dict[tuple[int, MediaType], str] = {}
    limited = limits is not None and limits.active
    unjudged: list[Candidate] = []
    for _order, (tid, media), f in eligible:
        if len(out) >= limit:
            break
        candidate = Candidate(
            tmdb_id=tid,
            title=f.title,
            media_type=media,
            year=f.year,
            rating_key=sec_idx[tid],
            seeds=[Seed(tmdb_id=tid, title=f.title, media_type=media)],
            sources={"history"},
        )
        # The free year check first: the genre check below can cost a TMDB call.
        if limited and not limits_mod.passes_year_and_rating(candidate, limits):
            continue
        if _in_excluded_genre(policy, tid, kind):
            continue
        reasons[(tid, media)] = _rewatch_reason(f, (tid, media) in taste)
        if not limited:
            out.append(candidate)
            continue
        unjudged.append(candidate)
        if len(out) + len(unjudged) >= limit:
            out.extend(limits_mod.apply_limits(unjudged, limits, policy.ctx.tmdb).kept)
            unjudged = []
    if unjudged:
        out.extend(limits_mod.apply_limits(unjudged, limits, policy.ctx.tmdb).kept)
    if limited:
        reasons = {(c.tmdb_id, c.media_type): reasons[(c.tmdb_id, c.media_type)] for c in out}
    return out, reasons


def started_shows(watched_shows: Mapping[int, tuple[int, int | None]]) -> set[tuple[int, MediaType]]:
    """Shows this person has watched ANY episode of — what an "unstarted only" row must exclude.

    Deliberately not ``watched_titles``: that one asks "have they finished it", so a show they are
    three episodes into passes. Here a single viewed episode disqualifies it.
    """
    return {(tid, MediaType.SHOW) for tid, (viewed, _total) in watched_shows.items() if viewed and viewed > 0}


def is_refresh_night(row_slug: str, owner_slug: str, run_day: int, refresh_days: int) -> bool:
    """Whether this row rebuilds today, vs redelivering last run's picks unchanged.

    ``refresh_days`` IS the cadence, in days: 0 = never refresh once built (a frozen, pinned row),
    1 = every night, N = every N days.

    A per-(row, owner) phase — a STABLE crc32, never Python's per-process-salted ``hash`` — spreads
    refreshes across the cycle so the whole server never re-curates (and re-writes to Plex) on one
    night. ``run_day <= 0`` (direct engine calls and tests, which pass no day) always refreshes.
    """
    if run_day <= 0:
        return True
    if refresh_days <= 0:
        return False
    if refresh_days == 1:
        return True
    phase = zlib.crc32(f"{row_slug}|{owner_slug}".encode()) % refresh_days
    return run_day % refresh_days == phase


def _run_now(ctx: EngineContext) -> datetime:
    """The moment this run's rows judge age and dates against: its start, or the clock on a direct
    engine call that set none."""
    return as_utc(ctx.run_at) or datetime.now(UTC)


def _held_for_idle(
    prior: list[Pick],
    last_watch: datetime | None,
    run_at: datetime | None,
    hold_days: int,
) -> bool:
    """Whether to skip this row's refresh night because its owner has watched nothing since it was
    last built — the per-person half of the cadence (issue #109).

    ``refresh_days`` asks "is it this row's night?"; this asks "is there anything new to say?". A
    row rebuilt against an unchanged watch set spends a real Plex membership write (16.5s per
    collection on a large TV library) to swap its weakest third for titles chosen from the same
    taste, on behalf of someone who has not watched anything since.

    A HOLD, never a freeze. ``hold_days`` is the CEILING: past it the row rebuilds however idle the
    person is. Without that bound this would do the opposite of what it is for — the row nobody
    watches is the one that most needs to look different when they next open Plex, and freezing it
    is how it stays unclicked for ever.

    Four things read as "not held", all of them falling back to the plain cadence rather than
    inventing behaviour:

    * ``hold_days <= 0`` — the setting is off, which is the default on every install.
    * no ``prior`` — a first build has nothing to hold, and holding would deliver an empty row.
    * no ``run_at`` — direct engine calls and tests pass none, exactly as they pass no ``run_day``,
      and ``is_refresh_night`` treats that as "always refresh". The two have to agree.
    * no ``built_at`` on any prior pick — picks written before the stamp existed. Same convention as
      ``recipe``: unknown never forces a decision. Holding on unknown would silently freeze every
      row on every server for the ceiling's length the moment this shipped.

    The row is as old as its NEWEST stamp. A row's picks normally share one, but a carry-forward
    night can pad in a title that left the library and a half-written run can mix two — taking the
    oldest would rebuild a row that was in fact just built.

    Args:
        prior: last run's still-valid picks for this row+library, carrying their ``built_at`` stamps.
        last_watch: the most recent thing this person watched, or None if they have watched nothing.
        run_at: when this run started; None on direct engine calls.
        hold_days: the ceiling in days, 0 = off.

    Returns:
        True to skip tonight's refresh and redeliver the row unchanged.
    """
    if hold_days <= 0 or run_at is None or not prior:
        return False
    built = max((as_utc(p.built_at) for p in prior if p.built_at is not None), default=None)
    if built is None:
        return False
    # CALENDAR days, the unit `is_refresh_night` counts in (`date.toordinal()`). An exact 24-hour
    # multiple would make the two halves of one decision disagree about what a day is: a run starting
    # even two minutes earlier in UTC than the one that stamped the row would not expire the ceiling
    # that night, and a local-time cron springing forward does that to every row at once, once a year.
    if (as_utc(run_at).date() - built.date()).days >= hold_days:
        return False
    watched = as_utc(last_watch)
    return watched is None or watched <= built


def _reusable_prior(
    prior: list[Pick],
    kind: MediaType,
    sec_idx: dict[int, int],
    watched: set[tuple[int, MediaType]],
    pct: float,
    *,
    keep_watched: bool = False,
    started: frozenset[tuple[int, MediaType]] = frozenset(),
    recently_finished: frozenset[tuple[int, MediaType]] = frozenset(),
    season: seasons_mod.SeasonTitles | None = None,
) -> list[Pick]:
    """Last run's picks for this library still valid to redeliver, in their original rank order: right
    media type, still in the library, and — for a 0%-watched row — not since watched.

    "Watched" here is whatever `RowPolicy.zero_pct_exclusions` says, which since 1.2 means STARTED,
    not merely finished. Without that, a show someone began after the last run kept its place in
    their row until the next rebuild — however long that row's `refresh_days` cadence is.

    ``keep_watched`` exempts a REWATCH row from that last rule. Its picks are already-finished titles
    by design, so the 0%-row filter discarded every one of them — and since a rewatch row inherits the
    default `watched_pct` of 0.0, that was the normal case, not an edge one. The row then never took a
    carry-forward branch at all: its `refresh_days` was inoperative, the anti-immediate-repeat guard never
    ran, and it re-wrote to Plex on nights nothing had changed.

    ``started`` drops shows the person has begun, and is checked at EVERY `pct`, unlike the rule
    above. A rewatch row passes the shows begun and not finished (`rewatchable_titles`), so a carried
    pick that no longer qualifies leaves. An "only series they haven't started" row above 0% took no
    filter at all here — and above 0% is exactly the configuration the row editor recommends for it
    ("this only changes anything if you've allowed already-watched titles above"). So the row went on
    showing a series they had since started, for up to a fortnight, in its documented setup.

    ``recently_finished`` is a rewatch row's cooldown, also checked at every `pct`. A pick they have
    just watched again leaves the row tonight rather than at its next rebuild: the cooldown promises
    not to show them what they finished last night, and that includes a title the row led them to.

    ``season`` is a seasonal row's season as read tonight: a pick the list no longer holds leaves the row
    now, since only a new season forces a rebuild.
    """
    out: list[Pick] = []
    for p in prior:
        if p.media_type is not kind or p.tmdb_id not in sec_idx:
            continue
        if pct <= 0 and not keep_watched and (p.tmdb_id, p.media_type) in watched:
            continue
        if (p.tmdb_id, p.media_type) in started or (p.tmdb_id, p.media_type) in recently_finished:
            continue
        if season is not None and not season.contains(p.tmdb_id, p.media_type):
            continue
        out.append(p)
    return out


def _names_a_seed(spec: RowSpec, user: UserProfile, config: EngineConfig) -> bool:
    """Whether this row's TITLE claims a particular watch, and so has to keep answering to it.

    Reads the EFFECTIVE template, not `spec.name_template`. The DEFAULT row's own column is blank on
    purpose — its title comes from the global `row.name_template`, which is what the wizard and
    Settings edit (`context_builder`) — so testing the column alone answered "no" for the one row
    every new install starts with, and the wizard offers "Because you watched {top_seed}" for
    exactly that row. It was then neither forced nightly nor rebuilt when its seed moved: the row
    kept a title naming a watch it was no longer built from, which is the whole bug this guards
    (issue #57). Worse, the editor computes the same claim from the effective name, so it HID the
    cadence control and promised "every night" for a row the engine refreshed every eight days.

    A library with no seed of its own borrows the ROW's (issue #84), and that borrowed title is
    outside this guard: the question "does this library's pool still lead with the seed the row is
    named after" is not the question being asked when the name came from another library's picks.
    Such a collection can therefore be renamed when the OTHER library's seed rotates, while its own
    contents are carried forward — the title then names a watch nothing in that collection was built
    from, which is exactly what this guard exists to prevent, one library over.

    `resolve_row_template` is the single source of truth for that precedence, and delivery renders
    the delivered title through it too — so this now asks the same question the title answers.
    """
    return names_a_seed(resolve_row_template(spec, user, config))


def _seed_moved(
    spec: RowSpec,
    prior_valid: list[Pick],
    sub: list[Candidate],
    user: UserProfile,
    config: EngineConfig,
    lead_tmdb_id: int | None = None,
) -> bool:
    """Whether a row NAMED after its seed is now built from a different one than last run's picks.

    A `{top_seed}` title renders from the LOWEST-RANKED pick's ``seed_title`` (``render_row_name``
    takes ``min(picks, key=rank)``, never ``picks[0]`` — display order is not rank), and the
    refresh branch always carries pick #1 forward — so without this the title stays pinned to the seed
    of the very FIRST build while later refreshes quietly fill the row's tail from newer watches. The
    row then claims "Because you watched X" over contents mostly chosen for something else, which is
    exactly what a one-seed row exists to prevent (measured on a real run: history seeded only by
    Fargo still delivered "Because you watched Chernobyl").

    Keyed on the NAME making the claim, not on a seed budget, so the two-seed `media=both` named row
    is covered too. Rows that name no seed keep the cheap carry-forward — re-deriving them on every
    seed drift would turn a normal 30-seed row's refresh into a near-total rebuild.

    Note what this does NOT promise above one seed. It asks whether the POOL still leads with the
    named seed; the title renders from the best-matching DELIVERED pick (`render_row_name` takes the
    lowest `rank`). Re-ranking survivors against newcomers can hand the lead to a differently-seeded
    newcomer while the pool's own top seed never moved, and the row then renames itself to match. That
    is the title correctly following its lead rather than a stale claim — the two only diverge above
    one seed, where a `{top_seed}` row already names its strongest watch while holding others.
    """
    if not _names_a_seed(spec, user, config) or not prior_valid or not sub:
        return False
    # Both sides skip UNSEEDED entries, as the title does (issue #133). Read as they stood, a row led by
    # a discover or web-search pick compared "no seed" with "no seed", never saw its seed move, and kept
    # carrying the old watch's picks — and its name — forward every night; and a row whose seed was
    # unchanged but had an unseeded pick on only ONE side read that as a move and rebuilt every night.
    named = named_seed_pick(prior_valid)
    if named is None:
        # No pick last run carried a seed, so the title named the watch the row was BUILT from — the lead
        # seed stamped on every pick (issue #133). Compare that with tonight's (`lead_tmdb_id`).
        was = prior_valid[0].lead_seed_tmdb_id
        if was is None:
            # Unknown: a cold-start row (the cold-start fill stamps nothing), or one written before the stamp
            # existed. It follows no watch, so it moved the night its pool first follows one — as 1.9.2 read
            # "no seed" against a seeded pool. Kept, most of it would be carried forward under a new
            # "Because you watched X" title. A pool that still follows no watch (nor a library with no watch
            # of its own) is not a move, so neither rebuilds every night; once rebuilt, the row is stamped.
            return lead_tmdb_id is not None and any(c.naming_seed for c in sub)
        return was != lead_tmdb_id
    current = next((c.naming_seed for c in sub if c.naming_seed), None)
    return named.seed_tmdb_id != (current.tmdb_id if current else None)


def _rated_by_source(picks: list[Pick], ctx: EngineContext) -> dict[tuple[int, MediaType], float] | None:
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
    * a title that service has no score for -> 0.0, which `_apply_order` already sorts last.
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
        overrides[(pick.tmdb_id, pick.media_type)] = found[0] if found else 0.0
    return overrides


ROW_ORDERS = ("best", "rating", "newest", "shuffle", "new_first", "rotate")


def _apply_order(
    picks: list[Pick],
    order: str,
    *,
    row_slug: str,
    user_slug: str,
    run_day: int,
    ratings: dict[tuple[int, MediaType], float] | None = None,
    new_keys: set[tuple[int, MediaType]] | None = None,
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
    `_seed_moved` read. Rotating gives what the request was actually after — every title gets a turn
    at the front, in the ranking's relative order — and gives it EVERY night rather than once per
    refresh cycle, because this function runs on the carried-forward path too.

    Picks missing the value being sorted on (``rating``/``year`` are None or 0 on rows delivered
    before those were recorded) sort last but keep their relative order, so such a row degrades to
    its existing ranking for one cycle rather than scrambling.

    ``ratings`` replaces the score used by the ``rating`` order — see ``_rated_by_source``. It is all
    or nothing on purpose: a partial map would mix two services' scales inside one row.
    """
    if order == "rating":
        # `ratings` overrides the TMDB score a Pick carries when the owner chose another service; it
        # covers every pick or none, so a row is never sorted on two services' scales (see
        # `_rated_by_source`).
        def score(pick: Pick) -> float:
            if ratings is not None:
                return ratings.get((pick.tmdb_id, pick.media_type), 0.0)
            return pick.rating or 0.0

        return sorted(picks, key=lambda p: -score(p))
    if order == "newest":
        return sorted(picks, key=lambda p: -(p.year or 0))
    if order == "shuffle":
        return sorted(picks, key=lambda p: _shuffle_key(row_slug, user_slug, run_day, p.tmdb_id))
    if order == "new_first":
        # Stable, so both groups keep the ranking's relative order inside themselves.
        arrived = new_keys or set()
        return sorted(picks, key=lambda p: 0 if (p.tmdb_id, p.media_type) in arrived else 1)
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


#: How `row_recipe` starts its season part.
_RECIPE_SEASON = "season="
#: How `row_recipe` starts its theme part.
_RECIPE_THEME = "theme="
_RECIPE_OVER_TIME = "over_time="


def _digest(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=8).hexdigest()


def _blocked_repr(blocked: set[BlockedSeed]) -> bytes:
    """One stable spelling of a block set. A set of bare ids spells as a sorted list of ints, the form stored
    recipes already hold, so it does not rebuild their rows."""
    return repr(sorted(blocked, key=lambda b: (b, "") if isinstance(b, int) else (b[0], b[1]))).encode()


def row_recipe(policy: RowPolicy, spec: RowSpec) -> str:
    """A fingerprint of the settings that decide a row's CONTENTS, for change detection.

    Freshness exists to suppress churn when nothing has changed — not to delay a change the owner
    deliberately made. Without this, editing a setting that decides which titles a row holds waits
    behind that cadence, which is indistinguishable from the setting not working. `_seed_moved` sets the
    precedent — the row's premise changed, so rebuild it.

    Contents only. `pick_order` decides presentation and `refresh_days` is the cadence itself, so
    neither belongs here: reordering a row must not force a rebuild, and changing the cadence must
    not trigger the very rebuild the cadence is there to schedule. Row NAME, poster and placement are
    likewise excluded — they change what a row looks like, never which titles are in it.

    EFFECTIVE values, not stored ones, so raising a global invalidates every row that inherits it.

    Includes this person's BLOCKED SEEDS, which are a fact about them rather than about the row — but
    they decide contents just as squarely as the row's own dials: without it a held row (the idle hold)
    goes on being built from, and named after, the watch they explicitly rejected until they watch
    something or the ceiling expires.

    Appended only when the set is NON-EMPTY, so the fingerprint of the 99% of people who have blocked
    nothing carries no component for it. An unconditional component would mismatch every stored recipe
    and rebuild every row at once, the churn the cadence exists to prevent.

    Their EXCLUDED GENRES are in it for the same reason, and on the same terms: only when they have some.

    HASHED, not listed: `picks.recipe` is `String(128)` and a bare list passes that at about nine
    blocked seeds (60 of them measured 472 chars). SQLite doesn't truncate, so a list is harmless
    today — but on a backend that does, two different block sets would collide into one fingerprint,
    which is a settings change that silently never rebuilds. A fixed-width digest cannot.
    """
    blocked = policy.user.blocked_seeds
    excluded_genres = sorted({g.lower() for g in policy.user.excluded_genres})
    return "|".join(
        str(part)
        for part in (
            spec.media,
            ",".join(sorted(str(k) for k in spec.library_keys)),
            ",".join(policy.effective_sources(spec)),
            policy.effective_recency(spec),
            policy.effective_watched_pct(spec),
            bool(spec.rewatch),
            bool(spec.unstarted_only),
            effective_max_seeds(spec, policy.cfg.max_seeds),
            effective_seed_window(spec),
            effective_cold_start(spec, policy.cfg),
            *((_digest(_blocked_repr(blocked)),) if blocked else ()),
            *((f"nogenre={_digest(repr(excluded_genres).encode())}",) if excluded_genres else ()),
            # Rewatch rows only, for the same reason the blocked seeds are conditional: an unconditional
            # part would mismatch every other row's stored recipe and rebuild the server on the night
            # this shipped. Rewatch rows DO rebuild once, which is what they need — they were broken.
            *((f"cooldown={spec.rewatch_cooldown_days}",) if spec.rewatch else ()),
            # Seasonal rows only, again so no other row's recipe changes. The season's DAY is in it, so a
            # new season — or next year's Christmas — rebuilds the row rather than carrying last one's
            # picks forward, cadence and idle hold notwithstanding. A custom season adds its sources'
            # hash (#137), so editing them rebuilds its rows; a built-in has none, so its part is unchanged.
            *(
                (
                    f"{_RECIPE_SEASON}{spec.season.built_for}"
                    + (f"#{spec.season.content_hash}" if spec.season.content_hash else ""),
                )
                if spec.season
                else ()
            ),
            # AI web search rows with instructions only, so no other row's recipe changes (#138). Editing
            # the instructions, or the server-wide text a row inherits, rebuilds that row.
            *(
                (f"guide={policy.effective_guidance(spec).fingerprint()}",)
                if not policy.effective_guidance(spec).is_builtin
                else ()
            ),
            # Rows with a length, year or rating limit only, so no other row's recipe changes (#138).
            *((f"limits={spec.limits().fingerprint()}",) if spec.limits().active else ()),
            # AI rows only (#138): the theme's contents, so editing them rebuilds the row while renaming it
            # only renames it.
            *((f"{_RECIPE_THEME}{spec.theme.slug}#{theme_content_hash(spec.theme)}",) if spec.theme else ()),
            # Only when a control is set (#138): rows without one keep their recipe byte for byte.
            *((f"{_RECIPE_OVER_TIME}{spec.over_time.fingerprint()}",) if spec.over_time.active else ()),
        )
    )


def recipe_season(recipe: str) -> str:
    """The season a stored recipe's picks were built for, as `RowSeason.built_for` renders it.

    Args:
        recipe: A `row_recipe` fingerprint as stored with the picks.

    Returns:
        ``slug@anchor`` without the custom season's source hash, or "" when the recipe names no season (the
        row was not seasonal when it was built).
    """
    for part in recipe.split("|"):
        if part.startswith(_RECIPE_SEASON):
            return part.removeprefix(_RECIPE_SEASON).split("#", 1)[0]
    return ""


def _rank_against_pool(picks: list[Pick], sub: list[Candidate]) -> list[Pick]:
    """Re-rank a refresh night's survivors and newcomers together, by the pool's CURRENT order.

    ``sub`` is already best-first (``ranking.pre_rank`` output), so a title's index in it is tonight's
    ranking. Without this the refresh branch concatenated ``kept + new``, which pinned last run's top
    two-thirds to the head of the row for ever: a newcomer could never place above a survivor however
    much better it scored, so on a 20-title row positions 1-13 never moved again. `ranking` already
    promises "the single best-scoring title is always kept first" — this is what makes that true once
    a row has history.

    A pick no longer in the pool sorts to the END, keeping its relative order there (Python's sort is
    stable) — it is still a valid delivery, just no longer a ranked candidate tonight. The caller
    then truncates to `k`, so such a pick is the first to lose its slot when the row is over-full,
    which is the right precedence: a ranked candidate outranks one the pool no longer holds.

    ORDERING ONLY. It must not decide MEMBERSHIP: sorting the merged list by pool index and then
    truncating to `k` evicts exactly the picks `diversify_by_seed` fought for, because pool order is
    pure score and a heavily-watched title's look-alikes dominate it. The caller therefore chooses
    its `k` first and hands only those here — see the refresh branch in `_warm_section_picks`.
    """
    order = {(c.tmdb_id, c.media_type): i for i, c in enumerate(sub)}
    return sorted(picks, key=lambda p: order.get((p.tmdb_id, p.media_type), len(order)))


def _reseed_survivors(kept: list[Pick], sub: list[Candidate], seeds: list[Seed]) -> list[Pick]:
    """A named row's refresh survivors, each attributed only to a watch in tonight's seed set.

    A carried pick keeps the seed it was found through, and a `{top_seed}` title names the best-ranked
    pick that has one (`delivery.named_seed_pick`). Above one seed per library, a survivor whose seed has
    since left the set (un-watched, or pushed out by newer watches) can be re-ranked to the head of the
    row by `_rank_against_pool` while `_seed_moved` passes — so the row was renamed after a watch it is no
    longer built from, until the next night's check read that name back and rebuilt the whole row.

    The pick stays; only its attribution changes, to what tonight's pool says (its candidate's
    `top_seed`, or no seed when no live watch vouches for it) — what a newcomer of the same title would
    carry. `reason` is left alone: it says how the pick was found, which is still true.
    """
    live = {(s.tmdb_id, s.media_type) for s in seeds}
    tonight = {(c.tmdb_id, c.media_type): c.naming_seed for c in sub}
    out: list[Pick] = []
    for p in kept:
        if p.seed_tmdb_id is None or (p.seed_tmdb_id, p.media_type) in live:
            out.append(p)
            continue
        seed = tonight.get((p.tmdb_id, p.media_type))
        out.append(replace(p, seed_tmdb_id=seed.tmdb_id if seed else None, seed_title=seed.title if seed else None))
    return out


def _rating_key_resolver(seed_index: dict[int, int]) -> Callable[[WatchedItem], int | None]:
    """A resolver from a watched item to its tmdb_id, via ratingKey, across EVERY library.

    A user's watches resolve against every library, not just the delivery ones: what they watched in
    a second movie library is still what they watched.

    `seed_index` is keyed by ratingKey for that reason. Inverting a tmdb_id -> ratingKey index here
    instead would silently drop libraries: the same film in "Movies" and "4K Movies" has ONE tmdb id
    and TWO ratingKeys, so only the last library scanned would survive the inversion — and every
    watch in the other one would resolve to nothing, leaving the user seedless and their row empty.
    """

    def resolve(item: WatchedItem) -> int | None:
        return seed_index.get(item.rating_key) if item.rating_key else None

    return resolve


def _stamp_disposition(
    gather_stats: candidates_mod.GatherStats,
    *,
    dropped: list[tuple[Candidate, str]],
    in_library: list[Candidate],
    ranked: list[Candidate],
    recency: float = 0.0,
    year_now: int = 0,
) -> None:
    """Annotate the gather trace with each candidate's FATE, so the operator can follow every title
    from a source's returns to the row (or to the reason it fell out).

    Reads only the lists selection already produced (``dropped`` from filter_candidates, ``in_library``,
    ``ranked``) — it computes nothing new about which candidates win and mutates none of them. Two
    things are written onto ``gather_stats.trace``:

    * a per-source ``disposition`` tally: ``{kept, already_watched, not_in_your_libraries,
      excluded_genre, hidden_by_their_restrictions, not_in_season, outside_row_limits, lost_ranking_cutoff,
      not_returned}`` counts, and
    * a ``fate`` on each already-recorded per-seed return, keyed by tmdb_id, and
    * the numbers that DECIDED that fate — the title's year, its rating, and the release-date weight
      applied to it. Without them the trace could say a title lost the cut but never why, so "it
      picked a 2003 film over a 2024 one" had no answer on the page built to answer it.

    A candidate that survived filtering but lost the ``candidates_pre_rank`` cut is
    ``lost_ranking_cutoff``; one that made the pre-rank is ``kept`` (whether or not it ends in the
    final row — the per-library row build, downstream of here, decides that and is traced separately
    by the delivered-picks stage).

    A gather is filed in the trace once. A later ranking of the same gather (other limits, another
    release-date weight, a library's share of it) is stamped on a copy and folded in by ``_fold_fates``.
    """
    ranked_ids = {(c.tmdb_id, c.media_type) for c in ranked}
    in_library_ids = {(c.tmdb_id, c.media_type) for c in in_library}
    # Every candidate we know anything about, dropped ones included — a title filtered out still has
    # a year worth showing next to the reason it went.
    known: dict[tuple[int, MediaType], Candidate] = {
        (c.tmdb_id, c.media_type): c for c in [*(cand for cand, _ in dropped), *in_library]
    }
    drop_reason: dict[tuple[int, MediaType], str] = {}
    for cand, reason in dropped:
        drop_reason.setdefault((cand.tmdb_id, cand.media_type), reason)

    def fate_of(tmdb_id: int, media: MediaType) -> str:
        key = (tmdb_id, media)
        if key in ranked_ids:
            return "kept"
        if key in in_library_ids:
            return "lost_ranking_cutoff"  # survived filtering but lost the pre-rank cut
        # Defensive fallback: a returned id with no matching pooled candidate. Shouldn't occur —
        # every returned title is added to the pool, so it resolves to a real fate above.
        return drop_reason.get(key, "not_returned")

    for source in gather_stats.trace.get("sources", []):
        for query in source.get("queries", []):
            qmedia = MediaType.SHOW if query.get("media") == "show" else MediaType.MOVIE
            for ret in query.get("returned", []):
                tmdb_id = int(ret.get("tmdb_id") or 0)
                verdict = fate_of(tmdb_id, qmedia)
                ret["fate"] = verdict
                cand = known.get((tmdb_id, qmedia))
                if cand is not None:
                    ret["year"] = cand.year
                    ret["rating"] = round(cand.rating, 1) if cand.rating else None
                    # The age multiplier this title was actually judged with. 1.0 when the setting is
                    # off or the title has no known year, which is the honest answer in both cases —
                    # and the UI omits it rather than printing a meaningless "x1.0".
                    ret["age_weight"] = round(ranking.recency_factor(cand.year, year_now, recency), 3)
        _tally_fates(source)

    # The web-search source records its proposals under trace["web"], not as per-seed `queries`, so it
    # needs the same fate stamp separately: which AI-proposed titles made this library's shortlist vs
    # fell out. Hallucinations (no TMDB match) never reach `proposals`, so they carry no fate — the UI
    # still strikes them through from the `unresolved` list.
    for proposal in gather_stats.trace.get("web", {}).get("proposals", []):
        pmedia = MediaType.SHOW if proposal.get("media") == "show" else MediaType.MOVIE
        proposal["fate"] = fate_of(int(proposal.get("tmdb_id") or 0), pmedia)


def row_library_index(
    ctx: EngineContext,
    spec: RowSpec,
    library_index: dict[MediaType, dict[int, int]],
) -> dict[MediaType, dict[int, int]]:
    """What THIS row may recommend: the index of the libraries it actually delivers into.

    An unpinned row keeps the union index (a title in any library of its type is deliverable). A row
    pinned to `library_keys` must be narrowed to those libraries — it was curated against the union,
    so a row pinned to a 200-title "Kids Movies" was choosing from the whole 5000-title movie
    catalogue, and delivery then dropped every pick that library didn't hold: a one-item row, or no
    row at all, reported as ok.
    """
    if not spec.library_keys:
        return library_index
    narrowed: dict[MediaType, dict[int, int]] = {MediaType.MOVIE: {}, MediaType.SHOW: {}}
    for section in sections_for_keys(ctx.delivery_sections, spec.library_keys):
        kind = section_kind(section)
        narrowed[kind].update(ctx.section_index.get(str(section.key), {}))
    return narrowed


def _with_resolved_rating_key(ctx: EngineContext, pick: Pick) -> Pick:
    """`pick` with its ratingKey filled in from its own section's index, when it is missing.

    Only ever fills a MISSING key — a pick that already resolved is returned untouched, so this can
    never move a row onto the wrong library's object. Returns the pick unchanged when the section is
    unknown or the title is not in that library's index, which is the same "leave it at 0" the caller
    already tolerated.
    """
    if pick.rating_key or not pick.section_key:
        return pick
    resolved = ctx.section_index.get(pick.section_key, {}).get(pick.tmdb_id)
    return replace(pick, rating_key=resolved) if resolved else pick


def _visible_candidates(
    ctx: EngineContext, candidates: list[Candidate], visible: Callable[[list[int]], set[int] | None]
) -> tuple[list[Candidate], list[Candidate]]:
    """``(kept, hidden)``: candidates with at least one copy this person can see, and the rest (#115).

    EVERY copy, not the candidate's own ratingKey. The pool's key comes from the union library index,
    which keeps whichever library was indexed last — so a title in both "Movies" and "4K Movies"
    carries the 4K key, and a person shared only "Movies" would read it as hidden (recorded: an unshared
    library's items read exactly like filtered ones). The delivery loop re-checks each library's own copy.
    Nothing is dropped when the check could not be made.
    """
    kinds = {str(section.key): section_kind(section) for section in ctx.delivery_sections}

    def copies(c: Candidate) -> set[int]:
        keys = {c.rating_key} if c.rating_key is not None else set()
        for section_key, index in ctx.section_index.items():
            if kinds.get(section_key) is c.media_type and c.tmdb_id in index:
                keys.add(index[c.tmdb_id])
        return keys

    by_candidate = [(c, copies(c)) for c in candidates]
    seen = visible(sorted({k for _, keys in by_candidate for k in keys}))
    if seen is None:
        return list(candidates), []
    kept = [c for c, keys in by_candidate if keys & seen]
    hidden = [c for c, keys in by_candidate if not keys & seen]
    return kept, hidden


def _tally_fates(source: dict) -> None:
    """Count one source's returned titles by fate, as ``source["disposition"]``."""
    tally = Counter(ret["fate"] for query in source.get("queries", []) for ret in query.get("returned", []))
    if tally:
        source["disposition"] = dict(tally)


#: How far a fate says a title got. A later ranking of a shared gather raises a filed fate, never lowers it;
#: every other fate (already watched, excluded genre, ...) is the same for every ranking of one gather.
_FATE_REACH = {"lost_ranking_cutoff": 1, "kept": 2}


def _fold_fates(filed: dict, later: dict) -> None:
    """Fold a later ranking's fates into the gather's filed trace entry, so ``kept`` means that some row using
    this search kept the title. Both are stamped copies of one gather's trace, so their titles line up."""

    def stamped(trace: dict) -> Iterator[dict]:
        for source in trace.get("sources", []):
            for query in source.get("queries", []):
                yield from query.get("returned", [])
        yield from trace.get("web", {}).get("proposals", [])

    for had, new in zip(stamped(filed), stamped(later), strict=True):
        if _FATE_REACH.get(new["fate"], 0) > _FATE_REACH.get(had["fate"], 0):
            had["fate"] = new["fate"]
            if new["fate"] == "kept" and "age_weight" in new:
                had["age_weight"] = new["age_weight"]  # the weight of the ranking that kept it
    for source in filed.get("sources", []):
        _tally_fates(source)


@dataclass
class _Gathered:
    """A pool's expensive half: what the sources returned, narrowed to what this person can be offered.

    Shared by every row whose ``RowPolicy.pool_key`` matches, limits or not — a limit only ever removes
    titles from ``in_library``, so a limited row can start from a sibling's gather instead of paying for its
    own (an AI web search has no cache of its own).
    """

    pool: list[Candidate]
    in_library: list[Candidate]
    dropped: list[tuple[Candidate, str]]
    stats: candidates_mod.GatherStats
    # The trace as the gather left it. Ranking stamps each title's fate onto the trace, so every ranking
    # after the first starts from this copy rather than from the first one's stamps.
    trace_at_gather: dict = field(default_factory=dict)
    paid: bool = False

    def within(self, library_index: dict[MediaType, dict[int, int]]) -> _Gathered:
        """This gather narrowed to the titles ``library_index`` holds, for a library ranking its row's gather."""
        held: list[Candidate] = []
        elsewhere: list[tuple[Candidate, str]] = []
        for c in self.in_library:
            if c.tmdb_id in library_index.get(c.media_type, {}):
                held.append(c)
            else:
                elsewhere.append((c, "not_in_your_libraries"))
        return replace(self, in_library=held, dropped=[*self.dropped, *elsewhere])

    def stats_for_ranking(self) -> candidates_mod.GatherStats:
        """The stats the next ranking of this gather writes to: the real ones the first time, which carry the
        AI cost, and a free copy every time after, so a shared gather is billed once."""
        if not self.paid:
            self.paid = True
            return self.stats
        return candidates_mod.GatherStats(trace=copy.deepcopy(self.trace_at_gather))


def _gather_pool(
    ctx: EngineContext,
    seeds: list,
    library_index: dict[MediaType, dict[int, int]],
    *,
    excluded_genres: set[str],
    profile=None,
    sources: list[str] | None = None,
    media: str = "both",
    watched_exclusions: set[tuple[int, MediaType]] | None = None,
    recent_count: int | None = None,
    visible: Callable[[list[int]], set[int] | None] | None = None,
    season: seasons_mod.SeasonTitles | None = None,
    season_source: str = "season",
    guidance: Guidance | None = None,
    taste: TastePrompt | None = None,
    favourite_seeds: list[Seed] | None = None,
    favourite_count: int = 0,
    older_seeds: list[Seed] | None = None,
    older_count: int = 0,
) -> _Gathered:
    """The first half of the candidate pool: gather, then keep what the libraries hold and this person may see."""
    # The titles this person has already watched (per the row's policy), not just the ~30 seeds — a
    # recommendation you've finished is the exact thing the row shouldn't surface. Falls back to the
    # seed set when the row has no exclusion rule (see `RowPolicy.pool_exclusions` for the None sentinel).
    watched_ids = watched_exclusions if watched_exclusions is not None else {(s.tmdb_id, s.media_type) for s in seeds}
    # Blocked titles are dropped at SEED DERIVATION only (`derive_seeds(..., blocked=...)`, called by
    # this row's caller before `seeds` reaches here) — nothing downstream re-checks `blocked_seeds`,
    # so a blocked title may still surface if a different seed's similar-titles search suggests it.
    # Matches the UI's "Don't seed" wording, which promises exactly that and no more.
    gather_stats = candidates_mod.GatherStats()
    pool = candidates_mod.gather_candidates(
        ctx.tmdb,
        seeds,
        sources=sources if sources is not None else ctx.config.candidate_sources,
        curator=ctx.curator,
        profile=profile,
        trakt=ctx.trakt,
        search=ctx.search,
        search_breaker=ctx.search_breaker,
        web_search_mode=ctx.config.web_search_provider,
        web_search_cache=ctx.web_search_cache,
        recent_count=recent_count if recent_count is not None else ctx.config.recent_count,
        stats=gather_stats,
        # Only the kinds of title this row holds: a films row offered the season's shows would count them as a
        # working source, and the media filter below would then empty the pool without the gather failing.
        season_items=(
            {kind: items for kind, items in season.in_library.items() if media in ("both", kind.value)}
            if season is not None
            else None
        ),
        season_source=season_source,
        web_guidance=guidance,
        taste=taste,
        favourite_seeds=favourite_seeds,
        favourite_count=favourite_count,
        older_seeds=older_seeds,
        older_count=older_count,
        credit_web_titles=ctx.config.credit_web_titles,
    )
    # `dropped` collects (candidate, reason) as filter_candidates works — observation only, it does
    # not change which candidates are kept.
    dropped: list[tuple[Candidate, str]] = []
    if season is not None:
        # A seasonal row holds its season and nothing else. Filtered against EVERY title in the season,
        # not only the ones on the server, and before the demand bookkeeping reads `pool` — so a missing
        # Christmas film similar to their watches can still be requested, and nothing else can be.
        in_season = [c for c in pool if season.contains(c.tmdb_id, c.media_type)]
        dropped.extend((c, "not_in_season") for c in pool if not season.contains(c.tmdb_id, c.media_type))
        pool = in_season
    checkable = candidates_mod.describe_library_titles(
        ctx.tmdb, pool, library_index, excluded_genres=excluded_genres, dropped=dropped
    )
    valid = candidates_mod.filter_candidates(
        checkable,
        library_index,
        watched_tmdb_ids=watched_ids,
        excluded_genres=excluded_genres,
        dropped=dropped,
    )
    in_library = media_filter(valid, media)
    # What this PERSON can see, BEFORE the pre-rank cut (#115). A pick their Plex restrictions hide is
    # invisible in their row, so an allow-list account was handed rows Plex emptied. Checked here, ahead
    # of the cut, so the cut fills from titles they can actually watch. None = could not be checked.
    if visible is not None and in_library:
        in_library, hidden = _visible_candidates(ctx, in_library, visible)
        dropped.extend((c, "hidden_by_their_restrictions") for c in hidden)
    # Stamped here, not per ranking: neither depends on a row's limits, and the candidates are shared by every
    # row on this gather, so a second stamp would stack a second franchise reason on each of them.
    # Measure genre avoidance BEFORE any cut, so the dial can rescue or demote a title across the
    # truncation boundary rather than only reordering whatever already survived — the same reason
    # `recency` participates in the cut. A no-op unless the owner turned the dial up, and the
    # library tally is empty in that case, so nothing is computed either.
    candidates_mod.stamp_genre_penalties(ctx.tmdb, in_library, seeds, ctx.library_genre_counts)
    # Seed-side only, so it costs a handful of calls whatever the pool size — safe to run before
    # the cut, where it can still rescue a sequel that would otherwise fall below the cap.
    if ctx.config.franchise > 0:
        candidates_mod.mark_franchise_members(in_library, ctx.tmdb)
    return _Gathered(
        pool=pool,
        in_library=in_library,
        dropped=dropped,
        stats=gather_stats,
        trace_at_gather=copy.deepcopy(gather_stats.trace),
    )


def _rank_pool(
    ctx: EngineContext,
    gathered: _Gathered,
    seeds: list,
    *,
    media: str,
    recency: float,
    limits: RowLimits | None,
    gather_stats: candidates_mod.GatherStats,
    who: str,
    named: frozenset[TitleKey] = frozenset(),
) -> tuple[Pool, candidates_mod.GatherStats]:
    """The second half of the candidate pool: the row's limits, then the pre-rank cut. ``who`` names the
    person and row in the log."""
    pool, in_library, dropped = gathered.pool, gathered.in_library, list(gathered.dropped)
    if limits is not None and limits.active:
        limited = limits_mod.apply_limits(in_library, limits, ctx.tmdb)
        logger.info(
            "{}: limits: kept={} dropped={} unknown={}", who, len(limited.kept), limited.dropped, limited.unknown
        )
        dropped.extend((c, "outside_row_limits") for c in limited.dropped_candidates)
        in_library = limited.kept
    # Pre-rank EACH media type to its own cap, not the mixed pool to one cap — otherwise a 'both'
    # row whose pool skews one way (a mostly-TV watcher) truncates the other type away before the
    # per-media curate ever sees it, and that library's collection comes up empty.
    kinds = [MediaType.MOVIE, MediaType.SHOW] if media == "both" else [MediaType(media)]
    cap = ctx.config.candidates_pre_rank
    # The cast dial is 0.0 for this first cut: cast overlap is stamped only on a cut's survivors, so passing
    # it here would score those against a majority still at the 0.0 default, and candidates are shared with
    # every row on this gather, so a sibling's stamps must not lean this row's cut. (cast_factor is exactly
    # 1.0 at 0.0, which is what a fresh candidate scores.)
    ranked = ranking.cut_per_media_type(
        in_library,
        kinds,
        cap,
        recency=recency,
        year_now=_run_year(ctx.run_day),
        genre_avoidance=ctx.config.genre_avoidance,
        franchise=ctx.config.franchise,
        cast=0.0,
        named=named,
    )
    # AFTER the cut, unlike the other two: cast overlap needs both sides' cast lists, so it is
    # the one signal whose cost scales with the pool. Bounded here to `candidates_pre_rank`
    # rather than the raw gather. It re-orders `ranked` and never changes its membership.
    if ctx.config.cast > 0:
        candidates_mod.enrich_cast_affinity(ranked, ctx.tmdb)
        ranked = ranking.cut_per_media_type(
            ranked,
            kinds,
            cap,
            recency=recency,
            year_now=_run_year(ctx.run_day),
            genre_avoidance=ctx.config.genre_avoidance,
            franchise=ctx.config.franchise,
            cast=ctx.config.cast,
            named=named,
        )
    # Stamp each traced return with its fate (kept as a candidate, or dropped and why), derived
    # entirely from the lists selection already produced above — so the trace can follow every title
    # in and out without altering a single delivered pick.
    _stamp_disposition(
        gather_stats,
        dropped=dropped,
        in_library=in_library,
        ranked=ranked,
        recency=recency,
        year_now=_run_year(ctx.run_day),
    )
    return (pool, in_library, ranked), gather_stats


def _add_step_tokens(report: UserRunReport, step: str, n: int) -> None:
    """Accumulate ``n`` AI tokens under a WHERE-it-went bucket on the user's report (no-op for 0)."""
    if n:
        report.llm_tokens_by_step[step] = report.llm_tokens_by_step.get(step, 0) + n


def _blank_row_cost() -> dict[str, float]:
    return {"duration_s": 0.0, "blocked_s": 0.0}


@contextmanager
def _row_timer(report: UserRunReport, slug: str) -> Iterator[None]:
    """Time one row's own work, charging any write-lock wait inside it to that row.

    Stamps on EVERY exit. The delivery loop `break`s both on a cancel and on a row whose write was
    stopped, and an interrupted row still cost the time it spent — leaving it unstamped would make
    it indistinguishable from a row that was never recorded at all.
    """
    entry = report.row_timing.setdefault(slug, _blank_row_cost())
    report.lock_bucket = slug
    started = time.monotonic()
    try:
        yield
    finally:
        entry["duration_s"] += round(time.monotonic() - started, 3)
        report.lock_bucket = None


@contextmanager
def _timed_lock(ctx: EngineContext, report: UserRunReport) -> Iterator[None]:
    """Take the run's write lock, charging the WAIT to the report's current row bucket.

    At concurrency > 1 every Plex write is serialized, so a row's wall clock silently absorbs time
    spent waiting on OTHER people's writes — time that is not this row's work, and that makes two
    rows on a busy run incomparable. Recording it separately is what keeps the comparison honest.

    The cursor lives on the REPORT, never on ``ctx``: ctx is shared by the whole user pool, so an
    accumulator there would bill one person's wait to another person's row.
    """
    started = time.monotonic()
    with ctx.write_lock:
        bucket = report.lock_bucket
        if bucket is not None:
            report.row_timing.setdefault(bucket, _blank_row_cost())["blocked_s"] += round(time.monotonic() - started, 3)
        yield


def _record_gather(
    report: UserRunReport,
    stats: candidates_mod.GatherStats,
    *,
    pool_label: str | None = None,
    duration_s: float = 0.0,
) -> dict | None:
    """Fold a candidate-gather's AI cost into the user report: per-source tokens (also into the grand
    total), Exa searches, and Exa cache hits. Called once per pool COMPUTATION — a cache hit re-adds
    nothing to tokens, but IS counted in exa_cache_hits so the run shows what the cache saved.

    This is the ONLY AI cost now — the AI is used only to FIND titles (web search). Ranking the pool
    and writing each row's reason are done in code (``picker.build_picks``), so there is no per-row
    LLM spend to attribute anymore.

    ``pool_label`` names the pool this gather computed (e.g. "movie · Movies"); its trace is filed
    under ``report.trace["gathers"]`` so the UI can show what each distinct pool queried. Most users
    have a single pool shared by every row, so this is usually one entry.

    Returns the filed trace entry, or None for a gather with no trace.
    """
    for source, tokens in stats.tokens_by_source.items():
        report.llm_tokens += tokens
        _add_step_tokens(report, source, tokens)
    report.llm_output_tokens += stats.output_tokens
    report.exa_searches += stats.exa_searches
    report.exa_cache_hits += stats.exa_cache_hits
    report.failed_sources |= {s["source"] for s in stats.trace.get("sources", []) if s["status"] == "failed"}
    if "ai_error" in stats.trace.get("web", {}):
        report.failed_sources.add("llm_web")  # the search's own titles went out, so the source itself reads ok
    traced = {"pool": pool_label or "", **stats.trace} if stats.trace else None
    if traced is not None:
        report.trace.setdefault("gathers", []).append(traced)
    # One entry per pool COMPUTATION. `rows` is filled by `pools_for` on every call, hit or miss —
    # a cache hit is exactly the case that proves a second row shared this gather, and it is what
    # stops the UI dividing one token figure between two rows.
    report.pool_costs.append(
        {
            "label": pool_label or "",
            "tokens": sum(stats.tokens_by_source.values()),
            "exa_searches": stats.exa_searches,
            "duration_s": round(duration_s, 3),
            "rows": [],
        }
    )
    return traced


def _library_resolvers(ctx: EngineContext) -> tuple[Callable[[WatchedItem], str], Callable[[object], str]]:
    """Two lookups mapping a watch / a seed to the display NAME of the Plex library it lives in.

    Both are built from data the run already holds — no extra Plex reads. A server can have several
    movie or TV libraries with custom names, so the trace groups by real library, not media type
    alone (a "Movies" and a "4K Movies" library must not collapse into one). Returns ``("", "")``
    resolvers for anything unknown, which the UI falls back to a media-type label for.
    """
    section_titles = {str(s.key): getattr(s, "title", "") or "" for s in ctx.delivery_sections}
    rating_key_to_section = _sections_of(ctx, [])  # ratingKey -> section key, across all libraries
    kinds = {str(s.key): section_kind(s) for s in ctx.delivery_sections}
    # (tmdb_id, media type) -> section key of the first library holding it. Films and shows number their
    # TMDB ids separately, so the id alone can name the wrong one.
    seed_sections: dict[tuple[int, MediaType], str] = {}
    for section_key, index in ctx.section_index.items():
        if (kind := kinds.get(section_key)) is None:
            continue
        for tmdb_id in index:
            seed_sections.setdefault((tmdb_id, kind), section_key)

    def library_of_watch(item: WatchedItem) -> str:
        return section_titles.get(rating_key_to_section.get(item.rating_key or -1, ""), "")

    def library_of_seed(s: Seed) -> str:
        return section_titles.get(seed_sections.get((s.tmdb_id, s.media_type), ""), "")

    return library_of_watch, library_of_seed


def _cold_origin(spec: RowSpec) -> str:
    """What a cold-start row is drawn from: "theme", "season" or "popular". The run page words itself from it."""
    if spec.theme is not None:
        return "theme"
    return "season" if spec.season is not None else "popular"


def _record_cold_start_trace(
    report: UserRunReport, built: dict[tuple[MediaType, str], set[int]], origins: dict[MediaType, set[str]]
) -> None:
    """File a minimal search stage for a COLD-START user: no TMDB/Trakt search ran, so the trace has
    no gathers, and without at least one the run page shows no "How we picked" button and a cold user
    reads as skipped. One synthetic ``cold_start`` source per media kind, so each library tab shows its
    own step; the delivered-picks stage shows the titles themselves.

    Args:
        report: The person's report.
        built: (media type, library key) -> the titles their rows were built with in that library. The
            source counts the fullest library of its kind.
        origins: media type -> what those rows were drawn from (`_cold_origin`).
    """
    counts: dict[MediaType, int] = {}
    for (kind, _section_key), titles in built.items():
        counts[kind] = max(counts.get(kind, 0), len(titles))
    for kind, count in counts.items():
        source = {
            "source": "cold_start",
            "status": "ok",
            "contributed": count,
            "detail": "",
            "drawn_from": sorted(origins.get(kind, ())),
        }
        report.trace.setdefault("gathers", []).append({"pool": f"{kind.value} · cold_start", "sources": [source]})


_TRACE_HISTORY_SAMPLE = 40  # most recent watches to record in the trace (display only — full count is in counts)


def _seeds_fed(specs: list[RowSpec], seeds_for: Callable[[RowSpec], list]) -> list:
    """Every watch that seeds one of ``specs``, once each: the widest spec's first, so its weights are the ones
    shown. A union, not the widest single set: a library split off its row (`RowPolicy.library_groups`) follows
    its own watches, which the row's own seeds can leave out."""
    seen: set[tuple[int | None, MediaType]] = set()
    fed = []
    for spec_seeds in sorted((seeds_for(spec) for spec in specs), key=len, reverse=True):
        for seed in spec_seeds:
            if (seed.tmdb_id, seed.media_type) not in seen:
                seen.add((seed.tmdb_id, seed.media_type))
                fed.append(seed)
    return fed


def _record_history_trace(
    report: UserRunReport,
    history: list,
    specs: list[RowSpec],
    seeds_for,
    watched_movies: set[int],
    watched_shows: Mapping[int, tuple[int, int | None]],
    library_of_watch=lambda _item: "",
    library_of_seed=lambda _seed: "",
    ratings: RatingsPolicy | None = None,
    run_at: datetime | None = None,
    resolve_tmdb_id: Callable[[WatchedItem], int | None] | None = None,
) -> None:
    """File the history/seeds/watched stage of the trace: the most recent watches, the seeds derived
    from them (every one that seeds any of ``specs``, `_seeds_fed`), and a watched summary. Display only.

    ``library_of_watch``/``library_of_seed`` resolve each item to its Plex library's display name so
    the UI can group by real library — a server can have several movie or TV libraries with custom
    names, so grouping by media type alone would be wrong. Both default to "" (unknown), which the UI
    falls back to a media-type label for.

    ``ratings`` is recorded, not applied — the seeds handed in were already filtered by it. It is
    here so a watch that did NOT become a seed can say why: a title silently missing from the seed
    list is the single hardest thing to explain about a run, and "they rated it 1 star" is the whole
    answer. It must be the SAME verdict the run filtered with, passed in rather than recomputed here:
    recomputing it from a threshold made the trace answer over the full history while the rows
    answered over their slices, so the explanation could name a title the run had kept, or stay
    silent about one it had dropped.

    Its summary is filed whole (`history.ratings`) because the OUTCOME cannot be read backwards from
    the watch list: no rated-out titles means the setting is off, or nobody rated anything low, or
    every rating on the account was tool-written and disbelieved — three very different runs that
    otherwise render as the same silence. Omitted entirely when no policy is passed, because the UI
    already degrades gracefully on a run that predates this: recording a DEFAULT there would publish
    "ratings were off" — a confident, possibly false statement — in place of "we didn't record it".

    Only ever per-person rows reach here. Shared rows are built by `run_shared` from several people's
    pooled history, deliberately without `disliked` (one person's rating must not reshape a row
    everyone sees), and file their own `history` stage, a watch tally with no ratings summary.
    """
    recent = sorted(history, key=lambda i: i.watched_at, reverse=True)[:_TRACE_HISTORY_SAMPLE]
    disliked = ratings.blocked if ratings else set()
    seeds = _seeds_fed(specs, seeds_for)
    # True per-library watched totals over the FULL history — NOT the recent sample. The sample is
    # time-ordered and capped, so a heavy-TV watcher's Movies tab would sample only a handful of recent
    # movies; and a per-MEDIA total can't tell two same-type libraries apart (a "Movies" and a "4K
    # Movies" library would show the same number). Each watch is resolved to its library and distinct
    # titles are counted per media type (a show's episodes share one title, so they count once).
    by_library: dict[str, dict[str, set]] = {}
    for item in history:
        bucket = by_library.setdefault(library_of_watch(item), {"movie": set(), "show": set()})
        bucket[item.media_type.value].add(item.tmdb_id if item.tmdb_id is not None else item.title)
    report.trace["history"] = {
        "total": len(history),
        "recent": [
            {
                "title": i.title,
                "media": i.media_type.value,
                "library": library_of_watch(i),
                "year": i.year,
                "watched_at": i.watched_at.isoformat() if i.watched_at else None,
                # Their own Plex rating, 0..10, and whether it is what kept this watch out of the
                # seeds. `rating` is shown whenever they gave one; `rating_blocked` is the narrower
                # claim that it ACTED — false for a rating above the threshold, for a tool-written
                # one, and whenever the feature is off.
                "rating": i.user_rating,
                # The PAIR, matching what the exclusion is keyed on — an id-only lookup here would
                # label a show "rated low" because a movie shares its TMDB number, printing a
                # confident false reason next to a title the person never rated.
                "rating_blocked": i.tmdb_id is not None and (i.tmdb_id, i.media_type) in disliked,
            }
            for i in recent
        ],
        "watched_movies": len(watched_movies),
        "watched_shows": len(watched_shows),
        "watched_by_library": {
            lib: {"movie": len(b["movie"]), "show": len(b["show"])} for lib, b in by_library.items()
        },
    }
    if ratings is not None:
        # The rating policy this run actually used — not what Settings says now. A run is read weeks
        # later, and a setting changed since would otherwise rewrite the history of what happened.
        report.trace["history"]["ratings"] = {
            "enabled": ratings.enabled,
            "threshold": ratings.threshold,
            "trusted": ratings.trusted,
            # Both counted over the WHOLE history, unlike `rating_blocked` above, which can only speak
            # for the bounded recent sample. The UI has to say which scope it is quoting: the two
            # numbers on that card do not describe the same set of titles.
            "blocked": len(ratings.blocked),
            "rated": ratings.rated,
            "rated_human": ratings.rated_human,
        }
    # How long before THIS RUN each seed was last watched. `recency_days` counts back from their newest
    # watch instead (it is what the weight decays with), so labelled "days ago" it read every seed short by
    # however long they had been away. Grouped as `derive_seeds` groups. None when nothing dates the
    # watch; absent on a direct engine call, which has no run time to count from.
    last_watched = {
        key: max(item.watched_at for item in copies) for key, copies in group_watches(history, resolve_tmdb_id).items()
    }
    run_moment = as_utc(run_at)

    def days_ago(seed: Seed) -> int | None:
        last = as_utc(last_watched.get((seed.media_type, seed.tmdb_id)))
        if run_moment is None or last is None or is_undated(last):
            return None
        return max(0, (run_moment - last).days)

    report.trace["seeds"] = [
        {
            "title": s.title,
            "media": s.media_type.value,
            "library": library_of_seed(s),
            "tmdb_id": s.tmdb_id,
            "weight": round(s.weight, 3),
            # What the UI says beside the bar, "watched 4x, last seen 3 days ago". The weight is the decay of
            # `recency_days` alone; `watch_count` is shown, never scored.
            "watch_count": s.watch_count,
            "recency_days": s.recency_days,
            **({"days_ago": days_ago(s)} if run_moment is not None else {}),
        }
        for s in sorted(seeds, key=lambda s: s.weight, reverse=True)
    ]


def _rows_as_seen_by(cfg: EngineConfig, user: UserProfile) -> list[RowSpec]:
    """Every per-person row with this person's own theme, so a sibling row claims the title it really wears (#121)."""
    return [spec.for_person(user.slug) for spec in cfg.per_person_rows()]


def _is_muted(user: UserProfile, spec: RowSpec) -> bool:
    override = user.row_overrides.get(spec.slug)
    return bool(override and override.muted)


def wants_row(user: UserProfile, spec: RowSpec) -> bool:
    """Whether this person gets this row at all: in its audience and not muted. Scope and season are separate."""
    return spec.is_for(user.plex_account_id) and not _is_muted(user, spec)


def builds_anything_for(user: UserProfile, cfg: EngineConfig) -> bool:
    """Whether this run will build any per-person row for this person.

    The conditions `run_user` applies before it does any work — in the audience, not muted, in this
    run's scope and in season. Public because the server needs the answer BEFORE the run, to
    skip pre-filling watch history for someone the engine would only skip: a whole per-user PMS read
    saved. The gate belongs to the engine, so the server asks rather than keeping its own copy —
    a second copy is a rule that drifts silently the next time this one changes.

    Shared rows are excluded on purpose: they are built once for the server, not per person, so
    nobody's history is read on their account.
    """
    return any(wants_row(user, spec) and cfg.should_build(spec) and not spec.dormant for spec in cfg.per_person_rows())


def _why_no_rows(user: UserProfile, cfg: EngineConfig) -> str:
    """Plain-English reason this person had no per-person row to build.

    "Skipped" on its own reads as a bug — a beta user turned their only row into a shared row, saw
    every user skipped with no collections created, and filed it as broken (issue #3). The answer is
    always in the configuration, so say which part of it.
    """
    per_person = cfg.per_person_rows()
    if not per_person:
        shared = len(cfg.shared_rows())
        return (
            "There are no per-person rows to build. Every enabled row is a shared row, built once from "
            "what several people have watched. Add a per-person row (Rows → New row) to give people "
            "their own."
            if shared
            else "No rows are enabled, so there was nothing to build."
        )
    if not any(spec.is_for(user.plex_account_id) for spec in per_person):
        return "This person isn't in the audience of any per-person row."
    if all(_is_muted(user, spec) for spec in per_person if spec.is_for(user.plex_account_id)):
        return "Every per-person row they're in is muted for this person."
    if all(spec.dormant for spec in per_person if spec.is_for(user.plex_account_id) and not _is_muted(user, spec)):
        return "Their rows are out of season, so they stay hidden until their next season starts."
    return "None of this person's rows were due to rebuild in this run."


def _why_nothing_rebuilt(selection: list[dict]) -> str | None:
    """Why this person's rows hold exactly what they held last night, as one sentence.

    The run page shows a carried-forward person their picks and nothing else, so a second run of the
    night reads as a run that silently did nothing — the owner's question about run #2 was literally
    "should it say because they watched nothing since the last run? it's not clear". The trace page
    has always explained it per row; this is the same answer at the level the run page asks it.

    None as soon as anything was actually rebuilt: there is then a change on the page to look at, and
    a sentence about the rows that did not move is noise. A cold-start row is `cold_start` here, not
    one of these two, so it returns None as well.

    Args:
        selection: The user's `trace["selection"]` entries, one per (row, library).

    Returns:
        The sentence, or None when this person had something rebuilt.
    """
    decisions = [str(entry.get("decision") or "") for entry in selection]
    if not decisions or any(decision not in ("held_idle", "carried_forward") for decision in decisions):
        return None
    # Counted as ROWS, which is the word the sentence uses. `selection` holds one entry per
    # (row, library), so one row spanning a movie and a TV library is two entries — counting those
    # tells someone with a single row that two of their rows did something.
    by_decision: dict[str, set[str]] = {}
    for entry in selection:
        by_decision.setdefault(str(entry.get("decision") or ""), set()).add(str(entry.get("row") or ""))
    held = len(by_decision.get("held_idle", set()))
    waiting = len(by_decision.get("carried_forward", set()))
    if not waiting:
        return "Nothing watched since their rows were last built, so last run's titles were kept."
    if not held:
        return "None of their rows were due tonight, so last run's titles were kept."
    return (
        f"Nothing was re-picked for them tonight: {waiting} {'row was' if waiting == 1 else 'rows were'} "
        f"not due to rebuild, and {held} {'was' if held == 1 else 'were'} held because they haven't "
        "watched anything since."
    )


#: What a row's titles are called, one and many, by its ``media``.
_TITLE_NOUNS = {"movie": ("film", "films"), "show": ("show", "shows"), "both": ("title", "titles")}


def _list_titles(ctx: EngineContext, spec: RowSpec) -> seasons_mod.SeasonTitles | None:
    """The titles a seasonal or AI row builds from, as read tonight; None when they could not be read."""
    if spec.theme is not None:
        found = ctx.theme_titles.get(spec.theme.slug)
        return found.titles if found is not None else None
    return ctx.season_titles.get(spec.season.slug) if spec.season is not None else None


def _season_in_row_libraries(ctx: EngineContext, spec: RowSpec) -> set[tuple[int, MediaType]]:
    """Tonight's season's (or theme's) titles that this row's own libraries hold, of the kinds each library holds."""
    season = _list_titles(ctx, spec)
    held: set[tuple[int, MediaType]] = set()
    for section in target_sections(ctx.delivery_sections, spec) if season is not None else []:
        kind = section_kind(section)
        index = ctx.section_index.get(str(section.key), {})
        held |= {(tmdb_id, kind) for tmdb_id in season.ids.get(kind, frozenset()) if tmdb_id in index}
    return held


def _why_season_row_empty(
    ctx: EngineContext,
    spec: RowSpec,
    *,
    seen: set[tuple[int, MediaType]] | None = None,
    audience: str = "",
    several: bool = False,
) -> str | None:
    """Plain-English reason a seasonal row built nothing tonight, naming the season — for the same reason
    `_why_no_rows` exists: an empty row reported `ok` reads as a bug, and thin seasons (Mother's Day holds 2
    films on a 10,000-film server) make it routine (#137).

    Args:
        ctx: The run, for tonight's season titles and this row's libraries.
        spec: A seasonal row that ended with no picks.
        seen: A per-person row's: what this person has already watched (`zero_pct_exclusions`).
        audience: A shared row's: why its audience gave it nothing, completing "has been watched by …".
        several: This sentence is joined to another empty seasonal row's, so "this row" would not say which:
            the row is named by its season instead.

    Returns:
        The sentence, or None for a season that could not be read tonight, which is reported as that.
    """
    if (spec.season is None and spec.theme is None) or _list_titles(ctx, spec) is None:
        return None
    # An AI row (#138) reads the same way, from its theme: its empty night is not the rebuild schedule's doing.
    named = spec.theme if spec.theme is not None else spec.season
    season = f"{named.emoji or ''} {named.name}".strip()
    one, many = _TITLE_NOUNS.get(spec.media, _TITLE_NOUNS["both"])
    libraries = f"the {named.name} row's libraries" if several else "this row's libraries"
    held = _season_in_row_libraries(ctx, spec)
    if not held:
        return f"No {season} {many} are in {libraries}, so it had nothing to show tonight."
    if audience:
        return f"No {season} {one} in {libraries} {audience}, so it had nothing to show tonight."
    if seen is not None and held <= seen:
        return f"No {season} {many} are left for them. They've seen {f'all {len(held)}' if len(held) > 1 else 'it'}."
    return f"None of the {len(held)} {season} {many} in {libraries} could be picked for them tonight."


def _why_cold_skipped(user: UserProfile, cfg: EngineConfig, specs: list[RowSpec], removed: int) -> str:
    """Plain-English reason a cold-start user got no row, for the same reason `_why_no_rows` exists:
    a bare status word reads as a failure, and this one is a deliberate setting.

    Args:
        user: The person, for their history count.
        cfg: The run's config, for the threshold they fell short of.
        specs: The rows this run was going to build for them — not every row they are in.
        removed: How many COLLECTIONS this skip deleted — a delta measured across it, never a total,
            since the muted/retired sweep appends to the same diff earlier in the run. A row lives in
            one collection per library, so this counts copies, and it is 0 for a row that was left
            alone (unrenderable title, no ledger key) or that had nothing on Plex to begin with.
    """
    # Scoped to THIS run's rows, not "every row they're in": each row has its own cron, so a
    # scheduled run usually carries one, and their other rows build on their own schedules.
    one_row = len(specs) == 1
    removal = ""
    if removed:
        copies = "copy" if removed == 1 else "copies"
        was = "was" if removed == 1 else "were"
        removal = f", so {removed} {copies} of {'it' if one_row else 'them'} already on Plex {was} removed"
    return (
        f"Not enough watch history yet: {len(user.history)} of {cfg.min_history} titles. "
        f"The {'row' if one_row else f'{len(specs)} rows'} due in this run "
        f"{'is' if one_row else 'are'} not built until then{removal}. "
        f"{'It is' if one_row else 'They are'} built once this person has {cfg.min_history} watched titles."
    )


def _ledger_entries(ctx: EngineContext, user: UserProfile) -> Iterator[tuple[str, str, int]]:
    """(row slug, section key, ratingKey) for every collection the delivery ledger gives this user."""
    for (slug, row_slug, section_key), key in ctx.delivered_keys.items():
        if slug == user.slug:
            yield row_slug, section_key, key


def _ledger_keys(
    ctx: EngineContext, user: UserProfile, spec: RowSpec, *, claimed_this_run: set[tuple[str, int]] | None = None
) -> dict[str, int]:
    """{section key -> ratingKey} for THIS user's copy of THIS row, from the delivery ledger.

    The only handle on a `{top_seed}` row, whose title was different every run and so matches nothing
    computed from config. See `remove_row` for why identity is safe here. `claimed_this_run` drops what this
    run has already delivered to (`_claimed_this_run`).
    """
    skip = claimed_this_run or set()
    return {
        section_key: key
        for row_slug, section_key, key in _ledger_entries(ctx, user)
        if row_slug == spec.slug and (section_key, key) not in skip
    }


def _other_rows_keys(
    ctx: EngineContext, user: UserProfile, spec: RowSpec, *, claimed_this_run: set[tuple[str, int]] | None = None
) -> dict[str, frozenset[int]]:
    """{section key -> ratingKeys} of this user's OTHER rows: the delivery ledger's, and what this run has
    already written for them (`_claimed_this_run`), which the ledger does not hold yet.

    Delivery never writes, rebuilds or deletes one of these: two rows rendering one title in a library look
    like each other's collection.
    """
    keys: dict[str, set[int]] = {}
    for row_slug, section_key, key in _ledger_entries(ctx, user):
        if row_slug != spec.slug:
            keys.setdefault(section_key, set()).add(key)
    for section_key, key in claimed_this_run or ():
        keys.setdefault(section_key, set()).add(key)
    return {section_key: frozenset(found) for section_key, found in keys.items()}


def _own_titles_tonight(ctx: EngineContext, spec: RowSpec) -> frozenset[TitleKey]:
    """The theme's own titles as loaded tonight; empty when it names none, could not be read, or lost a collection.

    Empty means "judge by kind only": a collection missing tonight (Kometa churn) drops its members from the
    list, and a read we cannot vouch for never authorises a delete.
    """
    found = ctx.theme_titles.get(spec.theme.slug)
    return found.own if found is not None and found.own_complete else frozenset()


def _holds_any(ctx: EngineContext, section, titles: frozenset[TitleKey]) -> bool:
    index = ctx.section_index.get(str(section.key), {})
    # An empty index (an unmounted share, a library whose agent lost its ids) is a read we cannot vouch for.
    # Known gap, accepted: a library whose only own title is deleted or re-matched flips to "holds none".
    if not index:
        return True
    kind = section_kind(section)
    return any(media == kind and tmdb_id in index for media, tmdb_id in titles)


def _leave_uncovered_libraries(
    ctx: EngineContext,
    user: UserProfile,
    cfg: EngineConfig,
    spec: RowSpec,
    targets: list,
    report: UserRunReport,
) -> list:
    """The libraries an AI row still builds in, after removing its copy from those its theme dropped.

    A theme covers only the kinds of title the AI named, so a row that once filled a TV library can lose
    it. So can a library that holds none of the theme's own titles (its picks and collection members): a
    heist list would otherwise fill a Sports library from genre matches alone. Delivery skips a library
    with no picks, which would leave the old collection frozen with stale titles; the guarded
    ``remove_row`` takes it out, and only where the delivery ledger says this row wrote one.
    """
    own = _own_titles_tonight(ctx, spec)
    covered = [s for s in targets if section_kind(s) in spec.theme.media and (not own or _holds_any(ctx, s, own))]
    uncovered = [s for s in targets if s not in covered]
    ledger = _ledger_keys(ctx, user, spec)
    for section in uncovered:
        if str(section.key) not in ledger:
            continue
        removed_in = _remove_row_and_forget(ctx, user, cfg, spec, report, [section])
        if removed_in:
            logger.info(
                "{}{}: AI row '{}' left '{}' — its theme has no titles there",
                "[dry-run] " if cfg.dry_run else "",
                user.slug,
                spec.slug,
                getattr(section, "title", "") or section.key,
            )
    return covered


def _has_history_row(ctx: EngineContext, user: UserProfile, specs: list[RowSpec]) -> bool:
    """Whether an earlier run delivered this person one of the ``specs`` that are built from their history."""
    slugs = {spec.slug for spec in specs if not spec.ledger_row}
    return any(
        person == user.slug and row in slugs for person, row, _library in (*ctx.previous_picks, *ctx.delivered_keys)
    )


def _drop_cold_skipped_rows(
    ctx: EngineContext,
    user: UserProfile,
    cfg: EngineConfig,
    specs: list[RowSpec],
    report: UserRunReport,
) -> list[RowSpec]:
    """Drop the rows this cold-start user's config says not to build, removing any copy already on Plex.

    "Skip" has to mean GONE, not merely "not refreshed". Someone warm last month already has this row
    on their Home, and a history that thins out (or a failed Plex or plex.tv read) would otherwise strand it there
    for ever, going stale, with nothing that ever cleans it up — the row would outlive the taste it was
    built from. Removal only ever makes the server more private, so it is safe wherever it lands.

    Returns the rows that should still be built.
    """
    keep: list[RowSpec] = []
    for spec in specs:
        if spec.ledger_row:
            # A requests or watchlist row needs no history depth — it is built from what they asked for or
            # saved, not what they watched.
            keep.append(spec)
            continue
        if effective_cold_start(spec, cfg) != "skip":
            keep.append(spec)
            continue
        logger.info(
            "{}: row '{}' not built — {} watched titles, below the minimum of {}",
            user.username,
            spec.slug,
            len(user.history),
            cfg.min_history,
        )
        # Scans EVERY library, not the run's delivery sections, so a copy left in a library the row no
        # longer targets goes too.
        _remove_row_and_forget(ctx, user, cfg, spec, report, ctx.plex.sections())
    return keep


def _remove_row_and_forget(
    ctx: EngineContext,
    user: UserProfile,
    cfg: EngineConfig,
    spec: RowSpec,
    report: UserRunReport,
    sections: list,
) -> list[str]:
    """Remove this person's copy of one row from ``sections``: every per-person removal a run makes.

    Holds the write lock (a Plex mutation, and the collections-cache read and invalidation inside it, must be
    serialized when users run concurrently), finds the collection by title or by the delivery ledger's
    ratingKey, never takes a title another of their rows builds under (issue #121), audits the delete on the
    report and notes the ledger entries it made dead.

    The notes matter most on paths that REPEAT: a cold-skipped user is skipped again every night, so a key
    left behind is re-presented for as long as they stay cold, and Plex reuses ratingKeys.

    Returns:
        The section keys a collection was removed from.
    """
    if report.diff is None:
        report.diff = CollectionDiff()
    removed_in: list[str] = []
    try:
        with _timed_lock(ctx, report):
            # Filled in place (`removed_in`), so what was deleted is still read when a later library fails.
            remove_row(
                ctx.plex,
                user,
                cfg,
                spec,
                dry_run=cfg.dry_run,
                diff=report.diff,
                sections=sections,
                delivered_keys=_ledger_keys(ctx, user, spec),
                other_rows=_rows_as_seen_by(cfg, user),
                removed_in=removed_in,
            )
    finally:
        # Also when a later library fails: what was deleted is gone, and Plex reuses its ratingKey.
        report.removed_deliveries.extend({"row_slug": spec.slug, "library_key": key} for key in removed_in)
    return removed_in


def _remove_muted_and_retired(ctx: EngineContext, user: UserProfile, cfg: EngineConfig, report: UserRunReport) -> None:
    """Remove this user's rows that were muted or disabled since the last run.

    A row muted or switched off in the UI is gone from ``cfg.rows``, but its collection still sits on
    this person's Home (excluded from everyone else, so private — just not gone). Removing it makes
    "muted"/"disabled" mean *gone*. This runs before the "no active rows -> return" check so a user
    whose every row was switched off is still cleaned up, and only ever makes the server MORE private,
    so it happens regardless of whether the user has any row this time.
    """
    muted = [s for s in cfg.per_person_rows() if s.is_for(user.plex_account_id) and _is_muted(user, s)]
    retired = [s for s in cfg.retired_rows if not s.shared and s.is_for(user.plex_account_id)]
    for spec in (*muted, *retired):
        # EVERY library, not the run's (targeting-scoped) delivery_sections: a muted row whose library_keys
        # later dropped a library can still have a stale copy there. The ledger ratingKey is what reaches a
        # muted `{top_seed}` row, which cannot be title-matched. plex.sections() is cached, so this is cheap.
        _remove_row_and_forget(ctx, user, cfg, spec, report, ctx.plex.sections())


# A row's candidate pool, as `_gather_pool` and `_rank_pool` return it: (pool, in_library, ranked).
Pool = tuple[list[Candidate], list[Candidate], list[Candidate]]


@dataclass
class RowPolicy:
    """How ONE person's rows resolve their settings, and the candidate pools they share.

    Every ``effective_*`` method answers "what does THIS row use for this setting", resolving in the
    one direction the whole app resolves in: the person's per-row override, then the row's own
    value, then the run's default. ``pools_for`` memoises the expensive candidate gather, so rows
    that resolve to the same ``pool_key`` pay for it once.

    These were nested closures inside ``run_user``, over mutable locals — two of them mutated in
    place *so that a closure would observe the change*. That is now explicit state, and the ORDER
    still matters: ``load_watched_breakdown`` (both branches) fills ``watched_movies`` and
    ``watched_shows``, ``mark_finished_titles`` (both branches; a cold rewatch row reads it) fills
    ``watched_titles``,
    and both must run before the first ``pools_for`` call. ``pool_exclusions`` reads all three, and
    a pool built ahead of them would exclude nothing and hand the row titles it must not use.
    """

    ctx: EngineContext
    user: UserProfile
    cfg: EngineConfig
    # Every row being built for this person this run. Read by `pools_for` to decide whether a pool's
    # label needs its seed count to tell it apart from a sibling's.
    specs: list[RowSpec]
    library_index: dict[MediaType, dict[int, int]]
    report: UserRunReport
    # A watched item -> its tmdb_id, via ratingKey, across EVERY library (see `_rating_key_resolver`).
    resolve: Callable[[WatchedItem], int | None]

    # This person's watched breakdown: every watched movie, and each show's watched-vs-total episode
    # counts as Plex records them for this user, marks included (one WatchedItem per title, no
    # per-play accumulation). Filled for BOTH branches: non-cold pools read it to exclude finished
    # titles, and either branch's trace shows "watched N movies / M shows" — honest even for a thin
    # cold-start history.
    watched_movies: set[int] = field(default_factory=set)
    watched_shows: dict[int, tuple[int, int | None]] = field(default_factory=dict)
    # Shows Plex records as played with no episode watched now (`UserProfile.played_earlier`, #173).
    # Started, so a 0% or unstarted-only row leaves them out; never finished, so nothing else reads them.
    played_earlier: set[int] = field(default_factory=set)
    # The FINISHED (tmdb_id, media_type) titles derived from that breakdown: read by `pools_for` (a
    # 0% row hard-excludes them) and by the per-row watched cap (>0). Filled by `mark_finished_titles`,
    # on the cold path too.
    watched_titles: set[tuple[int, MediaType]] = field(default_factory=set)
    # Shows the OWNER started on Plex Discover while the server holds only their trailer, filled by
    # `mark_finished_titles`. Joins `started()` so a 0% or unstarted-only row leaves them out, and nothing else.
    discover_started: frozenset[tuple[int, MediaType]] = frozenset()

    # A candidate pool per DISTINCT effective source-set among this user's rows. Rows that share
    # sources (the common case — every row inheriting the global set) reuse one pool; a row that
    # picks its own sources gets its own. Keyed by `pool_key`, memoised across the user.
    pool_cache: dict[tuple, Pool] = field(default_factory=dict)
    # pool_key -> that pool's gather, before any row's limits. A limited row ranks its own cut of it
    # (`pool_cache` is keyed by `pool_slot`), so the expensive part is paid once per `pool_key`.
    gathers: dict[tuple, _Gathered] = field(default_factory=dict)
    # pool_key -> the `report.pool_costs` entry and trace entry recorded for that gather, which later rankings
    # of it join.
    gather_costs: dict[tuple, tuple[dict, dict | None]] = field(default_factory=dict)
    # pool_key -> that pool's `report.pool_costs` entry, so a later row hitting the SAME cached pool
    # (never re-gathered) can still append its slug to `entry["rows"]` — the only way a cache hit
    # attributes its row to the cost it shared rather than paid for.
    pool_rows: dict[tuple, dict] = field(default_factory=dict)
    pool_failures: dict[tuple, str] = field(default_factory=dict)  # pool key -> why every source for it failed
    # row slug -> what its sources are missing, for a row left as it is because none of them could be asked
    held_for_setup: dict[str, str] = field(default_factory=dict)
    # (row slug, library key) -> library title, for each library `library_groups` split off its row.
    split_libraries: dict[tuple[str, str], str] = field(default_factory=dict)
    # (row slug, library key) -> that split library's seed budget. Kept out of the spec's `max_seeds`, which
    # `row_recipe` reads: the share moves as the person watches, and must not read as a settings change.
    split_budgets: dict[tuple[str, str], int] = field(default_factory=dict)
    # (row slug, library key) -> the row a split library came from (`row_of`).
    split_parents: dict[tuple[str, str], RowSpec] = field(default_factory=dict)
    # (row slug, library key) for each split library of a type the row has no seed of (`borrows_row_watches`).
    split_borrowed: set[tuple[str, str]] = field(default_factory=set)
    seed_cache: dict[tuple, list] = field(default_factory=dict)
    # (wide, media, libraries, favourites, older) -> the taste text and the titles to search, for `taste_for`.
    taste_cache: dict[tuple, HistoryMix] = field(default_factory=dict)
    # Set by the first failed TMDB genre lookup for a rewatch row; every later title is then kept out
    # without asking (`_in_excluded_genre`).
    genres_unreadable: bool = False
    # ratingKey -> can this person see it (`visible`). Memoised across their rows: one read per title.
    visibility: dict[int, bool] = field(default_factory=dict)
    # Set by the first read that fails; the rest of this person's run then picks as it always did.
    visibility_unreadable: bool = False
    # Their server token, fetched once: for a managed account every fetch is a fresh plex.tv exchange.
    visibility_token: str | None = None

    @property
    def can_check_visibility(self) -> bool:
        """Whether `visible` can answer for this person at all (not the owner, a token source, no failure)."""
        return (
            self.user.user_type is not UserType.OWNER
            and self.ctx.token_for_user is not None
            and not self.visibility_unreadable
        )

    def visible(self, rating_keys: list[int]) -> set[int] | None:
        """Which of these library items this person's Plex restrictions let them see (#115).

        Read AS them (`PlexClient.visible_to`), so Plex applies its own rules — allow lists, excluded
        ratings, anything the owner set — and nothing here re-implements them. The owner sees
        everything and is never read.

        Returns None when it cannot be checked (no token, or the read failed): the row is then built as
        it always was. That costs a restricted person some picks Plex hides, never a leak — what Plex
        shows each account is still decided by Plex.
        """
        if not self.can_check_visibility:
            return None
        unknown = [k for k in dict.fromkeys(rating_keys) if k not in self.visibility]
        if unknown:
            token = self.visibility_token or self.ctx.token_for_user(self.user)
            self.visibility_token = token
            if not token:
                self.visibility_unreadable = True
                logger.warning(
                    "{}: no server token, so picks are not limited to what their Plex restrictions allow",
                    self.user.username,
                )
                return None
            try:
                seen = self.ctx.plex.visible_to(token, unknown)
            except Exception as e:
                self.visibility_unreadable = True
                logger.warning(
                    "{}: could not read what their Plex restrictions allow ({}) — picking as before",
                    self.user.username,
                    type(e).__name__,
                )
                return None
            self.visibility.update({k: k in seen for k in unknown})
        return {k for k in rating_keys if self.visibility.get(k)}

    @cached_property
    def ratings(self) -> RatingsPolicy:
        """What Plex ratings do to this person's seeds tonight — the verdict AND the reasons behind it.

        Decided ONCE over their whole history. Once, and over everything, is the load-bearing part.
        `seeds_for` hands `derive_seeds` a row's SLICE of history (narrowed by the row's media and
        libraries), and whether a person's ratings can be trusted at all is an account-level judgement
        that abstains on a small sample — so deciding it per row let a movies-only row and a TV-only
        row reach opposite verdicts about the same person, and the run trace (which reads the full
        history) disagree with both.
        """
        # Played-earlier shows (#173) included: a rating is the person's own whatever became of the
        # episodes, and the user page judges trust over every cached rating, so the two must agree.
        return ratings_policy([*self.user.history, *self.user.played_earlier], self.cfg.dislike_threshold)

    @property
    def disliked(self) -> set[tuple[int, MediaType]]:
        """Titles this person rated low in Plex — the seeds `ratings` says to drop."""
        return self.ratings.blocked

    def load_watched_breakdown(self) -> None:
        """Fill ``watched_movies``/``watched_shows``/``played_earlier`` from this person's watched record.

        Must run before any pool is built — `pool_exclusions` reads all three.
        """
        for item in [*self.user.history, *self.user.played_earlier]:
            tid = item.tmdb_id if item.tmdb_id is not None else self.resolve(item)
            if tid is None:
                continue
            if item.only_played_earlier:
                self.played_earlier.add(tid)
            elif item.media_type is MediaType.MOVIE:
                self.watched_movies.add(tid)
            else:
                # KEEP THE FURTHEST-WATCHED COPY, never simply the last one seen. A show held in two
                # Plex libraries arrives here as two items with the same tmdb_id, and history is
                # newest-first, so a plain assignment let the OLDER copy overwrite the newer: someone
                # who finished all 28 episodes in one library but sampled three in another landed in
                # the engine as 3 of 28, stayed under the finished bar, and got recommended a show
                # they had finished (issue #111). Movies are unaffected — that side is a set.
                progress = item.viewed_leaf_count or item.watch_count
                seen = self.watched_shows.get(tid, (-1, None))[0]
                if progress > seen:
                    self.watched_shows[tid] = (progress, item.leaf_count)

    def mark_finished_titles(self) -> None:
        """Derive the finished-title set from the breakdown, once. Must run before any pool is built."""
        self.watched_titles |= watched_titles(self.watched_movies, self.watched_shows)
        if (discover := self.owner_discover()) is not None and discover.checked:
            # Kept apart from `watched_movies`/`watched_shows`: a Discover play is not history, so it
            # must seed nothing and count toward no rewatch or hit rate. It only keeps a title out.
            self.watched_titles |= watched_titles(set(discover.movies), discover.shows)
            self.discover_started = frozenset(started_shows(discover.shows))
            self.report.trace["discover_watched"] = {
                "checked": discover.checked,
                "answered": discover.answered,
                "matched": discover.matched,
                "watched": len(discover.movies) + len(discover.shows),
            }

    def owner_discover(self) -> DiscoverWatched | None:
        """The owner's Discover watch state, or None for anyone else: Discover answers for the owner's token only."""
        return self.ctx.discover_watched if self.user.user_type is UserType.OWNER else None

    def effective_watched_pct(self, spec: RowSpec) -> float:
        return spec.watched_pct if spec.watched_pct is not None else self.cfg.watched_pct

    def excludes_watched(self, spec: RowSpec) -> bool:
        """Whether this row's POOL drops watched titles outright (rather than capping at delivery).

        True for a REWATCH row too, whatever its percentage. Its finished titles come from history
        (`_rewatch_candidates`), not from this pool, so all the pool still has to supply is the unseen
        top-up — exactly what a 0% row's pool holds. Keeping watched titles here would cost a gather of its
        own for almost nothing (the search rarely names a finished title), and the None sentinel would
        exclude the row's seeds, its most-watched titles.
        """
        return self.effective_watched_pct(spec) == 0 or spec.rewatch

    def zero_pct_exclusions(self) -> set[tuple[int, MediaType]]:
        """What a 0% row must not contain: anything this person has TOUCHED, not merely finished.

        The slider says "already-watched titles: 0%", and Plex's own watched filter returns a show from
        its first episode, so at 0% started IS watched: otherwise a show they are two episodes into is
        recommended straight back. `watched_titles` serves the >0 cap, where "finished" has to mean
        something definite for `floor(k * pct)` to be meaningful.

        A UNION rather than a swap: `started_shows` needs ``viewed > 0``, while `watched_titles`
        also counts a show whose episode total Plex could not report at all. Dropping the latter would
        quietly re-admit those.
        """
        return self.watched_titles | self.started()

    def started(self) -> set[tuple[int, MediaType]]:
        """Shows this person has started: an episode watched now, or plays Plex still records (#173)."""
        return (
            started_shows(self.watched_shows)
            | {(tid, MediaType.SHOW) for tid in self.played_earlier}
            | self.discover_started
        )

    def pool_exclusions(self, spec: RowSpec) -> set[tuple[int, MediaType]] | None:
        """Titles this row's pool must not contain, or None when this row has no exclusion rule.

        The None sentinel is NOT "nothing to exclude" — `_gather_pool` reads it as "this caller
        didn't compute a watched breakdown, so fall back to excluding the seeds". An EMPTY SET is the
        meaningful other thing: "I did compute it, and there is nothing finished." So a row with a rule
        returns its set even when empty, and only a row with no rule at all returns None. Collapsing
        the two (`return excluded or None`) quietly changed every 0% row belonging to someone with no
        finished titles — a TV-only viewer part-way through everything — from excluding nothing to
        excluding their seeds.
        """
        rule = False
        excluded: set[tuple[int, MediaType]] = set()
        if self.excludes_watched(spec):
            excluded |= self.zero_pct_exclusions()
            rule = True
        # `and spec.media != "movie"` mirrors `pool_key` EXACTLY. `started_shows` only ever yields
        # SHOW keys, so on a movies row this contributes nothing — but setting `rule` anyway returned
        # an empty SET where an identical sibling row returns None, and `_gather_pool` reads None
        # as "exclude the seeds" and a set as "exclude exactly this". Same key, two different pools:
        # whichever row computed first would win, and the other could be handed back its own seeds.
        # Today the API refuses that combination, but a guard in another module is not what should be
        # keeping this correct.
        if spec.unstarted_only and spec.media != "movie":
            excluded |= self.started()
            rule = True
        return excluded if rule else None

    @cached_property
    def last_watch_at(self) -> datetime | None:
        """The most recent thing this person watched, or None if they have watched nothing.

        The whole signal behind the idle hold, and it costs no extra reads: `user.history` is already
        loaded for every user on every run. Per person rather than per row — the answer is a fact
        about them, identical across all their rows.

        `watched_at` is Plex's own `lastViewedAt`. A title Plex dates not at all arrives as the 1970
        epoch (`plex_pms` substitutes it, and `watch_cache` carries it through), so it never wins this
        `max()` and can never read as recent activity.

        Both directions of being wrong matter, and they cost differently. Reading too NEW costs one
        unnecessary rebuild. Reading too OLD — a watch a read missed (#108), or a library that failed to read
        for this person — holds a row that should have rebuilt, for up to the ceiling. That is the direction
        to worry about, and the ceiling is what bounds it.
        """
        return max((w.watched_at for w in self.user.history if w.watched_at), default=None)

    def effective_refresh_days(self, spec: RowSpec) -> int:
        """`effective_refresh_days` for this person's title of the row."""
        return effective_refresh_days(spec, resolve_row_template(spec, self.user, self.cfg), self.cfg)

    def effective_recency(self, spec: RowSpec) -> float:
        """How much this row weights a title's release date. Row's own value, else the global.

        Delegates to the module-level helper rather than re-inlining the expression.

        No forcing clause (unlike ``effective_refresh_days``): every row is free to hold any value,
        including an explicit 0.0 on a server whose global is high — that is how one person gets a
        "New & Notable" row and a "Hidden Gems" row at the same time.
        """
        return effective_recency(spec, self.cfg)

    def effective_recent_count(self, spec: RowSpec) -> int:
        # This person's per-row override wins, then the row's own setting, then the global default —
        # the same user -> row -> global direction the row size resolves in. pool_key already folds
        # this value in for web rows, so two of this person's rows that differ in it don't share a pool.
        override = self.user.row_overrides.get(spec.slug)
        if override and override.recent_count is not None:
            return override.recent_count
        return effective_recent_count(spec, self.cfg)

    def effective_favourite_count(self, spec: RowSpec) -> int:
        """Long-time favourites this row searches: this person's override, then the row's, then the run's."""
        override = self.user.row_overrides.get(spec.slug)
        if override and override.favourite_count is not None:
            return override.favourite_count
        return effective_favourite_count(spec, self.cfg)

    def effective_older_count(self, spec: RowSpec) -> int:
        """Older watches this row searches: this person's override, then the row's, then the run's."""
        override = self.user.row_overrides.get(spec.slug)
        if override and override.older_count is not None:
            return override.older_count
        return effective_older_count(spec, self.cfg)

    def season_titles(self, spec: RowSpec) -> seasons_mod.SeasonTitles | None:
        """This row's season as read tonight; None for a row that is not seasonal, or whose list
        could not be read (``ctx.season_failures`` says why). An AI row's theme is read the same way, so it
        answers here too (``ctx.theme_failures``)."""
        return _list_titles(self.ctx, spec)

    def effective_sources(self, spec: RowSpec) -> tuple[str, ...]:
        # Sorted so two rows with the same sources in a different order share ONE pool (gather is
        # set-based) — otherwise they'd each rebuild it, re-hitting rate-limited/LLM sources and, for
        # the non-deterministic llm_* sources, possibly diverging despite identical configuration.
        return effective_row_sources(spec, self.cfg.candidate_sources)

    def effective_guidance(self, spec: RowSpec) -> Guidance:
        """This row's AI web search guidance; built-in when the row does not use AI web search (#138).

        The provider's own search is also asked for the release years the row's Recent releases leans to. An
        external backend's prompts name none, so there the setting splits no search."""
        if "llm_web" not in self.effective_sources(spec):
            return BUILTIN
        native = self.cfg.web_search_provider not in candidates_mod.EXTERNAL_SEARCH_MODES
        recency = self.effective_recency(spec) if native else None
        return resolve_guidance(spec.ai_instructions, self.cfg.web_instructions, recency=recency)

    def seeds_for(self, spec: RowSpec) -> list:
        """This row's seeds, from the watches its own libraries hold. Memoised per (media,
        libraries, max_seeds) so rows that target the same thing derive them once.

        max_seeds is part of the key rather than a slice of a shared list because `derive_seeds`
        balances across media types (each present type keeps >= a third of the budget), so a
        5-seed list is not the first 5 of a 30-seed one.

        A CYCLING row keys on its window and its own cycle offset too. The offset folds in the row
        slug, so two cycling rows that match on everything else still derive separately — without it
        they would share one entry and land on the same watch, which is the opposite of what someone
        turning this on asked for. A non-cycling row keys exactly as it always did (window 1, offset
        0), so the common case still shares one derivation across rows."""
        if self.borrows_row_watches(spec):
            return self.seeds_for(self.row_of(spec))
        window = effective_seed_window(spec)
        offset = seed_cycle_offset(spec.slug, self.user.slug, self.ctx.run_day) if window > 1 else 0
        key = (
            spec.media,
            tuple(sorted(str(k) for k in spec.library_keys)),
            self.seed_budget(spec),
            window,
            offset,
        )
        if key not in self.seed_cache:
            relevant = _history_for_row(self.ctx, self.user.history, spec)
            self.seed_cache[key] = derive_seeds(
                relevant,
                self.resolve,
                max_seeds=self.seed_budget(spec),
                blocked=self.user.blocked_seeds,
                window=window,
                cycle_offset=offset,
                # Per-person rows only: a shared row derives no seeds.
                # Decided once over the whole history, NOT from this row's slice — see `disliked`.
                disliked=self.disliked,
                now=_run_now(self.ctx),
            )
        return self.seed_cache[key]

    def uses_wide_taste(self, spec: RowSpec) -> bool:
        """Whether this row's AI web search is told the person's whole viewing profile (#152).

        When it searches favourites or older watches. Not for a row seeded from a single title ("because you
        watched X"): it is about that one title, and a profile would drown it.
        """
        return wide_taste_applies(
            spec,
            favourite_count=self.effective_favourite_count(spec),
            older_count=self.effective_older_count(spec),
            default_sources=self.cfg.candidate_sources,
            default_max_seeds=self.cfg.max_seeds,
        )

    def taste_for(self, spec: RowSpec) -> HistoryMix:
        """What this row's AI web search is told of the person's history, and the titles to look up beyond the recent.

        A wide profile when `uses_wide_taste`; otherwise, for any other row with AI web search, the recent
        titles from this row's libraries minus their "Don't seed" and disliked ones, so the pick prompt
        matches the row's seeds. No prompt and no seeds for a row without AI web search.

        Built from the watches this row's libraries hold (as its seeds are), over the person's whole-history
        ratings verdict. Memoised per (mode, media, libraries, counts), the only things it depends on. The
        older sample rotates by the week, so one run's rows agree and next week's differ.
        """
        if self.borrows_row_watches(spec):
            return self.taste_for(self.row_of(spec))
        wide = self.uses_wide_taste(spec)
        if not wide and "llm_web" not in self.effective_sources(spec):
            return HistoryMix(None, [], [])
        favourites = self.effective_favourite_count(spec) if wide else 0
        older = self.effective_older_count(spec) if wide else 0
        # The recent group is the row's seeds, which a cycling row picks for itself, so they key the memo too.
        searched = (
            frozenset((s.tmdb_id, s.media_type) for s in self.seeds_for(spec)[: self.effective_recent_count(spec)])
            if wide
            else frozenset()
        )
        key = (wide, spec.media, tuple(sorted(str(k) for k in spec.library_keys)), favourites, older, searched)
        if key not in self.taste_cache:
            history = _history_for_row(self.ctx, self.user.history, spec)
            if wide:
                recent_weights = [s.weight for s in self.seeds_for(spec)[: self.effective_recent_count(spec)]]
                self.taste_cache[key] = history_mix(
                    history,
                    blocked=self.user.blocked_seeds,
                    ratings=self.ratings,
                    resolve=self.resolve,
                    favourites=favourites,
                    older=older,
                    now=_run_now(self.ctx),
                    lookback_years=self.cfg.older_lookback_years,
                    searched=searched,
                    seed_weight=median(recent_weights) if recent_weights else 1.0,
                )
            else:
                prompt = recent_taste(history, blocked=self.user.blocked_seeds, ratings=self.ratings)
                self.taste_cache[key] = HistoryMix(prompt, [], [])
        return self.taste_cache[key]

    def gathered_specs(self) -> list[RowSpec]:
        """The rows built from a candidate pool — every row of theirs except a requests or watchlist row,
        which are built from a ledger and must never cost a seed derivation or a TMDB/LLM gather."""
        return [spec for spec in self.specs if not spec.ledger_row]

    def pool_key(self, spec: RowSpec) -> tuple:
        # Sources alone is not enough. A row's media and its libraries both change which candidates
        # survive — and both now narrow the pool BEFORE the pre-rank truncation, so two rows that
        # differ in either must not share a pool. Rows that differ in none of the three (the common
        # case: everything inheriting the defaults) still share exactly one.
        return (
            self.effective_sources(spec),
            spec.media,
            tuple(sorted(str(k) for k in spec.library_keys)),
            # Only whether the pool hard-excludes watched titles changes the CANDIDATES: a 0% row
            # drops them from the pool; any >0 row keeps them and caps at delivery. Two >0 rows (20%
            # and 50%) share one pool and differ only in their cap, so they must not key apart.
            # A rewatch row takes its finished titles from history and wants only unseen ones from the
            # pool, so it keys with the 0% rows at any percentage — hence `excludes_watched`, not the
            # raw percentage.
            self.excludes_watched(spec),
            # An "unstarted shows only" row removes every started series from the POOL, so it cannot
            # share one with a row that keeps them — it would be handed candidates it must not use.
            #
            # Three ways this contributes nothing, and keying on it anyway costs a whole extra
            # TMDB/LLM gather per person per night:
            #   * a movies-only row — `started_shows` yields only SHOW keys, which can never match
            #     anything in that pool;
            #   * a 0% row — `zero_pct_exclusions` already unions the started shows in, so
            #     the two rows' exclusion sets are byte-identical. Without this term a default 0% row
            #     and a 0% + unstarted_only row (the commonest pairing, now that the toggle is
            #     reachable on "films and shows" rows) each paid for their own gather for no
            #     difference in candidates.
            #   * a >0% row — `excludes_watched` is false there, so the sets differ and the key must
            #     still split; that is why the check is `excludes_watched`, not `pct == 0`.
            # Over-eager separation is only ever a cost, never a leak — but it is a real cost.
            spec.unstarted_only and spec.media != "movie" and not self.excludes_watched(spec),
            # recent_count changes how many titles the WEB-SEARCH source searches, so its candidates
            # differ — but only for rows that actually use llm_web. Key on it only then, so two non-web
            # rows differing solely in recent_count still share one pool (no wasted TMDB/curate gather).
            self.effective_recent_count(spec) if "llm_web" in self.effective_sources(spec) else 0,
            # The SEEDS themselves, because max_seeds changes what every source searches from — not
            # just the web one. Keyed on the resulting seed list rather than the budget so two rows
            # whose different budgets yield the same seeds (a thin history: 12 watches, budgets of 20
            # and 30) still share one pool instead of paying for two gathers. seeds_for is memoised,
            # so asking for them here costs nothing. Order counts, not just membership: it feeds the
            # web-search slice and the trace sample, so two orderings of one set split the pool —
            # a wasted gather at worst, never a wrong share.
            tuple((seed.tmdb_id, seed.media_type) for seed in self.seeds_for(spec)),
            # A seasonal row's pool is its season's titles and nothing else, so it shares a gather with no
            # other kind of row — nor with a row following a different season.
            spec.season.slug if spec.season is not None else "",
            # Rows with different AI instructions must not share an AI web search (#138); "" otherwise,
            # which every row without instructions shares, so no pool splits on it.
            self.effective_guidance(spec).fingerprint(),
            # An AI row's pool is its theme's titles, so two themes — or one theme's contents before and after
            # an edit — never share a gather (#138). Nothing is added for any other row, so no key changes.
            *((spec.theme.slug, theme_content_hash(spec.theme)) if spec.theme is not None else ()),
            # A wide taste profile (and the favourites searched) changes what the AI is shown (#152). Added
            # only for a row that gets one, so every other row's key is what it always was.
            *(
                ("wide_taste", self.effective_favourite_count(spec), self.effective_older_count(spec))
                if self.uses_wide_taste(spec)
                else ()
            ),
        )

    def pool_slot(self, spec: RowSpec) -> tuple:
        """Which ranked pool this row reads: its gather (``pool_key``) plus its limits (#138) and its
        release-date weight.

        Neither is in ``pool_key``: they change only what is kept of the gather's finds, so rows that differ
        only in them share one gather and each ranks its own cut of it. The weight has to apply to the
        cut itself: re-ordering another weight's cut would cap the setting at whatever survived it.
        """
        return (self.pool_key(spec), spec.limits().fingerprint(), self.effective_recency(spec))

    def library_groups(self, spec: RowSpec, targets: list) -> list[tuple[RowSpec, list]]:
        """How this row is picked: each spec it is picked from, with the libraries that spec fills.

        A Plex collection lives in one library, so each library's copy of a row is its own row and is built from
        that library: its watches and its own pre-rank cut (issue #162). Picked as one, two show libraries
        shared the row's seeds and one cut per MEDIA type, so the library holding the fresher watches took every
        place: TV Shows got no candidates and carried last night's row forward (under an old watch's name, on a
        `{top_seed}` row, while Anime was named after a show in TV Shows). So each library that shares its media
        type with another of the row's libraries is split off. It seeds from its own watches (from all of them
        when it holds none, as `_history_for_row` does for any row) and gets its own gather and cut.

        Its seed budget (`seed_budget`) is its media type's share of the row's, so a movies-and-TV row set to
        one film and one show still follows one watch in each library. A library alone in its type stays with
        the row: films seed films and shows seed shows, so it is already built from its own watches and its own
        cut, and splitting it would only pay for a second gather (a second AI web search, on a row using one).
        A type the row has no seed of (no watches of it, all of them "Don't seed" or disliked, or the other type
        on a one-watch row) is split too, since its libraries would still share one cut, but each searches with
        the row's own seeds and taste (`borrows_row_watches`): it has none of its own to follow. An AI row is
        left whole: its libraries are what its theme covers, not its seeds.
        """
        if spec.theme is not None:
            return [(spec, targets)]
        libraries_of = Counter(section_kind(section) for section in targets)
        split = [s for s in targets if libraries_of[section_kind(s)] > 1]
        if not split:
            return [(spec, targets)]
        share = Counter(seed.media_type for seed in self.seeds_for(spec))
        rest = [s for s in targets if s not in split]
        groups: list[tuple[RowSpec, list]] = [(spec, rest)] if rest else []
        for s in split:
            key, kind = (spec.slug, str(s.key)), section_kind(s)
            self.split_libraries[key] = getattr(s, "title", "") or str(s.key)
            self.split_parents[key] = spec
            if share[kind]:
                self.split_budgets[key] = share[kind]
                # Its own media type too: a library holds one type, so a library holding none of their watches
                # falls back to their watches of THAT type, not to the shows a movies-and-TV row also covers.
                groups.append((replace(spec, library_keys=[key[1]], media=kind.value), [s]))
            else:
                self.split_borrowed.add(key)
                groups.append((replace(spec, library_keys=[key[1]]), [s]))
        return groups

    def borrows_row_watches(self, spec: RowSpec) -> bool:
        """Whether ``spec`` is a split library of a type its row has no seed of (`library_groups`). It searches
        with the row's seeds and taste, exactly as it did picked with the row; only its cut is its own."""
        return len(spec.library_keys) == 1 and (spec.slug, spec.library_keys[0]) in self.split_borrowed

    def row_of(self, spec: RowSpec) -> RowSpec:
        """The row as the owner configured it: a split library's parent (`library_groups`), else ``spec`` itself."""
        if len(spec.library_keys) == 1:
            return self.split_parents.get((spec.slug, spec.library_keys[0]), spec)
        return spec

    def seed_budget(self, spec: RowSpec) -> int:
        """How many watches seed this spec: a split library's share (`library_groups`), else the row's budget."""
        if len(spec.library_keys) == 1:
            budget = self.split_budgets.get((spec.slug, spec.library_keys[0]))
            if budget is not None:
                return budget
        return effective_max_seeds(spec, self.cfg.max_seeds)

    def pools_for(self, spec: RowSpec) -> Pool | None:
        """This row's pool, or None when every source it uses is down.

        Per ROW, not per user: a row pinned to a single source (a Trakt-only row while Trakt 502s)
        must not take the person's other rows down with it — those rows have working sources and a
        row they can still fill.
        """
        # A split library with no seed of its own searches exactly as its row does (`borrows_row_watches`), so it
        # ranks the row's gather, narrowed to its library, rather than paying for the same AI web search again.
        gather_spec = self.row_of(spec) if self.borrows_row_watches(spec) else spec
        gather_key = self.pool_key(gather_spec)
        key = self.pool_slot(spec)
        if gather_key in self.pool_failures or key in self.pool_failures:
            return None
        if key not in self.pool_cache:
            gather_started = time.monotonic()
            guidance = self.effective_guidance(spec)
            limits = spec.limits()
            mix = self.taste_for(spec)
            taste = mix.taste
            gathering = gather_key not in self.gathers
            try:
                if gathering:
                    season = None
                    if spec.season is not None or spec.theme is not None:
                        season = self.season_titles(spec)
                        if season is None:
                            # The season's list could not be read tonight. Failing the pool keeps the row as
                            # it is, exactly like a row whose every source is down; its siblings still build.
                            raise candidates_mod.NoWorkingSource(_unreadable_season(self.ctx, spec))
                    self.gathers[gather_key] = _gather_pool(
                        self.ctx,
                        self.seeds_for(spec),
                        row_library_index(self.ctx, gather_spec, self.library_index),
                        excluded_genres=self.user.excluded_genres,
                        profile=self.user,
                        sources=list(gather_key[0]),
                        recent_count=self.effective_recent_count(spec),
                        media=spec.media,
                        # See `pool_exclusions` for the full rules (0% vs >0, rewatch, unstarted-only) and
                        # for what the None sentinel means here.
                        watched_exclusions=self.pool_exclusions(spec),
                        visible=self.visible,
                        season=season,
                        season_source="theme" if spec.theme is not None else "season",
                        guidance=guidance,
                        taste=taste,
                        favourite_seeds=mix.favourite_seeds,
                        favourite_count=self.effective_favourite_count(spec) if taste is not None and taste.wide else 0,
                        older_seeds=mix.older_seeds,
                        older_count=self.effective_older_count(spec) if taste is not None and taste.wide else 0,
                    )
            except candidates_mod.NoWorkingSource as e:
                self.pool_failures[gather_key] = describe_error(e)
                self.report.failed_sources |= e.sources
                logger.warning(
                    "{}: row '{}' has no working candidate source ({})", self.user.username, spec.slug, redact(str(e))
                )
                return None
            except Exception as e:
                self.pool_failures[gather_key] = describe_error(e)
                self._log_row_failure(spec, e)
                return None
            shared = gathered = self.gathers[gather_key]
            # A rewatch row is built from what they finished, so it needs no source.
            if shared.stats.nothing_to_ask and not spec.rewatch:
                self._hold_for_setup(spec, gather_key, shared)
                return None
            # Taken from the gather itself, not a narrowed copy, so the gather is still billed once.
            ranking_stats = shared.stats_for_ranking()
            if gather_spec is not spec:
                gathered = shared.within(row_library_index(self.ctx, spec, self.library_index))
            try:
                self.pool_cache[key], gather_stats = _rank_pool(
                    self.ctx,
                    gathered,
                    self.seeds_for(spec),
                    media=spec.media,
                    recency=self.effective_recency(spec),
                    limits=limits,
                    gather_stats=ranking_stats,
                    who=f"{self.user.username}/{spec.slug}",
                    named=_named_titles(spec),
                )
            except Exception as e:
                if ranking_stats is shared.stats:
                    # Nothing recorded the gather's cost, so the next row ranking it must.
                    shared.paid = False
                self.pool_failures[key] = describe_error(e)
                self._log_row_failure(spec, e)
                return None
            # Once per pool computation (this cache miss) — the gather's AI cost belongs to this user.
            # Label the pool by its media + sources, and by its seed count when this person's rows
            # differ there: two rows sharing media and sources but not their seed budget are two real
            # gathers that would otherwise record under one identical name, leaving the trace unable to
            # say which is which. This names them in the RECORD; the trace page currently merges a
            # library's gathers into one source list and never renders the label, so nothing changes on
            # screen until that page grows a per-row axis. The media prefix must stay first —
            # `poolCoversMedia` splits on " · " to decide which library a gather belongs to.
            seed_n = len(self.seeds_for(spec))
            pool_label = f"{spec.media} · {', '.join(gather_key[0])}"
            if any(len(self.seeds_for(other)) != seed_n for other in self.gathered_specs()):
                pool_label += f" · {seed_n} seed{'' if seed_n == 1 else 's'}"
            # Named from the gather's spec: a search two libraries share is named after neither.
            if len(gather_spec.library_keys) == 1 and (spec.slug, gather_spec.library_keys[0]) in self.split_libraries:
                # Two libraries of one type split off a row gather separately, under otherwise identical labels.
                pool_label += f" · {self.split_libraries[(spec.slug, gather_spec.library_keys[0])]}"
            if not guidance.is_builtin:
                pool_label += " · own AI instructions"
            if limits.active:
                pool_label += _LIMITED_LABEL
            if gather_key in self.gather_costs:
                # A ranking of a gather another row already paid for and traced: it adds no cost, and a second
                # copy of the queries would show every one twice. Its fates fold into the filed entry, which
                # then no longer describes a limited pool alone.
                entry, traced = self.gather_costs[gather_key]
                if traced is not None:
                    _fold_fates(traced, gather_stats.trace)
                if not limits.active:
                    entry["label"] = entry["label"].removesuffix(_LIMITED_LABEL)
                    if traced is not None:
                        traced["pool"] = entry["label"]
                self.pool_rows[key] = entry
            else:
                traced = _record_gather(
                    self.report,
                    gather_stats,
                    pool_label=pool_label,
                    duration_s=time.monotonic() - gather_started,
                )
                self.pool_rows[key] = self.report.pool_costs[-1]
                self.gather_costs[gather_key] = (self.pool_rows[key], traced)
        # Hit or miss: a cache hit is the case that proves this row SHARED an existing gather.
        entry = self.pool_rows.get(key)
        if entry is not None and spec.slug not in entry["rows"]:
            entry["rows"].append(spec.slug)
        return self.pool_cache[key]

    def _log_row_failure(self, spec: RowSpec, error: Exception) -> None:
        """A fault that is not a source being down, so it keeps its traceback. Call from an ``except`` block."""
        logger.exception("{}: row '{}' could not be built ({})", self.user.username, spec.slug, redact(str(error)))

    def _hold_for_setup(self, spec: RowSpec, gather_key: tuple, gathered: _Gathered) -> None:
        """Leave this row as it is, and put the gather that names its unusable sources on the run."""
        self.held_for_setup[spec.slug] = gathered.stats.nothing_to_ask
        if gather_key not in self.gather_costs:
            traced = _record_gather(
                self.report, gathered.stats_for_ranking(), pool_label=f"{spec.media} · {', '.join(gather_key[0])}"
            )
            self.gather_costs[gather_key] = (self.report.pool_costs[-1], traced)
        entry = self.gather_costs[gather_key][0]
        if spec.slug not in entry["rows"]:
            entry["rows"].append(spec.slug)


class NothingToBuildFrom(RuntimeError):
    """Every row this person has due tonight has no working source. A failed person — but not one this run
    owes nothing: an out-of-season row of theirs still has to come off their Home."""


def _row_log_name(spec: RowSpec) -> str:
    """The row's name as the run log shows it: its template with the season or theme filled in."""
    return fill_theme(fill_season(spec.name_template, spec.season), spec.theme) or spec.slug


def _named_titles(spec: RowSpec) -> frozenset[TitleKey]:
    """The titles an AI row's theme names (the AI's or the owner's picks): they lead the row. Empty otherwise."""
    return frozenset((pick.media, pick.tmdb_id) for pick in spec.theme.picks) if spec.theme is not None else frozenset()


def _theme_reason_args(ctx: EngineContext, spec: RowSpec) -> dict:
    """The keywords `picker.build_picks` takes to word an AI row's picks; empty for any other row."""
    if spec.theme is None:
        return {}
    found = ctx.theme_titles.get(spec.theme.slug)
    return {
        "theme_name": spec.theme.name,
        "theme_reasons": found.reasons if found is not None else {},
        "theme_named": _named_titles(spec),
    }


def _unreadable_season(ctx: EngineContext, spec: RowSpec) -> str:
    """Why a seasonal or AI row has nothing to build from tonight, in the words both build paths report."""
    if spec.theme is not None:
        why = ctx.theme_failures.get(spec.theme.slug, "it was not loaded")
        return f"the {spec.theme.name} theme could not be read ({why})"
    why = ctx.season_failures.get(spec.season.slug, "it was not loaded")
    return f"the {spec.season.name} list could not be read ({why})"


def _cold_start(
    policy: RowPolicy,
    library_of_watch: Callable[[WatchedItem], str],
    library_of_seed: Callable[[object], str],
) -> None:
    """Set up a person whose history is too thin to seed from: finished titles for rewatch rows, the
    status, and the history stage of their trace. Each row then builds its own cold picks per library."""
    ctx, user, report = policy.ctx, policy.user, policy.report
    specs = policy.gathered_specs()
    # The rule `_warm_start` applies: a season list that could not be read is a row whose every source is
    # down, and a person whose EVERY row is down is a failed user, not a quiet cold start.
    unreadable = [
        spec
        for spec in specs
        if (spec.season is not None or spec.theme is not None) and policy.season_titles(spec) is None
    ]
    if unreadable and len(unreadable) == len(specs):
        raise NothingToBuildFrom("; ".join(sorted(_unreadable_season(ctx, spec) for spec in unreadable)))
    # A rewatch row is still built from what they finished, however little that is.
    policy.mark_finished_titles()
    report.status = "cold_start"
    # File the trace even though no TMDB/Trakt search ran: their (thin) watches as the first stage —
    # NO seeds, because nothing was searched from them (the point of cold start). The cold_start search
    # stage follows once the rows are built.
    _record_history_trace(
        report,
        user.history,
        policy.specs,
        lambda _spec: [],
        policy.watched_movies,
        policy.watched_shows,
        library_of_watch=library_of_watch,
        library_of_seed=library_of_seed,
        ratings=policy.ratings,
    )
    emit(ctx, user.slug, "candidates", {"history": len(user.history), "seeds": 0})


def _warm_start(
    policy: RowPolicy,
    demand: requests_mod.RowDemand | None,
    library_of_watch: Callable[[WatchedItem], str],
    library_of_seed: Callable[[object], str],
) -> None:
    """Derive this person's seeds, build every row's candidate pool up front, and record what came
    back: the trace, the run counts, and (when requests are on) the titles no library holds.

    Raises when EVERY row's sources are down — that is a failed user, not a quiet "ok".
    """
    ctx, user, report = policy.ctx, policy.user, policy.report
    # Each library a row is split into is picked from its own spec (`library_groups`).
    specs = [
        library_spec
        for spec in policy.gathered_specs()
        for library_spec, _ in policy.library_groups(spec, target_sections(ctx.delivery_sections, spec))
    ]
    # Every watch that seeds one of tonight's rows, so the number means "how much of their history fed
    # tonight's rows" rather than one arbitrary row's slice.
    report.counts.seeds = len(_seeds_fed(specs, policy.seeds_for))
    # The finished-title set, derived once: read by pools_for (0% hard-exclude) and the per-row
    # watched cap (>0). Must land BEFORE the first pool is built.
    policy.mark_finished_titles()
    _record_history_trace(
        report,
        user.history,
        specs,
        policy.seeds_for,
        policy.watched_movies,
        policy.watched_shows,
        library_of_watch=library_of_watch,
        library_of_seed=library_of_seed,
        ratings=policy.ratings,
        run_at=ctx.run_at,
        resolve_tmdb_id=policy.resolve,
    )
    emit(ctx, user.slug, "candidates", {"history": len(user.history), "seeds": report.counts.seeds})
    for spec in specs:  # build every row's pool up front so counts and demand see them all
        policy.pools_for(spec)
    # Only if EVERY row's sources are down do we know nothing about this person: that's a failed
    # user, not a quiet "ok" that leaves yesterday's rows in place. One dead row among several
    # is just that one row.
    if policy.pool_failures and not policy.pool_cache:
        raise NothingToBuildFrom("; ".join(sorted(policy.pool_failures.values())))
    # Counts are the distinct union across pools (a title in two rows' pools is one candidate).
    pools = policy.pool_cache.values()
    report.counts.candidates = len({(c.tmdb_id, c.media_type) for p in pools for c in p[0]})
    report.counts.in_library = len({(c.tmdb_id, c.media_type) for p in pools for c in p[1]})
    if demand is not None:
        _record_demand(policy, demand)
    report.status = "ok"


def requestable_in_enabled_libraries(
    missing: list[Candidate], group_sections: list, row_targets: list, skipped: frozenset[str]
) -> list[Candidate]:
    """The missing titles a row may still ask for once the owner has turned some of its libraries off (#169).

    ``group_sections`` are the libraries of the one group that surfaced ``missing``; ``row_targets`` are all
    the row's. For a title of media type T:

    - The group holds a library of type T: keep it while one of those is still on.
    - The group holds none of type T: keep it only when the row has a library of type T and NONE of them is
      skipped. After a #162 split the main group keeps the unchanged spec, so its pool spans every library's
      seeds and carries titles of types it holds no library for. Those are also surfaced by the split groups
      that do hold the type, so a title is asked for here only when no library of its type is off (a show led
      to by a TV watch must not go through the main group just because Anime is on), and never when the row
      has no library of the type at all.

    Only called when something is skipped, so a row with nothing turned off never reaches it.
    """
    kept = []
    for c in missing:
        in_group = [s for s in group_sections if section_kind(s) is c.media_type]
        if in_group:
            wanted = any(str(s.key) not in skipped for s in in_group)
        else:
            in_row = [s for s in row_targets if section_kind(s) is c.media_type]
            wanted = bool(in_row) and all(str(s.key) not in skipped for s in in_row)
        if wanted:
            kept.append(c)
    return kept


def _record_demand(policy: RowPolicy, demand: requests_mod.RowDemand) -> None:
    """Record what this user wanted that the server doesn't have, for the run-wide request pass.

    A missing title is attributed to exactly the rows whose pool surfaced it: it gets the user's own
    request tag plus the tag of each such row. Deduped per user AND PER ROW, so demand counts each
    person once within a row.

    Kept in a separate map per row, not one flat map, because ``min_demand`` is a per-row floor. One
    shared map would have a row set to "3 people" counting wanters from rows it has nothing to do
    with — the number would silently change meaning the moment the setting became per-row, and change
    it in a direction nobody would notice.
    """
    ctx, user, cfg = policy.ctx, policy.user, policy.cfg
    # An EXPLICIT per-user tag always wins: the owner typed it, so it replaces the automatic slug
    # rather than stacking with it — carrying both clutters the request app's tags.
    # Only when there is no explicit tag does `auto_user_tag` supply the slug,
    # and that decision is per row, so it is resolved inside the loop.
    explicit_tag = {user.request_tag} if user.request_tag else set()
    auto_tag = {user.slug} if user.slug else set()
    global_auto = bool(cfg.requests and cfg.requests.auto_user_tag)
    first_seen: dict[str, dict[tuple[int, MediaType], Candidate]] = {}
    title_tags: dict[str, dict[tuple[int, MediaType], set[str]]] = {}
    title_why: dict[str, dict[tuple[int, MediaType], list[RequestWhy]]] = {}
    for spec in policy.gathered_specs():
        if spec.theme is not None:
            # An AI row (#138) is library-only: titles it names that the server lacks are never requested.
            continue
        row_targets = target_sections(ctx.delivery_sections, spec)
        groups = policy.library_groups(spec, row_targets)
        gathers = [
            (group_sections, pools[0]) for s, group_sections in groups if (pools := policy.pools_for(s)) is not None
        ]
        if not gathers:
            continue
        # Only keys that are still one of the row's libraries: a deleted library's stale key must not narrow it.
        skipped = (
            frozenset(spec.request_overrides.skip_library_keys) & {str(s.key) for s in row_targets}
            if spec.request_overrides
            else frozenset()
        )
        # The row's own name, so the inbox can say WHICH row a request came from.
        row_template = resolve_row_template(spec, user, cfg)
        # None -> inherit the global switch; True/False is this row's own answer.
        row_auto = global_auto if spec.auto_user_tag is None else spec.auto_user_tag
        # A missing title still has a media type, so {library_name} renders as the library that
        # type would land in ("TV Shows" for a missing show). Keyed by media type; the first
        # library of that type wins when the row spans several.
        media_library: dict[MediaType, str] = {}
        for section in target_sections(ctx.delivery_sections, spec):
            media_library.setdefault(section_kind(section), getattr(section, "title", "") or "")
        row_seen = first_seen.setdefault(spec.slug, {})
        row_tags = title_tags.setdefault(spec.slug, {})
        row_why = title_why.setdefault(spec.slug, {})
        limits = spec.limits()
        missing = []
        for group_sections, gathered in gathers:
            group_missing = requests_mod.collect_missing(gathered, policy.library_index)
            if skipped:
                group_missing = requestable_in_enabled_libraries(group_missing, group_sections, row_targets, skipped)
            missing.extend(group_missing)
        if limits.active:
            # A title the row's limits would never show is not this row's to ask for. Year and rating only:
            # runtime needs a TMDB lookup per title, and a missing title is not worth one.
            missing = [c for c in missing if limits_mod.passes_year_and_rating(c, limits)]
        for c in missing:
            key = (c.tmdb_id, c.media_type)
            row_seen.setdefault(key, c)
            tags = row_tags.setdefault(key, set())
            # The user wanted it, whatever the row's media — so their tag is not media-gated the way
            # the row's own tag is below.
            tags |= explicit_tag or (auto_tag if row_auto else set())
            # ...but a row's tag only applies to titles that row could actually show, so a
            # shows-only row never tags a missing movie (its pool holds both until delivery).
            if spec.request_tag and spec.media in ("both", c.media_type.value):
                tags.add(spec.request_tag)
            # Provenance for the inbox: this row surfaced it for this user, seeded by the
            # strongest history title behind the candidate ("because you watched …").
            seed_title = c.top_seed.title if c.top_seed else ""
            # {library_name} renders as the library this title's media type lands in.
            library_name = media_library.get(c.media_type, "")
            # Delivery's renderer, so a `{top_seed}` row with no watch to name here is called by its own
            # fallback name. With neither, the delivered name is not knowable yet.
            row_name = render_row_name(
                row_template.replace(placeholders.TOP_SEED, seed_title) if seed_title else row_template,
                user,
                [],
                library_name,
                spec.fallback_name,
            ) or render_row_name(row_template.replace(placeholders.TOP_SEED, "your favourites"), user, [], library_name)
            entry = RequestWhy(
                user=user.username,
                row=row_name,
                seed=seed_title,
                source=(sorted(c.sources)[0] if c.sources else ""),
                row_slug=spec.slug,
            )
            why = row_why.setdefault(key, [])
            # Once per row: a row split by library gathers once per library, and each can surface the title.
            if not any(w.row_slug == entry.row_slug for w in why):
                why.append(entry)
    # `demand` is the run-wide shared map; the per-user tally above is local, so only this
    # merge needs the lock (Stage 3 parallel runs).
    with ctx.write_lock:
        for slug, seen in first_seen.items():
            row_demand = demand.setdefault(slug, {})
            for key, cand in seen.items():
                requests_mod.accumulate(
                    row_demand,
                    [cand],
                    tags=title_tags[slug][key],
                    wanter=user.username,
                    why=title_why[slug][key],
                )


def _plex_year(item: object) -> int | None:
    year = getattr(item, "year", None)
    return year if isinstance(year, int) else None


def _within_limits(policy: RowPolicy, spec: RowSpec, picks: list[Pick]) -> list[Pick]:
    """The cold-start ``picks`` that sit inside the row's limits (#138). Picks built outside the candidate
    pool never met them there. Unchanged, and no TMDB call, when the row has none."""
    limits = spec.limits()
    if not limits.active or not picks:
        return picks
    candidates = [
        Candidate(
            tmdb_id=p.tmdb_id,
            title=p.title,
            media_type=p.media_type,
            year=p.year,
            rating_key=p.rating_key,
        )
        for p in picks
    ]
    kept = {(c.tmdb_id, c.media_type) for c in limits_mod.apply_limits(candidates, limits, policy.ctx.tmdb).kept}
    return [p for p in picks if (p.tmdb_id, p.media_type) in kept]


def _season_cold_picks(
    season: seasons_mod.SeasonTitles,
    kind: MediaType,
    sec_idx: dict[int, int],
    *,
    theme_name: str | None = None,
    theme_reasons: dict[TitleKey, str] | None = None,
    theme_named: frozenset[TitleKey] = frozenset(),
) -> list[Pick]:
    """A seasonal row's fill for someone with too little history: the season's titles in this library, best
    rated first (an AI row's named titles ahead of the rest). The server's top-rated films are almost never
    Christmas films."""
    held = [item for item in season.in_library.get(kind, []) if int(item["id"]) in sec_idx]
    held.sort(
        key=lambda item: (
            (kind, int(item["id"])) not in theme_named,
            -float(item.get("vote_average") or 0.0),
            item.get("title") or item.get("name") or "",
        )
    )
    return [
        Pick(
            tmdb_id=int(item["id"]),
            rating_key=sec_idx[int(item["id"])],
            title=item.get("title") or item.get("name") or "",
            rank=i + 1,
            # No watch to name: an AI row's cold pick is worded like its seedless one.
            reason=(
                picker.theme_reason(
                    None,
                    theme_name,
                    (theme_reasons or {}).get((kind, int(item["id"]))),
                    named=(kind, int(item["id"])) in theme_named,
                )
                if theme_name
                else "Well rated for the season"
            ),
            media_type=kind,
            rating=float(item.get("vote_average") or 0.0),
            year=release_year(item),
            sources=(
                ["theme", *(["theme_named"] if (kind, int(item["id"])) in theme_named else [])]
                if theme_name
                else ["season"]
            ),
        )
        for i, item in enumerate(held)
    ]


def _without_excluded(
    policy: RowPolicy, spec: RowSpec, candidates: list[Candidate], *, spare: set[TitleKey]
) -> list[Candidate]:
    """``candidates`` minus what this AI row's no-repeat and keep-out controls rule out (#138).

    Applied to NEW candidates only: picks the row already carries are never touched. When the controls
    would leave nothing to pick from they are ignored for the night and the row says so on the report.
    """
    ctx = policy.ctx
    if not spec.over_time.active:
        return candidates
    excluded = excluded_titles(
        spec.over_time,
        user_slug=policy.user.slug,
        row_slug=spec.slug,
        today=_run_now(ctx).date(),
        history=ctx.pick_history,
        built_this_run=ctx.built_this_run,
        spare=spare,
    )
    result = apply_exclusions(candidates, excluded)
    if result.skipped and spec.slug not in policy.report.exclusions_skipped:
        policy.report.exclusions_skipped.append(spec.slug)
    return result.kept


def _build_section_picks(
    policy: RowPolicy,
    spec: RowSpec,
    targets: list,
    k: int,
    *,
    cold: bool,
    pool_for_row: list[Candidate],
    taste: set[tuple[int, MediaType]] | None = None,
) -> dict[str, list[Pick]]:
    """This row's picks for each library it targets — carried forward, refreshed, or built fresh.

    A row runs PER LIBRARY, not per media type: each library gets its own full collection of k,
    curated from that library's own contents. So a server with two movie libraries (Movies + 4K)
    gets a full row in EACH, and a mostly-TV watcher still gets a full movie row and a full show row
    (sharing one k between them leaves such a watcher a single film).

    ``pool_for_row`` is this row's pre-ranked candidates; on the cold path it is empty and unread.
    ``taste`` is every title tonight's gather turned up, before the pool dropped anything, which a
    rewatch row reads as "close to what they watch now".
    """
    ctx = policy.ctx
    section_picks: dict[str, list[Pick]] = {}
    refresh_days = policy.effective_refresh_days(spec)
    hold_days = effective_idle_hold_days(spec, policy.cfg)
    now = _run_now(ctx)
    finished = _finished_titles(policy) if spec.rewatch else {}
    cooling = frozenset(_recently_finished(finished, spec.rewatch_cooldown_days, now))
    for section in targets:
        if cold:
            picks = _cold_section_picks(policy, spec, section, k, finished=finished, cooling=cooling)
        else:
            picks = _warm_section_picks(
                policy,
                spec,
                section,
                k,
                pool_for_row=pool_for_row,
                taste=taste,
                finished=finished,
                cooling=cooling,
                refresh_days=refresh_days,
                hold_days=hold_days,
            )
        if picks is not None:
            section_picks[str(section.key)] = picks
    return section_picks


def _popular_picks(policy: RowPolicy, section, kind: MediaType, limit: int) -> list[Pick]:
    """One library's highest-rated titles as cold-start picks."""
    # `Any`: plexapi items, which `top_rated` can only declare as `object`.
    top: list[tuple[int, Any]] = policy.ctx.plex.top_rated(section, limit)
    return [
        Pick(
            tmdb_id=tmdb_id,
            rating_key=item.ratingKey,
            title=item.title,
            rank=i + 1,
            reason="Popular on this server",
            media_type=kind,
            sources=["cold_start"],  # no history to work from — say so rather than imply a match
            year=_plex_year(item),  # no rating: `Pick.rating` is TMDB's score and Plex's is another scale
        )
        for i, (tmdb_id, item) in enumerate(top)
    ]


def _cold_section_picks(
    policy: RowPolicy,
    spec: RowSpec,
    section,
    k: int,
    *,
    finished: dict,
    cooling: frozenset,
) -> list[Pick] | None:
    """One library's picks for a cold-start row, or None when the row has no candidate source here."""
    ctx, user = policy.ctx, policy.user
    kind = section_kind(section)
    # Pulled from THIS library, at this row's full size. A size split across media types leaves every row
    # half size, and titles from another library leave a pinned row unable to deliver them.
    if spec.season is not None or spec.theme is not None:
        season = policy.season_titles(spec)
        if season is None:
            # Warned like the warm path's dead pool: this row keeps what it has, its siblings build.
            logger.warning(
                "{}: row '{}' has no working candidate source ({})",
                user.username,
                spec.slug,
                _unreadable_season(ctx, spec),
            )
            return None
        cands = _season_cold_picks(
            season, kind, ctx.section_index.get(str(section.key), {}), **_theme_reason_args(ctx, spec)
        )
        genre_ids = {int(item["id"]): item.get("genre_ids") for item in season.in_library.get(kind, [])}
    else:
        # Three times the row when something will thin the list, so what goes is replaced rather than
        # leaving the row short: titles their restrictions hide (#115), the row's limits, what they have
        # already watched or started, and their excluded genres. A fixed multiple, because `top_rated`
        # is memoised per library and limit, so a per-person number would cost a Plex read each.
        thinned = (
            policy.can_check_visibility or spec.limits().active or policy.pool_exclusions(spec) or user.excluded_genres
        )
        wanted = k * 3 if thinned else k
        cands = _popular_picks(policy, section, kind, wanted)
        genre_ids = {}
    # A library with nothing rated borrows the popular titles of its type, those it holds itself. Never
    # for a seasonal row, whose fallback would be the server's top-rated films, not its season.
    if not cands and spec.season is None and spec.theme is None:
        representative = ctx.plex.sections_by_type().get(kind)
        if representative is not None and representative.key != section.key:
            held = ctx.section_index.get(str(section.key), {})
            cands = [p for p in _popular_picks(policy, representative, kind, wanted) if p.tmdb_id in held]
    # The rules a warm row's pool enforces, applied here because a cold list never passes through it.
    refused = policy.pool_exclusions(spec)
    if refused:
        cands = [p for p in cands if (p.tmdb_id, p.media_type) not in refused]
    cands = _within_limits(policy, spec, cands)
    if user.excluded_genres:
        cands = [p for p in cands if not _in_excluded_genre(policy, p.tmdb_id, kind, genre_ids.get(p.tmdb_id))]
    # Checked on THIS library's copy: borrowed titles carry another library's keys, and a
    # person not shared that one would read every title as hidden.
    cold_copy = ctx.section_index.get(str(section.key), {})
    cold_seen = policy.visible([cold_copy.get(p.tmdb_id, p.rating_key) for p in cands])
    if cold_seen is not None:
        cands = [p for p in cands if cold_copy.get(p.tmdb_id, p.rating_key) in cold_seen]
    cands = cands[:k]
    rewatches = library_cooling = 0
    if spec.rewatch:
        # Too little history to SEARCH from is not too little to rewatch from. The server's
        # top-rated titles under a "you've already seen" name are mostly things they haven't,
        # so what they did finish leads and the popular titles only fill what's left.
        cold_idx = ctx.section_index.get(str(section.key), {})
        history, reasons = _rewatch_candidates(
            policy,
            finished,
            cooling,
            kind,
            cold_idx,
            taste=set(),
            limit=k,
            season=policy.season_titles(spec),
            limits=spec.limits(),
        )
        library_cooling = sum(1 for tid, media in cooling if media is kind and tid in cold_idx)
        led = [
            Pick(
                tmdb_id=c.tmdb_id,
                rating_key=c.rating_key or 0,
                title=c.title,
                rank=0,
                reason=reasons[(c.tmdb_id, c.media_type)],
                media_type=c.media_type,
                sources=["history"],
                year=c.year,
                seed_tmdb_id=c.tmdb_id,
                seed_title=c.title,
            )
            for c in history[:k]
        ]
        led_seen = policy.visible([p.rating_key for p in led])
        if led_seen is not None:
            led = [p for p in led if p.rating_key in led_seen]
        # `cands` holds nothing they have watched: a rewatch row always excludes it (`pool_exclusions`).
        cands = [*led, *cands][:k]
        rewatches = len(history)
    if not cands and user.excluded_genres and policy.genres_unreadable:
        # Nothing could be checked, so leave the row as it is rather than record an empty build.
        logger.warning(
            "{}: row '{}' in '{}' not built tonight — its genres could not be checked",
            user.username,
            spec.slug,
            getattr(section, "title", section.key),
        )
        return None
    # Stamped like a warm row's, so a later settings change (their excluded genres among them) rebuilds
    # these picks if they are still carried once this person has history.
    recipe = row_recipe(policy, policy.row_of(spec))
    ranked_cold = [replace(p, rank=i + 1, recipe=recipe) for i, p in enumerate(cands)]
    # Ordered like any other row: a cold-start user who set their row to Shuffled expects it
    # to shuffle, and "their history is thin" is no reason to hand back a different feature.
    # No `ratings` override — a cold row is drawn from the library's top-rated, and spending
    # MDBList quota on a placeholder row is not worth it.
    ordered = _apply_order(ranked_cold, spec.pick_order, row_slug=spec.slug, user_slug=user.slug, run_day=ctx.run_day)
    # Recorded here too: the cold branch returns early, and a row missing from the trace
    # reads as "not built" rather than "built from the server's top-rated".
    record_selection(
        policy,
        spec,
        section,
        decision="cold_start",
        size=k,
        delivered=len(ranked_cold),
        candidates=len(cands),
        pick_order=spec.pick_order,
        drawn_from=[_cold_origin(spec)],
        **(
            {
                "rewatch": True,
                "rewatches": rewatches,
                "cooling": library_cooling,
                "rewatch_cooldown_days": spec.rewatch_cooldown_days,
            }
            if spec.rewatch
            else {}
        ),
    )
    return ordered


def _ratings_for_row(
    ranked: list[Pick], spec: RowSpec, ctx: EngineContext
) -> dict[tuple[int, MediaType], float] | None:
    """The ratings Shortlist sorts a "highest rated" row by, or None when nothing is looked up.

    Only a row Shortlist sorts on rating pays for the lookups. A row Plex sorts is ordered by Plex's own
    rating, so nothing is looked up for it.
    """
    if spec.pick_order == "rating" and plex_sort(spec) is None:
        return _rated_by_source(ranked, ctx)
    return None


def _warm_section_picks(
    policy: RowPolicy,
    spec: RowSpec,
    section,
    k: int,
    *,
    pool_for_row: list[Candidate],
    taste: set[tuple[int, MediaType]] | None,
    finished: dict,
    cooling: frozenset,
    refresh_days: int,
    hold_days: int,
) -> list[Pick] | None:
    """One library's picks for a row with history — carried forward, refreshed, or built fresh.

    Returns None when there is nothing to build here (no candidates, or a rewatch row held back by an
    unreadable genre lookup with no prior row to keep).
    """
    ctx, user = policy.ctx, policy.user
    kind = section_kind(section)
    sec_idx = ctx.section_index.get(str(section.key), {})
    pct = policy.effective_watched_pct(spec)
    theme_reasons = _theme_reason_args(ctx, spec)
    sub = [c for c in pool_for_row if c.media_type is kind and c.tmdb_id in sec_idx]
    if theme_reasons:
        # The theme's named titles lead the pool, so every ordering below agrees with the picker's choice.
        named = theme_reasons["theme_named"]
        sub = [c for c in sub if (c.media_type, c.tmdb_id) in named] + [
            c for c in sub if (c.media_type, c.tmdb_id) not in named
        ]
    # The watch this library's row is built from, for a row NAMED after one: its title falls back to
    # it when no pick carries a seed of its own, which is every pick discover and web search make.
    lead = (
        next((s for s in policy.seeds_for(spec) if s.media_type is kind), None)
        if _names_a_seed(spec, user, policy.cfg)
        else None
    )
    lead_tmdb_id = lead.tmdb_id if lead else None
    rewatch_reasons: dict[tuple[int, MediaType], str] = {}
    if spec.rewatch:
        # History first, then the pool's unseen titles as the top-up. The pool holds no finished
        # title for a rewatch row (`excludes_watched`), so the two never overlap in practice.
        history, rewatch_reasons = _rewatch_candidates(
            policy,
            finished,
            cooling,
            kind,
            sec_idx,
            taste=taste or set(),
            limit=_REWATCH_SPARES_PER_SLOT * k,
            season=policy.season_titles(spec),
            limits=spec.limits(),
        )
        history_keys = {(c.tmdb_id, c.media_type) for c in history}
        sub = [*history, *(c for c in sub if (c.tmdb_id, c.media_type) not in history_keys)]
    # Once, before anything picks from the pool, so a build, a refresh and a top-up all refuse the same titles.
    named_titles = _named_titles(spec)
    too_loose = [c for c in sub if _too_loose(c, named_titles)]
    sub = [c for c in sub if not _too_loose(c, named_titles)]
    # str(section.key): previous_picks is keyed by the PickRow.section_key STRING column, so the
    # live section key (which may not be a str) must be coerced or carry-forward silently misses.
    # A rewatch row refuses a show they began and never finished, carried or not.
    finished_keys = rewatchable_titles(policy.watched_movies, policy.watched_shows)
    refused_started: frozenset[tuple[int, MediaType]] = frozenset()
    if spec.rewatch:
        refused_started = frozenset(policy.zero_pct_exclusions() - finished_keys)
    elif spec.unstarted_only and spec.media != "movie":
        # Movies are exempt because a movie with any view is already finished, so "started" is not a
        # distinct state there.
        refused_started = frozenset(policy.started())
    prior_valid = _reusable_prior(
        ctx.previous_picks.get((user.slug, spec.slug, str(section.key)), []),
        kind,
        sec_idx,
        # The SAME set the 0% pool excludes, so a carried-forward pick can't survive a rule that
        # would have kept it out of the pool. Consulted only when `pct <= 0`; passing the wider
        # set unconditionally keeps the two definitions from drifting apart.
        policy.zero_pct_exclusions(),
        pct,
        keep_watched=spec.rewatch,
        # Independent of `pct`: see `_reusable_prior`.
        started=refused_started,
        recently_finished=cooling,
        season=policy.season_titles(spec),
    )
    # Per library, as delivered: a candidate's pool ratingKey can belong to a different library than
    # this one, and a pick carried forward from before restrictions were checked has never been.
    seen = policy.visible([sec_idx[c.tmdb_id] for c in sub] + [sec_idx[p.tmdb_id] for p in prior_valid])
    if seen is not None:
        sub = [c for c in sub if sec_idx[c.tmdb_id] in seen]
        prior_valid = [p for p in prior_valid if sec_idx[p.tmdb_id] in seen]
    # The ROW's settings, not the split spec's: whether a library is split off tonight follows which types of
    # watch seed the row, so a library moving in or out of the split must not read as the owner changing one.
    recipe = row_recipe(policy, policy.row_of(spec))
    was = ctx.previous_recipes.get((user.slug, spec.slug, str(section.key)), "")
    recipe_changed = bool(was) and was != recipe
    # `due` is what the CADENCE says; `refresh` is what we actually do. They differ only when the
    # idle hold intervenes, and both are reported — the trace has to be able to say "it was due
    # tonight and we held it", which a single flag cannot distinguish from "it was not due".
    due = is_refresh_night(spec.slug, user.slug, ctx.run_day, refresh_days)
    # Two things outrank the hold, both for the reason they outrank the cadence. A deliberate
    # settings edit: making the owner wait out the ceiling to see it reads as the setting being
    # broken. And a MOVED SEED: an un-watch is the one thing that can change what a `{top_seed}`
    # row should be named while nobody is watching anything — `last_watch_at` then moves
    # BACKWARDS onto an older watch, which reads as idle — and `_seed_moved` is otherwise only
    # consulted on the refresh branch, so the row would keep claiming "Because you watched X"
    # about a title the owner un-watched, for up to the ceiling.
    seed_moved = _seed_moved(spec, prior_valid, sub, policy.user, policy.cfg, lead_tmdb_id)
    held = (
        due
        and not recipe_changed
        and not seed_moved
        and _held_for_idle(prior_valid, policy.last_watch_at, ctx.run_at, hold_days)
    )
    refresh = due and not held
    genre_hold = spec.rewatch and policy.genres_unreadable
    if genre_hold:
        # A genre lookup failed, so every finished title was kept out (`_in_excluded_genre`) and a
        # rebuild tonight would be unseen titles only — which a full row then carries forward
        # untouched until its next refresh night. Keep last night's row instead, under last
        # night's recipe so a settings change made tonight is still seen as one tomorrow.
        if not prior_valid:
            logger.warning(
                "{}: rewatch row '{}' in '{}' not built tonight — its genres could not be checked",
                user.username,
                spec.slug,
                getattr(section, "title", section.key),
            )
            return None
        refresh = recipe_changed = False
        recipe = was or recipe
    # Hoisted out of the refresh branch because the `new_first` order needs it on every path: a
    # pick is "new" if this row was not already carrying it, whichever branch produced it.
    prior_ids = {(p.tmdb_id, p.media_type) for p in prior_valid}

    # Decided here, before the clearing below rewrites `prior_valid` — after it, a settings
    # change is indistinguishable from a first build.
    if not prior_valid:
        decision = "rebuilt"
    elif recipe_changed:
        decision = "settings_changed"
    elif held:
        decision = "held_idle"
    elif not refresh:
        decision = "carried_forward"
    elif seed_moved:
        decision = "seed_moved"
    else:
        decision = "refreshed"
    if held:
        logger.info(
            "{}: '{}' in '{}' due tonight but held — nothing watched since it was built ({}-day ceiling)",
            user.username,
            spec.slug,
            getattr(section, "title", section.key),
            hold_days,
        )

    if prior_valid and recipe_changed:
        # The owner changed a setting that decides this row's CONTENTS, so rebuild it now
        # whatever the cadence says. Freshness suppresses churn when nothing changed; a
        # deliberate edit is not churn, and making it wait up to a fortnight reads as the setting
        # being broken. Unknown (a row built before recipes were recorded)
        # is deliberately NOT a mismatch — see `EngineContext.previous_recipes`.
        #
        # Dropping the prior entirely rather than setting `refresh`: the refresh branch keeps
        # two-thirds of the OLD row, so a row switched to "prefer recent releases" would carry
        # most of its old titles forward and look like the change half-worked.
        prior_valid = []
        prior_ids = set()

    def eligible_newcomers() -> list[Candidate]:
        """What may come into the row as a new pick: not in last night's, and not ruled out by its controls."""
        unseen = [c for c in sub if (c.tmdb_id, c.media_type) not in prior_ids]
        return _without_excluded(policy, spec, unseen, spare=set())

    # Every fill below draws from `fill_from`, and from `held_over` (last night's picks that are no longer
    # in the row) only once that runs out: a title shown recently, kept out or just rotated out must not
    # come straight back as a new pick.
    held_over = [c for c in sub if (c.tmdb_id, c.media_type) in prior_ids]
    if prior_valid and not refresh:
        # Not this row's refresh night: redeliver last run's picks unchanged, so delivery's
        # unchanged-skip avoids the Plex write. Pad only if a title has since left the library,
        # so the row stays full.
        #
        # What a slower cadence does NOT save is LLM tokens: the candidate gather, the only thing that
        # calls a curator, runs in `pools_for` ABOVE this function, before the refresh check, so it
        # happens on every run at every cadence. `build_picks` is pure ranking. A slower cadence buys
        # Plex writes, nothing else.
        sec_picks = prior_valid[:k]
        # Not on a genre-hold night, here or in `_prefer_watched`'s top-up: `sub` holds no finished
        # title then, so a gap would take an unseen one and keep it until the next refresh. Short for
        # a night; tomorrow's fill closes it.
        reselect = False
        fill_from: list[Candidate] = []
        if genre_hold:
            held_over = []
        elif len(sec_picks) < k or pct > 0:
            fill_from = eligible_newcomers()
            sec_picks = _pad_picks(sec_picks, fill_from, k, then=held_over, **theme_reasons)
        spares = fill_from
    elif prior_valid and not seed_moved:
        # Refresh night: keep the strongest ~two-thirds by RANK (match quality — `prior_valid` is
        # ordered by the persisted rank column, not by how the row was displayed), and swap the
        # rest for genuinely-new titles.
        # Pick only from candidates NOT already in the row so a just-rotated-out title can't
        # bounce straight back — the internal anti-immediate-repeat guard that replaced staleness_runs.
        keep_n = min(len(prior_valid), round(spec.over_time.keep_fraction() * k))
        if spec.over_time.refresh_share is not None and spec.over_time.keep_fraction() < 1 and k > 1:
            keep_n = min(keep_n, k - 1)  # a share above zero always swaps at least one pick

        fresh_pool = eligible_newcomers()
        # On a small pool the new titles cannot fill the room the swap makes, so keep as many of last
        # night's as the row needs rather than deliver it short.
        keep_n = max(keep_n, min(len(prior_valid), k - len(fresh_pool)))
        kept = prior_valid[:keep_n]
        if _names_a_seed(spec, user, policy.cfg):
            kept = _reseed_survivors(kept, sub, policy.seeds_for(spec))
        new_picks = picker.build_picks(fresh_pool, k, **theme_reasons)
        newcomers = [p for p in new_picks if (p.tmdb_id, p.media_type) not in prior_ids]
        # Take only what there is ROOM for, before ordering. Handing the whole merged list to
        # `_rank_against_pool` and truncating there let pool order — pure score — decide who
        # stayed, which is the ordering `diversify_by_seed` exists to defeat: `new_picks` comes
        # back diversified and the truncation threw that away, collapsing the row onto the one
        # heavily-watched taste whose look-alikes lead the pool. Measured over 10 slots, a
        # bootstrap spread of 7/6/2 across three seeds returned as 15/0/0 on the first refresh,
        # and stayed there — the collapsed row is what carries forward to the next one.
        sec_picks = _rank_against_pool(kept + newcomers[: max(0, k - len(kept))], sub)
        spares, reselect = fresh_pool, True
        fill_from = fresh_pool
        # `_seed_moved` above asked whether the POOL still leads with the seed this row is named
        # after; the name renders from the best-matching DELIVERED pick. Re-ranking can put a
        # differently-seeded pick first while the pool's top seed never moved, and the title then
        # follows its new lead — a watch still in the seed set, because `_reseed_survivors` left no
        # survivor claiming one that has gone. Only reachable above one seed.
    else:
        # Bootstrap: this row+library has never been built (or its picks predate row/library
        # stamping) — build a fresh full row, exactly like a first run. Also reached on a refresh
        # night when `_seed_moved` says the seed this row is NAMED after has changed: carrying
        # anything forward would leave the title claiming a watch the contents no longer answer to.
        if not sub:
            # Say so: this is the ONLY exit that leaves a library with no collection and no
            # trace entry, so without a line here "why is my Movies row empty?" cannot be
            # answered from the run page at all. The commonest cause is a seed budget too
            # small to cover both media types (a media=both row at max_seeds=1 seeds one
            # type, so the other's pool is empty) — the row editor steers away from that,
            # but a hand-set budget or an API edit can still land there.
            logger.info(
                "{}: row '{}' has no candidates for section '{}' ({} too loosely related) — nothing to build there",
                user.username,
                spec.slug,
                getattr(section, "title", section.key),
                len(too_loose),
            )
            return None
        fresh_pool = _without_excluded(policy, spec, sub, spare=set())
        sec_picks = picker.build_picks(fresh_pool, k, **theme_reasons)
        spares, reselect = fresh_pool, True
        # Nothing of last night's is being carried, so there is nothing to fall back to.
        fill_from, held_over = fresh_pool, []

    if spec.rewatch:
        # A rewatch row wants the opposite of the cap: finished titles FIRST. Checked before
        # `pct` because a rewatch row left at the default 0% would otherwise skip both branches
        # and deliver whatever order the ranking happened to produce. Spares on a refresh night
        # are the titles NOT in last run's row, so a rotated-out rewatch can't bounce straight back.
        sec_picks = _prefer_watched(sec_picks, spares, finished_keys, k, reselect=reselect)
        sec_picks = [replace(p, reason=rewatch_reasons.get((p.tmdb_id, p.media_type), p.reason)) for p in sec_picks]
    elif pct > 0:
        # Let at most `pct` of this library's row be already-finished titles; backfill the
        # rest from its fresh candidates. (At pct == 0 the pool already dropped finished ones.)
        sec_picks = _apply_watched_cap(
            sec_picks, fill_from, policy.watched_titles, k, pct, then=held_over, **theme_reasons
        )
    # `rank` is stamped from the SELECTION order and the display order is applied after it, so the
    # two never collapse into one another. Everything that asks "which pick is this row's best
    # match" reads rank — `render_row_name`, which the `{top_seed}` title comes from, and
    # `_seed_moved`, which reads it back through `previous_picks` (ordered by the rank column).
    # Ordering last WITHOUT this made both of those answer "whichever pick sorted first tonight":
    # a `{top_seed}` row ordered by rating renamed itself after a different seed, and a shuffled
    # one re-derived `_seed_moved` off an arbitrary pick and rebuilt itself every refresh night.
    # When this row's CONTENTS were decided — `now` whenever we re-picked, otherwise the stamp the
    # row already carried. NOT `PickRow.created_at`: a reused row is re-persisted under every run,
    # so a stamp that moved with delivery would report every row as freshly built, the idle
    # ceiling would never expire, and nothing would ever read as watched-since (`_held_for_idle`).
    # A refresh re-stamps the SURVIVORS too: they were re-ranked against tonight's pool and kept
    # on purpose, so the whole row is as new as this decision.
    #
    # `default=None`, never `run_at`: reusing an UNSTAMPED row (pre-0086 picks, or a row still
    # carrying cold-start picks — that branch stamps nothing) decides nothing, so claiming
    # tonight would make the stamp newer than a watch that really did happen after the true
    # build, and the next due night would hold a row with new watches to answer to. Unknown stays
    # unknown until something is actually re-picked, which is the convention `recipe` uses and
    # what `_held_for_idle` reads as "fall back to the plain cadence".
    built_at = (
        ctx.run_at
        if refresh or not prior_valid
        else max((p.built_at for p in prior_valid if p.built_at is not None), default=None)
    )
    ranked = [
        replace(
            p,
            rank=i + 1,
            recipe=recipe,
            built_at=built_at,
            lead_seed_tmdb_id=lead_tmdb_id,
            lead_seed_title=lead.title if lead else "",
        )
        for i, p in enumerate(sec_picks[:k])
    ]
    # Only a row actually sorting on rating pays for the lookups, and only for its own k picks. A row Plex
    # sorts is ordered by Plex's own rating, so nothing here is looked up for it.
    ratings = _ratings_for_row(ranked, spec, ctx)
    ctx.built_this_run.setdefault((user.slug, spec.slug), set()).update((p.media_type, p.tmdb_id) for p in ranked)
    # Derived from the FINAL list rather than from the refresh branch's `new_picks`, because the
    # watched cap and the rewatch reordering above can both backfill titles from `sub` that the
    # branch never saw — those are new to the row too, and `new_first` has to lead with them.
    new_keys = {(p.tmdb_id, p.media_type) for p in ranked if (p.tmdb_id, p.media_type) not in prior_ids}
    # What happened to this row tonight, and the settings that decided it. Without this the run
    # page can say what a row HOLDS but never why it holds it — and the commonest question ("I
    # changed a setting, why did nothing move?") is answered by a line that was not recorded
    # anywhere: most nights a row is redelivered untouched and the report looked identical to a
    # rebuild. Cheap to write (a dict per row per library) and read straight from the values the
    # branch above already computed, so it cannot drift from what actually happened.
    record_selection(
        policy,
        spec,
        section,
        decision=decision,
        size=k,
        delivered=len(ranked),
        candidates=len(sub),
        pick_order=spec.pick_order,
        cut_cap=ctx.config.candidates_pre_rank,
        carried=len(prior_valid),
        new=len(new_keys),
        refresh_night=due,  # the CADENCE's answer; `decision` says whether we acted on it
        rebuild_every_days=refresh_days or None,  # 0 = frozen, never rebuilt
        idle_hold_days=hold_days or None,  # 0/None = the hold is off for this row
        recency=policy.effective_recency(spec),
        watched_pct=pct,
        rewatch=bool(spec.rewatch),
        unstarted_only=bool(spec.unstarted_only),
        # How many finished titles this library could offer a rewatch row tonight, and how
        # many the cooldown held back — the two numbers behind "why is it topped up?".
        **(
            {
                "rewatches": len(rewatch_reasons),
                "rewatch_cooldown_days": spec.rewatch_cooldown_days,
                "cooling": sum(1 for tid, media in cooling if media is kind and tid in sec_idx),
            }
            if spec.rewatch
            else {}
        ),
    )
    # "best" is a no-op, which is what keeps the rewatch/watched-cap orderings above intact
    # unless the owner explicitly asked for a different one.
    ordered = _apply_order(
        ranked,
        spec.pick_order,
        row_slug=spec.slug,
        user_slug=user.slug,
        run_day=ctx.run_day,
        ratings=ratings,
        new_keys=new_keys,
    )
    if ratings is not None:
        # So the run page can show the number the row was sorted on, not TMDB's.
        ordered = [
            replace(
                p,
                order_rating=ratings.get((p.tmdb_id, p.media_type), 0.0),
                order_rating_source=ctx.config.rating_source,
            )
            for p in ordered
        ]
    _log_row_provenance(user, spec, section, ordered, sub, too_loose, k)
    return ordered


def _written_details(ctx: EngineContext, owner_slug: str, row_slug: str) -> dict[str, WrittenDetails]:
    """{section key -> what Shortlist last wrote to that collection's summary and sort title} for one
    row and owner (a person's slug, or a shared row's), from the delivery ledger."""
    return {
        section_key: record
        for (owner, row, section_key), record in ctx.delivered_details.items()
        if owner == owner_slug and row == row_slug
    }


def _deliver_row(
    policy: RowPolicy,
    spec: RowSpec,
    picks: list[Pick],
    section_picks: dict[str, list[Pick]],
    *,
    sole_row: bool,
    stored_labels: dict[str, str],
    order_work: list[tuple] | None,
    on_first_row: Callable[[], None] | None = None,
) -> bool:
    """Write one person's row to Plex (`_deliver_with_retry`). False when a cancel stopped the write."""
    ctx, user, cfg, user_report = policy.ctx, policy.user, policy.cfg, policy.report
    artist = _drawn_posters(ctx, user, picks, cfg, spec, section_picks)

    def deliver(retry_state: RowDeliveryRetry) -> None:
        claimed_this_run = _claimed_this_run(user_report)
        deliver_rows(
            ctx.plex,
            user,
            picks,
            cfg,
            spec,
            sole_row=sole_row,
            # {section key -> ratingKey} for THIS row and user: which object delivery should
            # retitle rather than rebuild when the title has moved on.
            #
            # Minus anything THIS RUN has already delivered to. Plex ratingKeys are rowids and
            # get reused: the sweep can free row A's id at the top of a run, row B create and
            # be handed it, and row A then match B's brand-new collection and retitle it. The
            # breakdown is the record of what this run has already written, so excluding it
            # closes that window outright.
            delivered_keys=_ledger_keys(ctx, user, spec, claimed_this_run=claimed_this_run),
            other_rows_keys=_other_rows_keys(
                ctx, user, spec, claimed_this_run=_claimed_this_run(user_report, other_than=spec.slug)
            ),
            dry_run=cfg.dry_run,
            stored_labels=stored_labels,
            diff=user_report.diff,
            sections=ctx.delivery_sections,
            section_index=ctx.section_index,
            section_picks=section_picks,
            breakdown=user_report.breakdown,
            poster_artist=artist,
            order_work=order_work,
            on_write=lambda counts: emit(ctx, user.slug, "delivering", counts),
            # Inside this lock hold, before the row's next library is written.
            on_label_stored=on_first_row,
            written_details=_written_details(ctx, user.slug, spec.slug),
            retry_state=retry_state,
            plex_sort=plex_sort(spec),
        )

    return _deliver_with_retry(
        ctx,
        user_report,
        who=user.username,
        row_slug=spec.slug,
        libraries=len(section_picks),
        deliver=deliver,
    )


def _drawn_posters(
    ctx: EngineContext,
    profile: UserProfile,
    picks: list[Pick],
    cfg: EngineConfig,
    spec: RowSpec,
    section_picks: dict[str, list[Pick]],
) -> PosterArtist | None:
    """`draw_posters` for one row of this run, before it queues for the write-lock; nothing once cancelled."""
    if ctx.cancelled():
        return None
    return draw_posters(
        profile,
        picks,
        cfg,
        spec,
        sections=ctx.delivery_sections,
        section_index=ctx.section_index,
        section_picks=section_picks,
        artist=ctx.poster_artist,
    )


def _deliver_with_retry(
    ctx: EngineContext,
    user_report: UserRunReport,
    *,
    who: str,
    row_slug: str,
    libraries: int,
    deliver: Callable[[RowDeliveryRetry], None],
) -> bool:
    """Run one row's Plex writes under the write-lock and with an idempotent retry, for a person's row and a
    shared row alike.

    ``deliver`` makes one attempt (a ``deliver_rows`` call) and may be called again. ``who`` and ``row_slug``
    name the row in the log, ``libraries`` is how many it writes to.

    Returns False when the run was cancelled while this row was QUEUED for the write-lock. The attempt that
    saw the cancel wrote nothing; an EARLIER attempt of the same row may have written part of it before
    timing out, and that part keeps its audit entry.

    write_lock: the Plex collection writes AND the shared stored_labels mutation inside deliver_rows
    must be serial across users — the leak-safe half of Stage 3 parallelism. Timed on both sides so a
    slow run can be split into lock-CONTENTION (waiting behind another user's write) vs real WORK
    (this row's own PMS calls) — the two look identical in wall-clock otherwise, and only the second
    is fixable by making the writes cheaper.

    Delivery is upsert-idempotent (re-reads current membership, re-applies only the delta), so a PMS
    timeout retries JUST this write, NOT the expensive gather+curate that produced the picks. Each
    attempt re-acquires the write-lock and THIS ladder's backoff happens outside it. Some client writes
    inside an attempt (membership, sort, smart rule, labels, posters) also retry, and back off with the
    lock held. Retrying the whole person instead would re-run the LLM and the full gather on a single
    Plex hiccup.
    """
    # A delivery RETRY re-runs deliver_rows for the whole row, which appends one breakdown entry
    # per library — so a mid-row timeout (library 1 delivered, library 2 stalls) would record
    # library 1 twice on the retry. Reset the per-row breakdown to its pre-attempt length on each
    # attempt so the audit stays idempotent too, not just the Plex writes (rule 10). user_report.diff is
    # not reset, so a retried delivery can count a kept title in it twice; the run page reads the
    # per-library breakdown.
    breakdown_mark = len(user_report.breakdown)
    retry_state = RowDeliveryRetry()
    cancelled = False

    def _deliver_locked() -> None:
        nonlocal cancelled
        lock_wait_start = time.monotonic()
        # Timed, not bare, like every write lock taken inside the per-row loop: an untimed wait there makes
        # one row look slower than its sibling. The setup-time locks (`_remove_muted_and_retired`,
        # `_drop_cold_skipped_rows`, `_record_demand`) charge no row: no row timer is open yet, and
        # `setup_started` in `run_user` starts before the first of them, so their waits land inside `setup_s`.
        with _timed_lock(ctx, user_report):
            # THE boundary a cancel actually needs. Every row's writes serialize on this one lock, so
            # at concurrency 8 seven people are parked right here when Cancel is pressed — already past
            # the caller's check, each one still writing a full row as its turn comes. On a PMS
            # answering in ~17s that is the minutes of "Stopping…" the checks above could not explain,
            # because the code that would have stopped them ran before they started queuing.
            #
            # Safe because we hold the lock and this attempt has written nothing: returning here is
            # indistinguishable from never having been called. `retry_idempotent` retries on
            # exceptions only, so a clean return is final.
            if ctx.cancelled():
                cancelled = True
                logger.info("{}: cancelled while '{}' waited for the write-lock — stopping here", who, row_slug)
                return
            # AFTER the cancel check, not before it. On a retry this truncation is only safe because
            # the attempt below re-appends; a cancel landing during the backoff would otherwise return
            # having deleted the audit entry for a library the FIRST attempt really did write —
            # leaving a collection on someone's Plex with no `events` row and no ledger entry (rule
            # 10). The next run then cannot find it by key, and for a {top_seed} row (whose title
            # differs nightly) builds a second one beside the orphan.
            del user_report.breakdown[breakdown_mark:]  # drop any entries a prior failed attempt appended
            work_start = time.monotonic()
            deliver(retry_state)
            logger.debug(
                "{}: row '{}' delivery — waited {:.1f}s for write-lock, wrote {} librar(ies) in {:.1f}s",
                who,
                row_slug,
                work_start - lock_wait_start,
                libraries,
                time.monotonic() - work_start,
            )

    try:
        retry_idempotent(_deliver_locked, label=f"{who} delivery of {row_slug!r}")
    finally:
        # Separate from the replaceable UI breakdown: even a final uncertain attempt must not
        # leave an older snapshot eligible beyond a replacement we already confirmed.
        present = {(e.get("row_slug"), str(e.get("library_key"))) for e in user_report.breakdown[breakdown_mark:]}
        for (_account, _owner, row, library), entry in retry_state.confirmations.items():
            if (row, library) not in present:
                # A later retry can fail before reaching another library that already succeeded.
                # Its unattempted confirmation is still valid; popped/uncertain ones are absent.
                user_report.breakdown.append(entry)
        user_report.delivery_boundaries.extend(retry_state.boundaries.values())
    return not cancelled


def run_user(
    ctx: EngineContext,
    user: UserProfile,
    seed_index: dict[int, int],
    library_index: dict[MediaType, dict[int, int]],
    stored_labels: dict[str, str],
    user_report: UserRunReport,
    demand: requests_mod.RowDemand | None = None,
    order_work: list[tuple] | None = None,
    swept: int = 0,
    on_first_row: Callable[[], None] | None = None,
) -> bool:
    """Deliver every per-person row this user is in the audience of. Candidates are computed once
    and reused across rows; each row curates and delivers with its own size/media/recipe. Returns
    True when this person is a candidate for promotion: at least one row was delivered, or a row this
    run covers is out of season, or seasonal and in season, and its collection may need hiding.

    When ``demand`` is provided (requests are on), the candidates this user wanted but no delivery
    library holds are folded into it, so the run-wide request pass can ask Sonarr/Radarr for them.
    """
    cfg = ctx.config

    user_report.diff = CollectionDiff()
    # Started here, not after the `specs` computation below: `_remove_muted_and_retired` takes
    # `ctx.write_lock` (a Plex mutation, serialized across concurrent users), and that wait must land
    # inside `setup_s` like the other setup-time locks — otherwise it vanishes from both the row it
    # never reaches and the shared-setup total, understating the person's measured time by exactly the
    # lock contention this feature exists to explain. Runs on every call regardless of whether `specs`
    # ends up empty (see the `if not specs:` return below) — `user_report.setup_s` is only ever
    # assigned past that return, so a person with no active rows still reports `setup_s == 0.0`.
    setup_started = time.monotonic()
    _remove_muted_and_retired(ctx, user, cfg, user_report)

    # Every row that could still have a COLLECTION under this user's label — the predicate `sole_row`
    # actually needs, since it licenses delivery to treat a title mismatch as an in-place rename and
    # that is only safe when one collection could plausibly be there.
    #
    # Deliberately NOT filtered by scope or by mute:
    #   * scope — every row has its own cron, so every scheduled run is scoped. Counting the built set
    #     made row A's 3am cron claim "this user has one row", find row B's collection alone in that
    #     library (all their rows share one label; only the title tells them apart) and rebuild it as
    #     row A. Row B destroyed nightly, reported as an ordinary delivery.
    #   * mute — `_remove_muted_and_retired` runs just above and now reaches even a `{top_seed}` row,
    #     via its delivery-ledger ratingKey. But only when the ledger HAS one: a row delivered before
    #     the ledger existed, or one whose entry two rows both claim (dropped as ambiguous), is still
    #     left alone by design. Its collection is then still on the server, and excluding it here
    #     re-opens the same takeover through a different door.
    owned = [spec for spec in cfg.per_person_rows() if spec.is_for(user.plex_account_id)]
    specs = [s for s in owned if not _is_muted(user, s) and cfg.should_build(s) and not s.dormant]
    # Each AI row as THIS person sees it, so the recipe, pool key and theme reads all see their theme (#138).
    specs = [s.for_person(user.slug) for s in specs]
    # Rows out of season (discussion #124) build nothing, but their collections still have to be HIDDEN,
    # and promotion is where a row's `off` placement is applied — to people this returns True for. So
    # someone whose only row is out of season is still a promotion candidate; otherwise the row they had
    # in season would stay on their Home until its next one. Only in a run that covers the row: a run
    # scoped to another row must not make this person a candidate and re-place every row they have.
    # The midnight `rows.visibility` pass hides it on the day it turns over whatever runs that night.
    dormant = [s for s in owned if not _is_muted(user, s) and s.dormant and cfg.should_build(s)]
    # A seasonal row building tonight is owed the same pass: in a library where it finds nothing for this
    # season it delivers nothing, so that library keeps LAST season's collection, possibly promoted. Promotion
    # hides it (`pipeline.built_seasons`), but only for a person it reaches (#137 C-1).
    owes_hiding = bool(dormant) or any(s.season is not None for s in specs)
    # The same conditions, recorded per row rather than collapsed into one sentence. `reason`
    # explains the person; this attributes the decision to the ROW, which is what a rows-first run
    # view needs to place someone under the rows they were skipped for. Written on every path — a
    # user who builds successfully is in the tree too.
    user_report.rows_considered = {
        spec.slug: (
            "not_in_audience"
            if not spec.is_for(user.plex_account_id)
            else "muted"
            if _is_muted(user, spec)
            else "out_of_season"
            if spec.dormant
            else "due"
            if cfg.should_build(spec)
            else "not_due"
        )
        for spec in cfg.per_person_rows()
    }
    if not specs:
        # Mark the STATUS too, not just the live event: the pipeline's terminal event said "skipped"
        # while the persisted row kept its default "pending", so a reload showed a user stuck
        # mid-run forever.
        user_report.status = "skipped"
        user_report.reason = _why_no_rows(user, cfg)
        return owes_hiding
    emit(ctx, user.slug, "history", {})
    # Reuse a history the CALLER already filled, exactly as the shared-row path does. The server
    # pre-fills it from its watched-title cache, which turns the run's second complete per-user read
    # of the night into a no-op; a direct engine run leaves it empty and reads here as before.
    if not user.history:
        user.take_history(ctx.history_source.fetch(user))
    user_report.counts.history = len(user.history)

    # Decided BEFORE the policy is built, because a row set to skip a cold start is not this person's
    # row tonight at all: it must not seed a pool or appear in the trace.
    cold = len(user.history) < cfg.min_history
    # A read that failed cannot show someone is new. Where they already have a row built from their history,
    # leave it: a cold start would rewrite it as popular titles, or delete it where the row skips one.
    unread = cold and user.history_read_failed and _has_history_row(ctx, user, specs)
    if unread:
        user_report.status = "error"
        user_report.error = (
            "Their watch history could not be read, so their rows were left as they were. "
            "The next run that can read it rebuilds them."
        )
        logger.warning("{}: {}", user.username, user_report.error)
        specs = [spec for spec in specs if spec.ledger_row]
        if not specs:
            return owes_hiding
    elif cold:
        due = specs
        # A DELTA, not a total: `_remove_muted_and_retired` above appends to this same diff, so a
        # total would credit the skip with a muted row's deletion and tell the owner the skip removed
        # something when it removed nothing.
        deleted_before = len(user_report.diff.deleted) if user_report.diff else 0
        specs = _drop_cold_skipped_rows(ctx, user, cfg, specs, user_report)
        if not specs:
            # Every row they have skips a cold start. Their status stays `cold_start`, NOT "skipped":
            # the reason there is no row is that their history is thin, and `user.cold_start` (which
            # run_persistence derives from exactly this status) is what the Users page reads to say so.
            # Reporting "skipped" would clear that flag and leave the UI unable to explain the absence.
            user_report.status = "cold_start"
            deleted_now = len(user_report.diff.deleted) if user_report.diff else 0
            user_report.reason = _why_cold_skipped(user, cfg, due, deleted_now - deleted_before)
            # Nothing built, but a row of theirs out of season, or in season with last season's collection,
            # may still need hiding.
            return owes_hiding

    policy = RowPolicy(
        ctx=ctx,
        user=user,
        cfg=cfg,
        specs=specs,
        library_index=library_index,
        report=user_report,
        resolve=_rating_key_resolver(seed_index),
    )
    policy.load_watched_breakdown()
    library_of_watch, library_of_seed = _library_resolvers(ctx)

    # (media type, library key) -> the titles a cold-start person's rows were built with there.
    cold_built: dict[tuple[MediaType, str], set[int]] = {}
    cold_origins: dict[MediaType, set[str]] = {}
    try:
        if all(spec.ledger_row for spec in specs):
            # A requests or watchlist row is built from a ledger, not a pool: no seeds, no TMDB, no cold-start
            # fallback. A person whose only rows are ledger rows gathers nothing at all.
            if not unread:
                user_report.status = "cold_start" if cold else "ok"
        elif cold:
            _cold_start(policy, library_of_watch, library_of_seed)
        else:
            _warm_start(policy, demand, library_of_watch, library_of_seed)
    except NothingToBuildFrom as e:
        # A failed person, but kept a promotion candidate while a row of theirs is out of season: raising
        # took them out of promotion and left that row up. No type name in front: the message is either a
        # sentence or already names each source's own error type.
        user_report.status = "error"
        user_report.error = redact(str(e))
        logger.error("{}: pipeline failed ({})", user.username, user_report.error)
        return owes_hiding

    # Everything above is shared by every row this person has — the history read and the candidate
    # gather, which is where all AI spend happens. Closed here, before the first row is touched.
    user_report.setup_s = round(time.monotonic() - setup_started, 3)

    if not ctx.plex.sections_by_type():
        raise RuntimeError("no movie or show library found for delivery")

    # Cancelled while this person was still GATHERING — stop before writing anything to Plex.
    #
    # The only other check is at the top of `process`, which is enough at concurrency 1 but not at
    # 8: `pool.map` keeps eight people in flight, and each ran every Plex write to completion no
    # matter when Cancel was pressed. On a server answering a collection DELETE in ~17s that was
    # eight full row-writes — minutes of "Stopping…" with rows still being written. Here is the last
    # safe boundary before the writes begin: gathering is reads and LLM calls only, so stopping
    # costs nothing and leaves nothing half-applied. A person who has STARTED delivering still
    # finishes every row, which is the per-user transactionality a cancel must not break.
    if ctx.cancelled():
        user_report.status = "skipped"
        user_report.reason = "The run was cancelled before this person's rows were written."
        logger.info("{}: run cancelled before delivery — nothing written", user.slug)
        return False

    # One diff and label map for the whole user, accumulated across their rows (already holding any
    # muted-row deletions from above). Handed to delivery rather than returned from it: a row can
    # half-succeed across libraries, and a row that was created and labelled must reach
    # `stored_labels` even if a later write blows up — otherwise nobody's share filter excludes it
    # and it is visible to everyone (the leak we exist to fix).
    all_picks: list[Pick] = []
    delivered_any = False

    for spec in specs:
        with _row_timer(user_report, spec.slug):
            # A per-row override lets this one person resize or restyle this one row; each field falls
            # through to the row's own setting when unset. Row beats global — the same direction the
            # name template and the curation recipe resolve in.
            override = user.row_overrides.get(spec.slug)
            k = (override.size if override and override.size else None) or spec.size or cfg.row_size
            targets = target_sections(ctx.delivery_sections, spec)
            if spec.theme is not None:
                targets = _leave_uncovered_libraries(ctx, user, cfg, spec, targets, user_report)
            section_picks = _row_section_picks(policy, spec, targets, k, cold=cold)
            if cold and not spec.ledger_row:
                # Counted per library, and filed even when nothing was built: see `_record_cold_start_trace`.
                for section in targets:
                    cold_origins.setdefault(section_kind(section), set()).add(_cold_origin(spec))
                    built = cold_built.setdefault((section_kind(section), str(section.key)), set())
                    built.update(p.tmdb_id for p in (section_picks or {}).get(str(section.key), []))
            if section_picks is None:
                continue
            section_picks, picks = _stamp_row_picks(policy, spec, targets, section_picks)
            # Cancelled while this person was mid-delivery: stop before the NEXT row is written.
            #
            # Checking only before a person's first row is not enough at concurrency 8 — eight people are
            # mid-delivery when Cancel is pressed, and each finishing all of their rows on a PMS
            # answering in ~17s is minutes of a run that was asked to stop. A ROW is the real boundary:
            # it is delivered whole, so stopping between rows leaves nothing half-written and no
            # collection un-hidden. Within a row is where walking away would be unsafe, and that is
            # untouched.
            if ctx.cancelled():
                logger.info(
                    "{}: cancelled — stopping before '{}', rows already written are intact", user.slug, spec.slug
                )
                break
            emit(ctx, user.slug, "delivering", {"row": _row_log_name(spec), "picks": len(picks)})
            if not _deliver_row(
                policy,
                spec,
                picks,
                section_picks,
                sole_row=len(owned) == 1,
                stored_labels=stored_labels,
                order_work=order_work,
                on_first_row=on_first_row,
            ):
                # Cancelled while this row waited its turn for the write-lock — see `_deliver_row`.
                break
            # Only once the row is on the server: `picks` is the record of what this person was actually
            # recommended, and a row a cancel stopped is not that.
            all_picks.extend(picks)
            delivered_any = delivered_any or bool(picks)

    _record_cold_start_trace(user_report, cold_built, cold_origins)

    # Resolve the ratingKey of every pick before it is RECORDED, not just before it is delivered.
    #
    # A carried-forward pick is rebuilt from the database with `rating_key=0`
    # (`context_builder._previous_picks`), because the right key is per-library and only known once a
    # section is chosen. `delivery.deliver_rows` already corrects a COPY on its way to Plex, so
    # delivery was always right — but this list is what `run_persistence` writes back, so every reused
    # pick was stored with 0. On a settled server that is most of them: 94.6% of one real run.
    #
    # Nothing depended on the stored value until the pick list grew artwork keyed on `rating_key`, at
    # which point the posters silently fell back to a placeholder for almost every row. Each pick
    # carries its own `section_key`, so the lookup here is unambiguous — unlike at delivery, where a
    # pick can be offered to several sections in turn.
    all_picks = [_with_resolved_rating_key(ctx, pick) for pick in all_picks]
    user_report.picks = all_picks
    user_report.counts.picks = len(all_picks)
    _explain_empty_user(policy, specs, all_picks, swept)
    return delivered_any or owes_hiding  # nothing delivered and nothing to hide -> nothing to promote


def _row_section_picks(
    policy: RowPolicy,
    spec: RowSpec,
    targets: list,
    k: int,
    *,
    cold: bool,
) -> dict[str, list[Pick]] | None:
    """The picks for each library one row targets, or None when there is nothing to build or deliver.

    A requests or watchlist row is built from its ledger (and removes its own collections where it has
    nothing to show); every other row is curated from its own pool.
    """
    ctx, user = policy.ctx, policy.user
    if spec.requests_row:
        ledger = ctx.request_ledger
        if ledger is None:
            return None  # no source configured — the Rows page says so; nothing to build or remove
        if not ledger.complete:
            # A source that failed reads as "nothing there", so a partial ledger would rewrite the row with
            # only the titles that survived. Neither written nor removed; the run already logs each problem.
            logger.info(
                "{}: row '{}' left as it was — not every request source could be read", user.username, spec.slug
            )
            return None
        section_picks = build_requests_picks(policy, spec, targets, k, ledger, now=_run_now(ctx))
        return _picks_or_remove_empty(policy, spec, targets, section_picks, complete=True)
    if spec.watchlist_row:
        watchlist = ctx.watchlist_ledger
        if watchlist is None:
            return None  # Seerr is not configured — the Rows page says so; nothing to build or remove
        section_picks = build_watchlist_picks(policy, spec, targets, k, watchlist)
        return _picks_or_remove_empty(
            policy, spec, targets, section_picks, complete=watchlist.complete_for(user.plex_account_id)
        )
    groups = [(spec, targets)] if cold else policy.library_groups(spec, targets)
    built = [_pooled_section_picks(policy, group_spec, sections, k, cold=cold) for group_spec, sections in groups]
    if all(picks is None for picks in built):
        return None
    return {key: picks for section_picks in built if section_picks for key, picks in section_picks.items()}


def _picks_or_remove_empty(
    policy: RowPolicy, spec: RowSpec, targets: list, section_picks: dict[str, list[Pick]], *, complete: bool
) -> dict[str, list[Pick]] | None:
    """A ledger row's picks, removing its collection from each library where it has nothing to show.

    The one kind of row that REMOVES its collection when it has nothing to show: leaving it would keep
    watched titles sitting in it. Only on a COMPLETE read: a source outage reads as "nothing there" for
    everyone, and must never take everyone's row down.
    """
    if complete:
        for section in targets:
            if section_picks.get(str(section.key)):
                continue
            _remove_row_and_forget(policy.ctx, policy.user, policy.cfg, spec, policy.report, [section])
    if not any(section_picks.values()):
        return None
    return section_picks


def _pooled_section_picks(
    policy: RowPolicy,
    spec: RowSpec,
    targets: list,
    k: int,
    *,
    cold: bool,
) -> dict[str, list[Pick]] | None:
    """The picks for each of ``targets`` from this row's own pool, or None when every source it uses is down."""
    ctx, user = policy.ctx, policy.user
    pool_for_row: list[Candidate] = []
    taste: set[tuple[int, MediaType]] = set()
    if not cold:
        # This row's own pool: its sources, its media and its libraries — already narrowed to
        # all three BEFORE the pre-rank truncation, so nothing this row could show was cut by
        # candidates it could never show.
        pools = policy.pools_for(spec)
        if pools is None:
            return None  # every source this row uses is down; its siblings still deliver
        gathered, _, pool_for_row = pools
        taste = {(c.tmdb_id, c.media_type) for c in gathered} if spec.rewatch else set()
        row_label = _row_log_name(spec)
        emit(ctx, user.slug, "curating", {"candidates": len(pool_for_row), "row": row_label})
    return _build_section_picks(policy, spec, targets, k, cold=cold, pool_for_row=pool_for_row, taste=taste)


def _stamp_row_picks(
    policy: RowPolicy,
    spec: RowSpec,
    targets: list,
    section_picks: dict[str, list[Pick]],
) -> tuple[dict[str, list[Pick]], list[Pick]]:
    """Stamp each pick with its row and library, and record the title delivery will write per library.

    Returns the stamped ``section_picks`` and every pick flattened.
    """
    user, cfg, user_report = policy.user, policy.cfg, policy.report
    # Stamp each pick with the row AND the library it belongs to, so the user page can group picks
    # per row and the effectiveness report can split a multi-library row into one line per library.
    library_names = {str(section.key): getattr(section, "title", "") or "" for section in targets}
    section_picks = {
        key: [replace(p, collection_slug=spec.slug, section_key=key, library=library_names.get(key, "")) for p in sp]
        for key, sp in section_picks.items()
    }
    # Record the exact title delivery will write for EACH library, so the promote phase can apply
    # this row's placement/pin. Per library, because a {top_seed} OR {library_name} title differs
    # library to library. Must match delivery's `render_row_name(..., library_name) + marker` — same
    # section title in, or promote would look for a row delivery never wrote (it'd stay unhidden).
    #
    # Stamped BEFORE the write, and deliberately not rolled back when a cancel stops that write.
    # The two directions are not symmetric: an entry for a row we did not write is inert (no
    # collection on the server carries that title), while a MISSING one for a row that IS there
    # from a previous run drops it to `_promote_one`'s no-spec branch, which forces
    # `recommended=False` whatever the row's placement says — flipping a visibility flag against
    # the owner's configuration. Withholding it is the more dangerous of the two.
    title_template = resolve_row_template(spec, user, cfg)
    marker = row_marker(user.plex_account_id)
    picks = [pick for sp in section_picks.values() for pick in sp]
    for section_key, sp in section_picks.items():
        if sp:
            # This library's own picks when they carry a seed, else the ROW's — the same order
            # delivery uses (issue #84). It has to render byte-identically or promote looks
            # for a title delivery never wrote, and the row stays unhidden.
            seed_picks = seed_source(sp, picks)
            title = render_row_name(
                title_template,
                user,
                seed_picks,
                library_name=library_names.get(section_key, ""),
                fallback_name=spec.fallback_name,
            )
            if not title:
                # No name for this person in this library, so delivery will not write the row
                # either (issue #84). Stamping the empty string would map the bare marker onto
                # this row's spec, and every OTHER unnameable row of theirs would collide on
                # that same key — handing promote one arbitrary spec for all of them.
                continue
            key = (section_key, title + marker)
            # Two of this person's rows rendering ONE title in one library is unrecoverable
            # silently: they share a label and a per-account marker, so delivery's title match
            # hands the second row the first row's collection and overwrites its membership —
            # one row simply vanishes, and this map collapses to whichever stamped last.
            # Borrowing the row's seed made this reachable in a new shape (two rows whose
            # templates render alike, both seedless in this library). Nothing can be done
            # about it here without breaking lockstep with delivery, which renders the same
            # title independently — but a collision that names itself in the log is one
            # somebody can act on.
            if user_report.placement_titles.get(key, spec.slug) != spec.slug:
                logger.warning(
                    "{}: rows '{}' and '{}' both render '{}' in '{}' — they share one "
                    "collection there, and only the last one written survives. Give one of "
                    "them a distinct name.",
                    user.username,
                    user_report.placement_titles[key],
                    spec.slug,
                    title,
                    library_names.get(section_key, section_key),
                )
            user_report.placement_titles[key] = spec.slug
    return section_picks, picks


def _explain_empty_user(
    policy: RowPolicy,
    specs: list[RowSpec],
    all_picks: list[Pick],
    swept: int,
) -> None:
    """Set the reason a person got nothing, and log the line an operator is asked about most."""
    ctx, user, cfg, user_report = policy.ctx, policy.user, policy.cfg, policy.report
    # Only when nothing else already explains this person: the skip and cancellation reasons are more
    # specific than anything this can say, and they are set before the rows are walked. A seasonal row that
    # built nothing comes first: it leaves no selection entry, so the sentence below cannot see it. Only for a
    # person who got NOTHING: the Runs page reads this reason as "why they got nothing", in place of their pick
    # counts (`recent-runs.tsx`, `user-panel.tsx`, `run-user-trace.tsx`), so an empty seasonal row beside a row
    # that delivered must not set it.
    if user_report.reason is None and not all_picks:
        empty = [spec for spec in specs if spec.season is not None or spec.theme is not None]
        seen = policy.zero_pct_exclusions() if empty else set()
        several = len(empty) > 1
        reasons = [why for spec in empty if (why := _why_season_row_empty(ctx, spec, seen=seen, several=several))]
        reasons += [f"Their row was left as it was. {why}" for why in policy.held_for_setup.values()]
        user_report.reason = " ".join(dict.fromkeys(reasons)) or None
    if user_report.reason is None:
        user_report.reason = _why_nothing_rebuilt(user_report.trace.get("selection") or [])
    if not all_picks:
        # "My row is empty / hasn't changed" is the most common thing an operator gets asked, and
        # the answer is always somewhere in this chain — no watch history, no seeds from it, no
        # candidates from the sources, or nothing of the candidates actually in their libraries.
        # Without the counts this line said only that it happened, sending the operator to the trace.
        counts = user_report.counts
        # The removal paths above record into `diff.deleted` (a dry run too, where it is a preview),
        # so "left as they are" is only true when this run removed nothing for the person. The sweep of
        # unhideable rows is added to that diff by the caller afterwards, so it comes in as `swept`.
        removed = (len(user_report.diff.deleted) if user_report.diff else 0) + swept
        if removed:
            verb = "would remove" if cfg.dry_run else "removed"
            outcome = f"{verb} {removed} row(s) this run; any other rows are left as they are"
        else:
            outcome = "existing rows are left as they are"
        logger.warning(
            "{}: no picks produced — {} (history={} seeds={} candidates={} in_library={}){}",
            user.username,
            outcome,
            counts.history,
            counts.seeds,
            counts.candidates,
            counts.in_library,
            f" — {user_report.reason}" if user_report.reason else "",
        )


def _claimed_this_run(user_report, *, other_than: str | None = None) -> set[tuple[str, int]]:
    """(library_key, ratingKey) pairs this run has already delivered to for this user, for any row or, with
    ``other_than``, for every row but that one.

    Delivery may retitle a collection the ledger names — so a key that has ALREADY been written this
    run must not be offered to a second row, or the later row takes over the earlier one's brand-new
    collection. Reachable because Plex ratingKeys are reused rowids and the sweep frees ids mid-run.
    """
    return {
        (str(entry.get("library_key") or ""), int(entry.get("rating_key") or 0))
        for entry in (user_report.breakdown or [])
        if entry.get("rating_key") and (other_than is None or entry.get("row_slug") != other_than)
    }


def run_shared(
    ctx: EngineContext,
    spec: RowSpec,
    users: list[UserProfile],
    seed_index: dict[int, int],
    stored_labels: dict[str, str],
    report,
    order_work: list[tuple] | None = None,
    on_first_row: Callable[[], None] | None = None,
) -> tuple[UserRunReport, UserProfile | None]:
    """Deliver one shared 'popular on this server' row from AGGREGATE history.

    Owns its own report row and its own error handling, so one shared row failing never stops the
    others and never leaves the run unaudited. Returns ``(user_report, agg)`` — the synthetic
    profile is a promotion candidate when a row was delivered, else None.

    `on_first_row` is called each time one of this row's libraries stores its label, before the next
    library is written — so a new row is hidden from everyone outside its audience first
    (`pipeline._deliver_phase`). It must not raise.
    """
    started = time.monotonic()
    slug = f"{SHARED_SLUG_PREFIX}_{spec.slug}"
    user_report = UserRunReport(username=f"Shared · {spec.slug}", slug=slug)
    report.users.append(user_report)
    try:
        agg = _shared_row(ctx, spec, users, seed_index, stored_labels, user_report, slug, order_work, on_first_row)
    except Exception as e:  # one shared row's failure never stops the next (rule 6 resume-safety)
        user_report.status = "error"
        user_report.error = describe_error(e)
        logger.exception("shared row '{}': failed", spec.slug)
        agg = None
    finally:
        user_report.duration_s = round(time.monotonic() - started, 2)
        # A shared row has no per-user terminal event, so a skip left the activity feed showing it
        # mid-flight forever and its reason nowhere on screen (issue #3). Emit its outcome like any
        # other participant in the run.
        if user_report.status == "skipped":
            emit(ctx, slug, "skipped", {}, user_report.reason)
    return user_report, agg


def _shared_row(
    ctx: EngineContext,
    spec: RowSpec,
    users: list[UserProfile],
    seed_index: dict[int, int],
    stored_labels: dict[str, str],
    user_report: UserRunReport,
    slug: str,
    order_work: list[tuple] | None = None,
    on_first_row: Callable[[], None] | None = None,
) -> UserProfile | None:
    """Build and deliver the shared row's picks (the body ``run_shared`` guards).

    A row with a theme is per-person only (#138): it is skipped here, never built as an ordinary shared row.

    A title only qualifies once at least ``spec.min_watchers`` distinct people in the audience have
    watched it, so no single person's viewing can reach a public row. Reasons are aggregate-framed —
    never "because you watched X", since there is no single "you".
    """
    if spec.theme is not None:
        logger.warning("shared row '{}' has a theme, which only a per-person row can follow; skipped", spec.slug)
        user_report.status = "skipped"
        user_report.reason = SHARED_AI_ROW_REASON
        user_report.reason_code = SkipReason.INCOMPATIBLE_SHARED_TEMPLATE
        return None
    cfg = ctx.config
    audience = [u for u in users if spec.is_for(u.plex_account_id)]
    if not audience:
        user_report.status = "skipped"
        user_report.reason = "Nobody in this row's audience is enabled, so there was no history to build it from."
        user_report.reason_code = SkipReason.NO_ENABLED_AUDIENCE
        return None

    base_resolve = _rating_key_resolver(seed_index)

    def resolve(item: WatchedItem) -> int | None:
        return item.tmdb_id or base_resolve(item)

    # Count DISTINCT watchers per title across the audience; keep only titles enough people watched.
    watchers: dict[tuple[int, MediaType], set[int]] = {}
    example: dict[tuple[int, MediaType], WatchedItem] = {}
    for user in audience:
        # Reuse the history run_user already fetched rather than re-fetching
        # it per shared row — that was S*A redundant PMS calls. Fall back to a fetch only
        # when it's empty (a user with genuinely none, or whose per-user pass errored before fetching).
        user_history = user.history or [item for item in ctx.history_source.fetch(user) if not item.only_played_earlier]
        for item in user_history:
            tmdb_id = resolve(item)
            if tmdb_id is None:
                continue
            key = (tmdb_id, item.media_type)
            watchers.setdefault(key, set()).add(user.plex_account_id)
            example.setdefault(key, item)
    # Hard floor of 2, regardless of config: a public row must never be shaped by one person's
    # viewing, so a title needs at least two distinct watchers even if the row was set to 1.
    threshold = max(2, spec.min_watchers)
    agg_history = [example[key] for key, who in watchers.items() if len(who) >= threshold]
    user_report.counts.history = len(agg_history)

    agg = UserProfile(
        username="Everyone",
        plex_account_id=0,
        user_type=UserType.SHARED,
        slug=slug,
        history=agg_history,
    )
    if not agg_history:
        user_report.status = "skipped"
        # The commonest cause by far is a shared row whose audience is smaller than the floor, where
        # it is arithmetically unreachable — so say which it is rather than leaving someone to
        # conclude the app is broken (issue #3).
        #
        # "in this row's audience" is the honest phrase, NOT "enabled": `users` has already been
        # narrowed to people who are enabled AND not paused, then narrowed again by spec.audience.
        # Saying "only 1 user is enabled" to someone looking at ten enabled users on the Users page
        # is exactly the kind of confidently-wrong explanation that sends them back to the tracker.
        who = f"{len(audience)} {'person' if len(audience) == 1 else 'people'}"
        user_report.reason = (
            f"No title has been watched by {threshold} or more of the {who} in this row's audience yet. "
            f"A shared row is built only from titles several people have watched, so it needs {threshold} "
            f"of them with some viewing in common."
            if len(audience) >= threshold
            else f"A shared row needs at least {threshold} people with overlapping viewing, but only {who} "
            f"{'is' if len(audience) == 1 else 'are'} in this row's audience and active in runs (enabled, "
            f"not paused), so it can never build. Add more people to the audience, or make this a "
            f"per-person row so each of them gets their own."
        )
        user_report.reason_code = (
            SkipReason.INSUFFICIENT_COMMON_HISTORY
            if len(audience) >= threshold
            else SkipReason.INSUFFICIENT_ACTIVE_AUDIENCE
        )
        logger.info("shared row '{}': no title watched by >= {} people yet", spec.slug, threshold)
        return None

    # "Popular on this server" is a COUNT, not a recommendation — so nothing is searched for and no
    # LLM is asked.
    #
    # Deriving SEEDS from the pooled history and running the same TMDB-similar + web-search
    # pipeline a per-person row uses would be wrong here. `_gather_pool` excludes the seeds from its own results (a
    # recommendation you have already watched is the thing a row shouldn't surface), and here the
    # seeds ARE the popular titles — so the most-watched titles on the server were structurally
    # barred from the row named after them, and every pick was a similar-title suggestion hard-stamped
    # "Popular on this server". On a live server that cost ~10k AI tokens and a minute a night to
    # produce a list this `sorted()` answers exactly (owner decision, 2026-08-13).
    # The owner's server-wide block list still applies, in this one place: blocking simply keeps the
    # title out, which is what the setting claims to do. Never the union of everyone's personal blocks:
    # a shared row is public, and one person's block must not reshape what everyone else sees.
    blocked = set(cfg.blocked_shared_seeds)
    season = _list_titles(ctx, spec)
    if spec.season is not None and season is None:
        user_report.status = "skipped"
        user_report.reason = (
            f"The {spec.season.name} films could not be read tonight, so this seasonal row was left as it was. "
            "It rebuilds on the next run that can read them."
        )
        return None
    ranked_titles = sorted(
        (
            (key, len(who))
            for key, who in watchers.items()
            if len(who) >= threshold
            and key[0] not in blocked
            # A seasonal shared row counts its season's titles and nothing else.
            and (season is None or season.contains(key[0], key[1]))
        ),
        # Watcher count, then title as a stable tiebreak so a re-run reproduces the same row rather
        # than reshuffling everything that drew level.
        key=lambda kv: (-kv[1], example[kv[0]].title.lower()),
    )
    # Record WHY the row looks like this: there is no search to leave a trace, but a tally has
    # plenty to show.
    user_report.trace["history"] = {
        "total": len(agg_history),
        "recent": [
            {
                "title": f"{example[key].title}: {n} people watched it",
                "media": key[1].value,
                "library": "",
                "year": example[key].year,
                "watched_at": None,
                "rating": None,
                "rating_blocked": False,
            }
            for key, n in ranked_titles[:_TRACE_HISTORY_SAMPLE]
        ],
        "watched_movies": sum(1 for key, _ in ranked_titles if key[1] is MediaType.MOVIE),
        "watched_shows": sum(1 for key, _ in ranked_titles if key[1] is MediaType.SHOW),
        "watched_by_library": {},
    }
    k = spec.size
    targets = target_sections(ctx.delivery_sections, spec)
    library_names = {str(section.key): getattr(section, "title", "") or "" for section in targets}
    # Built PER LIBRARY, exactly like a per-person row: each targeted library gets its own full k from
    # its own contents, so a 'both' row can never come back all-movies-no-shows.
    section_picks: dict[str, list[Pick]] = {}
    for section in targets:
        kind = section_kind(section)
        sec_idx = ctx.section_index.get(str(section.key), {})
        sec_picks: list[Pick] = []
        for (tmdb_id, media_type), count in ranked_titles:
            if media_type is not kind:
                continue
            # In THIS library, or it is not on offer: the row is what the server has and people
            # watched, never something it would have to acquire.
            rating_key = sec_idx.get(tmdb_id)
            if rating_key is None:
                continue
            item = example[(tmdb_id, media_type)]
            sec_picks.append(
                Pick(
                    tmdb_id=tmdb_id,
                    rating_key=rating_key,
                    title=item.title,
                    rank=len(sec_picks) + 1,
                    # The real number, not a fixed label. It is the entire reason the title is here,
                    # and a constant "Popular on this server" would be untrue of every pick it sat on.
                    reason=f"{count} people watched it",
                    media_type=media_type,
                    collection_slug=spec.slug,
                    section_key=str(section.key),
                    library=library_names.get(str(section.key), ""),
                    # No `sources`: the reason already says "19 people watched it", which IS the
                    # provenance, and a second line reading "suggested by watched" only repeated it
                    # more clumsily. seed_* stay None too, so a {top_seed} name template still has
                    # nothing to surface and a shared row can never be titled after one person.
                    year=item.year,
                )
            )
            if len(sec_picks) >= k:
                break
        if sec_picks:
            # `pick_order` is presentation and still applies. "Highest rated" has no score to sort on
            # here — no TMDB lookup happens — so it leaves the popularity order alone, which is the
            # honest fallback for a row whose ranking IS the count.
            section_picks[str(section.key)] = _apply_order(
                sec_picks, spec.pick_order, row_slug=spec.slug, user_slug="", run_day=ctx.run_day
            )
    picks = [pick for sp in section_picks.values() for pick in sp]
    if spec.season is not None and not picks:
        who = f"{len(audience)} {'person' if len(audience) == 1 else 'people'}"
        user_report.reason = _why_season_row_empty(
            ctx, spec, audience=f"has been watched by {threshold} or more of the {who} in its audience yet"
        )
    user_report.diff = CollectionDiff()
    emit(ctx, slug, "delivering", {"picks": len(picks)})
    artist = _drawn_posters(ctx, agg, picks, cfg, spec, section_picks)

    def deliver(retry_state: RowDeliveryRetry) -> None:
        deliver_rows(
            ctx.plex,
            agg,
            picks,
            cfg,
            spec,
            sole_row=True,  # one shared row per label
            dry_run=cfg.dry_run,
            stored_labels=stored_labels,
            diff=user_report.diff,
            sections=ctx.delivery_sections,
            section_index=ctx.section_index,
            section_picks=section_picks,
            breakdown=user_report.breakdown,
            poster_artist=artist,
            order_work=order_work,
            on_write=lambda counts: emit(ctx, slug, "delivering", counts),
            on_label_stored=on_first_row,
            written_details=_written_details(ctx, slug, spec.slug),
            retry_state=retry_state,
            plex_sort=plex_sort(spec),
        )

    delivered = _deliver_with_retry(
        ctx, user_report, who=slug, row_slug=spec.slug, libraries=len(section_picks), deliver=deliver
    )
    if delivered:
        # Only once delivery returned: a failed row must not be saved listing picks it never wrote.
        user_report.picks = picks
        user_report.counts.picks = len(picks)
        user_report.status = "ok"
    else:
        user_report.status = "skipped"
        user_report.reason = "The run was cancelled before this row was written."
    # A cancelled row is still offered for promotion: without it a seasonal row reads as built nowhere and is
    # hidden as out of season, so cancelling a run would take down a row that is on screen.
    return agg if picks else None


# Below this, a title is in the pool because TMDB mentioned it somewhere near the bottom of a list,
# not because it resembles anything the person watched. A row of four genuinely-similar titles is
# worth more than ten where six are filler — and filler is what a beta user saw when a medical drama
# produced The Sandman, Servant and Torchwood, each captioned "Because you watched The Pitt".
MIN_FILLER_AFFINITY = 0.35
#: The sources that measure how close a title is to the watch it came from. A title another source also vouches
#: for (discover, Trakt, web search, a season, a theme) stays, whatever that measure says.
_MEASURED_SOURCES = frozenset({"tmdb_similar"})


def _too_loose(candidate: Candidate, named: frozenset[TitleKey]) -> bool:
    """Whether a title is too loosely related to the person's watches to go in a row. ``named`` are the titles
    an AI row's theme names, which are never refused."""
    return (
        candidate.affinity < MIN_FILLER_AFFINITY
        and candidate.sources <= _MEASURED_SOURCES
        and (candidate.media_type, candidate.tmdb_id) not in named
    )


def _log_row_provenance(
    user: UserProfile,
    spec: RowSpec,
    section,
    picks: list[Pick],
    pool: list[Candidate],
    too_loose: list[Candidate],
    wanted: int,
) -> None:
    """Explain a finished row in the log: what went in, and what was rejected as too loose.

    A beta user reported a medical-drama row full of fantasy, and answering "why?" meant querying
    TMDB by hand — nothing in the log said where any pick came from or how strong the claim was. One
    DEBUG block per row makes the same question answerable from a downloaded log.
    """
    label = f"{user.username}/{spec.slug}@{getattr(section, 'title', '?')}"
    if not picks:
        logger.debug("{}: no picks — {} candidates, none worth delivering", label, len(pool))
        return
    logger.debug("{}: {} picks from {} candidates (row size {})", label, len(picks), len(pool), wanted)
    for pick in picks:
        logger.debug(
            "  #{} {} — {} · {} · affinity {:.2f}",
            pick.rank,
            pick.title,
            f"seed {pick.seed_title}" if pick.seed_title else "no seed",
            "+".join(pick.sources) or "source not recorded",
            pick.affinity,
        )
    if len(picks) < wanted:
        # The row is deliberately short: the floor kept the tail out. Say so, or it reads as a bug — a short
        # row is the floor working, not the pipeline failing. A title carried from an earlier night can be
        # below the floor and still in the row, so it is not named as rejected.
        delivered = {(p.tmdb_id, p.media_type) for p in picks}
        rejected = [c for c in too_loose if (c.tmdb_id, c.media_type) not in delivered]
        logger.info(
            "{}: row is {} short of {} — {} candidate(s) were too loosely related to deliver{}",
            label,
            wanted - len(picks),
            wanted,
            len(rejected),
            f" (closest rejected: {max(rejected, key=lambda c: c.affinity).title})" if rejected else "",
        )


def _pad_picks(
    picks: list[Pick],
    ranked: list[Candidate],
    k: int,
    *,
    then: list[Candidate] | None = None,
    theme_name: str | None = None,
    theme_reasons: dict[TitleKey, str] | None = None,
    theme_named: frozenset[TitleKey] = frozenset(),
) -> list[Pick]:
    """Top up a short row from the ranked pool (never invents titles), and from ``then`` once it runs out."""
    out = list(picks)
    for pool in (ranked, then or []):
        have = {(p.tmdb_id, p.media_type) for p in out}  # movie 1399 and TV 1399 are different titles
        fillers = picker.build_picks(
            [c for c in pool if (c.tmdb_id, c.media_type) not in have],
            k - len(out),
            theme_name=theme_name,
            theme_reasons=theme_reasons,
            theme_named=theme_named,
        )
        for f in fillers:
            out.append(replace(f, rank=len(out) + 1))
    return out
