"""A row's candidate pool: the per-person ``RowPolicy``, the gather and ranking it memoises, and the trace
stamped on them."""

from __future__ import annotations

import copy
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import cached_property
from statistics import median

from loguru import logger

from shortlist.engine import candidates as candidates_mod
from shortlist.engine import limits as limits_mod
from shortlist.engine import ranking
from shortlist.engine import seasons as seasons_mod
from shortlist.engine.clients.http_retry import describe_error, redact
from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.context import EngineContext
from shortlist.engine.discover_watched import DiscoverWatched
from shortlist.engine.history import (
    RatingsPolicy,
    derive_seeds,
    ratings_policy,
)
from shortlist.engine.models import (
    Candidate,
    EngineConfig,
    MediaType,
    Pick,
    RowLimits,
    RowSpec,
    TitleKey,
    UserProfile,
    UserRunReport,
    UserType,
    WatchedItem,
)
from shortlist.engine.row_settings import (
    effective_favourite_count,
    effective_max_seeds,
    effective_older_count,
    effective_recency,
    effective_recent_count,
    effective_refresh_days,
    effective_row_sources,
    effective_seed_window,
    run_year,
    seed_cycle_offset,
    wide_taste_applies,
)
from shortlist.engine.row_targets import sections_for_keys
from shortlist.engine.row_titles import resolve_row_template
from shortlist.engine.row_watched import history_for_row, media_filter, started_shows, watched_titles
from shortlist.engine.taste import HistoryMix, history_mix, recent_taste
from shortlist.engine.themes import theme_content_hash
from shortlist.engine.timestamps import as_utc
from shortlist.engine.web_guidance import BUILTIN, Guidance, resolve_guidance

#: Ends a pool's label when the only rows ranking it have limits.
_LIMITED_LABEL = " · limits"


def run_now(ctx: EngineContext) -> datetime:
    """The moment this run's rows judge age and dates against: its start, or the clock on a direct
    engine call that set none."""
    return as_utc(ctx.run_at) or datetime.now(UTC)


def rating_key_resolver(seed_index: dict[int, int]) -> Callable[[WatchedItem], int | None]:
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
    ranked_ids = {c.key for c in ranked}
    in_library_ids = {c.key for c in in_library}
    # Every candidate we know anything about, dropped ones included — a title filtered out still has
    # a year worth showing next to the reason it went.
    known: dict[tuple[int, MediaType], Candidate] = {c.key: c for c in [*(cand for cand, _ in dropped), *in_library]}
    drop_reason: dict[tuple[int, MediaType], str] = {}
    for cand, reason in dropped:
        drop_reason.setdefault(cand.key, reason)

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


def with_resolved_rating_key(ctx: EngineContext, pick: Pick) -> Pick:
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
    web: candidates_mod.WebSearchRequest,
    visible: Callable[[list[int]], set[int] | None] | None = None,
    season: seasons_mod.SeasonTitles | None = None,
    season_source: str = "season",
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
        web=web,
        stats=gather_stats,
        # Only the kinds of title this row holds: a films row offered the season's shows would count them as a
        # working source, and the media filter below would then empty the pool without the gather failing.
        season_items=(
            {kind: items for kind, items in season.in_library.items() if media in ("both", kind.value)}
            if season is not None
            else None
        ),
        season_source=season_source,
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
        year_now=run_year(ctx.run_day),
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
            year_now=run_year(ctx.run_day),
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
        year_now=run_year(ctx.run_day),
    )
    return (pool, in_library, ranked), gather_stats


def _add_step_tokens(report: UserRunReport, step: str, n: int) -> None:
    """Accumulate ``n`` AI tokens under a WHERE-it-went bucket on the user's report (no-op for 0)."""
    if n:
        report.llm_tokens_by_step[step] = report.llm_tokens_by_step.get(step, 0) + n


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


