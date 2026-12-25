"""Which of a person's watches a row reads, and which titles count as watched, started or worth rewatching."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from loguru import logger

from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    MediaType,
    RowSpec,
    Seed,
    WatchedItem,
)


def sections_of(ctx: EngineContext) -> dict[int, str]:
    """ratingKey -> section key, inverted from the per-section tmdb->ratingKey index the run already holds.

    One ratingKey per TMDB id per library, so it misses a second copy; `_section_of` asks the watch first.
    """
    return {
        rating_key: section_key for section_key, index in ctx.section_index.items() for rating_key in index.values()
    }


def _section_of(watch: WatchedItem, by_rating_key: Mapping[int, str]) -> str:
    """The key of the library a watch lives in, or "" when neither it nor the index says."""
    return watch.section_key or by_rating_key.get(watch.rating_key or -1, "")


def history_for_row(ctx: EngineContext, history: list[WatchedItem], spec: RowSpec) -> list[WatchedItem]:
    """`history_in_libraries` with the run's ratingKey index."""
    return history_in_libraries(history, spec, sections_of(ctx) if spec.library_keys else {})


def history_in_libraries(
    history: list[WatchedItem], spec: RowSpec, by_rating_key: Mapping[int, str]
) -> list[WatchedItem]:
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
    wanted = {str(k) for k in spec.library_keys}
    in_library = [w for w in by_media if _section_of(w, by_rating_key) in wanted]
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


def started_shows(watched_shows: Mapping[int, tuple[int, int | None]]) -> set[tuple[int, MediaType]]:
    """Shows this person has watched ANY episode of — what an "unstarted only" row must exclude.

    Deliberately not ``watched_titles``: that one asks "have they finished it", so a show they are
    three episodes into passes. Here a single viewed episode disqualifies it.
    """
    return {(tid, MediaType.SHOW) for tid, (viewed, _total) in watched_shows.items() if viewed and viewed > 0}


def library_resolvers(ctx: EngineContext) -> tuple[Callable[[WatchedItem], str], Callable[[Seed], str]]:
    """Two lookups mapping a watch / a seed to the display NAME of the Plex library it lives in.

    Both are built from data the run already holds — no extra Plex reads. A server can have several
    movie or TV libraries with custom names, so the trace groups by real library, not media type
    alone (a "Movies" and a "4K Movies" library must not collapse into one). Returns ``("", "")``
    resolvers for anything unknown, which the UI falls back to a media-type label for.
    """
    section_titles = {str(s.key): getattr(s, "title", "") or "" for s in ctx.delivery_sections}
    rating_key_to_section = sections_of(ctx)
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
        return section_titles.get(_section_of(item, rating_key_to_section), "")

    def library_of_seed(s: Seed) -> str:
        return section_titles.get(seed_sections.get((s.tmdb_id, s.media_type), ""), "")

    return library_of_watch, library_of_seed
