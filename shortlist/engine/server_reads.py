"""What a run and a refresh both read from Plex before they build anything."""

from __future__ import annotations

from loguru import logger

from shortlist.engine.clients.plex_pms import content_sections, section_kind
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType, OwnedRow, RunReport, TitleKey, UserProfile, UserType
from shortlist.engine.plex.indexes import build_indexes, film_indexes_from_table
from shortlist.engine.watching.discover_watched import DiscoverWatched, read_discover_watched


def read_server(
    ctx: EngineContext, users: list[UserProfile], sections: list, report: RunReport
) -> tuple[dict[int, int], dict[MediaType, dict[int, int]], dict[str, OwnedRow]]:
    """The reads a run needs before it can build: `read_libraries`, and the rows already on the server."""
    seed_index, library_index = read_libraries(ctx, users, sections, report)
    return seed_index, library_index, ctx.plex.owned_collections()


def read_libraries(
    ctx: EngineContext, users: list[UserProfile], sections: list, report: RunReport
) -> tuple[dict[int, int], dict[MediaType, dict[int, int]]]:
    """The library indexes and Discover: all that choosing titles needs, without one read per collection."""
    seed_index, library_index = build_indexes(ctx, users, sections)
    _read_discover(ctx, users, content_sections(sections))
    # What the delivery libraries now hold — so the server can drop inbox candidates that have since
    # arrived on the server (grabbed elsewhere) instead of leaving them to linger forever.
    report.library_present = {
        TitleKey(tmdb_id, media_type) for media_type, idx in library_index.items() for tmdb_id in idx
    }
    return seed_index, library_index


def read_films(
    ctx: EngineContext, users: list[UserProfile], report: RunReport
) -> tuple[dict[int, int], dict[MediaType, dict[int, int]]]:
    """`read_libraries` for a preview of a row of films, without reading a library the table already holds."""
    sections = ctx.plex.sections()
    films = [section for section in content_sections(sections) if section_kind(section) is MediaType.MOVIE]
    indexes = film_indexes_from_table(ctx, films)
    if indexes is None:
        return read_libraries(ctx, users, sections, report)
    _read_discover(ctx, users, films)
    return indexes


def _read_discover(ctx: EngineContext, users: list[UserProfile], sections: list) -> None:
    """What the owner has watched away from this server, when they are among ``users``."""
    if not any(user.user_type is UserType.OWNER for user in users):
        ctx.discover_watched = DiscoverWatched()
        return
    ctx.discover_watched = read_discover_watched(ctx, sections)
    logger.info(
        "Discover watch state: checked {}, answered {}, matched {}, watched {}",
        ctx.discover_watched.checked,
        ctx.discover_watched.answered,
        ctx.discover_watched.matched,
        len(ctx.discover_watched.movies) + len(ctx.discover_watched.shows),
    )
