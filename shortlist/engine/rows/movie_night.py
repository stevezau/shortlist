"""A movie night: films every chosen person can watch and none of them has seen, ranked so that one person's
taste never decides the row.

The server's preview and a run both call :func:`eligible`, so what the owner is shown is what gets built. Nothing
here writes to Plex, and nothing it returns says who watched what.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

from loguru import logger

from shortlist.engine.context import EngineContext
from shortlist.engine.models import Candidate, MediaType, RowSpec, UserProfile, UserRunReport, UserType, is_blocked
from shortlist.engine.picking import ai_similar, ranking
from shortlist.engine.rows.pools import RowPolicy, rating_key_resolver
from shortlist.engine.rows.targets import target_sections
from shortlist.engine.threads import map_in_context

#: Sources a movie night never uses: both send titles a person watched to the AI provider. ``library_similar``
#: compares them on this server, so it stays.
_NEVER_SOURCES = frozenset({"llm_web", ai_similar.SOURCE})
#: With fewer titles than this from the pools, the library's best rated are considered too.
_TOP_UP_BELOW = 100
_TOP_UP = 200
#: A title in a person's pool scores from here to 1; one only their genres speak for, from 0 to here.
_POOL_FLOOR = 0.5

NOBODY_HAS_SEEN = "Nobody here has seen it"


@dataclass(frozen=True)
class NightTitle:
    """One film that passed for everyone. ``lowest`` is the score of the person who would like it least."""

    tmdb_id: int
    title: str
    year: int | None
    minutes: int | None
    #: Library key -> ratingKey, only for copies every chosen person can see.
    copies: dict[str, int]
    lowest: float
    mean: float


@dataclass
class Night:
    """``titles`` are best first. ``unreadable`` names the people whose history or visibility could not be read;
    when it is not empty there are no titles, because nothing can be promised for them."""

    titles: list[NightTitle] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)


@dataclass
class _Person:
    policy: RowPolicy
    candidates: list[Candidate]
    #: tmdb_id -> pool score scaled to 0..1.
    scores: dict[int, float]
    #: Genre (casefolded) -> how often they watch it, against their most watched.
    genres: dict[str, float]


def night_sources(ctx: EngineContext, spec: RowSpec) -> list[str]:
    """The row's candidate sources without the ones that would tell an AI what a person watched."""
    sources = spec.candidate_sources or ctx.config.candidate_sources
    return [source for source in sources if source not in _NEVER_SOURCES] or ["tmdb_similar"]


def _read_person(
    ctx: EngineContext,
    spec: RowSpec,
    person: UserProfile,
    *,
    resolve: Callable,
    library_index: dict[MediaType, dict[int, int]],
) -> _Person | None:
    """What one person has watched and what their taste brings up, or None when their history can't be read."""
    try:
        if not person.history:
            person.take_history(ctx.history_source.fetch(person))
    except Exception as e:
        logger.warning("movie night: could not read a person's history ({})", type(e).__name__)
        return None
    if person.history_read_failed:
        return None
    policy = RowPolicy(
        ctx=ctx,
        user=person,
        cfg=ctx.config,
        specs=[spec],
        library_index=library_index,
        report=UserRunReport(username=person.username, slug=person.slug),
        resolve=resolve,
    )
    policy.load_watched_breakdown()
    policy.mark_finished_titles()
    pool = policy.pools_for(spec)
    candidates = [c for c in (pool[2] if pool else []) if c.media_type is MediaType.MOVIE]
    raw = {c.tmdb_id: ranking.score(c) for c in candidates}
    best = max(raw.values(), default=0.0) or 1.0
    return _Person(policy, candidates, {key: value / best for key, value in raw.items()}, {})


