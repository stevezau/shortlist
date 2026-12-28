"""Candidate discovery from one or more configurable sources.

Every source returns "titles this person might like"; the pool is the union, deduped by
(tmdb_id, media_type) with seed provenance kept. Which sources run is owner-configurable, so the
recommendation engine is not locked to TMDB's per-seed similarity. Sources today:

* ``tmdb_similar`` — TMDB /recommendations + /similar for each seed (the recall baseline).
* ``tmdb_discover`` — TMDB /discover in the genres a person's history skews toward (widens recall).
* ``trakt`` — Trakt's related-titles graph for each seed.
* ``library_similar`` — the library's own titles most alike each seed (`library.similar`), worked out on this
  server. It only ever names owned titles.
* ``llm_web`` — a live web search proposes titles to watch next, each resolved via TMDB search.
  Backed by the model's own web-search tool (Claude/GPT/Gemini) or an external provider (Exa, SearXNG or
  Keenable), chosen by ``web_search_provider`` — an external backend is the only path for a local Ollama
  model, which cannot search on its own. This is the only AI-powered source: the providers are used to FIND
  titles, never to rank them.
"""

from __future__ import annotations

import json
import math
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Hashable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING

import httpx
from loguru import logger

from shortlist.engine.breaker import TRIP_AFTER, Breaker
from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.search import (
    SearchAnswerUnreadable,
    SearchResult,
    SearchServerError,
    SearchUnavailable,
    TitleCandidate,
    WebSearchProvider,
    extracts_titles,
)
from shortlist.engine.clients.tmdb import Cache, NullCache, TmdbClient
from shortlist.engine.clients.trakt import TraktClient
from shortlist.engine.curator.base import (
    Curator,
    CuratorError,
    build_web_pick_prompt,
    build_web_query_for_title,
    build_web_rag_prompt,
    try_parse_web_titles,
)
from shortlist.engine.curator.openai_compatible import OLLAMA_CONTEXT_FIX
from shortlist.engine.library.table import TitleRow
from shortlist.engine.models import MAX_ROW_SIZE, Attribution, Candidate, MediaType, Seed, UserProfile
from shortlist.engine.picking import ai_similar, just_finished
from shortlist.engine.picking.limits import LookupGuard
from shortlist.engine.picking.ranking import discount_web_only
from shortlist.engine.picking.taste import TastePrompt
from shortlist.engine.picking.title_match import TitleSet, best_match, release_year, title_words
from shortlist.engine.picking.web_guidance import Guidance
from shortlist.engine.threads import map_in_context

if TYPE_CHECKING:
    from shortlist.engine.library.similar import SimilarTitles

# One cached web search PER recent title (Exa bills per search): cache the RESULTS by (media, tmdb_id)
# so a title many users watched is searched once server-wide.
#
# 7 days is a freshness/cost trade, not a technical limit. A cached search cannot contain anything released after it
# was made, so the TTL is the worst-case blind spot for new releases and seasons. Not lower: re-running 2-day-old
# searches returned titles 2 years OLDER on average and agreed with the cached set only ~54% of the time (measured
# 2026-09-05), so re-buying sooner mostly re-rolls Exa's variance. Not higher: a title nobody was shown is never
# reported, so staleness is invisible while the bill is not.
WEB_SEARCH_CACHE_TTL_S = 7 * 24 * 3600
_WEB_SEARCH_MAX_TITLES = 10  # default number of recent titles to search; overridden by recent_count
_WEB_SEARCH_RAG_CAP = 40  # cap the unioned results handed to the web-search LLM so the RAG prompt stays bounded
# The same cap for the STRUCTURED path, and far higher on purpose. `_WEB_SEARCH_RAG_CAP` is small
# because each entry is an 800-character article block; a TitleCandidate is a title, a year and a
# media type — roughly 15 tokens — so 300 of them cost less prompt than 40 prose blocks. That is the
# point of the structured path: the curator picks from everything the searches found instead of from
# a rationed slice of it.
_WEB_PICK_CAP = 300
_MIN_SNIPPET_TITLE_CHARS = 4  # a shorter title ("It", "You") is in almost any text
_MAX_CREDITED_SEEDS = 3  # a web title is credited to at most this many watches, in search order
_KIND_ORDER = ("recent", "favourite", "older")  # which kind owns a title several searches found
# A normal reply is ~2,500 characters, so real failures are kept whole; a runaway one must not bloat the run trace.
_UNPARSED_REPLY_CAP = 20_000
# A search that came back nearly empty is cached BRIEFLY rather than for the usual week. Exa's
# `deep-lite` is measurably variable — three identical calls returned 36, 45 and 38 usable titles,
# sharing only 45% — so a thin draw should not be served to every user for a whole week. But refusing to
# cache it at all is worse: a seed that genuinely has little written about it would then be a fresh
# billable search for every user, every night, forever. A day is long enough to cover one nightly run
# across the whole roster and short enough that tomorrow tries again.
_MIN_CACHEABLE_TITLES = 3
_THIN_CACHE_TTL_S = 24 * 3600
_FAILED_CACHE_TTL_S = 3600  # an answer we could not read: long enough to span a run, short enough to retry soon
# Bumped from `websearch:` when the cached shape changed from a bare result list to {results,titles}.
# Old entries are never read again and age out on their own TTL.
_WEB_SEARCH_CACHE_PREFIX = "websearch2"

# Every candidate source a row or the server may choose. The owner can enable any subset globally
# (settings ``candidates.sources``) or per row (``collections.candidate_sources``); an unknown value
# is simply ignored by ``gather_candidates``, but the API validates against this set for good errors.
LIBRARY_SIMILAR = "library_similar"
KNOWN_SOURCES = ("tmdb_similar", "tmdb_discover", "trakt", LIBRARY_SIMILAR, "llm_web", ai_similar.SOURCE)
#: Most alike titles taken per watched title.
_LIBRARY_MATCHES = 20
#: TMDB lookups made at once for the library's matches.
_LIBRARY_LOOKUP_WORKERS = 8
# `web_search_mode` values that mean "search through the external backend the context carries". The
# engine deliberately does NOT distinguish Exa, SearXNG and Keenable: which client to build is the server's
# decision (context_builder), and every provider looks the same through `WebSearchProvider`.
EXTERNAL_SEARCH_MODES = ("exa", "searxng", "keenable")
#: Every value of the web-search provider setting; "native" is the AI provider's own search.
SEARCH_PROVIDERS = ("native", *EXTERNAL_SEARCH_MODES)
DEFAULT_SOURCES = ("tmdb_similar",)
_DISCOVER_TOP_GENRES = 3  # how many of a person's dominant genres to widen into
_REASON_MAX_GENRES = 2  # how many shared genres a pick's reason names
# How many titles the web-search LLM proposes (each resolved to TMDB, then verified): the largest legal row, so
# this source can fill one on its own. They are asked for in ONE completion, and the per-seed searches are driven by
# `recent_count`, so a larger number costs output tokens, not extra requests.
LLM_WEB_K = MAX_ROW_SIZE  # public: the server's prompt preview shows the same count
_TRACE_SEEDS_SAMPLE = 12  # per source, how many seeds' queries to record in the trace (display only)
_TRACE_RETURNS_SAMPLE = 25  # per seed, how many returned titles to record in the trace (display only —
# the UI shows the first few and lets you expand the rest, so this is the ceiling on what "expand" reveals)


class NoWorkingSource(RuntimeError):
    """A pool has nothing to gather from tonight: every source it asked failed.

    ``sources`` names the ones that did, for the run's count of failed sources.
    """

    def __init__(self, message: str, sources: Iterable[str] = ()) -> None:
        super().__init__(message)
        self.sources = frozenset(sources)


class _NotReady(Exception):
    """A source that cannot answer yet. Not a failure: the message is what the run says about it."""


