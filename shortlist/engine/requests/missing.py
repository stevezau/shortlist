"""Request missing picks: ask for titles the curator wanted that the library lacks.

The engine already drops every candidate that isn't in a delivery library (``filter_candidates``);
this module keeps a record of those drops instead, ranks them by how many people wanted them and how
well-regarded they are, and — only when the owner has turned requests on — asks for the top few. It
never touches Plex, so it lives entirely outside the privacy machinery: a request pass can fail
without affecting a single row's visibility.

Two routes, chosen by ``RequestConfig`` and never both at once: straight to Radarr/Sonarr
(``clients/arr.py``), or as a request in Overseerr/Jellyseerr (``clients/seerr.py``), which then
drives those apps under its own rules. Each seam below branches once, at the top.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import NamedTuple

from loguru import logger

from shortlist.engine.clients import http_retry
from shortlist.engine.clients.arr import ArrError, ArrNotSentError, ArrRefusedError, RadarrClient, SonarrClient
from shortlist.engine.clients.mdblist import (
    RATING_CACHE_TTL_S,
    VOTE_SOURCES,
    MdbListClient,
    MdbListRateLimitError,
    MdbListUnavailableError,
)
from shortlist.engine.clients.seerr import SeerrClient, SeerrError, SeerrNotSentError, SeerrRefusedError
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.models import (
    DEFAULT_DISPLAY_LANGUAGE,
    OTHER_LANGUAGE_BAR_GAP,
    ArrTarget,
    Candidate,
    MediaType,
    MissingTitle,
    RequestConfig,
    RequestOutcome,
    RequestReport,
    RequestStatus,
    RequestWhy,
    SeerrTarget,
    TitleKey,
)
from shortlist.engine.picking.limits import LookupGuard
from shortlist.engine.requests.alloc import allocate
from shortlist.engine.requests.holds import held_detail, hold_reason
from shortlist.engine.requests.show_seasons import tmdb_request_seasons, tmdb_season_airing

AcquisitionGuard = Callable[
    [str, MissingTitle, RequestConfig], AbstractContextManager[Callable[[RequestOutcome], None] | None]
]

# When gating on a non-TMDB source, only so many candidates are rated on MDBList per run, so a large
# missing pool can't blow the daily cap (each title's whole rating set is cached, so re-runs mostly
# hit the cache). It scales with `requests.max_per_run` so that raising the cap really does let a run
# look harder — but it does NOT bottom out at the cap, and that floor is the important part.
#
# `max_per_run` means "how many to auto-send per run"; everything qualifying beyond it overflows into
# the Waiting inbox rather than being lost. So it is a SEND rate, and the owner sets it low on purpose
# — 3 a night is a perfectly sane answer to "how much should this add to my library". Deriving the
# evaluation depth from it alone made a modest send rate also mean "and barely look", which is not
# what the setting says and not what anyone choosing 3 is asking for. The floor is what keeps the two
# apart: a run figures out the field properly, sends `max_per_run` of it, and queues the rest.
#
# 100, because about 10% of rated titles pass: 100 lookups find about ten, and cost about 10% of
# MDBList's free daily allowance on a nightly run.
#
# The quota is protected by the rate-limit fallback below (a 429 stops the gate, falls back to TMDB
# for the whole run and raises an owner notification), not by quietly honouring a smaller number than
# the owner asked for.
_LOOKUP_HEADROOM = 4
_MIN_LOOKUP_POOL = 100


def _walk_limit(budget: int) -> int:
    """A hard stop on how far the gate will WALK, distinct from what it may SPEND.

    Quota is capped by the caller's budget; this only bounds the pathological pool whose head is
    thousands of already-cached titles, where every step is a cheap local read and the loop would
    otherwise scan the lot.

    Derived, never flat, because the head is made of cached ratings and its length is a function of
    the spend rate. Two things pile up in front of the frontier, and the walk has to clear BOTH or the
    row is starved by its own cache:

        deferred rejects   budget/day for _REJECT_RECHECK_TTL_S   (60 days)
        near misses        budget/day for RATING_CACHE_TTL_S      (7 days, the normal re-check)

    Plus one more budget, so a run always has room to reach that much NEW ground beyond the head.
    """
    days = (_REJECT_RECHECK_TTL_S + RATING_CACHE_TTL_S) // (24 * 3600)
    return budget * (days + 1)


# How long a title that missed the rating floor by MORE than `_NEAR_MISS` keeps its cached score,
# instead of the usual week.
#
# Ratings cache for 7 days, so in a steady state the number of titles expiring each night equals the
# number rated each night, which equals the budget: the whole allowance would go on re-rating the
# same high-demand rejects and the walk would stop advancing. A title 0.5 below the bar does not climb
# over it in a week, so re-asking is pure cost. Near misses are deliberately NOT deferred: those are
# the ones that genuinely can cross, so they keep the normal weekly re-check.
#
# It defers RE-FETCHING, never the verdict: the score stays readable, so lowering `min_rating` still
# admits a deferred title on the very next run, for free.
_NEAR_MISS = 0.5
_REJECT_RECHECK_TTL_S = 60 * 24 * 3600


def _lookup_budget(max_per_run: int) -> int:
    """How many BILLABLE MDBList lookups this run may spend, from the owner's own request cap.

    A budget of calls, not of titles: cached ratings cost nothing and are walked past for free (see
    ``_gate_by_source``), so this is the number of titles the run may rate that it has not rated
    recently — which is what MDBList's daily allowance actually meters.
    """
    return max(_MIN_LOOKUP_POOL, max(0, max_per_run) * _LOOKUP_HEADROOM)


# Demand accumulator: TitleKey -> the missing title and how many users wanted it. The
# pair, never the bare id — movie 1399 and TV 1399 are different titles (see filter_candidates).
DemandMap = dict[TitleKey, MissingTitle]

# One demand map PER ROW, keyed by row slug, in run order. `min_demand` is a per-row floor, so a
# single flat map would have a row set to "3 people" counting wanters from other rows entirely.
RowDemand = dict[str, DemandMap]


def wanted_count(row_demands: Iterable[DemandMap], handled: set[TitleKey]) -> int:
    """How many titles the owner is missing: distinct across rows, and net of the ones already handled.

    DISTINCT, not a sum over rows: a title two rows want is one title the owner does not have. The live
    progress line and `RequestReport.wanted` both come from here, so they cannot disagree.

    Args:
        row_demands: Each row's demand map.
        handled: Titles already requested or turned down.
    """
    return len({key for demand in row_demands for key in demand if key not in handled})


def collect_missing(pool: list[Candidate], library_index: dict[MediaType, dict[int, int]]) -> list[Candidate]:
    """Candidates from the pool that no delivery library holds — the requestable titles.

    Mirrors ``filter_candidates``'s library test exactly (a title is 'present' iff its
    (tmdb_id, media_type) maps to a ratingKey), so the two can never disagree about what's missing.
    Watched/excluded/stale filtering is intentionally NOT applied: those shape one user's row, but a
    title being absent from the server is a fact about the server, and worth requesting regardless.
    """
    return [c for c in pool if library_index.get(c.media_type, {}).get(c.tmdb_id) is None]


def accumulate(
    demand: DemandMap,
    missing: list[Candidate],
    tags: set[str] | None = None,
    wanter: str | None = None,
    why: list[RequestWhy] | None = None,
) -> None:
    """Fold one user's missing candidates into the run-wide demand map, counting distinct wanters.

    ``tags`` are the request tags to attach to every title in this batch — the wanting user's own tag
    plus each row they're in the audience of. They accumulate across users, so a title three people
    want carries the union of all three users' (and their rows') tags when it's finally requested.

    ``wanter`` is the username whose taste surfaced these titles; it's collected into each title's
    ``wanters`` so the inbox can show WHO drove the demand, not just the count. ``why`` is the fuller
    provenance for the same batch (one entry per row that surfaced it, with the seed/source), merged
    and de-duplicated so the inbox can explain which row each request came from and why.
    """
    tags = {t for t in (tags or set()) if t}
    who = {wanter} if wanter else set()
    reasons = list(why or [])
    for c in missing:
        key = c.key
        existing = demand.get(key)
        if existing is None:
            demand[key] = MissingTitle(
                tmdb_id=c.tmdb_id,
                title=c.title,
                media_type=c.media_type,
                year=c.year,
                rating=c.rating,
                vote_count=c.vote_count,
                poster_path=c.poster_path,
                overview=c.overview,
                language=c.language,
                demand=1,
                tags=set(tags),
                wanters=set(who),
                why=list(reasons),
            )
        else:
            existing.demand += 1
            # A copy with no votes (Trakt carries none) has no rating to judge. The two are one measurement,
            # so they travel together, or the rating floors depend on who was processed first.
            if not existing.vote_count:
                existing.rating, existing.vote_count = c.rating, c.vote_count
            existing.year = existing.year or c.year
            # A title several people wanted may have arrived from a poster-less source for one of
            # them and a TMDB list for another — keep whichever copy actually has the artwork.
            existing.poster_path = existing.poster_path or c.poster_path
            existing.overview = existing.overview or c.overview
            # Same rule as the artwork: one person's copy may have come from Trakt (no language) and
            # another's from TMDB. Keep whichever copy actually knows, or the bar is picked blind.
            existing.language = existing.language or c.language
            existing.tags |= tags
            existing.wanters |= who
            for reason in reasons:
                if reason not in existing.why:
                    existing.why.append(reason)


# Sonarr's "how much of a show" modes that an Overseerr request, which takes only a season list, cannot express.
_OVERSEERR_UNSUPPORTED_MODES = ("pilot", "none")


def _within_year_window(year: int | None, min_year: int, max_year: int) -> bool:
    """Whether a candidate's release year falls inside the requested window.

    Both bounds are inclusive; ``<= 0`` disables that end (so ``0, 0`` accepts everything). A show's
    ``year`` is its first-air year (set at the candidate source). When a bound is active but the
    title has no year, it is excluded — a year restriction can't be judged against an unknown date,
    so the conservative choice is not to auto-request it.
    """
    if min_year <= 0 and max_year <= 0:
        return True
    if year is None:
        return False
    return (min_year <= 0 or year >= min_year) and (max_year <= 0 or year <= max_year)


def is_preferred_language(cfg: RequestConfig, language: str) -> bool:
    """Whether this title counts as one of the owner's preferred languages.

    An UNKNOWN language ("") counts as preferred, and that is a deliberate choice with a real cost,
    not a free one. Only `merge()`-built candidates lack a language — in practice Trakt, an opt-in
    source — because every TMDB list response carries `original_language`. We COULD resolve those:
    TMDB's detail endpoint has the field. What makes it the wrong trade is WHERE the answer is
    needed. The base gate runs over the whole demand pool (thousands of titles on a real server),
    before anything has been narrowed, so resolving there is a detail call per unknown title on every
    run. Doing it later — in `_enrich`, which already fetches that same cached payload for the gated
    few — would fix "prefer" and leave "only" judging the same title differently, which is worse than
    one rule applied consistently.

    So the rule is: unknown is preferred, deliberately permissive, so that enabling a second
    candidate source never silently stops it contributing. The year window makes the opposite call
    because a year bound is a hard restriction, where this is a preference.

    Consistency across rows is handled separately — see `_agree_on_language`.
    """
    return not language or language in cfg.preferred_languages


def _agree_on_language(rows: list[RowRequest]) -> None:
    """Give every row's copy of a title the language whichever row actually knows it.

    Per-row demand splits one title into one object per row, and each row's copy is built from its
    OWN users' candidates — so a title one row saw only via Trakt carries "" while another row's copy,
    found via TMDB, carries "ja". The two rows would then judge the same title against different
    bars, and in "only" mode the row holding the blank copy can request a title the owner said never
    to ask for.

    Runs BEFORE `_gate_rows`, unlike `_merge_across_rows` (tags/wanters/why), and that is the whole
    point: "only" mode drops at the base gate, so a fold that happens after it is already too late.

    Costs one pass over the pool and no API calls — it only moves knowledge the run already has.
    """
    known: dict[TitleKey, str] = {}
    for row in rows:
        for m in row.demand.values():
            key = m.key
            if m.language and not known.get(key):
                known[key] = m.language
    if not known:
        return
    for row in rows:
        for m in row.demand.values():
            if not m.language:
                m.language = known.get(m.key, "")


def other_language_bar(cfg: RequestConfig) -> float:
    """The auto-send rating bar a non-preferred title must clear, resolved for THIS row's config.

    Follows the row's own ``min_rating`` plus :data:`OTHER_LANGUAGE_BAR_GAP` until the owner sets a
    number, so a row that raises its base floor carries this bar up with it and the shipped default
    encodes the owner's taste rather than ours.

    CLAMPED to 10 and rounded to one decimal, and both matter:

    * ``min_rating`` may legally be up to 10, so the raw sum reaches 11.5 — a bar no rating can
      clear, which turns "prefer" into "hold back every other language" without ever saying so.
    * The settings API accepts two decimals (``7.25``), so an unrounded ``8.75`` would disagree with
      the ``8.8`` the settings screen shows for the same server.

    ``floor(x * 10 + 0.5) / 10`` rather than the obvious ``round(x, 1)``, because this rule has a
    second implementation — ``otherLanguageBar`` in ``web/src/lib/requests/request-language.ts`` — and the two
    have to agree on every input. They did not: Python's ``round`` is banker's rounding applied to the
    true binary value, while JavaScript's ``Math.round`` scales first and rounds half UP, so the pair
    disagreed by 0.1 on 42 of the 1001 two-decimal floors between 0 and 10 (``7.15`` → 8.6 against
    8.7). This expression is JS's ``Math.round`` spelled out, and matches it on all 1001. The engine
    is the source of truth; the TS mirrors it, and neither may be "tidied" alone.
    """
    if cfg.min_rating_other is None:
        return math.floor(min(10.0, cfg.min_rating + OTHER_LANGUAGE_BAR_GAP) * 10 + 0.5) / 10
    return cfg.min_rating_other


def language_allowed(cfg: RequestConfig, language: str) -> bool:
    """Whether a title in ``language`` may be asked for or offered at all.

    Only ``"only"`` mode ever answers False, and that is the one language decision that DISCARDS: a
    title dropped here never reaches the inbox, exactly like one below ``min_rating``. ``"prefer"``
    never drops — it holds back at the auto tier instead, where the reason survives onto the title
    and the owner can still say yes.

    An EMPTY preferred list in ``"only"`` mode rejects everything, unknown included. That is the one
    state where :func:`is_preferred_language`'s permissiveness has nothing to be permissive relative
    TO: "only these languages" with none listed reads as "nothing", and it is what the settings
    screen, the row editor and the reference table all promise. Without this, a server in that state
    still auto-sent every Trakt-sourced title — the copy and the code disagreeing on a path that adds
    titles to Radarr.

    That also decides how a POISONED setting behaves, and the direction is deliberate.
    `normalise_languages` degrades an unusable stored value to `()` rather than raising, so a corrupt
    list lands in exactly this branch: in ``"only"`` mode the run now requests NOTHING, where before
    it would have requested everything. Failing closed is the right way round here — this path adds
    titles to someone's library, and a run that asks for nothing is a visible non-event the owner can
    investigate, while a run that asks for everything is a mess to undo.
    """
    if cfg.language_mode != "only":
        return True
    if not cfg.preferred_languages:
        return False
    return is_preferred_language(cfg, language)


def _gate_rows(
    rows: list[RowRequest],
    handled: set[TitleKey],
    report: RequestReport,
    *,
    mdblist: MdbListClient | None,
    budget: int,
) -> list[tuple[str, RequestConfig, list[MissingTitle]]]:
    """Apply each row's base floors and then its rating gate, sharing one lookup budget between them.

    Each row gets an even share of what is LEFT rather than a fixed slice, so a row that spends
    little hands the rest on automatically — the same redistribution the slot allocator does.

    A spent MDBList quota (``ratings_rate_limited``) short-circuits every LATER row straight to TMDB:
    the allowance is gone for the day, so asking again can only produce another 429. Without it each
    row fired its own doomed request and logged its own "daily limit reached", turning one event into
    N wasted calls against an API already refusing us.
    """
    gated: list[tuple[str, RequestConfig, list[MissingTitle]]] = []
    # From the RUN's budget, not a row's share of it — see `_gate_by_source`. Every row walks past the
    # same run-wide rating cache, so every row gets the same allowance for getting past it.
    walk_limit = _walk_limit(budget)
    # TITLES dropped for language, deduplicated across rows — never a per-row sum. `report.wanted` is
    # a deduplicated set of keys, and the notification compares the two ("did the language setting
    # rule out EVERYTHING the run wanted?"). A sum counts a title two rows both wanted twice, so it
    # can exceed `wanted` and claim the language setting is the sole cause when it is not — the very
    # mis-attribution this counter exists to prevent, reintroduced one level up.
    dropped_language_keys: set[TitleKey] = set()
    # The most permissive row's demand floor, so the server can tell a zero the settings caused from
    # one the run's own population made impossible (see `RequestReport.demand_floor`). Taken across
    # rows, not per row: if ANY row could have passed a title, the floor was reachable this run.
    report.demand_floor = min((row.cfg.min_demand for row in rows), default=0)
    for index, row in enumerate(rows):
        in_play = [
            m
            for m in row.demand.values()
            if m.key not in handled
            and m.demand >= row.cfg.min_demand
            and _within_year_window(m.year, row.cfg.min_year, row.cfg.max_year)
        ]
        pool = [m for m in in_play if language_allowed(row.cfg, m.language)]
        # Counted separately from the demand/year drops, because the "nothing qualified" alert tells
        # the owner WHICH limit to loosen. A pool emptied by "only" mode would otherwise be reported
        # as their demand and year settings being too tight — advice they could follow forever
        # without effect.
        kept = {m.key for m in pool}
        dropped_language_keys |= {m.key for m in in_play} - kept
        report.pool_size += len(pool)
        report.pool_by_row[row.slug] = len(pool)
        share = -(-(budget - report.lookups_spent) // (len(rows) - index))  # ceiling division
        before_examined = report.examined
        if row.cfg.rating_source != "tmdb" and mdblist is not None and not report.ratings_rate_limited:
            qualifying = _gate_by_source(row.cfg, mdblist, pool, report, budget=share, walk_limit=walk_limit)
        else:
            qualifying = _gate_by_tmdb(row.cfg, pool)
            report.examined += len(pool)  # the TMDB gate reads the whole pool and bills nothing
        report.examined_by_row[row.slug] = report.examined - before_examined
        gated.append((row.slug, row.cfg, qualifying))
    report.dropped_by_language = len(dropped_language_keys)
    return gated


def _count_who_asked(rows: list[RowRequest], asked: dict[TitleKey, set[str]]) -> None:
    for row in rows:
        for title in row.demand.values():
            new = asked.get(title.key, set()) - title.wanters
            title.wanters |= new
            title.demand += len(new)


def reason_to_wait(
    cfg: RequestConfig, title: MissingTitle, *, no_tvdb: bool = False, hold: str = "", refusal: Refusal | None = None
) -> str:
    """Why this title waits for the owner whoever wants it, or "" when nothing keeps it from being sent.

    The one answer for a title a run found and for one somebody asked for. How many people want it, and how well it
    has to be rated, count only for a title nobody asked for (`_auto_eligible`).

    Args:
        cfg: The settings of the row that found it.
        title: The title, checked against the app (``excluded``).
        no_tvdb: Whether it is a show with no TheTVDB id (`shows_without_tvdb`).
        hold: What the owner's genre and tag filter matched (`holds.hold_reason`).
        refusal: A send of it refused lately with a `STANDING_REFUSALS` status.
    """
    via_arr, movie = cfg.target != "overseerr", title.media_type is MediaType.MOVIE
    if via_arr and movie and cfg.radarr is None:
        return "Radarr isn't fully set up. Connect it and pick a quality profile and root folder"
    if via_arr and not movie and cfg.sonarr is None:
        return "Sonarr isn't fully set up. Connect it and pick a quality profile and root folder"
    if not via_arr and cfg.overseerr is None:
        return "Overseerr isn't connected. Add its address and API key"
    if no_tvdb:
        return "no TheTVDB id on TMDB, and Sonarr needs one. Add this show in Sonarr yourself"
    if not via_arr and not movie and cfg.sonarr_monitor in _OVERSEERR_UNSUPPORTED_MODES:
        return "not possible through Overseerr: Pilot episode or Add unmonitored. Pick first or last seasons"
    if refusal and SendSetup.of(cfg, title.media_type).repeats(refusal.target):
        return f"refused when last sent, tried again in a week: {refusal.detail}"
    if title.excluded:
        # Named for the route: the Arrs call it an import-exclusion list and a *seerr calls it a blocklist, and a
        # reason that names the wrong one sends the owner to the wrong app to undo it.
        return "on the blocklist" if not via_arr else "on an Arr exclusion list"
    if hold:
        return held_detail(hold)
    if not language_allowed(cfg, title.language):
        return "not in a language you request"
    return ""


def _auto_eligible(
    cfg: RequestConfig,
    survivors: list[MissingTitle],
    blocked: Counter[str],
    no_tvdb: set[TitleKey] | None = None,
    holds: dict[TitleKey, str] | None = None,
    refused: dict[TitleKey, Refusal] | None = None,
) -> tuple[list[MissingTitle], list[MissingTitle]]:
    """Split one row's qualifying titles into ``(eligible, held_back)`` on its auto-send bar.

    Both lists are returned rather than deriving one from the other by membership: ``MissingTitle`` is
    a plain dataclass, so ``in`` compares by VALUE, and two distinct titles that happen to match
    field-for-field would collapse into one.

    The run cap is deliberately NOT applied here: allocation decides who gets the slots, so no row can
    fill the cap before another has been considered. A held-back title keeps its reason ON itself —
    that is what the DB row and the run trace carry, and the only answer to "why didn't THIS one go?".

    A title that can never land is held here, BEFORE allocation, rather than skipped at the send: a
    skip is recorded nowhere, so the same title qualified again the next night and took a slot again.
    That covers a route or media type with no app to send to, and ``no_tvdb`` — the shows Sonarr
    can never be sent (see :func:`shows_without_tvdb`), and a show on the *seerr route set to a mode it
    cannot take. ``refused`` are titles a send was refused for lately with a `STANDING_REFUSALS` status,
    keyed like ``already_handled``; each is held while the row would still send it the same way.
    ``holds`` are the titles the owner's genre/tag filter keeps out of auto-send (see :mod:`requests.holds`),
    each with what matched.
    """
    eligible: list[MissingTitle] = []
    held_back: list[MissingTitle] = []
    other_bar = other_language_bar(cfg)
    for m in survivors:  # already ranked best-first by the gate
        waits = reason_to_wait(
            cfg,
            m,
            no_tvdb=m.key in (no_tvdb or set()),
            hold=(holds or {}).get(m.key, ""),
            refusal=(refused or {}).get(m.key),
        )
        if not cfg.auto_send:
            reason = "auto-send is off"
        elif waits:
            reason = waits
        elif m.demand < cfg.auto_min_demand:
            reason = f"wanted by fewer than {cfg.auto_min_demand} people, your minimum for automatic sending"
        elif m.rating < cfg.auto_min_rating:
            reason = f"rated below {cfg.auto_min_rating}, your minimum for automatic sending"
        elif cfg.language_mode == "prefer" and not is_preferred_language(cfg, m.language) and m.rating < other_bar:
            reason = f"rating below the minimum for other languages ({other_bar})"
        else:
            eligible.append(m)
            continue
        blocked[reason] += 1
        m.detail = reason
        held_back.append(m)
    return eligible, held_back


class RowRequest(NamedTuple):
    """One row's slice of the request pass: its slug, its effective config, and its own demand map."""

    slug: str
    cfg: RequestConfig
    demand: DemandMap