def list_titles(ctx: EngineContext, spec: RowSpec) -> seasons_mod.SeasonTitles | None:
    """The titles a seasonal or AI row builds from, as read tonight; None when they could not be read."""
    if spec.theme is not None:
        found = ctx.theme_titles.get(spec.theme.slug)
        return found.titles if found is not None else None
    return ctx.season_titles.get(spec.season.slug) if spec.season is not None else None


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
    # A watched item -> its tmdb_id, via ratingKey, across EVERY library (see `rating_key_resolver`).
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
            read_token = self.ctx.token_for_user
            token = self.visibility_token or (read_token(self.user) if read_token is not None else None)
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
        return ratings_policy(self.user.rated_history, self.cfg.dislike_threshold)

    @property
    def disliked(self) -> set[tuple[int, MediaType]]:
        """Titles this person rated low in Plex — the seeds `ratings` says to drop."""
        return self.ratings.blocked

    def load_watched_breakdown(self) -> None:
        """Fill ``watched_movies``/``watched_shows``/``played_earlier`` from this person's watched record.

        Must run before any pool is built — `pool_exclusions` reads all three.
        """
        for item in self.user.rated_history:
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
        return list_titles(self.ctx, spec)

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
            relevant = history_for_row(self.ctx, self.user.history, spec)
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
                now=run_now(self.ctx),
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
            history = history_for_row(self.ctx, self.user.history, spec)
            if wide:
                recent_weights = [s.weight for s in self.seeds_for(spec)[: self.effective_recent_count(spec)]]
                self.taste_cache[key] = history_mix(
                    history,
                    blocked=self.user.blocked_seeds,
                    ratings=self.ratings,
                    resolve=self.resolve,
                    favourites=favourites,
                    older=older,
                    now=run_now(self.ctx),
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
        when it holds none, as `history_for_row` does for any row) and gets its own gather and cut.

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
                            raise candidates_mod.NoWorkingSource(unreadable_season(self.ctx, spec))
                    wide = taste is not None and taste.wide
                    web = candidates_mod.WebSearchRequest(
                        mode=self.cfg.web_search_provider,
                        cache=self.ctx.web_search_cache,
                        recent_count=self.effective_recent_count(spec),
                        guidance=guidance,
                        taste=taste,
                        favourite_seeds=mix.favourite_seeds,
                        favourite_count=self.effective_favourite_count(spec) if wide else 0,
                        older_seeds=mix.older_seeds,
                        older_count=self.effective_older_count(spec) if wide else 0,
                        credit=self.cfg.credit_web_titles,
                    )
                    self.gathers[gather_key] = _gather_pool(
                        self.ctx,
                        self.seeds_for(spec),
                        row_library_index(self.ctx, gather_spec, self.library_index),
                        excluded_genres=self.user.excluded_genres,
                        profile=self.user,
                        sources=list(gather_key[0]),
                        web=web,
                        media=spec.media,
                        # See `pool_exclusions` for the full rules (0% vs >0, rewatch, unstarted-only) and
                        # for what the None sentinel means here.
                        watched_exclusions=self.pool_exclusions(spec),
                        visible=self.visible,
                        season=season,
                        season_source="theme" if spec.theme is not None else "season",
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
                    named=row_named_titles(spec),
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


def row_named_titles(spec: RowSpec) -> frozenset[TitleKey]:
    """The titles an AI row's theme names (the AI's or the owner's picks): they lead the row. Empty otherwise."""
    return (
        frozenset(TitleKey(pick.tmdb_id, pick.media) for pick in spec.theme.picks)
        if spec.theme is not None
        else frozenset()
    )


def unreadable_season(ctx: EngineContext, spec: RowSpec) -> str:
    """Why a seasonal or AI row has nothing to build from tonight, in the words both build paths report."""
    if spec.theme is not None:
        why = ctx.theme_failures.get(spec.theme.slug, "it was not loaded")
        return f"the {spec.theme.name} theme could not be read ({why})"
    if spec.season is None:
        raise ValueError(f"row {spec.slug} has no season or theme to be unreadable")
    why = ctx.season_failures.get(spec.season.slug, "it was not loaded")
    return f"the {spec.season.name} list could not be read ({why})"