class _SingleFlight:
    """Runs one call per key at a time: whoever arrives while it runs waits and gets its result, or its failure.

    An entry lives only while its call runs, so the table never grows.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flights: dict[Hashable, Future] = {}

    def run[T](self, key: Hashable, call: Callable[[], T]) -> tuple[T, bool]:
        """``(call(), True)`` for the caller that ran it, ``(its result, False)`` for one that waited."""
        with self._lock:
            flight = self._flights.get(key)
            leads = flight is None
            if leads:
                flight = self._flights[key] = Future()
        if not leads:
            return flight.result(), False
        try:
            value = call()
        except BaseException as e:
            flight.set_exception(e)
            raise
        else:
            flight.set_result(value)
            return value, True
        finally:
            with self._lock:
                del self._flights[key]


_SEARCHES = _SingleFlight()


@dataclass
class GatherStats:
    """AI cost incurred while gathering candidates, so a run can show WHERE its tokens went.

    Keyed by source because only the AI-powered source (``llm_web``) costs tokens — the TMDB/Trakt
    sources add nothing here. ``exa_searches`` is tracked separately on purpose: Exa bills per search
    request, not per token (it counts every request that got an HTTP answer, even an unparseable one),
    so it must never be folded into a token total.

    ``exa_cache_hits`` counts searches served from the shared 7-day cache instead of billed. It's
    tracked next to ``exa_searches`` so a run can show "1 searched · 793 from cache" — without it a
    fully-cached run reads ``exa_searches: 1`` and is indistinguishable from a run that searched
    nothing, which is precisely how a warm cache gets misread as a broken source.
    """

    tokens_by_source: dict[str, int] = field(default_factory=dict)
    # The output share of those tokens. Providers bill output at several times the input rate (5x on
    # Claude Haiku), so one total hides where the money goes.
    output_tokens: int = 0
    exa_searches: int = 0
    exa_cache_hits: int = 0
    # A diagnostic record of WHAT each source queried and returned this gather — the raw material of
    # the per-user run trace (``UserRunReport.trace``). Always populated (it's a few bounded lists of
    # strings, negligible next to the network calls a gather makes) and purely for display; the engine
    # never reads it back. Shape: {"sources": [{source, status, contributed, sample, detail}],
    # "web": {mode, searches, rag_system, rag_user, proposed, resolved}}.
    trace: dict = field(default_factory=dict)
    # Why nothing could be asked: every source of this gather is missing its setup. Empty when one ran.
    nothing_to_ask: str = ""
    # Media types whose titles were left out because TMDB's genre list could not be read. Kept with the gather, which
    # rows share: `RowPolicy.genres_unreadable` is set only for a person who excludes genres.
    unnamed_media: set[MediaType] = field(default_factory=set)

    def add_tokens(self, source: str, n: int, output: int = 0) -> None:
        """Add a source's token spend, `output` of it being output (a no-op for 0, e.g. NullCurator or a
        skipped call)."""
        if n:
            self.tokens_by_source[source] = self.tokens_by_source.get(source, 0) + n
            self.output_tokens += output


@dataclass(frozen=True)
class WebSearchRequest:
    """What one row asks of the ``llm_web`` source. Built once per gather and passed down whole.

    ``mode`` names the ONE backend to search with:

    * ``native`` — the provider's own web-search tool (Claude/GPT/Gemini only).
    * ``exa`` / ``searxng`` / ``keenable`` — the external backend the server built for us. Identical branches here;
      which client it is was decided in ``context_builder.make_search_client``. Either is the only
      path for a local Ollama model, which has no web search of its own.

    ``cache`` holds the external path's search results, shared by everyone on the server.
    ``recent_count`` caps how many recent titles the external path searches (one cached search each).
    ``guidance`` is the row's AI instructions (#138), handed to whichever prompt the backend sends.
    ``taste`` is the history text for the pick prompt (#152), scoped to the row; None keeps the 20 newest titles.
    ``favourite_seeds`` / ``favourite_count`` add up to that many long-time favourites, and ``older_seeds`` /
    ``older_count`` that many older watches, to the external path's searches. The native path takes ``taste``
    but not the seeds: the model picks its own.

    ``credit`` (#152) gives each proposal the seeds it is credited to, as ``rec["for"]``: the watches whose search
    found it, else the watched title the model named as its ``because``, which the snippet prompt asks for. A
    credited title ranks and spreads like a similar title from those watches, at the price
    `ranking.discount_web_only` sets. Only the external paths credit: native titles stay uncredited, as crediting
    them cost hits (measured 2026-10-11). Without it the prompts and the proposals are what they always were.

    The defaults send exactly what this source has always sent.
    """

    mode: str = "native"
    cache: Cache | None = None
    recent_count: int = _WEB_SEARCH_MAX_TITLES
    guidance: Guidance | None = None
    taste: TastePrompt | None = None
    favourite_seeds: Sequence[Seed] = ()
    favourite_count: int = 0
    older_seeds: Sequence[Seed] = ()
    older_count: int = 0
    credit: bool = False


@dataclass(frozen=True)
class LibrarySimilar:
    """What the ``library_similar`` source searches: which titles are alike, within one row's libraries."""

    similar: SimilarTitles
    section_keys: Collection[str]


def _web_search_capable(curator, search, mode: str) -> bool:
    """Whether the ``llm_web`` source can actually run for this curator + search backend under ``mode``.

    Gates ``attempted``: a source that CANNOT run (e.g. Ollama with no external backend) must not
    register as attempted, or the "every source failed" check would misread an incapable setup as a
    failure.
    """
    if mode in EXTERNAL_SEARCH_MODES:
        if search is None:
            return False
        # A backend alone is not enough — something has to turn results into titles. Exa does that
        # itself (`outputSchema`), so it runs with no AI at all; SearXNG returns raw snippets that
        # only a model can read. Without this split, SearXNG with no AI provider registered as
        # ATTEMPTED and returned nothing, which is exactly what this function exists to prevent.
        return extracts_titles(search) or curator.can_complete
    return curator.supports_native_web_search


def web_recommendations(
    curator: Curator,
    search: WebSearchProvider | None,
    web: WebSearchRequest,
    profile: UserProfile,
    seeds: list[Seed],
    k: int,
    stats: GatherStats,
    *,
    breaker: Breaker | None = None,
) -> list[dict]:
    """Titles to watch next from a web search, as ``[{title, year, media}]`` for TMDB resolution.

    ``web`` says which backend to search with and what the row asks of it.
    ``stats`` accumulates this source's token spend (and searches) for per-run AI accounting —
    read ``last_tokens`` right after each LLM call, before the next one overwrites it.
    """
    web_trace: dict = {"mode": web.mode}
    stats.trace["web"] = web_trace
    watched = _watched_titles([*seeds, *web.favourite_seeds, *web.older_seeds], profile)
    if web.mode in EXTERNAL_SEARCH_MODES:
        if search is None:
            return []
        recs = _web_via_search(
            curator, search, web, profile, seeds, k, stats, web_trace, watched=watched, breaker=breaker
        )
    elif not curator.supports_native_web_search:
        return []
    else:
        recs = curator.recommend_web(profile, seeds, k, guidance=web.guidance, taste=web.taste)
        stats.add_tokens("llm_web", curator.last_tokens, curator.last_output_tokens)
    recs = _drop_watched_proposals(recs, watched, web_trace)
    # Cap here, not before the filter: the keyless path hands back every extracted title so that
    # dropping watched ones eats into the surplus rather than into the row. A no-op for the model
    # paths, which never return more than k.
    recs = recs[:k]
    web_trace["proposed"] = [_rec_label(r) for r in recs]
    return recs


def _watched_titles(seeds: list[Seed], profile) -> TitleSet:
    """Every title this person has watched, seeds and whole history, with the years the history records."""
    history = [w for w in getattr(profile, "history", None) or [] if getattr(w, "title", "")]
    years_by_id = {
        (w.tmdb_id, w.media_type): w.year for w in history if getattr(w, "tmdb_id", None) is not None and w.year
    }
    years_by_name = {w.title: w.year for w in history if getattr(w, "year", None)}
    # A seed has no year of its own; the history entry it came from does. With no entry, the seed matches any year.
    entries = [
        (s.title, years_by_id.get((s.tmdb_id, s.media_type)) or years_by_name.get(s.title)) for s in seeds if s.title
    ]
    entries += [(w.title, getattr(w, "year", None)) for w in history]
    return TitleSet(entries)


def _drop_watched_proposals(recs: list[dict], watched: TitleSet, web_trace: dict) -> list[dict]:
    """Drop proposals naming a title this person has already watched.

    Both prompts say not to recommend one, the structured path also removes watched titles from the list the model
    sees, and models still propose them from their own knowledge. `filter_candidates` would drop them later, but
    they would have used up some of the k proposals and read as real suggestions in the run trace. Filtering here
    covers every mode, native included, in the one place they converge.

    Matched against the whole HISTORY, not just this pool's seeds: pools carry their own seed subset, so a title
    seeded in one pool is not seeded in another.
    """
    kept = [r for r in recs if not watched.matches(r.get("title", ""), r.get("year"))]
    dropped = len(recs) - len(kept)
    if dropped:
        # Recorded rather than silent: a model that spends a quarter of its answer on already-watched
        # titles is a prompt problem, and this is the number that would show it.
        web_trace["already_watched"] = dropped
    return kept


def _label(title: str, year: int | None, media: str) -> str:
    """A title as the run trace shows it: ``Title (2024) [show]``."""
    return f"{title}{f' ({year})' if year else ''} [{media}]"


def _rec_label(rec: dict) -> str:
    return _label(rec.get("title", "?"), rec.get("year"), rec.get("media") or "movie")


def _capped_reply(reply: str) -> str:
    """An unparseable model reply as kept in the run trace: whole up to the cap, else its head plus its length."""
    if len(reply) <= _UNPARSED_REPLY_CAP:
        return reply
    return f"{reply[:_UNPARSED_REPLY_CAP]}\n… [truncated; reply was {len(reply)} characters]"


def _local_model_prose_hint(system: str, user: str) -> str:
    """Why a local model's reply was unparseable, when Ollama truncating the prompt is the likely cause.

    Ollama's default window is 2-4k tokens, its OpenAI-compatible API cannot raise it per request, and
    it drops the START of an oversized prompt — the system instructions. Sizes only; never the prompt.
    """
    tokens = (len(system) + len(user)) // 4
    return (
        "the local model answered in prose. If it is Ollama, its context window is probably too small "
        f"for this prompt (~{tokens:,} tokens); {OLLAMA_CONTEXT_FIX}"
    )


def _web_via_search(
    curator,
    search,
    web: WebSearchRequest,
    profile,
    seeds: list[Seed],
    k: int,
    stats: GatherStats,
    web_trace: dict,
    *,
    watched: TitleSet,
    breaker: Breaker | None = None,
) -> list[dict]:
    """External-search path: one CACHED web search per recent title, then the curator picks from the
    union. Caching by (media, tmdb_id) means a title many users watched is searched once server-wide —
    Exa bills per search, so this is what keeps the per-title approach affordable across a big roster.

    ``web_trace`` collects a display record of the queries sent, whether each was cached,
    the RAG prompt handed to the curator, and the titles it proposed — the raw material of the run
    trace. Purely diagnostic; nothing here reads it back.

    ``watched`` is the person's watched titles, built once by `web_recommendations`.
    """
    cache = web.cache or NullCache()
    guidance, taste = web.guidance, web.taste
    breaker = breaker or Breaker()
    trace_queries: list[dict] = []
    per_seed: list[list[SearchResult]] = []
    per_seed_titles: list[list[TitleCandidate]] = []
    failed_seeds: list[str] = []
    seen_urls: set[str] = set()
    provider = search.name
    per_query = search.results_per_query
    # Exa extracts the recommended titles server-side inside the price of the search; SearXNG has no
    # synthesis of its own, so its snippets still go to the curator as prose. One code path, two
    # shapes, decided per provider rather than per setting.
    structured = extracts_titles(search)
    # Which backend actually ran, recorded from the provider itself rather than inferred from the configured mode.
    web_trace["provider"] = provider
    web_trace["structured"] = structured
    searched = _seeds_to_search(seeds, web)
    for seed, kind in searched:
        # `cache_identity`, not the name: it also tells apart settings that change the results (Exa's depth), so
        # neither a backend switch nor a depth change stays invisible for the whole TTL.
        key = f"{_WEB_SEARCH_CACHE_PREFIX}:{search.cache_identity}:{seed.media_type.value}:{seed.tmdb_id}"
        query = build_web_query_for_title(seed.title)
        stored = cache.get(key)
        bought = False  # whether this gather paid for the search, rather than reusing one
        if stored is None:
            try:
                payload, bought = _buy_search(search, cache, breaker, key, query, per_query, structured, stats)
            except Exception as e:
                # One seed's failure must not cost the other nine. Exa's deeper modes take ~10s against a 100s
                # ceiling at its CDN, and a request that exceeds it comes back as an HTML 524.
                logger.warning("llm_web: search failed for {!r} ({}); continuing", seed.title, type(e).__name__)
                failed_seeds.append(seed.title)
                per_seed.append([])
                per_seed_titles.append([])
                continue
        else:
            payload = json.loads(stored)
        if not bought:
            stats.exa_cache_hits += 1  # served from the shared cache — not billed (see GatherStats)
            if isinstance(payload, dict) and payload.get("failed"):
                # A remembered failure is still a failure: never serve it as "the web had nothing".
                failed_seeds.append(seed.title)
                per_seed.append([])
                per_seed_titles.append([])
                continue
            # A cache row is data from outside this function's control: it outlives the process and
            # survives upgrades, so a malformed one must not take down the whole source for this user
            # (the caller's guard would disable `llm_web` for them entirely).
            if not isinstance(payload, dict):
                logger.warning("llm_web: ignoring a malformed cache entry for {!r}", seed.title)
                payload = {}
        items = payload.get("results") or []
        found = _titles_from_cache_payload(payload)
        # Whichever shape this seed produced, sampled — the trace is stored per user per run.
        returned = [t.title for t in found] if found else [i["title"] for i in items]
        trace_queries.append(
            {
                "seed": seed.title,
                "query": query,
                "cached": not bought,
                "kind": kind,
                "returned": returned[:_TRACE_RETURNS_SAMPLE],
            }
        )
        per_seed.append(_dedupe_by_url(items, seen_urls))
        per_seed_titles.append(found)
    # Tolerating one dead seed must not quietly tolerate a dead BACKEND. If every search failed, the
    # source really is down, and the caller's "every source failed" check has to see that rather than
    # read an empty return as "the web had nothing to suggest tonight".
    if failed_seeds and len(failed_seeds) == len(searched):
        raise RuntimeError(f"every web search failed ({len(failed_seeds)} seeds)")
    results = _interleave(per_seed)
    deduped = _dedupe_titles(_interleave(per_seed_titles))
    candidates = _drop_watched_titles(deduped, watched)
    web_trace["searches"] = trace_queries
    web_trace["watched_before_prompt"] = len(deduped) - len(candidates)
    # Sampled like every other trace list. The prompt may carry 300 candidates; the trace is stored per user
    # per run and rendered in a browser, so it takes a readable sample of them.
    web_trace["extracted"] = [_label(t.title, t.year, t.media) for t in candidates[:_TRACE_RETURNS_SAMPLE]]
    if failed_seeds:
        # Without this a run that lost most of its searches looks the same on the run page as one where the
        # web had little to say.
        web_trace["failed_seeds"] = failed_seeds
    # Prefer the structured list when the provider produced one: it costs a fraction of the prompt
    # and carries every seed's findings rather than a capped slice. An extraction that came back
    # empty — a mode that declined to synthesise, a shape change — still has the snippets, so this
    # degrades to exactly the path that shipped before rather than to nothing.
    read_snippets = False
    if candidates:
        kinds = [kind for _, kind in searched]
        if structured and any(kind != "recent" for kind in kinds):
            groups, shares = _fair_share(candidates, per_seed_titles, kinds, k)
            web_trace["shares"] = shares
            system, user = build_web_pick_prompt(profile, [], k, guidance=guidance, taste=taste, groups=groups)
        else:
            system, user = build_web_pick_prompt(profile, candidates[:_WEB_PICK_CAP], k, guidance=guidance, taste=taste)
    elif results:
        system, user = build_web_rag_prompt(
            profile, results[:_WEB_SEARCH_RAG_CAP], k, guidance=guidance, taste=taste, because=web.credit
        )
        read_snippets = True
    else:
        return []

    def credited(recs: list[dict]) -> list[dict]:
        if web.credit:
            shown = {id(r) for r in results[:_WEB_SEARCH_RAG_CAP]}
            read = [[r for r in snippets if id(r) in shown] for snippets in per_seed] if read_snippets else None
            _credit_proposals(recs, searched, per_seed_titles, read)
        return recs

    # No model to ask: Exa's `outputSchema` already returned clean titles, so they go straight to the pipeline, which
    # ranks and explains every candidate in code. Only Exa reaches here with candidates; SearXNG returns snippets
    # something must still read, and native search IS the model.
    if not curator.can_complete:
        return credited(_titles_as_proposals(candidates, web_trace, reason="no AI provider configured"))
    # Recorded before the call, so a reply that was unusable still has the prompt that produced it beside it.
    web_trace["rag_system"] = system
    web_trace["rag_user"] = user
    try:
        reply = curator.complete(system, user)
    except CuratorError as e:
        web_trace["ai_error"] = str(e)
        # The searches are paid for, so Exa's own extracted titles still go out. With none there is nothing to
        # fall back to, and the source has failed.
        if not candidates:
            raise
        return credited(_titles_as_proposals(candidates, web_trace, reason="the AI did not answer"))
    parsed = try_parse_web_titles(reply, k)
    titles = parsed or []
    if parsed is None:
        # The parse warning logs only a preview; the full reply is what shows where it went wrong.
        web_trace["unparsed_reply"] = _capped_reply(reply)
    # A blank reply is a provider that never answered, not a model that answered in prose.
    if parsed is None and reply.strip() and curator.name == "openai_compatible":
        hint = _local_model_prose_hint(system, user)
        logger.warning("llm_web: {}", hint)
        web_trace["hint"] = hint
    stats.add_tokens("llm_web", curator.last_tokens, curator.last_output_tokens)
    # Same fallback for a model that answered with nothing usable: blank, or replying in prose. Degrading to
    # Exa's own extraction beats losing the searches we just paid for.
    if not titles and candidates:
        return credited(_titles_as_proposals(candidates, web_trace, reason="the model returned no usable titles"))
    # `proposed` is recorded by the caller, once, AFTER already-watched titles are dropped — so the
    # trace shows what the run actually used rather than what the model first said.
    return credited(titles)


def _seeds_to_search(seeds: list[Seed], web: WebSearchRequest) -> list[tuple[Seed, str]]:
    """The watches the web search is about, as ``(seed, kind)``: recent first, then favourites, then older.

    A watch already searched under an earlier kind is not searched again.
    """
    searched = [(seed, "recent") for seed in seeds[: max(1, web.recent_count)]]
    already = {(seed.tmdb_id, seed.media_type) for seed, _ in searched}
    for kind, extra_seeds, extra_count in (
        ("favourite", web.favourite_seeds, web.favourite_count),
        ("older", web.older_seeds, web.older_count),
    ):
        extra = [f for f in extra_seeds if (f.tmdb_id, f.media_type) not in already]
        chosen = extra[: max(0, extra_count)]
        searched += [(seed, kind) for seed in chosen]
        already |= {(seed.tmdb_id, seed.media_type) for seed in chosen}
    return searched


def _named_in(title: str, text: str) -> bool:
    """Whether ``title`` appears in ``text`` as whole words, ignoring case and punctuation."""
    needle = title_words(title)
    return len(needle) >= _MIN_SNIPPET_TITLE_CHARS and f" {needle} " in f" {title_words(text)} "


def _credit_proposals(
    recs: list[dict],
    searched: list[tuple[Seed, str]],
    per_seed_titles: list[list[TitleCandidate]],
    per_seed_snippets: list[list[SearchResult]] | None,
) -> None:
    """Set ``rec["for"]`` on each proposal to the watches it is credited to (#152), in search order.

    The searches that extracted the title come first; for a proposal none of them held, the searches whose
    snippets the model read name it (only when it read snippets); for one still without, the model's own
    ``because``. Snippets are matched on their titles, and only the ones the model was shown. A proposal is
    credited to at most `_MAX_CREDITED_SEEDS` watches. A proposal nothing credits keeps no ``for`` and ranks
    as it always did.
    """
    found_by: dict[tuple[str, str], list[Seed]] = {}
    for (seed, _), titles in zip(searched, per_seed_titles, strict=True):
        for title in titles:
            credited = found_by.setdefault(_title_key(title.title, title.media), [])
            if seed not in credited:
                credited.append(seed)
    for rec in recs:
        key = _title_key(str(rec.get("title", "")), "show" if rec.get("media") == "show" else "movie")
        credited = list(found_by.get(key, []))
        if not credited and per_seed_snippets is not None:
            for (seed, _), snippets in zip(searched, per_seed_snippets, strict=True):
                if any(_named_in(rec["title"], r.title) for r in snippets):
                    credited.append(seed)
        if credited:
            rec["for"] = credited[:_MAX_CREDITED_SEEDS]
    _credit_by_because([r for r in recs if "for" not in r], [seed for seed, _ in searched])


def _shortens(a: str, b: str) -> bool:
    """Whether one normalised title is the other cut short at a word boundary."""
    return bool(a and b) and (b.startswith(a + " ") or a.startswith(b + " "))


def _credit_by_because(recs: list[dict], listed: list[Seed]) -> None:
    """Credit each uncredited proposal to the one listed watch its ``because`` names (#152).

    Anything else the model wrote there — a title it was not shown, or one two listed watches share — is
    ignored rather than guessed at.
    """
    for rec in recs:
        named = rec.get("because")
        if "for" in rec or not isinstance(named, str) or not title_words(named):
            continue
        wanted = title_words(named)
        matches = {(s.tmdb_id, s.media_type): s for s in listed if title_words(s.title) == wanted}
        if not matches:
            # A model asked for a because on every title shortens about 1 in 15 of them ("Mission Impossible"
            # for "Mission: Impossible - Dead Reckoning", measured 2026-10-11). A whole-word prefix names a watch
            # only when it fits exactly one, so "Alien" credits nothing beside "Alien: Romulus" and "Alien: Earth".
            matches = {(s.tmdb_id, s.media_type): s for s in listed if _shortens(wanted, title_words(s.title))}
        if len(matches) == 1:
            rec["for"] = list(matches.values())


def _title_key(title: str, media: str) -> tuple[str, str]:
    """What makes two mentions of a title the same one: its name and media type, never the year."""
    return (title.strip().lower(), media)


def _fair_share(
    candidates: list[TitleCandidate], per_seed_titles: list[list[TitleCandidate]], kinds: list[str], k: int
) -> tuple[list[tuple[str, list[TitleCandidate], int]], dict[str, int]]:
    """Split the extracted titles by the kind of search that found them, with each kind's share of the ``k`` picks.

    A title belongs to the first kind in recent, favourite, older order that any search of it came
    from, so a title a recent watch found is "recent" however many older searches found it too. Each
    kind's picks are in proportion to its share of the searches run, and recent takes what the others
    leave. A kind with no searches or no titles gets no share and no list, and its share goes to recent; when
    recent is the one with no titles, its picks and its part of the pool cap go to the first kind that has some.
    The pool the model reads is capped per kind in the same proportion, so a large recent haul cannot
    push the favourites and older titles out of the prompt.

    Returns:
        ``(kind, titles, share)`` per kind kept, recent first, and the shares by kind for the trace.
    """
    owner: dict[tuple[str, str], str] = {}
    for kind in _KIND_ORDER:
        for found, found_kind in zip(per_seed_titles, kinds, strict=True):
            if found_kind == kind:
                for title in found:
                    owner.setdefault(_title_key(title.title, title.media), kind)
    searches = {kind: kinds.count(kind) for kind in _KIND_ORDER}
    by_kind = {kind: [c for c in candidates if owner.get(_title_key(c.title, c.media)) == kind] for kind in _KIND_ORDER}
    heir = next(kind for kind in _KIND_ORDER if by_kind[kind])  # takes what the other kinds leave
    shares = {
        kind: max(1, round(k * searches[kind] / len(kinds))) if kind != heir and searches[kind] and by_kind[kind] else 0
        for kind in _KIND_ORDER
    }
    shares[heir] = max(0, k - sum(shares.values()))
    caps = dict(searches)
    if heir != "recent":
        caps[heir] += searches["recent"]
    groups = [
        (kind, by_kind[kind][: math.ceil(_WEB_PICK_CAP * caps[kind] / len(kinds))], shares[kind])
        for kind in _KIND_ORDER
        if by_kind[kind] and (kind == heir or shares[kind])
    ]
    return groups, {kind: shares[kind] for kind in _KIND_ORDER}


def _titles_as_proposals(candidates: list[TitleCandidate], web_trace: dict, *, reason: str) -> list[dict]:
    """Exa's extracted titles as proposals, skipping the model entirely.

    The list is already interleaved across seeds, deduplicated and stripped of watched titles, so the
    first k are a spread rather than one seed's haul. Downstream is unchanged: they resolve against
    TMDB, get filtered to the library, and are ranked and explained by `picker`, which needs no LLM.
    """
    web_trace["unpicked"] = reason
    # NOT `candidates[:k]`: the caller drops already-watched proposals AFTER this returns, and run 18
    # measured about 1 in 10 of them watched. Slicing first would hand back k and deliver k-1 while
    # hundreds of unwatched candidates went unused. The model path cannot do this — it only ever
    # returns k — but this one has the whole list.
    return [{"title": c.title, "year": c.year, "media": c.media} for c in candidates]


def _dedupe_by_url(items: list[dict], seen_urls: set[str]) -> list[SearchResult]:
    """One seed's snippets as SearchResults, dropping any URL another seed already contributed.

    ``seen_urls`` is shared across seeds and mutated here — ten "what to watch after X" searches hit
    a lot of the same articles. Deduped only when there IS a url: Exa maps a missing one to ``""``,
    and treating that as a key would collapse every url-less snippet into one, losing real context.
    """
    kept: list[SearchResult] = []
    for it in items:
        url = it["url"]
        if url and url in seen_urls:
            continue
        if url:
            seen_urls.add(url)
        kept.append(SearchResult(title=it["title"], url=url, text=it["text"]))
    return kept


def _is_unusable_answer(error: Exception) -> bool:
    """Did the backend answer 200 with a body that cannot be read (only Exa says so)?

    SearXNG's "not SearXNG JSON" ``RuntimeError`` deliberately does not match: it means a wrong address or
    an expired login page, a config fault the owner will fix, so it must never be remembered.
    """
    return isinstance(error, SearchAnswerUnreadable)


def _is_no_answer(error: Exception) -> bool:
    """Did the search backend fail to answer at all (timeout, connection, 5xx), rather than answer badly?"""
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code >= 500
    return isinstance(error, httpx.TransportError | SearchServerError)


def _buy_search(
    search, cache: Cache, breaker: Breaker, key: str, query: str, per_query: int, structured: bool, stats: GatherStats
) -> tuple[dict, bool]:
    """A search the cache lacked, bought once however many people need it at the same moment.

    Returns ``(payload, bought)``; ``bought`` is False when another gather's search was reused.
    """

    def buy() -> tuple[dict, bool]:
        # Read again: the search this caller missed may have been stored since.
        stored = cache.get(key)
        if stored is not None:
            return json.loads(stored), False
        if breaker.open:
            raise SearchUnavailable(f"{search.name} has stopped answering, so it is not asked again this run")
        try:
            payload = _search_one_seed(search, query, per_query, structured)
        except Exception as e:
            if not _is_no_answer(e):
                breaker.succeeded()
            elif breaker.failed():
                logger.warning(
                    "llm_web: {} did not answer {} searches in a row; not searching again this run",
                    search.name,
                    TRIP_AFTER,
                )
            if _is_unusable_answer(e):
                stats.exa_searches += 1  # an unparseable 200 is still billed
                # Remembered briefly so a stuck title is not re-billed by every user in the same run, flagged
                # so a served hit still counts as failed. A transport error or an outage says nothing about the
                # title and is never cached.
                cache.set(key, json.dumps({"results": [], "titles": [], "failed": True}), _FAILED_CACHE_TTL_S)
            raise
        breaker.succeeded()
        stats.exa_searches += 1
        cache.set(key, json.dumps(payload), _cache_ttl(payload, structured))
        return payload, True

    # Per client: a budget refusal or a failure of one configuration must not be handed to another.
    (payload, bought), led = _SEARCHES.run((id(search), key), buy)
    return payload, bought and led


def _search_one_seed(search, query: str, per_query: int, structured: bool) -> dict:
    """One seed's search, as the JSON-serialisable shape the cache stores.

    ``{"results": [...], "titles": [...]}`` for every provider — SearXNG simply contributes an empty
    ``titles``. Keeping one shape means the cached entry says what it holds without the reader having
    to know which backend wrote it.
    """
    if structured:
        hits, found = search.search_detailed(query, num_results=per_query)
    elif hasattr(search, "search_status"):
        hits, dead = search.search_status(query, num_results=per_query)
        found = []
        if not hits and dead:
            # Measured on a fresh SearXNG (2026-10-11): rate-limited engines answer an empty page, and
            # caching it as a thin result hid that title's suggestions into the next night's run.
            raise SearchUnavailable(f"every search engine failed: {', '.join(dead)}")
    else:
        hits, found = search.search(query, num_results=per_query), []
    return {
        "results": [{"title": r.title, "url": r.url, "text": r.text} for r in hits],
        "titles": [{"title": t.title, "year": t.year, "media": t.media} for t in found],
    }


def _cache_ttl(payload: dict, structured: bool) -> int:
    """How long this seed's search should be reused for.

    Everything is cached — the alternative is re-billing a search for every user every night — but a
    thin draw only lasts a day rather than a week. Exa's `deep-lite` genuinely varies run to
    run, so a search that found almost nothing is more likely to be a bad draw than a fact about the
    title, and tomorrow gets to try again. A rich draw is what the week is for.
    """
    thin = len(payload.get("titles") or []) < _MIN_CACHEABLE_TITLES if structured else not payload.get("results")
    return _THIN_CACHE_TTL_S if thin else WEB_SEARCH_CACHE_TTL_S


def _titles_from_cache_payload(payload: dict) -> list[TitleCandidate]:
    """Rebuild TitleCandidates from a cached (or freshly built) seed payload."""
    out: list[TitleCandidate] = []
    for t in payload.get("titles") or []:
        title = str(t.get("title") or "").strip()
        if not title:
            continue
        year = t.get("year")
        out.append(
            TitleCandidate(
                title=title,
                year=int(year) if isinstance(year, int) else None,
                media="show" if t.get("media") == "show" else "movie",
            )
        )
    return out


def _dedupe_titles(candidates: list[TitleCandidate]) -> list[TitleCandidate]:
    """Drop repeats across seeds, keeping the first (best-ranked) mention of each title.

    Ten seeds searched for "what to watch after X" name a lot of the same titles, and a prompt that
    lists Silo nine times spends its budget saying one thing. Keyed on title+media, not the year —
    sources disagree about a series' year far more often than they disagree about its name.
    """
    seen: set[tuple[str, str]] = set()
    out: list[TitleCandidate] = []
    for c in candidates:
        key = _title_key(c.title, c.media)
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
    return out


def _drop_watched_titles(candidates: list[TitleCandidate], watched: TitleSet) -> list[TitleCandidate]:
    """Remove every title this person has watched from the titles a search suggests, before the model sees them.

    An article headed "shows like Severance" names Severance, and any title in the person's history can turn up
    the same way. Offered, it burns one of the k proposal slots; `_drop_watched_proposals` only removes it after
    the model has spent the slot. ``watched`` is `_watched_titles`: the whole history plus the
    searched seeds. Matched on the title and, when both sides give one, the year.
    """
    return [c for c in candidates if not watched.matches(c.title, c.year)]


def _interleave[T](per_seed: list[list[T]]) -> list[T]:
    """Round-robin the per-seed result lists into one, best-first within each seed.

    The prompt is capped (``_WEB_SEARCH_RAG_CAP``). Appending each seed's results in turn would let the first few
    seeds consume the whole cap, so later ones would be searched and counted, then never seen. One result per seed
    per pass shares it: every seed is represented, and a wider page adds depth instead of crowding others out.

    Used for both shapes — prose snippets and extracted TitleCandidates — because the reasoning is
    the same either way: whatever the cap is, every seed should be represented under it.
    """
    merged: list[T] = []
    for rank in range(max((len(s) for s in per_seed), default=0)):
        for seed_results in per_seed:
            if rank < len(seed_results):
                merged.append(seed_results[rank])
    return merged


def _seed_genre_ids(tmdb: TmdbClient, seed: Seed) -> set[int]:
    """The seed's own genres, for `genre_coherence`. Cached by the client; a failure just means
    "no opinion" — never a dead source."""
    try:
        return set(tmdb.genre_ids_for(seed.tmdb_id, seed.media_type))
    except Exception as e:
        logger.debug("could not read genres for seed {} ({})", seed.title, type(e).__name__)
        return set()


#: Empirical-Bayes shrinkage strength for the genre profile — on the order of half of TMDB's ~19
#: movie genres. A flat additive constant cannot serve both ends of this range: tuned to steady a
#: 3-watch estimate it swamps a 30-watch one, and tuned for 30 it barely touches 3. `n / (n + K)`
#: does both with one number, trusting a 3-watch history for 23% of the estimate and a 30-watch one
#: for 75%. NOT VALIDATED against live data.
GENRE_SHRINK_K = 10.0
#: +/- 2 in log2, i.e. a 4x ratio. Past this a genre with almost no presence in the library stops
#: carrying information and starts carrying noise.
GENRE_LOG_CLAMP = 2.0


def genre_avoidance_profile(user_counts: dict[str, float], pool_counts: dict[str, int]) -> dict[str, float]:
    """Per-genre shrunk log2(userShare / poolShare), clamped. Negative means avoided.

    This is Hardie's Log Ratio, and the reason it needs shrinking is that Shortlist's histories are
    exactly the size where a raw ratio misleads: someone who has watched three things has a 33%
    "share" in each of them, which is not evidence of a preference. So the estimate is pulled toward
    the population it is being compared against, by an amount that depends on how much evidence there
    actually is.

    `pool_counts` must come from the LIBRARY this person can see, never from the candidate pool. The
    candidate pool is built from their own seeds, so comparing their taste against it compares them
    with an echo of themselves — and an avoided genre is under-represented in both halves, which is
    exactly the signal being measured cancelling itself out.

    The sum of `user_counts` is read as that evidence, so it must be the number of watches behind them.

    Returns both signs; only the negative half is used for scoring (see `candidate_genre_penalty`).
    Liking something is already expressed by the seeds that produced the candidate.
    """
    n = sum(user_counts.values())
    pool_total = sum(pool_counts.values())
    if n == 0 or pool_total == 0:
        return {}
    trust = n / (n + GENRE_SHRINK_K)
    profile: dict[str, float] = {}
    for genre, pool_n in pool_counts.items():
        pool_share = pool_n / pool_total
        if pool_share <= 0:
            continue
        user_share = user_counts.get(genre, 0) / n
        shrunk = trust * user_share + (1 - trust) * pool_share
        profile[genre] = max(-GENRE_LOG_CLAMP, min(GENRE_LOG_CLAMP, math.log2(shrunk / pool_share)))
    return profile


def candidate_genre_penalty(genres: list[str], profile: dict[str, float]) -> float:
    """This candidate's avoidance signal: the mean of its genres' log ratios, negative half only.

    A genre missing from the profile is one the library does not stock, so we have nothing to compare
    against and it contributes 0.0 — neutral, never a penalty. Guessing in either direction here
    would put a thumb on the scale for titles whose genres happen to be unrecorded.
    """
    if not genres or not profile:
        return 0.0
    return sum(min(0.0, profile.get(g, 0.0)) for g in genres) / len(genres)


TOP_CAST_N = 5
#: Summed IDF at which cast overlap counts as "as related as it gets". With the smoothed IDF below,
#: one shared lead who appears in 1 of 50 pooled titles scores ~4.2 and saturates alone, while the
#: prolific-actor case (40 of 50) scores ~1.2 and contributes barely a third — which is the whole
#: point of discounting. NOT VALIDATED against live data.
CAST_NORMALIZER = 3.0


def mark_franchise_members(pool: list[Candidate], tmdb: TmdbClient) -> None:
    """Flag any pooled MOVIE that shares a TMDB collection with one of its own seeds.

    Seed-side, not candidate-side, and that is the difference between one call per SEED and one per
    CANDIDATE: asking every pooled title whether it belongs to a collection is hundreds of detail
    calls, where asking the handful of seeds and then fetching each collection's member list is a
    couple of dozen — and the membership test that follows is a set lookup, not a request.

    A no-op for shows. TMDB has no `belongs_to_collection` for TV, so there is nothing to look up,
    and pretending otherwise would mean querying a namespace that does not exist.
    """
    seed_ids = dict.fromkeys(
        seed.tmdb_id
        for candidate in pool
        if candidate.media_type is MediaType.MOVIE
        for seed in candidate.seeds
        if seed.media_type is MediaType.MOVIE
    )
    seed_collections: dict[int, tuple[int, str]] = {}
    for seed_id in seed_ids:
        try:
            collection = tmdb.details(seed_id, MediaType.MOVIE).get("belongs_to_collection")
        except Exception as exc:
            logger.debug("franchise: could not read seed {} ({})", seed_id, type(exc).__name__)
            continue
        if isinstance(collection, dict) and "id" in collection:
            seed_collections[seed_id] = (collection["id"], collection.get("name", ""))

    members: dict[int, set[int]] = {}
    for collection_id, _name in seed_collections.values():
        if collection_id not in members:
            try:
                members[collection_id] = tmdb.collection_members(collection_id)
            except Exception as exc:
                logger.debug("franchise: could not read collection {} ({})", collection_id, type(exc).__name__)
                members[collection_id] = set()

    for candidate in pool:
        if candidate.media_type is not MediaType.MOVIE:
            continue
        for seed in candidate.seeds:
            entry = seed_collections.get(seed.tmdb_id)
            if entry and candidate.tmdb_id in members.get(entry[0], set()):
                candidate.in_seed_franchise = True
                candidate.attributions.append(Attribution("franchise", seed.title, seed.tmdb_id, entry[1]))
                break


def cast_idf(pool_cast_lists: list[set[str]]) -> dict[str, float]:
    """Smoothed inverse document frequency over THIS pool's cast lists.

    The failure this exists to prevent: a prolific actor appearing in 40 unrelated titles makes all
    40 look related to each other, and to anything else they are in. Weighting each shared name by
    how rare it is in the set being compared is the textbook fix.

    Scoping the corpus to the current pool is correct here, not a compromise — unlike the genre
    baseline, which must NOT use the pool because it is built from the person's own seeds. Here the
    pool IS the set of things being compared to one another, which is exactly what a document
    frequency is measured over.
    """
    n = len(pool_cast_lists)
    if n == 0:
        return {}
    df: Counter[str] = Counter()
    for cast in pool_cast_lists:
        df.update(cast)
    return {actor: math.log((1 + n) / (1 + count)) + 1 for actor, count in df.items()}


def cast_overlap_score(seed_cast: set[str], candidate_cast: set[str], idf: dict[str, float]) -> float:
    """0..1 for how much MEANINGFUL cast two titles share — rare names count, ubiquitous ones barely."""
    shared = seed_cast & candidate_cast
    if not shared:
        return 0.0
    return min(1.0, sum(idf.get(actor, 0.0) for actor in shared) / CAST_NORMALIZER)


def enrich_cast_affinity(ranked: list[Candidate], tmdb: TmdbClient) -> None:
    """Stamp `cast_overlap` on an ALREADY-BOUNDED list of candidates, in place.

    Cast overlap needs BOTH sides' cast lists, unlike the franchise signal which only needs the
    seeds'. That makes it the one signal here with a real per-candidate cost, so it must run after
    the pool has been cut — bounded by `candidates_pre_rank` (a few dozen) rather than the raw gather
    (hundreds). Same "cheap cut, then a bounded expensive re-rank" layering `cut_per_media_type` uses.

    ORDERS, NEVER SELECTS. This mutates scores and nothing else: no candidate is added and none is
    removed, so it can change the row's order but can never change what was eligible for it. The same
    discipline `TestRankAgainstPoolOrdersOnly` enforces elsewhere, and for the same reason — a
    re-ranking step that quietly changes membership is invisible in a diff and catastrophic in a row.
    """
    # A pool nothing seeded has no cast to compare against, so it must not pay a cast lookup per candidate.
    if not any(candidate.seeds for candidate in ranked):
        return
    casts: dict[tuple[int, MediaType], set[str]] = {}

    def cast_for(tmdb_id: int, media_type: MediaType) -> set[str]:
        key = (tmdb_id, media_type)
        if key not in casts:
            try:
                casts[key] = set(tmdb.top_cast(tmdb_id, media_type, TOP_CAST_N))
            except Exception as exc:
                logger.debug("cast: could not read {} ({})", tmdb_id, type(exc).__name__)
                casts[key] = set()
        return casts[key]

    candidate_casts = [cast_for(c.tmdb_id, c.media_type) for c in ranked]
    idf = cast_idf([c for c in candidate_casts if c])
    for candidate, own_cast in zip(ranked, candidate_casts, strict=True):
        if not own_cast:
            continue
        best = 0.0
        best_seed: Seed | None = None
        best_actor = ""
        for seed in candidate.seeds:
            shared = own_cast & cast_for(seed.tmdb_id, seed.media_type)
            if not shared:
                continue
            score = cast_overlap_score(own_cast, cast_for(seed.tmdb_id, seed.media_type), idf)
            if score > best:
                best, best_seed = score, seed
                best_actor = max(shared, key=lambda a: idf.get(a, 0.0))
        candidate.cast_overlap = best
        # Candidates are SHARED objects and every row's ranking of a gather enriches them (`rows.pools._rank_pool`), so
        # the cast reason is REPLACED, never appended to. Replaced only once the overlap has been worked out:
        # clearing it first left the boost applied and the reason gone when a TMDB failure stopped the rebuild.
        candidate.attributions = [a for a in candidate.attributions if a.signal != "cast"]
        if best_seed is not None and best > 0:
            # The single highest-IDF shared name, because "shares Timothée Chalamet with Dune" is an
            # explanation and a list of five co-stars is not.
            candidate.attributions.append(Attribution("cast", best_seed.title, best_seed.tmdb_id, best_actor))


def stamp_genre_penalties(
    tmdb: TmdbClient,
    candidates: list[Candidate],
    seeds: list[Seed],
    library_genre_counts: Mapping[MediaType, Mapping[str, int]],
) -> None:
    """Measure this person's genre avoidance and stamp it on every candidate, in place.

    Films and shows are measured apart, each candidate against its own type's profile: TMDB names their genres
    differently (a show has no "Thriller"), so one shared tally reads a mostly-TV history as avoiding film genres.

    The person's own mix comes from their SEEDS, not their raw history: `WatchedItem` carries no
    genres, and seeds are already this codebase's operational stand-in for "what this person likes"
    everywhere else in this module. It also caps the sample at `max_seeds`, so a 2000-watch account
    and a 30-watch one are compared on the same footing.

    Both sides must speak the same vocabulary or nothing matches. Candidates carry TMDB genre NAMES
    (mapped through `genre_names`), and Plex's `<Genre>` tags come from its metadata agent, which for
    the Plex Movie agent is TMDB-derived — so "Horror" and "Science Fiction" line up. Where they do
    NOT, the mismatch degrades to silence rather than error: a genre missing from the profile scores
    0.0, so an unfamiliar vocabulary costs the signal, never the ranking.
    """
    if not seeds or not candidates:
        return
    for media_type, counts in library_genre_counts.items():
        of_type = [candidate for candidate in candidates if candidate.media_type is media_type]
        if not counts or not of_type:
            continue
        user_counts = _watched_genre_counts(tmdb, [s for s in seeds if s.media_type is media_type], media_type)
        profile = genre_avoidance_profile(user_counts, dict(counts))
        if not profile:
            continue
        for candidate in of_type:
            candidate.genre_penalty = candidate_genre_penalty(candidate.genres, profile)


def _watched_genre_counts(tmdb: TmdbClient, seeds: list[Seed], media_type: MediaType) -> dict[str, float]:
    """The genre mix of one media type's seeds, weighted by recency and summing to the number of watches."""
    if not seeds:
        return {}
    names = tmdb.genre_names(media_type)
    weighted: dict[str, float] = defaultdict(float)
    watches = 0
    for seed in seeds:
        genres = [names[gid] for gid in _seed_genre_ids(tmdb, seed) if gid in names]
        if not genres:
            continue
        watches += 1
        # `Seed.weight` is recency alone, so a genre watched lately has the larger share.
        for genre in genres:
            weighted[genre] += seed.weight
    total = sum(weighted.values())
    if not total:
        return {}
    # The shrinkage reads the sum of the counts as its evidence: scaled to the number of watches, so neither how
    # old they are nor how many genres each carries changes how far the shares are trusted.
    return {genre: weight * watches / total for genre, weight in weighted.items()}


def genre_coherence(seed_genre_ids: set[int], candidate_genre_ids: list[int]) -> float:
    """How much a candidate stays inside the seed's genres, 0.5..1.0.

    Position in TMDB's list is not enough on its own. `The Pitt` is tagged simply "Drama", and so is
    almost everything it suggests — but Torchwood and The Sandman are ALSO "Sci-Fi & Fantasy", and
    that foreign genre is the whole difference between a medical drama and a fantasy series. TMDB
    still recommends them, fairly high up; nothing in position or rating says they don't belong.

    Measured on genres the candidate has that the seed does NOT, as a share of its own genres — not
    on overlap, which cannot discriminate when every title shares the one broad genre. Floored at
    0.5 so this shades the ranking rather than dominating it, and returns 1.0 (no opinion) whenever
    either side has no genres recorded.
    """
    if not seed_genre_ids or not candidate_genre_ids:
        return 1.0
    foreign = set(candidate_genre_ids) - seed_genre_ids
    return 1.0 - 0.5 * (len(foreign) / len(set(candidate_genre_ids)))


def mark_shared_genres(
    tmdb: TmdbClient, pool: list[Candidate], genres_for: Callable[[MediaType], dict[int, str]]
) -> None:
    """Record which of each candidate's genres the watch its reason names (`top_seed`) also has.

    Run once every source has added its seeds. The record's detail is those genres as the reason words them,
    empty when the two share none or the watch's genres could not be read. Compared normalised, because a
    candidate Trakt found first carries Trakt's slugs ("science-fiction"). Each watch is read once, and after
    repeated failures no more are: a failed read is not cached and costs its full retry time.
    """
    guard = LookupGuard()
    watched: dict[tuple[int, MediaType], list[int]] = {}
    for candidate in pool:
        seed = candidate.top_seed
        if seed is None:
            continue
        candidate.attributions = [a for a in candidate.attributions if a.signal != "genre"]
        names = genres_for(seed.media_type)
        watch = (seed.tmdb_id, seed.media_type)
        if watch not in watched:
            got = guard.call(seed.title, partial(tmdb.genre_ids_for, *watch))
            watched[watch] = got[0] if got else []
        theirs = {title_words(names[gid]): names[gid] for gid in watched[watch] if gid in names}
        shared = [theirs[key] for genre in candidate.genres if (key := title_words(genre)) in theirs]
        detail = " and ".join(shared[:_REASON_MAX_GENRES]).lower()
        candidate.attributions.append(Attribution("genre", seed.title, seed.tmdb_id, detail))


class _SourceGuard(LookupGuard):
    """One source's lookups, and what it had to leave out."""

    def __init__(self) -> None:
        super().__init__()
        self.unnamed: dict[MediaType, str] = {}  # media types left out for want of a genre list, and why

    @property
    def got_nothing(self) -> bool:
        """Whether the source lost something and nothing it asked for worked."""
        return not self.succeeded and bool(self.error or self.unnamed)

    def note(self) -> str:
        """What was lost, for the log and the run trace; empty when nothing was."""
        parts = list(self.unnamed.values())
        if self.failures:
            noun = "lookup" if self.failures == 1 else "lookups"
            parts.append(f"{self.failures} {noun} failed: {', '.join(self.failed[:_TRACE_SEEDS_SAMPLE])}")
        if self.skipped:
            parts.append(f"{self.skipped} not tried after repeated failures")
        return "; ".join(parts)


def _describe(candidate: Candidate, item: dict, genre_names: dict[int, str]) -> None:
    """Fill in a candidate from TMDB's own item for it. TMDB's genre names, year, rating and votes replace any
    another source gave: they are what exclusions, genre avoidance, a pick's reason and the request gate read."""
    candidate.genres = [genre_names[g] for g in item.get("genre_ids", []) if g in genre_names]
    candidate.year = release_year(item) or candidate.year
    candidate.rating = float(item.get("vote_average") or 0.0)
    candidate.vote_count = int(item.get("vote_count") or 0)
    candidate.poster_path = candidate.poster_path or (item.get("poster_path") or "")
    candidate.overview = candidate.overview or (item.get("overview") or "")
    candidate.language = candidate.language or str(item.get("original_language") or "").lower()
    candidate.described = True


def describe_library_titles(
    tmdb: TmdbClient,
    candidates: list[Candidate],
    library_index: dict[MediaType, dict[int, int]],
    *,
    excluded_genres: set[str],
    dropped: list[tuple[Candidate, str]],
) -> list[Candidate]:
    """Describe from TMDB the library's titles that only a source without TMDB's data named (Trakt).

    Only titles a library holds are looked up, from the cached details read: they are the ones that can reach a
    row. One TMDB cannot describe loses the other source's genre words, and is left out when the person excludes
    any genre: an exclusion is often a parent's, so "we couldn't check" is not a reason to show the title.

    Args:
        tmdb: The TMDB client.
        candidates: The gathered pool; its candidates are updated in place.
        library_index: media_type -> {tmdb_id -> ratingKey}.
        excluded_genres: The person's genre exclusions.
        dropped: Out-list for the run trace, as ``filter_candidates`` fills it.

    Returns:
        ``candidates`` without the ones left out.
    """
    guard = LookupGuard()
    described: list[Candidate] = []
    unchecked: set[int] = set()

    def lookup(candidate: Candidate) -> tuple[dict, dict[int, str]] | None:
        item = tmdb.list_item(candidate.tmdb_id, candidate.media_type)
        return (item, tmdb.genre_names(candidate.media_type)) if item else None

    for candidate in candidates:
        if candidate.described or candidate.tmdb_id not in library_index.get(candidate.media_type, {}):
            continue
        got = guard.call(candidate.title, partial(lookup, candidate))
        found = got[0] if got else None
        if found:
            _describe(candidate, *found)
            described.append(candidate)
            continue
        candidate.genres = []
        if excluded_genres:
            unchecked.add(id(candidate))
            dropped.append((candidate, "excluded_genre"))
    if guard.failures:
        logger.warning("TMDB could not describe {} title(s) another source found ({})", guard.failures, guard.reason)
    # Their genre reason was worked out from the other source's words, so work it out again.
    mark_shared_genres(tmdb, described, tmdb.genre_names)
    return [c for c in candidates if id(c) not in unchecked]


class _Pool:
    """The titles gathered so far, one per (tmdb_id, media_type), and the genre lists they are named from."""

    def __init__(self, tmdb: TmdbClient) -> None:
        self.tmdb = tmdb
        self.candidates: dict[tuple[int, MediaType], Candidate] = {}
        # The best MEASURED affinity per title. Kept separately from `Candidate.affinity` because the
        # field's default (1.0) is "no ranking information", which is indistinguishable from a source
        # claiming a perfect match — so a title that tmdb_discover also found would otherwise have its
        # measured position overwritten by that neutral default and sail back to the top of the row.
        self.measured: dict[tuple[int, MediaType], float] = {}
        self._genre_maps: dict[MediaType, dict[int, str]] = {}
        self.genre_errors: dict[MediaType, str] = {}

    def genres_for(self, media_type: MediaType) -> dict[int, str]:
        if media_type not in self._genre_maps:
            try:
                self._genre_maps[media_type] = self.tmdb.genre_names(media_type)
            except Exception as e:
                self.genre_errors[media_type] = f"no {media_type.value} genre list ({type(e).__name__})"
                self._genre_maps[media_type] = {}
                logger.warning("candidates: {}; left those titles out tonight", self.genre_errors[media_type])
        return self._genre_maps[media_type]

    def named(self, guard: _SourceGuard, media_type: MediaType) -> bool:
        """Whether this type's titles can be taken. Genre NAMES are what a person's excluded genres are checked
        against, so without the list a title would slip past one: that type sits the night out."""
        self.genres_for(media_type)
        if media_type in self.genre_errors:
            guard.unnamed[media_type] = self.genre_errors[media_type]
        return media_type not in self.genre_errors

    def add(self, item: dict, media_type: MediaType, source: str, affinity: float | None = None) -> Candidate:
        """Merge a TMDB list item into the pool."""
        key = (item["id"], media_type)
        if key not in self.candidates:
            title = item.get("title") or item.get("name") or ""
            self.candidates[key] = Candidate(tmdb_id=item["id"], title=title, media_type=media_type, described=False)
        candidate = self.candidates[key]
        if not candidate.described:
            _describe(candidate, item, self.genres_for(media_type))
        # A list item can lack artwork, a synopsis or a language that another source's item for the title has.
        candidate.poster_path = candidate.poster_path or (item.get("poster_path") or "")
        candidate.overview = candidate.overview or (item.get("overview") or "")
        candidate.language = candidate.language or str(item.get("original_language") or "").lower()
        # A title two sources both found belongs to both — it competes in each one's share, and
        # keeps the STRONGEST claim any of them made for it. A source with nothing to claim
        # (`affinity is None`) adds itself to `sources` but never touches the score.
        candidate.sources.add(source)
        if affinity is not None:
            self.measured[key] = max(self.measured.get(key, 0.0), affinity)
            candidate.affinity = self.measured[key]
        return candidate

    def merge(
        self,
        tmdb_id: int,
        title: str,
        media_type: MediaType,
        year: int | None,
        genres: list[str] | None,
        source: str,
        affinity: float | None = None,
    ) -> Candidate:
        """Merge a candidate described by explicit fields (non-TMDB sources) into the pool."""
        key = (tmdb_id, media_type)
        if key not in self.candidates:
            self.candidates[key] = Candidate(
                tmdb_id=tmdb_id,
                title=title,
                media_type=media_type,
                year=year,
                genres=list(genres or []),
                described=False,
            )
        candidate = self.candidates[key]
        candidate.sources.add(source)
        if affinity is not None:
            self.measured[key] = max(self.measured.get(key, 0.0), affinity)
            candidate.affinity = self.measured[key]
        return candidate


class _QueryLog:
    """What each source asked and what came back, for the run trace.

    Lets the operator follow a TMDB/Trakt query the same way they can an AI web search. Each returned title carries
    its tmdb_id so the disposition pass (in row_pools._rank_pool) can mark it kept/dropped precisely, not by fuzzy
    title match.
    """

    def __init__(self) -> None:
        self.queries: dict[str, list[dict]] = {}  # per source, a bounded sample
        # How many searches each source ACTUALLY ran, per media — counted before the sample cap.
        # Without it the trace reported the size of its own display sample as the number of searches, so
        # a run that queried 30 seeds could show "searched 12" and look like a much narrower run than it
        # was. A trace that misstates the engine is worse than no trace.
        self.searched: dict[tuple[str, str], int] = {}

    def record(self, source: str, label: str, media: str, returned: list[tuple[int, str]]) -> None:
        self.searched[(source, media)] = self.searched.get((source, media), 0) + 1
        rows = self.queries.setdefault(source, [])
        if len(rows) >= _TRACE_SEEDS_SAMPLE:
            return
        rows.append(
            {
                "seed": label,
                "media": media,
                "returned": [{"tmdb_id": tid, "title": title} for tid, title in returned[:_TRACE_RETURNS_SAMPLE]],
                "total": len(returned),
            }
        )


def _returned(item: dict) -> tuple[int, str]:
    """A TMDB list item as the query log lists it."""
    return int(item.get("id") or 0), item.get("title") or item.get("name") or ""


# The sources below each ask one title at a time behind `guard`: a failure loses that title, not the titles after
# it. What no single lookup explains is raised, and `gather_candidates` records the source as failed.


def _gather_similar(pool: _Pool, log: _QueryLog, seeds: list[Seed], guard: _SourceGuard) -> None:
    for seed in seeds:
        if not pool.named(guard, seed.media_type):
            continue
        got = guard.call(seed.title, partial(pool.tmdb.suggestions, seed.tmdb_id, seed.media_type))
        if got is None:
            continue
        seed_genres = _seed_genre_ids(pool.tmdb, seed)
        returned: list[tuple[int, str]] = []
        for item, affinity in got[0]:
            coherence = genre_coherence(seed_genres, item.get("genre_ids") or [])
            pool.add(item, seed.media_type, "tmdb_similar", affinity * coherence).seeds.append(seed)
            returned.append(_returned(item))
        log.record("tmdb_similar", seed.title, seed.media_type.value, returned)


def _gather_discover(pool: _Pool, log: _QueryLog, seeds: list[Seed], stats: GatherStats, guard: _SourceGuard) -> None:
    def widen(media_type: MediaType) -> tuple[list[str], list[dict]]:
        genre_ids = _dominant_genre_ids(pool.tmdb, seeds, media_type)
        gmap = pool.genres_for(media_type)
        return [gmap[g] for g in genre_ids if g in gmap], pool.tmdb.discover(media_type, genre_ids)

    discover_genres: dict[str, list[str]] = {}
    for media_type in {s.media_type for s in seeds}:
        if not pool.named(guard, media_type):
            continue
        got = guard.call(f"{media_type.value} discover", partial(widen, media_type))
        if got is None:
            continue
        genre_names, items = got[0]
        discover_genres[media_type.value] = genre_names
        returned = []
        for item in items:
            # No seed provenance — this is "in genres you like", not "because you watched X".
            pool.add(item, media_type, "tmdb_discover")
            returned.append(_returned(item))
        # Record the returns so the trace can expand this source title-by-title like the others.
        # The "seed" here is the genre set it widened into, not a watched title.
        log.record("tmdb_discover", " · ".join(genre_names) or "your genres", media_type.value, returned)
    stats.trace["discover_genres"] = discover_genres  # the top genres discover widened into, per type


def _gather_trakt(pool: _Pool, log: _QueryLog, seeds: list[Seed], trakt: TraktClient, guard: _SourceGuard) -> None:
    for seed in seeds:
        if not pool.named(guard, seed.media_type):
            continue
        got = guard.call(seed.title, partial(trakt.related, seed.tmdb_id, seed.media_type))
        if got is None:
            continue
        returned = []
        for item in got[0]:
            # Related-to-a-seed, so keep the provenance (a real "because you watched X").
            cand = pool.merge(
                item["tmdb_id"], item["title"], seed.media_type, item.get("year"), item.get("genres"), "trakt"
            )
            cand.seeds.append(seed)
            returned.append((int(item["tmdb_id"]), item["title"]))
        log.record("trakt", seed.title, seed.media_type.value, returned)


def _gather_library_similar(
    pool: _Pool, log: _QueryLog, seeds: list[Seed], library: LibrarySimilar, guard: _SourceGuard
) -> None:
    facts: list[tuple[Seed, TitleRow]] = []
    for seed in seeds:
        if not pool.named(guard, seed.media_type):
            continue
        # From any library: what a title is about does not depend on which of them this row uses.
        got = guard.call(seed.title, partial(ai_similar.title_facts, library.similar.table, pool.tmdb, seed))
        if got:
            facts.append((seed, got[0]))
    library.similar.prepare([row for _, row in facts])
    matches: list[tuple[Seed, list[TitleRow]]] = []
    unanswered = 0
    for seed, row in facts:
        near = library.similar.nearest(
            row, media=seed.media_type, section_keys=library.section_keys, limit=_LIBRARY_MATCHES
        )
        if near is None:
            unanswered += 1
        else:
            matches.append((seed, near))
    if unanswered and not matches:
        raise _NotReady("Similar titles in your library isn't ready. Check Settings, Defaults, Where picks come from.")

    wanted = {(row.tmdb_id, row.media): row for _, near in matches for row in near}

    def lookup(row: TitleRow) -> dict | None:
        got = guard.call(row.title, partial(pool.tmdb.list_item, row.tmdb_id, row.media))
        return got[0] if got else None

    with ThreadPoolExecutor(max_workers=_LIBRARY_LOOKUP_WORKERS, thread_name_prefix="library-similar") as threads:
        items = dict(zip(wanted, map_in_context(threads, lookup, list(wanted.values())), strict=True))

    for seed, near in matches:
        seed_genres = _seed_genre_ids(pool.tmdb, seed)
        returned: list[tuple[int, str]] = []
        for position, row in enumerate(near):
            strength = 1.0 - 0.5 * position / max(len(near) - 1, 1)
            item = items[(row.tmdb_id, row.media)]
            if item:
                strength *= genre_coherence(seed_genres, item.get("genre_ids") or [])
                candidate = pool.add(item, seed.media_type, LIBRARY_SIMILAR, strength)
            else:
                candidate = pool.merge(
                    row.tmdb_id,
                    row.title,
                    seed.media_type,
                    row.year,
                    [genre for genre in row.genres.split("\n") if genre],
                    LIBRARY_SIMILAR,
                    strength,
                )
            candidate.seeds.append(seed)
            candidate.match_strengths[(seed.tmdb_id, seed.media_type)] = strength
            returned.append((row.tmdb_id, row.title))
        log.record(LIBRARY_SIMILAR, seed.title, seed.media_type.value, returned)


def _gather_ai_similar(
    pool: _Pool,
    log: _QueryLog,
    seeds: list[Seed],
    lists: ai_similar.SimilarLists,
    stats: GatherStats,
    guard: _SourceGuard,
) -> None:
    for seed in seeds:
        if not pool.named(guard, seed.media_type):
            continue
        entries = lists.for_title(seed)
        returned = []
        for entry in entries:
            cand = pool.merge(
                entry["tmdb_id"], entry["title"], seed.media_type, entry.get("year"), None, ai_similar.SOURCE
            )
            cand.seeds.append(seed)
            returned.append((int(entry["tmdb_id"]), entry["title"]))
        if entries:
            log.record(ai_similar.SOURCE, seed.title, seed.media_type.value, returned)


def _gather_just_finished(
    pool: _Pool,
    log: _QueryLog,
    seeds: list[Seed],
    finished: Callable[[Seed], list[dict]],
    guard: _SourceGuard,
) -> None:
    for seed in seeds[:1]:
        returned = []
        for entry in finished(seed):
            media = MediaType(entry["media"])
            if not pool.named(guard, media):
                continue
            cand = pool.merge(entry["tmdb_id"], entry["title"], media, entry.get("year"), None, just_finished.SOURCE)
            cand.seeds.append(seed)
            cand.reason = entry["reason"]
            returned.append((int(entry["tmdb_id"]), entry["title"]))
        log.record(just_finished.SOURCE, seed.title, seed.media_type.value, returned)


def _gather_web(
    pool: _Pool,
    seeds: list[Seed],
    stats: GatherStats,
    propose: Callable[[], list[dict]],
    guard: _SourceGuard,
) -> str:
    """Resolve the web search's proposals to TMDB titles and pool them.

    ``propose`` is `web_recommendations` bound to this gather. A proposal is resolved to the TMDB title of that name
    (`title_match.best_match`) and later library-verified, so a hallucinated title resolves to nothing rather than
    to whatever TMDB's search returned for its words.

    Returns:
        What to say about the source before what its lookups lost; empty when there is nothing.
    """
    resolved: list[str] = []
    unresolved: list[str] = []
    # Each resolved proposal WITH its tmdb_id + media, so the disposition pass can mark whether it
    # made this library's shortlist (kept) or fell out (already watched / not in library / lost the
    # ranking cut) — the same fate every TMDB/Trakt return carries. `resolved`/`unresolved` stay as
    # bare labels for the "hallucinated, no match" strike-through; this is the richer join key.
    proposals: list[dict] = []
    for rec in propose():
        media_type = MediaType.SHOW if rec.get("media") == "show" else MediaType.MOVIE
        if not pool.named(guard, media_type):
            continue
        got = guard.call(rec["title"], partial(pool.tmdb.search_all, rec["title"], media_type))
        if got is None:
            continue
        # TMDB answers almost any words with something, so a result is only taken when it is that title.
        found = best_match(got[0], rec["title"], rec.get("year"))
        if found is None:
            unresolved.append(_rec_label(rec))  # no TMDB title by that name and year
            continue
        if credit_seeds := rec.get("for"):
            _add_credited(pool, found, media_type, credit_seeds)
        else:
            pool.add(found, media_type, "llm_web")
        resolved.append(_rec_label(rec))
        proposals.append({"title": _rec_label(rec), "tmdb_id": int(found["id"]), "media": media_type.value})
    web_trace = stats.trace.setdefault("web", {})
    web_trace["resolved"] = resolved
    web_trace["unresolved"] = unresolved
    web_trace["proposals"] = proposals
    if "ai_error" not in web_trace:
        return ""
    return f"the AI did not answer ({web_trace['ai_error']}), so the search's own titles were used"


def _add_credited(pool: _Pool, found: dict, media_type: MediaType, credit_seeds: list[Seed]) -> None:
    """Pool a web title under the watches it is credited to (#152)."""
    # The coherence only prices a title no other source scored: one tmdb_similar already
    # measured keeps that score, or the same similarity would be counted twice. Discover and
    # Trakt claim no affinity, so a title they also found is priced as the web's alone.
    key = (found["id"], media_type)
    existing = pool.candidates.get(key)
    coherence = None
    if key not in pool.measured:
        lead = max(credit_seeds, key=lambda s: s.weight)
        coherence = genre_coherence(_seed_genre_ids(pool.tmdb, lead), found.get("genre_ids") or [])
    first_web_touch = existing is None or "llm_web" not in existing.sources
    before = pool.measured.get(key)
    web_title = pool.add(found, media_type, "llm_web", coherence)
    if first_web_touch:
        web_title.pre_web_affinity = before
    known = {(s.tmdb_id, s.media_type) for s in web_title.seeds}
    for seed in credit_seeds:
        if (seed.tmdb_id, seed.media_type) not in known:
            web_title.seeds.append(seed)
            web_title.web_seeds.append(seed)
            known.add((seed.tmdb_id, seed.media_type))


def _gather_season(
    pool: _Pool,
    log: _QueryLog,
    seeds: list[Seed],
    season_items: dict[MediaType, list[dict]],
    source: str,
) -> tuple[bool, str]:
    """Pool a season's (or theme's) titles.

    Returns:
        Whether there were any to offer, and why a media type had to be left out (empty when none was).
    """
    offered, skipped = False, ""
    for media_type, items in season_items.items():
        if not items:
            continue
        # Counted once it has titles to offer: a season with nothing here is no working source, so with
        # every other source down the pool fails loudly instead of passing as a quiet empty.
        offered = True
        pool.genres_for(media_type)
        if media_type in pool.genre_errors:  # see `_Pool.named`
            skipped = pool.genre_errors[media_type]
            continue
        # No seed: these are in the pool because of the calendar, not because of a watch. What makes
        # them PERSONAL is this weight — how far each title stays inside the genres this person
        # watches most, the same 0.5..1.0 `genre_coherence` tmdb_similar already applies per seed.
        # Ranked on rating alone, two people's 15-film Christmas rows overlapped 48% on a real
        # server; with this weight, 13%.
        try:
            theirs = set(_dominant_genre_ids(pool.tmdb, seeds, media_type))
        except Exception as e:
            # A failed lookup costs the weight, never the titles: unweighted is still the season.
            logger.debug("season source: could not read seed genres ({})", type(e).__name__)
            theirs = set()
        returned = []
        for item in items:
            # Only a title the season alone found takes this weight. One a seeded source already
            # measured keeps that measurement: raising it to the genre fit and then multiplying by
            # its seed put a kids' animation watcher's weak match for a cannibal horror at the top
            # of their Halloween row, measured on a real server.
            already = (item["id"], media_type) in pool.measured
            fit = None if already else genre_coherence(theirs, item.get("genre_ids") or [])
            pool.add(item, media_type, source, fit)
            returned.append(_returned(item))
        log.record(source, f"the {source}'s titles in your libraries", media_type.value, returned)
    return offered, skipped


def gather_candidates(
    tmdb: TmdbClient,
    seeds: list[Seed],
    *,
    sources: list[str] | None = None,
    curator: Curator | None = None,
    profile: UserProfile | None = None,
    trakt: TraktClient | None = None,
    search: WebSearchProvider | None = None,
    search_breaker: Breaker | None = None,
    web: WebSearchRequest | None = None,
    stats: GatherStats | None = None,
    season_items: dict[MediaType, list[dict]] | None = None,
    season_source: str = "season",
    similar: ai_similar.SimilarLists | None = None,
    finished: Callable[[Seed], list[dict]] | None = None,
    library: LibrarySimilar | None = None,
) -> list[Candidate]:
    """Pool candidates from every enabled source, deduped by (tmdb_id, media_type).

    ``season_items`` is a seasonal row's season, as the TMDB list items the server's libraries hold
    (`seasons.SeasonTitles.in_library`). When given, they join the pool as the ``season`` source whatever
    ``sources`` says — they are what the row is made of. ``season_source`` names that source: an AI row's
    theme (#138) is read the same way and reports as ``theme``.

    ``curator``/``profile`` are only needed by the ``llm_web`` source and ``trakt`` by the Trakt
    source; the TMDB sources ignore them. ``similar`` is the AI matches' saved and new lists, and
    ``finished`` the whole of the ``just_finished`` source (`just_finished.gather`), which runs on its own.
    ``library`` is what ``library_similar`` searches; None when the owner switched it off.
    ``search`` is the ``llm_web`` source's external-search backend
    (Exa, SearXNG or Keenable) — None when none is configured. ``search_breaker`` is the run's, so a backend
    that stopped answering is not asked again; None gives this call its own.
    ``web`` is what the row asks of that source (:class:`WebSearchRequest`); None sends the defaults.

    Pass a ``stats`` (a :class:`GatherStats`) to have the AI token spend of the ``llm_web`` source
    (and Exa searches) accumulated into it, for per-run AI accounting.
    """
    enabled = set(sources) if sources else set(DEFAULT_SOURCES)
    web = web or WebSearchRequest()
    stats = stats if stats is not None else GatherStats()
    pool = _Pool(tmdb)
    log = _QueryLog()

    # Each enabled source that can run, in the order it adds to the pool: the web and season sources price a title
    # by what was measured before them. Each returns what to say about itself ahead of what its lookups lost.
    gatherers: dict[str, Callable[[_SourceGuard], str | None]] = {}
    if "tmdb_similar" in enabled:
        gatherers["tmdb_similar"] = partial(_gather_similar, pool, log, seeds)
    if "tmdb_discover" in enabled:
        gatherers["tmdb_discover"] = partial(_gather_discover, pool, log, seeds, stats)
    if "trakt" in enabled and trakt is not None:
        gatherers["trakt"] = partial(_gather_trakt, pool, log, seeds, trakt)
    if LIBRARY_SIMILAR in enabled and library is not None:
        gatherers[LIBRARY_SIMILAR] = partial(_gather_library_similar, pool, log, seeds, library)
    # Whether this source can run is `_web_search_capable`'s question ALONE — also requiring
    # a real (non-Null) curator would quietly outrank it and make that function's Exa branch dead
    # code. Exa returns extracted titles, so Exa with no AI provider is a complete setup.
    if (
        "llm_web" in enabled
        and curator is not None
        and profile is not None
        and _web_search_capable(curator, search, web.mode)
    ):
        propose = partial(
            web_recommendations, curator, search, web, profile, seeds, LLM_WEB_K, stats, breaker=search_breaker
        )
        gatherers["llm_web"] = partial(_gather_web, pool, seeds, stats, propose)
    if ai_similar.SOURCE in enabled and similar is not None:
        gatherers[ai_similar.SOURCE] = partial(_gather_ai_similar, pool, log, seeds, similar, stats)
    if just_finished.SOURCE in enabled and finished is not None:
        # It reads the AI matches itself, to take them in turns with its other parts.
        gatherers = {just_finished.SOURCE: partial(_gather_just_finished, pool, log, seeds, finished)}

    attempted: set[str] = set(gatherers)
    failures: dict[str, str] = {}  # source -> why it failed; named in the raise when ALL of them do
    notes: dict[str, str] = {}  # source -> what it lost while still working
    # An enabled source that could not run for want of setup. Not in `attempted`: it is no failure, but the run
    # has to say why it added nothing.
    unavailable: dict[str, str] = {}
    for source, gather in gatherers.items():
        guard = _SourceGuard()
        # Isolated per source: one source's outage must not kill the user's run and discard the pools
        # the other sources gathered.
        try:
            said = gather(guard)
        except _NotReady as e:
            attempted.discard(source)
            unavailable[source] = str(e)
            logger.info("{}: {}", source, e)
            continue
        except Exception as e:
            failures[source] = describe_error(e)
            logger.warning("{} source failed ({}); continuing with the other sources", source, type(e).__name__)
            continue
        # A source failed only when nothing it asked for worked.
        lost = guard.note()
        if guard.got_nothing:
            failures[source] = describe_error(guard.error) if guard.error else lost
        elif lost:
            notes[source] = lost
        if lost:
            logger.warning("{}: {}; continuing", source, lost)
        if said:
            notes[source] = "; ".join(filter(None, [said, notes.get(source)]))

    if similar is not None:
        stats.add_tokens(ai_similar.SOURCE, similar.tokens, similar.output_tokens)

    if season_items is not None:
        offered, season_skipped = _gather_season(pool, log, seeds, season_items, season_source)
        if offered:
            attempted.add(season_source)
        if season_skipped and not any(season_source in c.sources for c in pool.candidates.values()):
            failures[season_source] = season_skipped

    if LIBRARY_SIMILAR in enabled and library is None:
        unavailable[LIBRARY_SIMILAR] = "Similar titles in your library is switched off in Settings."
    if "trakt" in enabled and trakt is None:
        unavailable["trakt"] = "Trakt is not set up. Add its API key in Connections."
    if ai_similar.SOURCE in enabled and similar is None:
        unavailable[ai_similar.SOURCE] = "AI names similar titles needs an AI provider. Add one in Connections."
    if "llm_web" in enabled and "llm_web" not in attempted:
        unavailable["llm_web"] = "AI web search is not set up. Check its search and AI provider in Connections."
    # A season's titles are a source of their own, so a seasonal row is not left without one.
    if season_items is None and not attempted:
        stats.nothing_to_ask = " ".join(unavailable.values())

    # One source down is a degradation the other sources absorb. EVERY source down is not: we know
    # nothing about this person tonight, and returning an empty pool would report a cheerful "ok"
    # while quietly leaving yesterday's row in place. Fail loudly instead — the caller isolates it
    # to this one user, and the run report names them.
    if attempted and set(failures) == attempted and not pool.candidates:
        detail = "; ".join(f"{source}: {why}" for source, why in sorted(failures.items()))
        raise NoWorkingSource(f"every candidate source failed, so no candidates were gathered ({detail})", failures)

    # Per-source contribution, so a run's log shows WHERE candidates came from — e.g.
    # "candidates · tmdb_similar 142, trakt 63, tmdb_discover 40 → 187 unique". A title found by two
    # sources counts under each (its .sources set), so the parts sum to more than the unique total.
    by_source = Counter(source for cand in pool.candidates.values() for source in cand.sources)
    breakdown = ", ".join(f"{source} {count}" for source, count in by_source.most_common())
    logger.debug("candidates · {} → {} unique from {} seeds", breakdown or "none", len(pool.candidates), len(seeds))
    # A per-source line for the run trace: every source we tried, whether it worked, and how many
    # pooled candidates it contributed (a title several sources found counts under each).
    stats.trace["sources"] = [
        {
            "source": source,
            "status": "failed" if source in failures else "unavailable" if source in unavailable else "ok",
            "contributed": by_source.get(source, 0),
            "detail": failures.get(source) or unavailable.get(source) or notes.get(source, ""),
            # Per-seed "searched for X → got these back" sample; only the seeded TMDB/Trakt sources
            # have one (discover queries by genre, llm_web records its own queries under `web`).
            "queries": log.queries.get(source, []),
            # The REAL number of searches this source ran, per media — `queries` above is a capped
            # display sample, so the UI must not count it and call that the answer.
            "searched": {media: n for (src, media), n in log.searched.items() if src == source},
        }
        for source in sorted(attempted | unavailable.keys())
    ]
    mark_shared_genres(tmdb, list(pool.candidates.values()), pool.genres_for)
    stats.unnamed_media = set(pool.genre_errors)
    return discount_web_only(list(pool.candidates.values()))


def _dominant_genre_ids(tmdb: TmdbClient, seeds: list[Seed], media_type: MediaType) -> list[int]:
    """The genres this person's seeds skew toward, weighted by each seed's recency.

    Raises:
        Exception: the last lookup's error, when not one seed's genres could be read.
    """
    counts: Counter[int] = Counter()
    guard = LookupGuard()
    for seed in seeds:
        if seed.media_type is not media_type:
            continue
        got = guard.call(seed.title, partial(tmdb.genre_ids_for, seed.tmdb_id, seed.media_type))
        for gid in got[0] if got else []:
            counts[gid] += seed.weight
    if guard.error and not guard.succeeded:
        raise guard.error
    return [gid for gid, _ in counts.most_common(_DISCOVER_TOP_GENRES)]


def filter_candidates(
    candidates: list[Candidate],
    library_index: dict[MediaType, dict[int, int]],
    *,
    watched_tmdb_ids: set[tuple[int, MediaType]],
    excluded_genres: set[str],
    dropped: list[tuple[Candidate, str]] | None = None,
) -> list[Candidate]:
    """Intersect with the library and drop watched/excluded titles.

    Titles are identified by (tmdb_id, media_type), never by id alone: TMDB ids are unique only
    WITHIN a namespace, so movie 550 and TV 550 are different titles. Keying on the bare id makes
    watching a film silently blacklist the show that happens to share its number.

    Args:
        candidates: The pooled TMDB candidates.
        library_index: media_type -> {tmdb_id -> ratingKey} built once per run.
        watched_tmdb_ids: (tmdb_id, media_type) this user has already watched.
        excluded_genres: Per-user genre exclusions (case-insensitive).
        dropped: Optional out-list; each dropped candidate is appended as ``(candidate, reason)`` for
            the run trace. Purely observational — it never changes which candidates are kept.
    """
    excluded = {g.lower() for g in excluded_genres}
    kept = []
    for c in candidates:
        rating_key = library_index.get(c.media_type, {}).get(c.tmdb_id)
        if rating_key is None:
            if dropped is not None:
                dropped.append((c, "not_in_your_libraries"))
            continue
        if c.key in watched_tmdb_ids:
            if dropped is not None:
                dropped.append((c, "already_watched"))
            continue
        if excluded and any(g.lower() in excluded for g in c.genres):
            if dropped is not None:
                dropped.append((c, "excluded_genre"))
            continue
        c.rating_key = rating_key
        kept.append(c)
    return kept