def request_missing(
    base_cfg: RequestConfig,
    tmdb: TmdbClient,
    rows: list[RowRequest],
    *,
    dry_run: bool,
    min_write_interval: float = 1.0,
    already_handled: set[TitleKey] | None = None,
    asked: dict[TitleKey, set[str]] | None = None,
    mdblist: MdbListClient | None = None,
    acquisition_guard: AcquisitionGuard | None = None,
    recently_refused: dict[TitleKey, Refusal] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> RequestReport:
    """Auto-request the strongest missing titles per row; queue the rest for the owner to approve.

    Each row is gated on ITS OWN floors and its own share of the rating-lookup budget, so one row can
    neither spend the whole allowance nor take every slot. ``rows`` is in RUN ORDER, which decides the
    even-split remainder and which row claims a title several rows want.

    The two ceilings stay global and come from ``base_cfg``: ``max_per_run`` (the run's request cap)
    and the lookup budget derived from it. A row may only make itself more restrictive.

    Whoever ``asked`` for a title counts as one more person who wants it, in every row that found it.

    One title's failure never stops the rest: each is caught and recorded as its own outcome. Once
    ``cancelled`` answers True nothing more is sent, and the titles left go to the inbox.
    """
    report = RequestReport(warnings=list(base_cfg.incomplete_targets))
    # A title the owner already asked for or turned down is out of the running: one still downloading
    # is still "missing" and would take a slot every run, and a "no" has to stay a no.
    handled = already_handled or set()
    budget = _lookup_budget(base_cfg.max_per_run)
    # Before any floor, deduplicated across rows and net of handled titles: it tells "nothing was
    # missing" apart from "plenty was missing and your floors rejected all of it".
    report.wanted = wanted_count((row.demand for row in rows), handled)

    # Before any gate: "only" mode drops at the base gate, so a row holding a copy with no language
    # would otherwise request a title another row knows is excluded.
    _agree_on_language(rows)
    _count_who_asked(rows, asked or {})
    gated = _gate_rows(rows, handled, report, mdblist=mdblist, budget=budget)

    apps = DownloadApps(base_cfg, min_write_interval=min_write_interval)
    kept_keys = _reconcile(apps, tmdb, gated, report)
    # Before a copy is claimed and sent: it has to carry every row's evidence.
    _merge_across_rows(gated)

    blocked: Counter[str] = Counter()
    auto_by_row = _split_rows(tmdb, gated, kept_keys, report, blocked, recently_refused)
    cfg_by_row = {slug: cfg for slug, cfg, _ in gated}
    claims = allocate(
        auto_by_row,
        cap=base_cfg.max_per_run,
        row_caps={slug: cfg.max_per_row for slug, cfg in cfg_by_row.items()},
    )
    for slug, _m in claims:
        report.claimed_by_row[slug] = report.claimed_by_row.get(slug, 0) + 1
    _stamp_claiming_row(claims, [m for _, eligible in auto_by_row for m in eligible] + report.queued)
    _queue_overflow(base_cfg, auto_by_row, claims, cfg_by_row, report, blocked)
    if blocked:
        logger.info(
            "requests: {} queued rather than auto-sent — {}",
            sum(blocked.values()),
            "; ".join(f"{n} {reason}" for reason, n in blocked.most_common()),
        )

    if not claims:
        report.queued = _dedupe_queued(report.queued, set())
        _log_nothing_sent(report)
        return report

    report.outcomes = _send_claims(
        claims,
        cfg_by_row,
        tmdb,
        dry_run=dry_run,
        min_write_interval=min_write_interval,
        seerr=apps.seerr,
        acquisition_guard=acquisition_guard,
        cancelled=cancelled,
    )
    _record_sent(claims, report)
    _queue_failed(claims, report)
    report.queued = _dedupe_queued(report.queued, {m.key for m in report.sent})
    logger.info(
        "requests: {} of {} auto-{}, {} queued for approval ({} considered across {} row(s))",
        report.requested,
        len(claims),
        "would-send" if dry_run else "sent",
        len(report.queued),
        report.considered,
        len(rows),
    )
    return report


class DownloadApps:
    """The clients for the route a request takes, to ask what the apps on it already hold.

    What an app holds is a fact about the server, not about a row: per-row targets differ only in profile and root
    folder, so the server's own config names the app. Each client reads an app's lists once, so one of these serves a
    whole run, or a pass over many people's titles.

    ``lookups`` stops asking TMDB for shows' TVDB ids while it is down. A show with no id passes for one the app
    neither has nor excludes, so it is only for a pass that offers titles, never for one that sends them.
    """

    def __init__(
        self, cfg: RequestConfig, *, min_write_interval: float = 1.0, lookups: LookupGuard | None = None
    ) -> None:
        pace = min_write_interval
        self.seerr = SeerrClient(cfg.overseerr, min_write_interval=pace) if cfg.overseerr else None
        arrs = self.seerr is None
        self.radarr = RadarrClient(cfg.radarr, min_write_interval=pace) if arrs and cfg.radarr else None
        self.sonarr = SonarrClient(cfg.sonarr, min_write_interval=pace) if arrs and cfg.sonarr else None
        self.lookups = lookups


def _reconcile(
    apps: DownloadApps,
    tmdb: TmdbClient,
    gated: list[tuple[str, RequestConfig, list[MissingTitle]]],
    report: RequestReport,
) -> set[TitleKey]:
    """Ask the route's app what it already holds; return the keys still wanted. Fails open (see
    ``_apply_arr_state``)."""
    flat = [m for _, _, qualifying in gated for m in qualifying]
    seerr = apps.seerr
    if seerr is not None:
        kept, held, report.arr_present = _apply_seerr_state(flat, seerr)
        if seerr.blocklist_error:
            report.warnings.append(
                "Overseerr's blocklist could not be read, so a blocklisted title may be requested. "
                f"{seerr.blocklist_error}"
            )
    else:
        kept, held, report.arr_present = _apply_arr_state(tmdb, flat, apps.radarr, apps.sonarr, apps.lookups)
    if held:
        logger.info("requests: {} qualifying already in {} — dropped", held, "Overseerr" if seerr else "Sonarr/Radarr")
    return {m.key for m in kept}


def drop_what_apps_have(
    cfg: RequestConfig, tmdb: TmdbClient, titles: list[MissingTitle], apps: DownloadApps | None = None
) -> list[MissingTitle]:
    """The titles the configured app does not already hold, for a send outside a run.

    A title on its exclusion list or blocklist is kept with ``excluded`` set. A read that fails skips that check,
    as in a run.

    Args:
        cfg: The route to ask.
        tmdb: Used to find a show's TVDB id for Sonarr.
        titles: Changed in place.
        apps: The clients to ask with, shared by a pass that calls this once per person.

    Returns:
        The titles still wanted.
    """
    kept = _reconcile(apps or DownloadApps(cfg), tmdb, [("", cfg, titles)], RequestReport())
    return [title for title in titles if title.key in kept]


def _split_rows(
    tmdb: TmdbClient,
    gated: list[tuple[str, RequestConfig, list[MissingTitle]]],
    kept_keys: set[TitleKey],
    report: RequestReport,
    blocked: Counter[str],
    recently_refused: dict[TitleKey, Refusal] | None,
) -> list[tuple[str, list[MissingTitle]]]:
    """Enrich each row's surviving titles and split them on that row's auto-send bar.

    Returns each row's auto-eligible titles; the held-back ones go straight onto ``report.queued``.
    The run cap is not applied here, so no row can fill it before another has been considered.
    """
    auto_by_row: list[tuple[str, list[MissingTitle]]] = []
    hold_memo: dict[TitleKey, str] = {}
    card_guard = LookupGuard()  # one for the run, so a TMDB outage isn't waited out again for every row
    for slug, cfg, qualifying in gated:
        survivors = [m for m in qualifying if m.key in kept_keys]
        report.considered += len(survivors)
        report.considered_by_row[slug] = len(survivors)
        _enrich(tmdb, survivors, cfg.display_language, card_guard)
        # Both routes end at Sonarr for a show: the *seerr passes it on by TVDB id, and deletes it when
        # it has none (see `_request_one_seerr`).
        no_tvdb = shows_without_tvdb(tmdb, survivors) if cfg.target == "overseerr" or cfg.sonarr else set()
        holds = _holds(tmdb, survivors, cfg, hold_memo)
        eligible, held_back = _auto_eligible(cfg, survivors, blocked, no_tvdb, holds, recently_refused)
        report.queued.extend(held_back)
        auto_by_row.append((slug, eligible))
    return auto_by_row


def _stamp_claiming_row(claims: list[tuple[str, MissingTitle]], copies: list[MissingTitle]) -> None:
    """Record on every copy of a claimed title which row's target it went out under.

    ``why`` lists every row that wanted it, so it cannot answer that, and a later approval has to reuse
    this row or it files into a different folder. Every copy, because ``_dedupe_queued`` keeps the
    earliest, which is not necessarily the claimed one.
    """
    claimer_of = {m.key: slug for slug, m in claims}
    for copy in copies:
        owner = claimer_of.get(copy.key)
        if owner is not None:
            copy.row_slug = owner


def _queue_overflow(
    base_cfg: RequestConfig,
    auto_by_row: list[tuple[str, list[MissingTitle]]],
    claims: list[tuple[str, MissingTitle]],
    cfg_by_row: dict[str, RequestConfig],
    report: RequestReport,
    blocked: Counter[str],
) -> None:
    """Queue every auto-eligible title that no row won a slot for, naming the limit that bound."""
    won = {m.key for _, m in claims}
    for slug, eligible in auto_by_row:
        for m in eligible:
            if m.key in won:
                continue
            # The row's own limit is the cause only when the owner set it below the run cap and the row
            # reached it. A row that inherits the run cap is bound by the run, and naming the other
            # setting would send the owner to raise one that changes nothing.
            row_cap = cfg_by_row[slug].max_per_row
            row_bound = (
                row_cap is not None and row_cap < base_cfg.max_per_run and report.claimed_by_row.get(slug, 0) >= row_cap
            )
            m.detail = (
                f"this row's own limit ({row_cap}), held for your approval"
                if row_bound
                else f"over your per-run limit of {base_cfg.max_per_run}"
            )
            blocked[m.detail] += 1
            report.queued.append(m)


def _log_nothing_sent(report: RequestReport) -> None:
    """Say how far the run looked, not only what it found: a bare "0 qualifying" reads the same whether
    the floors emptied the pool, the gate rejected all it rated, or the lookup budget ran out first."""
    logger.info(
        "requests: {} qualifying, 0 auto-sent, {} queued for approval ({} past the floors, {} rated, {} live lookups)",
        report.considered,
        len(report.queued),
        report.pool_size,
        report.examined,
        report.lookups_spent,
    )
    if report.ratings_unavailable:
        logger.warning("requests: MDBList stopped answering, so titles it had not already rated were not requested")
    elif report.pool_size and not report.considered and report.examined < report.pool_size:
        logger.warning(
            "requests: the rating gate stopped {} titles into a pool of {} — nothing it rated "
            "cleared the rating floor. Raise requests.max_per_run to rate more per run, or lower it.",
            report.examined,
            report.pool_size,
        )


def _record_sent(claims: list[tuple[str, MissingTitle]], report: RequestReport) -> None:
    """Fill ``sent`` with the claims the app accepted; anything else must stay requestable."""
    accepted = {o.key: o.arr_slug for o in report.outcomes if o.status in ("requested", "would_request")}
    for slug, m in claims:
        key = m.key
        if key in accepted:
            m.arr_slug = accepted[key]
            report.sent.append(m)
            report.sent_by_row[slug] = report.sent_by_row.get(slug, 0) + 1


def _queue_failed(claims: list[tuple[str, MissingTitle]], report: RequestReport) -> None:
    """Put a send that failed, or was refused for something the owner can act on, in the inbox with why.

    Otherwise it is in neither ``sent`` nor ``queued`` and retries unseen every run. The other skips
    (already in the app, no TVDB id) are settled facts and would only be noise.
    """
    failed = {o.key: o for o in report.outcomes if o.status in ("error", *_REQUEUED_SKIPS)}
    # Every queued copy of a key takes the failure: `_dedupe_queued` keeps one of them and does not merge
    # `detail`, so a threshold note left on the keeper would hide it.
    queued_by_key: dict[TitleKey, list[MissingTitle]] = {}
    for queued in report.queued:
        queued_by_key.setdefault(queued.key, []).append(queued)
    for _, m in claims:
        key = m.key
        if key not in failed:
            continue
        copies = queued_by_key.get(key)
        if copies is None:
            copies = [m]
            report.queued.append(m)
        for copy in copies:
            copy.detail, copy.send_failed = failed[key].detail, failed[key].send_failed


def _merge_across_rows(gated: list[tuple[str, RequestConfig, list[MissingTitle]]]) -> None:
    """Give every row's copy of a title the tags, wanters and provenance of ALL of them.

    Per-row demand splits one title into one object per row, and only the claiming row's object is
    ever sent — so without this a title two rows wanted went to Radarr carrying one row's tag. That
    contradicts the documented contract ("the tags of every per-person row they're in") and breaks
    exactly the thing the tag is for: hanging Radarr/Sonarr rules on which rows asked.

    Demand stays each row's own — it is the floor `min_demand` is checked against, and merging it
    would let one row's popularity satisfy another row's threshold.
    """
    merged: dict[TitleKey, tuple[set[str], set[str], list[RequestWhy]]] = {}
    for _slug, _cfg, titles in gated:
        for m in titles:
            tags, wanters, why = merged.setdefault(m.key, (set(), set(), []))
            tags |= m.tags
            wanters |= m.wanters
            for reason in m.why:
                if reason not in why:
                    why.append(reason)
    for _slug, _cfg, titles in gated:
        for m in titles:
            tags, wanters, why = merged[m.key]
            m.tags = set(tags)
            m.wanters = set(wanters)
            m.why = list(why)


def _dedupe_queued(queued: list[MissingTitle], sent: set[TitleKey]) -> list[MissingTitle]:
    """One inbox row per title, however many rows wanted it — and none for a title already sent.

    Per-row demand means a title several rows want exists as several MissingTitle objects, one per
    row. `request_candidates` has a UNIQUE constraint on (tmdb_id, media_type), so two of them in
    `report.queued` would fail the whole inbox write, not just the duplicate.

    The earliest row's copy wins, matching the collision rule in `allocate`, but the others' evidence
    is folded in: the inbox exists to say WHO wanted a title and from WHICH row, and dropping a copy
    silently would drop half that answer. `demand` takes the max rather than the sum — a person in two
    rows is one person, and summing would inflate them into two.
    """
    first: dict[TitleKey, MissingTitle] = {}
    for m in queued:
        key = m.key
        if key in sent:
            continue  # it went out under another row; an inbox row would name a title Radarr has
        keeper = first.get(key)
        if keeper is None:
            first[key] = m
            continue
        keeper.tags |= m.tags
        keeper.wanters |= m.wanters
        keeper.demand = max(keeper.demand, m.demand)
        for reason in m.why:
            if reason not in keeper.why:
                keeper.why.append(reason)
    return list(first.values())


def _holds(
    tmdb: TmdbClient,
    titles: list[MissingTitle],
    cfg: RequestConfig,
    memo: dict[TitleKey, str],
) -> dict[TitleKey, str]:
    """Which of one row's titles the owner's genre/tag filter holds, and on what.

    Only asked when something could auto-send: with auto-send off every title waits anyway, so the
    filter has nothing to decide and costs no TMDB call. Each title is judged on its own kind's picks
    alone. ``memo`` spans the run's rows — the picks are global, and so is the rating source an
    exception reads, so a title several rows offer is judged once.
    """
    if not cfg.auto_send or not (cfg.hold_movies.picked or cfg.hold_shows.picked):
        return {}
    held: dict[TitleKey, str] = {}
    for m in titles:
        key = m.key
        if key not in memo:
            memo[key] = hold_reason(tmdb, m, cfg.holds_for(m.media_type))
        if memo[key]:
            held[key] = memo[key]
    return held


def _enrich(tmdb: TmdbClient, titles: list[MissingTitle], display_language: str, card_guard: LookupGuard) -> None:
    """Fill the inbox's IMDb deep-link, poster and synopsis for titles that survived the Arr drop.

    Deliberately after `_apply_arr_state`, not before — enriching first paid a TMDB detail call per
    title the very next line then discarded. All three are best-effort: a miss leaves the IMDb search
    fallback / a placeholder tile / no synopsis paragraph, never a failed run.
    """
    for m in titles:
        if not m.imdb_id:
            try:
                m.imdb_id = tmdb.imdb_id(m.tmdb_id, m.media_type) or ""
            except Exception as e:  # never fail the run for a link nicety
                logger.debug("imdb id lookup for {!r} failed: {}", m.title, e)
        if not m.poster_path:
            try:
                # `or ""` at the client: a title TMDB has no artwork for must not put None into the
                # NOT NULL column — it would fail the whole request-queue persist, not just this row.
                m.poster_path = tmdb.poster_path(m.tmdb_id, m.media_type)
            except Exception as e:  # never fail the run for a picture
                logger.debug("poster lookup for {!r} failed: {}", m.title, e)
        if not m.overview:
            try:
                # Hits the same detail endpoint the poster lookup just did, and `TMDBClient._get`
                # caches on path — so a title missing both pays one HTTP round-trip, not two.
                m.overview = tmdb.overview(m.tmdb_id, m.media_type)
            except Exception as e:  # never fail the run for a paragraph of text
                logger.debug("synopsis lookup for {!r} failed: {}", m.title, e)
    if display_language != DEFAULT_DISPLAY_LANGUAGE:
        _translate(tmdb, titles, display_language, card_guard)


def _translate(tmdb: TmdbClient, titles: list[MissingTitle], language: str, guard: LookupGuard) -> None:
    """Put each title's card text into ``language``. One that can't be read keeps its English, marked unread."""
    unread = 0
    for m in titles:
        got = guard.call(f"{m.media_type} {m.tmdb_id}", lambda m=m: tmdb.card_text(m.tmdb_id, m.media_type, language))
        if got is None:
            m.text_unread = True
            unread += 1
        elif text := got[0]:
            m.title = text.title or m.title
            m.overview = text.overview or m.overview
            m.poster_path = text.poster_path or m.poster_path
    if unread:
        logger.warning("requests: {} title(s) left in English, TMDB could not be read ({})", unread, guard.reason)


@dataclass
class RequestBatch:
    """Invocation-local clients and server pacing for separately checkpointed title sends.

    Targets include credentials and request configuration. Never retain this context across jobs
    or share it between concurrent batches: its clients cache remote state for this one batch.
    """

    radarr: dict[ArrTarget, RadarrClient] = field(default_factory=dict)
    sonarr: dict[ArrTarget, SonarrClient] = field(default_factory=dict)
    seerr: dict[SeerrTarget, SeerrClient] = field(default_factory=dict)
    clocks: dict[str, list[float]] = field(default_factory=dict)


def _outcome(
    title: MissingTitle, status: RequestStatus, detail: str, slug: str | None = None, *, send_failed: bool = False
) -> RequestOutcome:
    """What happened to one title's send."""
    return RequestOutcome(
        tmdb_id=title.tmdb_id,
        title=title.title,
        media_type=title.media_type,
        status=status,
        detail=detail,
        arr_slug=slug,
        send_failed=send_failed,
    )


def _send_claims(
    claims: list[tuple[str, MissingTitle]],
    cfg_by_row: dict[str, RequestConfig],
    tmdb: TmdbClient,
    *,
    dry_run: bool,
    min_write_interval: float,
    seerr: SeerrClient | None = None,
    batch: RequestBatch | None = None,
    acquisition_guard: AcquisitionGuard | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> list[RequestOutcome]:
    """Send each claimed title under the target of the row that claimed it.

    Clients are cached by their whole target, so rows sharing a profile and folder share one client
    and its rate limiter — the plex-safety throttle is per client, and one per row would multiply the
    write rate by the number of rows.
    """
    batch = batch if batch is not None else RequestBatch()
    clocks = batch.clocks
    # Seed the run's own reconcile client, so the send reuses its memoised media state instead of
    # walking /media a second time. Seeded into the SAME cache rather than special-cased in the loop
    # below: keyed by its target, it is reused only for rows that actually point at that instance,
    # and the loop keeps one code path. The inbox-approval path passes none and builds its own.
    if seerr is not None:
        batch.seerr[seerr.target] = seerr
    outcomes: list[RequestOutcome] = []
    for slug, title in claims:
        if cancelled():
            # Asked before every title: an add cannot be undone.
            detail = "the run was stopped before this was sent. It will be tried again next run"
            outcomes.append(_outcome(title, "skipped_not_sent", detail))
            continue
        cfg = cfg_by_row[slug]
        guard = None if dry_run else acquisition_guard
        entered = False
        try:
            with guard(slug, title, cfg) if guard else nullcontext(None) as record:
                entered = True
                if guard and record is None:
                    outcome = _outcome(title, "skipped_claimed", "Another request already covers this title.")
                elif cfg.target == "overseerr":
                    # A chosen-but-unconnected Overseerr must not fall through to the Arr route.
                    target = _cached_client(batch.seerr, clocks, cfg.overseerr, SeerrClient, min_write_interval)
                    outcome = _request_one_seerr(
                        title, target, tmdb, dry_run=dry_run, monitor=cfg.sonarr_monitor, season_count=cfg.season_count
                    )
                else:
                    radarr = _cached_client(batch.radarr, clocks, cfg.radarr, RadarrClient, min_write_interval)
                    sonarr = _cached_client(batch.sonarr, clocks, cfg.sonarr, SonarrClient, min_write_interval)
                    outcome = _request_one(
                        title,
                        radarr,
                        sonarr,
                        tmdb,
                        dry_run=dry_run,
                        sonarr_monitor=cfg.sonarr_monitor,
                        season_count=cfg.season_count,
                    )
                if record is not None:
                    record(outcome)
        except Exception as e:
            # One title's failure never costs the others, or the record of what was already sent. A guard
            # that could not be entered claimed and sent nothing. Once inside, the send may have landed.
            logger.warning("request for {!r} failed ({}): {}", title.title, type(e).__name__, http_retry.redact(str(e)))
            if dry_run:
                outcome = _outcome(title, "error", "The preview failed; nothing was sent.")
            elif entered:
                outcome = _outcome(
                    title,
                    "error",
                    "The acquisition outcome is uncertain; check the destination before retrying.",
                )
            else:
                outcome = _outcome(
                    title,
                    "skipped_not_sent",
                    "Nothing was sent: the title could not be claimed first. It will be tried again next run",
                )
        outcomes.append(outcome)
    return outcomes


def _cached_client[TargetT: (ArrTarget, SeerrTarget), ClientT](
    clients: dict[TargetT, ClientT],
    clocks: dict[str, list[float]],
    target: TargetT | None,
    factory: Callable[..., ClientT],
    min_write_interval: float,
) -> ClientT | None:
    """One client per distinct target, but one write clock per SERVER.

    Rows differ only in root folder and quality profile, so several targets are usually the same
    Radarr. A client each is fine — they are cheap and hold per-target state — but a rate limiter each
    would multiply the write rate to that one server by the number of rows (plex-safety rule 6).
    """
    if target is None:
        return None
    if target not in clients:
        clock = clocks.setdefault(target.url.rstrip("/"), [0.0])
        clients[target] = factory(target, min_write_interval=min_write_interval, write_clock=clock)
    return clients[target]


def request_titles_by_row(
    cfg_by_row: dict[str, RequestConfig],
    tmdb: TmdbClient,
    claims: list[tuple[str, MissingTitle]],
    *,
    dry_run: bool,
    min_write_interval: float = 1.0,
    batch: RequestBatch | None = None,
) -> RequestReport:
    """Send titles the owner approved from the inbox, each under its own row's target.

    An approval is a delayed send, so it must land exactly where a same-night send would have — which
    means one config per row, not one for the batch. Routed through ``_send_claims`` (the same path a
    run uses) rather than a loop of per-group sends: a loop builds a fresh client per group,
    and several rows are usually the SAME Radarr with different folders, so each group would get its
    own rate limiter and multiply the write rate to one server (plex-safety rule 6).
    """
    report = RequestReport(considered=len(claims))
    report.outcomes = _send_claims(
        claims, cfg_by_row, tmdb, dry_run=dry_run, min_write_interval=min_write_interval, batch=batch
    )
    return report


def _apply_arr_state(
    tmdb: TmdbClient,
    pool: list[MissingTitle],
    radarr: RadarrClient | None,
    sonarr: SonarrClient | None,
    lookups: LookupGuard | None = None,
) -> tuple[list[MissingTitle], int, set[TitleKey]]:
    """Reconcile the gated pool against what the Arrs already know.

    Drops titles an Arr already tracks (they aren't really "missing" — a downloading title just isn't
    in Plex yet) and flags titles on an Arr import-exclusion list (``m.excluded``) so the inbox can
    show why approving one wouldn't add it. Returns ``(kept, dropped_count, arr_present)`` — the last
    is the key of every title the Arrs track, for the server's stale-pending-row prune
    (see ``RequestReport.arr_present``); shows land in it via Sonarr v4's own ``tmdbId`` (empty on v3).

    Fails OPEN: any fetch error skips that Arr's checks entirely — a redundant request is a far
    smaller sin than silently dropping a title the owner actually wanted. Shows are matched on TVDB
    (Sonarr's key), resolved once per title and cached on ``m.tvdb_id`` for the later send.
    """
    if not pool:
        return pool, 0, set()
    # Only fetch the sets for media types actually present — a movie-only pool shouldn't pay for
    # Sonarr's two calls, and vice versa.
    want_movies = any(m.media_type is MediaType.MOVIE for m in pool)
    want_shows = any(m.media_type is not MediaType.MOVIE for m in pool)
    movie_present: set[int] = set()
    movie_excluded: set[int] = set()
    show_present: set[int] = set()
    show_present_tmdb: set[int] = set()
    show_excluded: set[int] = set()
    if radarr and want_movies:
        movie_present = _fetch_or_empty(radarr.library_tmdb_ids, set())
        movie_excluded = _fetch_or_empty(radarr.excluded_tmdb_ids, set())
    if sonarr and want_shows:
        show_present, show_present_tmdb = _fetch_or_empty(sonarr.library_ids, (set(), set()))
        show_excluded = _fetch_or_empty(sonarr.excluded_tvdb_ids, set())
    arr_present: set[TitleKey] = {TitleKey(tid, MediaType.MOVIE) for tid in movie_present}
    arr_present |= {TitleKey(tid, MediaType.SHOW) for tid in show_present_tmdb}

    kept: list[MissingTitle] = []
    dropped = 0
    for m in pool:
        # Sonarr's own tmdbId settles a show without a TVDB crossing, and MUST, because `arr_present` is
        # keyed that way for the server's stale-row prune. If TVDB said otherwise (TMDB maps it to a
        # different id, or none), the title would be both "in the app" and "queue it", and the persist
        # would prune and re-file one inbox key, which fails on its UNIQUE constraint (issue #104).
        if m.key in arr_present:
            dropped += 1
            continue
        if m.media_type is MediaType.MOVIE:
            present, excluded = movie_present, movie_excluded
            key: int | None = m.tmdb_id
        else:
            present, excluded = show_present, show_excluded
            # Only pay the TVDB lookup when there's actually a Sonarr set to match against.
            key = _resolve_tvdb(tmdb, m, lookups) if (show_present or show_excluded) else None
        if key is not None and key in present:
            dropped += 1
            continue
        if key is not None and key in excluded:
            m.excluded = True  # surfaced as its own inbox flag; the app is inferred from media_type
        kept.append(m)
    return kept, dropped, arr_present


def _apply_seerr_state(
    pool: list[MissingTitle],
    seerr: SeerrClient,
) -> tuple[list[MissingTitle], int, set[TitleKey]]:
    """``_apply_arr_state`` for an Overseerr/Jellyseerr target — one fetch instead of four.

    Overseerr's media table already IS the union of "in the Plex library" and "requested and on its
    way", both keyed by TMDB id for movies AND shows. So there is no TVDB crossing to do here, and
    ``present`` needs no separate exclusion set: a title the instance knows about in any actionable
    state is one Shortlist must not ask for again.

    ``m.excluded`` is set from the instance's BLOCKLIST, which is the *seerr's own spelling of an Arr
    import-exclusion list. Flagged and KEPT rather than dropped — the same choice the Arr twin makes
    — so the inbox can say why approving it would not help, and `_auto_eligible` holds it back from
    auto-send. An instance too old to serve `/blocklist` simply contributes no exclusions.

    Fails OPEN, exactly like its Arr twin: a fetch error skips the check entirely, because a
    redundant request is a far smaller sin than silently dropping a title the owner wanted.

    ``SeerrError`` only: the client reports every transport and body problem as that one type, so
    anything else reaching here is a bug in our own code, and swallowing it would hide it for good.
    """
    if not pool:
        return pool, 0, set()
    try:
        state = seerr.media_state()
        # Inside the same guard, not after it. `blocklisted()` swallows its own transport errors, but
        # a shape it cannot parse must not be the one thing in this function that fails the request
        # pass — the whole point here is that a reconcile problem costs a redundant request, never a
        # run.
        blocklisted = seerr.blocklisted()
    except SeerrError as e:
        logger.warning("Overseerr state fetch failed, skipping that check this run: {}", e)
        return pool, 0, set()
    known = set(state)
    kept: list[MissingTitle] = []
    for m in pool:
        if m.key in known:
            continue
        if m.key in blocklisted:
            m.excluded = True
        kept.append(m)
    return kept, len(pool) - len(kept), known


def _fetch_or_empty[T](fetch: Callable[[], T], empty: T) -> T:
    """One Radarr/Sonarr read for the reconcile, failing open: ``empty`` when the read fails.

    Failing open costs a redundant request; failing closed would drop every wanted title. The client
    reports every connect, address, auth, HTTP and body problem as ``ArrError``. Anything else is a bug
    here and must not read as "the app holds nothing".
    """
    try:
        return fetch()
    except ArrError as e:
        logger.warning("Arr state fetch failed, skipping that check this run: {}", http_retry.redact(str(e)))
        return empty


def shows_without_tvdb(tmdb: TmdbClient, titles: list[MissingTitle]) -> set[TitleKey]:
    """The shows TMDB answered for and has no TheTVDB id — which Sonarr can never be asked for.

    Decided BEFORE allocation, not left to the send: a show skipped at the send lands in neither `sent`
    nor `queued`, so it would qualify again and take a slot every run.

    A lookup that RAISES is deliberately not in the set. TMDB being down says nothing about the show,
    so that one still goes to the send, which retries the lookup and records the failure as a failure.
    The lookup is TMDB's cached external-ids payload, which `_enrich` has just read for the IMDb id.
    """
    unmapped: set[TitleKey] = set()
    for m in titles:
        if m.media_type is MediaType.MOVIE:
            continue
        found = _tvdb_for_sonarr(m, tmdb)
        if isinstance(found, RequestOutcome) and found.status == "skipped_no_tvdb":
            unmapped.add(m.key)
    return unmapped


def _resolve_tvdb(tmdb: TmdbClient, m: MissingTitle, lookups: LookupGuard | None) -> int | None:
    """A show's TVDB id, cached on the title so presence-check and send don't each look it up. None when it could not
    be read, which only means the show can't be matched against what Sonarr has."""
    if m.tvdb_id is None:
        found = (lookups or LookupGuard()).call(m.title, lambda: tmdb.tvdb_id(m.tmdb_id, m.media_type))
        m.tvdb_id = found[0] if found else None
    return m.tvdb_id


def _gate_by_tmdb(cfg: RequestConfig, pool: list[MissingTitle]) -> list[MissingTitle]:
    """Keep titles clearing the TMDB rating/vote floors, ranked by demand then score."""
    qualifying = [m for m in pool if m.rating >= cfg.min_rating and m.vote_count >= cfg.min_votes]
    qualifying.sort(key=lambda m: (m.demand, m.rating, m.vote_count), reverse=True)
    return qualifying


def _gate_by_source(
    cfg: RequestConfig,
    mdblist: MdbListClient,
    pool: list[MissingTitle],
    report: RequestReport,
    *,
    budget: int,
    walk_limit: int,
) -> list[MissingTitle]:
    """Keep titles clearing the chosen MDBList source's rating/vote floors, ranked by demand then score.

    Walks the demand-ranked pool and rates titles until ``_lookup_budget`` LIVE lookups have been
    spent, so a big missing pool stays well under MDBList's daily cap. A lookup that fails or has no
    score for this source just drops that title. Once MDBList stops answering, only titles already in
    the cache can qualify and the run is flagged: nothing is judged on TMDB instead, because a quiet
    night is harmless and an unwanted download is not. If the daily quota runs out mid-gate, we stop, flag
    the run, and fall back to TMDB for the WHOLE pool so the run still completes (the owner is alerted
    from the flag).

    The budget counts API CALLS, not titles inspected, and the difference is the whole point. Ratings
    cache for a week (``RATING_CACHE_TTL_S``) and the demand ranking barely moves between nights, so
    the head of this list is mostly titles already rated on an earlier run. Charging those cache hits
    against the budget would spend the allowance re-reading the same rejects every run and never reach
    the titles below them, and it would stay that way: the list is ordered by how many people want a
    title while the gate asks how well-rated it is, and the most-wanted MISSING titles are often ones
    nobody thought worth adding.

    ``budget`` is this row's share of the run's lookups; ``walk_limit`` is derived from the whole
    run's, and the two are deliberately not the same number. The cache the walk has to get past is
    global to the run, so a row scaled to a fraction of it stops INSIDE that head, spends nothing and
    hands its share to the next row — starving whichever rows the owner happens to have put first,
    while the run reports every slot filled. Splitting the quota is right; splitting the free walk is
    not.
    """
    source = cfg.rating_source
    enforce_votes = source in VOTE_SOURCES  # RT/Metacritic are critic scores — no audience-vote floor
    ranked = sorted(pool, key=lambda m: (m.demand, m.rating, m.vote_count), reverse=True)
    start = mdblist.live_lookups
    scored: list[tuple[MissingTitle, float, int]] = []
    examined = 0

    def spent() -> int:
        return mdblist.live_lookups - start

    for title in ranked:
        if spent() >= budget or examined >= walk_limit:
            break
        examined += 1
        try:
            score = mdblist.rating(title.tmdb_id, title.media_type, source)
        except MdbListRateLimitError:
            logger.warning("MDBList daily limit reached — falling back to TMDB ratings for this run")
            report.ratings_rate_limited = True
            report.examined += len(pool)  # TMDB reads the whole pool, the part walked here included
            report.lookups_spent += spent()
            return _gate_by_tmdb(cfg, pool)
        except MdbListUnavailableError:
            report.ratings_unavailable = True
            continue
        except Exception as e:  # a single lookup hiccup drops that title, never the whole gate
            logger.warning("{} rating lookup for {!r} failed: {}", source, title.title, e)
            continue
        if score is None:
            continue
        rating, votes = score
        if rating >= cfg.min_rating and (not enforce_votes or votes >= cfg.min_votes):
            scored.append((title, rating, votes))
        elif rating < cfg.min_rating - _NEAR_MISS:
            # Nowhere near the bar. Hold the score so next week's run reads it for free instead of
            # spending one of its lookups re-learning the same answer (see _REJECT_RECHECK_TTL_S).
            mdblist.defer_recheck(title.tmdb_id, title.media_type, _REJECT_RECHECK_TTL_S)
    report.examined += examined
    report.lookups_spent += spent()
    scored.sort(key=lambda row: (row[0].demand, row[1], row[2]), reverse=True)
    # The auto-send bar and the inbox show the chosen source's score. Written only once the walk has
    # finished: a rate-limit fallback gates these same titles on the TMDB scores they arrived with.
    for title, rating, votes in scored:
        title.rating, title.vote_count = rating, votes
    return [title for title, _, _ in scored]


def _tvdb_for_sonarr(title: MissingTitle, tmdb: TmdbClient) -> int | RequestOutcome:
    """A show's TheTVDB id for Sonarr, or the outcome saying why it cannot be sent.

    Both routes need this. The Arr route names the show to Sonarr by TVDB id itself; a *seerr is asked
    by TMDB id but hands the show to Sonarr by TVDB id, and Seerr 3.4.1 DELETES a request it cannot map
    (`MediaRequestSubscriber.sendToSonarr`: no `external_ids.tvdb_id` -> remove the media and the
    request, throw "TVDB ID not found") — after Shortlist had already filed it as sent.

    Reuses the id if the reconcile or the auto-send bar already resolved it this run.
    """
    if title.tvdb_id is not None:
        return title.tvdb_id
    try:
        title.tvdb_id = tmdb.tvdb_id(title.tmdb_id, title.media_type)
    except Exception as e:
        # The TVDB lookup is a TMDB call, not an Arr one, so it raises RuntimeError/httpx errors rather
        # than ArrError — caught here so one show's lookup hiccup becomes that title's outcome, never an
        # escape that discards the whole pass's recorded outcomes.
        logger.warning("TVDB lookup for {!r} failed: {}", title.title, e)
        # Distinct from the skip below on purpose: THIS one is a lookup that failed (TMDB down, a
        # timeout), so retrying may well work. The skip is a settled fact about the data and never will.
        return _outcome(
            title, "skipped_not_sent", "couldn't reach TMDB to look up this show's TheTVDB id. It may work next run"
        )
    if title.tvdb_id is None:
        # Says what to DO, because nothing here can. Sonarr identifies shows by TheTVDB id and TMDB is
        # where we look it up; when TMDB has not recorded one there is no way to name the show to
        # Sonarr, and guessing is worse than skipping — the nearest title match for "The Haunting of
        # Bly Manor" is "The Haunting", a different and much larger series.
        #
        # A bare "no TheTVDB id" reads like a fault report, so the reason says whose data is missing
        # and the one thing that fixes it.
        return _outcome(
            title,
            "skipped_no_tvdb",
            "TMDB has no TheTVDB id for this show, and Sonarr needs one. Add it in Sonarr yourself",
        )
    return title.tvdb_id


# Skips the inbox should still show. They are `skipped_*` rather than "error" because the request
# claim records any other status as an uncertain send, which is never retried — "error" is kept for a
# failure that may have reached the app. `skipped_not_sent` is a send that certainly did not arrive,
# `skipped_refused` one the app turned down.
_REQUEUED_SKIPS = (
    "skipped_unsupported",
    "skipped_no_seasons",
    "skipped_not_sent",
    "skipped_not_found",
    "skipped_refused",
)
# The ones that will say the same thing tomorrow. The server hands back the titles refused with one of
# these lately (`recently_refused`), and they sit out auto-send for a while instead of winning a slot
# every night; `skipped_not_sent` is a blip and is retried the next run.
STANDING_REFUSALS = ("skipped_unsupported", "skipped_no_seasons", "skipped_not_found", "skipped_refused")


@dataclass(frozen=True)
class SendSetup:
    """How one title is sent: the app, the server and the choices a refusal depends on.

    The server's claim snapshot takes these values from here (`requests.actions.target_snapshot`), and a
    refused send is compared through it. None means the value does not apply or was not recorded.
    """

    service: str
    destination: str | None = None
    request_as_user_id: int | None = None
    quality_profile_id: int | None = None
    root_folder: str | None = None
    monitor: str | None = None
    season_count: int | None = None

    @classmethod
    def of(cls, cfg: RequestConfig, media_type: str) -> SendSetup:
        """How ``cfg`` sends this media type now. An app that is not connected has no destination."""
        movie = media_type == MediaType.MOVIE
        via_seerr = cfg.target == "overseerr"
        app = "overseerr" if via_seerr else "radarr" if movie else "sonarr"
        monitor, season_count = (None, None) if movie else (cfg.sonarr_monitor, cfg.season_count)
        target = cfg.overseerr if via_seerr else cfg.radarr if movie else cfg.sonarr
        if target is None:
            return cls(app, monitor=monitor, season_count=season_count)
        destination = http_retry.without_url_credentials(target.url).rstrip("/")
        if isinstance(target, SeerrTarget):
            return cls(
                app,
                destination,
                request_as_user_id=target.request_as_user_id,
                monitor=monitor,
                season_count=season_count,
            )
        return cls(
            app,
            destination,
            quality_profile_id=target.quality_profile_id,
            root_folder=target.root_folder,
            monitor=monitor,
            season_count=season_count,
        )

    @classmethod
    def from_snapshot(cls, snapshot: dict) -> SendSetup:
        """The setup a stored claim snapshot records."""
        return cls(
            service=snapshot.get("service", ""),
            destination=snapshot.get("destination"),
            request_as_user_id=snapshot.get("request_as_user_id"),
            quality_profile_id=snapshot.get("quality_profile_id"),
            root_folder=snapshot.get("root_folder"),
            monitor=snapshot.get("monitor"),
            season_count=snapshot.get("season_count"),
        )

    def repeats(self, refused: SendSetup) -> bool:
        """Whether sending this way goes the way the refused send went. A change of app, of server, of the
        quality profile, root folder or request-as account, or of how much of a show to grab is a new
        attempt, so the hold lifts. A value the refused send did not record matches."""
        if self.service != refused.service:
            return False
        for now, then in (
            (self.destination, refused.destination),
            (self.request_as_user_id, refused.request_as_user_id),
            (self.quality_profile_id, refused.quality_profile_id),
            (self.root_folder, refused.root_folder),
        ):
            if now is not None and then is not None and now != then:
                return False
        # A film has no season settings to differ on.
        return self.monitor is None or (self.monitor, self.season_count) == (refused.monitor, refused.season_count)


class Refusal(NamedTuple):
    """A standing refusal the server hands back: its reason, and how that send was made."""

    detail: str
    target: SendSetup


def _today() -> date:
    """Today's date; its own function so a test can pin the day a season "has aired" against."""
    return datetime.now(UTC).date()


def _request_one_seerr(
    title: MissingTitle,
    seerr: SeerrClient | None,
    tmdb: TmdbClient,
    *,
    dry_run: bool,
    monitor: str = "all",
    season_count: int = 1,
) -> RequestOutcome:
    """``_request_one`` for an Overseerr/Jellyseerr target.

    Shorter than its Arr twin because the *seerr takes movies and shows through one endpoint, both
    keyed by TMDB id — so there is no app to choose. A show still needs a TheTVDB id, because the
    *seerr needs one to pass it on to Sonarr (see :func:`_tvdb_for_sonarr`).

    ``seerr`` is None when the route is chosen but the instance is not connected — the same shape as
    ``_request_one``'s missing Arr, and it earns the same kind of skip rather than being explained in
    the other route's words.

    ``monitor``/``season_count`` are "how much of a show to grab". Overseerr can only be sent a season
    list, so first/last N are worked out here from TMDB; "pilot" and "none" are Sonarr-only and are
    refused rather than quietly widened to every season.
    """

    if seerr is None:
        return _outcome(
            title, "skipped_no_target", "Overseerr is the chosen request target but has no address or API key"
        )
    if title.media_type is not MediaType.MOVIE:
        found = _tvdb_for_sonarr(title, tmdb)
        if isinstance(found, RequestOutcome):
            return found
    seasons: list[int] | None = None
    if title.media_type is not MediaType.MOVIE:
        if monitor in _OVERSEERR_UNSUPPORTED_MODES:
            label = "Pilot episode" if monitor == "pilot" else "Add unmonitored"
            return _outcome(
                title,
                "skipped_unsupported",
                f'Overseerr can\'t take "{label}". It only works when requests go straight to Sonarr. '
                "Choose first or last seasons under How much of a show to grab.",
            )
        if monitor in ("firstSeason", "lastSeason"):
            try:
                details = tmdb.details(title.tmdb_id, title.media_type)
            except Exception as e:
                # Never fall back to every season: that is the expensive answer the owner opted out of.
                logger.warning(
                    "requests: couldn't read TMDB seasons for {!r} ({}) — will try again next run",
                    title.title,
                    type(e).__name__,
                )
                return _outcome(
                    title,
                    "skipped_not_sent",
                    "Couldn't read this show's season list from TMDB; it will be tried again next run",
                )
            seasons = tmdb_request_seasons(details, monitor, season_count, _today())
            if not seasons:
                return _outcome(title, "skipped_no_seasons", "TMDB lists no seasons for this show yet")
    try:
        status, detail, slug = seerr.request_title(title.tmdb_id, title.media_type, dry_run=dry_run, seasons=seasons)
    except SeerrError as e:
        # A request failing is a footnote, never a run failure — the *seerr is optional plumbing.
        logger.warning("request for {!r} failed: {}", title.title, e)
        statuses: dict[type[SeerrError], RequestStatus] = {
            SeerrNotSentError: "skipped_not_sent",
            SeerrRefusedError: "skipped_refused",
        }
        return _outcome(title, statuses.get(type(e), "error"), str(e), send_failed=True)
    return _outcome(title, status, detail, slug)


def _tmdb_seasons(title: MissingTitle, tmdb: TmdbClient) -> dict[int, bool] | None:
    """The show's TMDB seasons and whether each has aired, for "last seasons" via Sonarr; None if unreadable.

    Unlike the Overseerr route this never holds the request back: Sonarr has its own season list, and
    without TMDB it only risks monitoring an announced season, which is what it did before.
    """
    try:
        return tmdb_season_airing(tmdb.details(title.tmdb_id, title.media_type), _today())
    except Exception as e:
        logger.warning(
            "requests: couldn't read TMDB seasons for {!r} ({}); Sonarr picks the last seasons itself",
            title.title,
            type(e).__name__,
        )
        return None


def _request_one(
    title: MissingTitle,
    radarr: RadarrClient | None,
    sonarr: SonarrClient | None,
    tmdb: TmdbClient,
    *,
    dry_run: bool,
    sonarr_monitor: str = "all",
    season_count: int = 1,
) -> RequestOutcome:
    """Route one missing title to the right app; translate any failure into an outcome, never a raise."""

    try:
        if title.media_type is MediaType.MOVIE:
            if radarr is None:
                return _outcome(
                    title,
                    "skipped_no_target",
                    "Choose Quality and Save to for Radarr in Settings, Requests, Download options",
                )
            status, detail, slug = radarr.add_movie(title.tmdb_id, dry_run=dry_run, extra_tags=title.tags)
            return _outcome(title, status, detail, slug)
        # Sonarr keys on TVDB, so cross the namespace first.
        if sonarr is None:
            return _outcome(
                title,
                "skipped_no_target",
                "Choose Quality and Save to for Sonarr in Settings, Requests, Download options",
            )
        tvdb_id = _tvdb_for_sonarr(title, tmdb)
        if isinstance(tvdb_id, RequestOutcome):
            return tvdb_id
        status, detail, slug = sonarr.add_series(
            tvdb_id,
            dry_run=dry_run,
            extra_tags=title.tags,
            monitor=sonarr_monitor,
            season_count=season_count,
            tmdb_seasons=_tmdb_seasons(title, tmdb) if sonarr_monitor == "lastSeason" else None,
        )
        return _outcome(title, status, detail, slug)
    except ArrNotSentError as e:
        logger.warning("request for {!r} failed before anything was sent: {}", title.title, e)
        return _outcome(title, "skipped_not_sent", str(e), send_failed=True)
    except ArrRefusedError as e:
        logger.warning("request for {!r} was refused: {}", title.title, e)
        return _outcome(title, "skipped_refused", str(e))
    except ArrError as e:
        # A request failing is a footnote, never a run failure — Sonarr/Radarr are optional plumbing.
        logger.warning("request for {!r} failed: {}", title.title, e)
        return _outcome(title, "error", str(e))
