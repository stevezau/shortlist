"""What the server owner has watched, for titles their server holds only as an Agregarr trailer.

Plex never copies an account's watch state onto a trailer stand-in, so a film the owner watched elsewhere reads
as unwatched there. Plex Discover keeps the account-wide state, and answers for the owner's token alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from loguru import logger

from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.models import MediaType

if TYPE_CHECKING:
    from shortlist.engine.context import EngineContext

_DISCOVER_KIND = {MediaType.MOVIE: "movie", MediaType.SHOW: "show"}


@dataclass(frozen=True)
class DiscoverWatched:
    """The owner's watched trailer-only titles: films watched, and shows with some episodes watched."""

    movies: frozenset[int] = frozenset()
    #: tmdb_id -> (episodes watched, episodes in the show), the same pair a library read gives.
    shows: Mapping[int, tuple[int, int]] = field(default_factory=dict)
    #: How many titles Discover was asked about.
    checked: int = 0
    #: How many of them Discover returned.
    answered: int = 0
    #: How many returned answers named the same type and TMDB id, so their watch state was read.
    matched: int = 0


def read_discover_watched(ctx: EngineContext, sections: list) -> DiscoverWatched:
    """Ask Discover about every title the server holds only as a trailer. Never raises.

    A failed read is an empty answer, today's behaviour, with one warning that names the exception type and
    nothing else: the request URL and the token must not reach a log.
    """
    candidates = _trailer_only_titles(ctx, sections)
    if not candidates:
        return DiscoverWatched()
    try:
        states = ctx.plextv.discover_user_state(list(dict.fromkeys(candidates.values())))
    except Exception as e:
        logger.warning(
            "Discover watch state: read failed ({}), so trailer-only titles read as unwatched", type(e).__name__
        )
        return DiscoverWatched()

    movies: set[int] = set()
    shows: dict[int, tuple[int, int]] = {}
    answered = matched = 0
    for (tmdb_id, kind), hex_key in candidates.items():
        state = states.get(hex_key)
        if state is None:
            continue
        answered += 1
        if state.kind != _DISCOVER_KIND[kind] or tmdb_id not in state.tmdb_ids:
            continue
        matched += 1
        if kind is MediaType.MOVIE and state.view_count > 0:
            movies.add(tmdb_id)
        elif kind is MediaType.SHOW and state.viewed_leaf_count > 0 and state.leaf_count > 0:
            shows[tmdb_id] = (state.viewed_leaf_count, state.leaf_count)
    return DiscoverWatched(
        movies=frozenset(movies), shows=shows, checked=len(candidates), answered=answered, matched=matched
    )


def _trailer_only_titles(ctx: EngineContext, sections: list) -> dict[tuple[int, MediaType], str]:
    """(tmdb_id, type) -> Discover key, for titles every indexed library holds only as a placeholder."""
    candidates: dict[tuple[int, MediaType], str] = {}
    real_copies: set[tuple[int, MediaType]] = set()
    for section in sections:
        index = ctx.section_index.get(str(section.key))
        if not index:
            continue
        kind = section_kind(section)
        # An unknown placeholder answer means no trailers known: every title there counts as a real copy.
        guids = ctx.plex.placeholder_guids(section.key, kind) or {}
        for tmdb_id, rating_key in index.items():
            guid = guids.get(rating_key)
            if guid is None:
                real_copies.add((tmdb_id, kind))
            elif guid.startswith(f"plex://{_DISCOVER_KIND[kind]}/"):
                candidates[(tmdb_id, kind)] = guid.rsplit("/", 1)[-1]
    return {title: hex_key for title, hex_key in candidates.items() if title not in real_copies}