def eligible(
    ctx: EngineContext,
    spec: RowSpec,
    people: Sequence[UserProfile],
    *,
    seed_index: dict[int, int],
    library_index: dict[MediaType, dict[int, int]],
) -> Night:
    """The films that pass for every one of ``people``, ranked.

    A film passes when it is in one of the row's libraries, every person can see it, none of them has watched or
    started it, and none has blocked it or excludes one of its genres.
    """
    spec = replace(spec, watched_pct=0.0, candidate_sources=night_sources(ctx, spec))
    night = Night()
    resolve = rating_key_resolver(seed_index)

    def read(person: UserProfile) -> _Person | None:
        return _read_person(ctx, spec, person, resolve=resolve, library_index=library_index)

    # Side by side: one person's history and pool take 10 seconds or more on a busy Plex, and the owner is waiting.
    if ctx.concurrency > 1 and len(people) > 1:
        with ThreadPoolExecutor(max_workers=min(ctx.concurrency, len(people))) as pool:
            found = map_in_context(pool, read, people)
    else:
        found = [read(person) for person in people]
    night.unreadable = [person.display_name for person, state in zip(people, found, strict=True) if state is None]
    if night.unreadable:
        return night

    states = [state for state in found if state is not None]
    watched: set[tuple[int, MediaType]] = set()
    blocked: set = set(ctx.config.blocked_shared_seeds)
    excluded_genres: set[str] = set()
    pooled: dict[int, Candidate] = {}
    for state in states:
        person = state.policy.user
        watched |= state.policy.zero_pct_exclusions()
        blocked |= person.blocked_seeds
        excluded_genres |= {genre.casefold() for genre in person.excluded_genres}
        pooled.update({c.tmdb_id: c for c in state.candidates})

    targets = target_sections(ctx.delivery_sections, spec)
    section_keys = [str(section.key) for section in targets]
    table = ctx.library_table
    ids = list(pooled)
    if table is not None and len(ids) < _TOP_UP_BELOW:
        top = table.search(media=MediaType.MOVIE, section_keys=section_keys, limit=_TOP_UP)
        ids += [row.tmdb_id for row in top if row.tmdb_id not in pooled]
    held = {r.tmdb_id: r for r in table.by_tmdb(MediaType.MOVIE, ids, section_keys)} if table is not None else {}
    for state in states:
        state.genres = _genre_taste(ctx, state.policy, section_keys)

    passing: dict[int, dict[str, int]] = {}
    for tmdb_id in ids:
        row, candidate = held.get(tmdb_id), pooled.get(tmdb_id)
        if (tmdb_id, MediaType.MOVIE) in watched or is_blocked(blocked, tmdb_id, MediaType.MOVIE):
            continue
        if excluded_genres & set(_genres_of(row, candidate)):
            continue
        copies = {
            key: ctx.section_index[key][tmdb_id] for key in section_keys if tmdb_id in ctx.section_index.get(key, {})
        }
        if copies:
            passing[tmdb_id] = copies

    every_key = [key for copies in passing.values() for key in copies.values()]
    for state in states:
        person = state.policy.user
        if person.user_type is UserType.OWNER:
            continue  # the owner sees everything, and Plex is never asked
        seen = state.policy.visible(every_key)
        if seen is None or state.policy.visibility_unreadable:
            night.unreadable.append(person.display_name)
            continue
        passing = {
            tmdb_id: kept
            for tmdb_id, copies in passing.items()
            if (kept := {section: key for section, key in copies.items() if key in seen})
        }
    if night.unreadable:
        return night

    for tmdb_id, copies in passing.items():
        row, candidate = held.get(tmdb_id), pooled.get(tmdb_id)
        title = row.title if row is not None else getattr(candidate, "title", "")
        if not title:
            continue
        genres = _genres_of(row, candidate)
        scores = [_score(state, tmdb_id, genres) for state in states]
        night.titles.append(
            NightTitle(
                tmdb_id=tmdb_id,
                title=title,
                year=row.year if row is not None else getattr(candidate, "year", None),
                minutes=row.minutes if row is not None else None,
                copies=copies,
                lowest=min(scores, default=0.0),
                mean=sum(scores) / len(scores) if scores else 0.0,
            )
        )
    night.titles.sort(key=lambda t: (-t.lowest, -t.mean, t.title.casefold()))
    return night


def arrange(night: Night, chosen: Sequence[tuple[int, str]], *, only_chosen: bool) -> list[tuple[NightTitle, str]]:
    """The row's titles and their reasons, best first: the saved list's titles that still pass, in its order,
    then the rest by rank. ``only_chosen`` is for a list made to a mood, which nothing else may join."""
    by_id = {title.tmdb_id: title for title in night.titles}
    listed = [(by_id.pop(tmdb_id), reason or NOBODY_HAS_SEEN) for tmdb_id, reason in chosen if tmdb_id in by_id]
    if only_chosen:
        return listed
    return listed + [(title, NOBODY_HAS_SEEN) for title in night.titles if title.tmdb_id in by_id]


def _genres_of(row, candidate) -> list[str]:
    if row is not None and row.genres:
        return [g.casefold() for g in row.genres.split("\n") if g]
    return [g.casefold() for g in getattr(candidate, "genres", None) or []]


def _genre_taste(ctx: EngineContext, policy: RowPolicy, section_keys: list[str]) -> dict[str, float]:
    if ctx.library_table is None:
        return {}
    counts: Counter[str] = Counter()
    for row in ctx.library_table.by_tmdb(MediaType.MOVIE, list(policy.watched_movies), section_keys):
        counts.update(g.casefold() for g in row.genres.split("\n") if g)
    most = max(counts.values(), default=0)
    return {genre: count / most for genre, count in counts.items()}


def _score(person: _Person, tmdb_id: int, genres: list[str]) -> float:
    if tmdb_id in person.scores:
        return _POOL_FLOOR + (1 - _POOL_FLOOR) * person.scores[tmdb_id]
    if not genres:
        return 0.0
    return _POOL_FLOOR * sum(person.genres.get(genre, 0.0) for genre in genres) / len(genres)


__all__ = ["NOBODY_HAS_SEEN", "Night", "NightTitle", "arrange", "eligible", "night_sources"]
