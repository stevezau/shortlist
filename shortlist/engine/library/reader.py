"""A library's section listing, as rows of the library table.

Nothing here asks Plex for more than the listing. The one `section.all()` a run makes already carries genres,
cast, director, summary, year and length inline (tests/fixtures/pms_library_listing_films.xml.txt). They are read
from each item's XML, because reading an empty plexapi attribute re-fetches that one item.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from shortlist.engine.clients.guids import parse_tmdb_guid
from shortlist.engine.clients.plex_pms import PlexClient, section_kind
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType

if TYPE_CHECKING:
    from xml.etree.ElementTree import Element

    from plexapi.library import LibrarySection


@dataclass
class RefreshResult:
    """What one pass over some libraries did: how many were rebuilt, left alone or could not be built."""

    rebuilt: int = 0
    unchanged: int = 0
    failed: int = 0
    titles: int = 0


def _number(raw: str | None, kind: type = int):
    try:
        return kind(raw) if raw else None
    except ValueError:
        return None


def _tags(element: Element, name: str) -> list[str]:
    return [tag for child in element.findall(name) if (tag := child.get("tag"))]


def title_rows(
    items: Sequence, section_key: str, media: MediaType, *, skip: frozenset[int] = frozenset()
) -> list[TitleRow]:
    """The listing's items as table rows.

    Args:
        items: The items of one section listing (plexapi objects).
        section_key: The library they are in.
        media: Its media type.
        skip: ratingKeys to leave out: stand-in trailers.

    Returns:
        One row per item that has a TMDB id and is of the library's own type.
    """
    kind = "movie" if media == MediaType.MOVIE else "show"
    rows: list[TitleRow] = []
    stand_ins = without_id = 0
    for item in items:
        element = item._data
        rating_key = _number(element.get("ratingKey"))
        if rating_key is None or element.get("type") != kind:
            continue
        if rating_key in skip:
            stand_ins += 1
            continue
        ids = (parse_tmdb_guid(guid.get("id")) for guid in element.findall("Guid"))
        tmdb_id = next((found for found in ids if found is not None), None)
        if tmdb_id is None:
            without_id += 1
            continue
        milliseconds = _number(element.get("duration"))
        rows.append(
            TitleRow(
                section_key=section_key,
                rating_key=rating_key,
                tmdb_id=tmdb_id,
                media=media,
                title=element.get("title") or "",
                year=_number(element.get("year")),
                minutes=round(milliseconds / 60_000) or None if milliseconds else None,
                summary=element.get("summary") or "",
                genres="\n".join(_tags(element, "Genre")),
                people="\n".join(dict.fromkeys(_tags(element, "Director") + _tags(element, "Role"))),
                rating=_number(element.get("audienceRating") or element.get("rating"), float),
                added_at=_number(element.get("addedAt")),
                slug=element.get("slug") or "",
            )
        )
    if stand_ins or without_id:
        logger.info(
            "library table: section {} leaves out {} stand-in trailer(s) and {} title(s) with no TMDB id",
            section_key,
            stand_ins,
            without_id,
        )
    return rows


def is_stale(table: LibraryTable, section_key: str | int, signature: str | None) -> bool:
    """Whether a library's rows need building. A library with no signature is always rebuilt."""
    return signature is None or table.signature(section_key) != signature


def refresh_section(
    table: LibraryTable,
    plex: PlexClient,
    section: LibrarySection,
    signature: str | None,
    *,
    listing: Sequence | None = None,
) -> int | None:
    """Rebuild one library's rows. Never raises: on failure the old rows stay.

    Args:
        table: The library table.
        plex: The owner's server.
        section: The library.
        signature: `PlexClient.section_signature` for it.
        listing: Its items when the caller has just listed them, so they are not listed twice.

    Returns:
        How many titles it now holds, or None when it could not be built.
    """
    try:
        items = section.all() if listing is None else listing
        media = section_kind(section)
        skip = plex.placeholder_keys(str(section.key), media) or frozenset()
        rows = title_rows(items, str(section.key), media, skip=skip)
        count = table.replace_section(str(section.key), signature or "", rows)
    except Exception as e:
        logger.warning(
            "library table: could not rebuild '{}', keeping what it had ({}: {})", section.title, type(e).__name__, e
        )
        return None
    logger.info("library table: '{}' rebuilt with {} titles", section.title, count)
    return count


def refresh_library(table: LibraryTable, plex: PlexClient, sections: Sequence[LibrarySection]) -> RefreshResult:
    """Rebuild each of these libraries whose contents changed. Never raises.

    Args:
        table: The library table.
        plex: The owner's server.
        sections: The libraries to bring up to date.

    Returns:
        What happened.
    """
    result = RefreshResult()
    for section in sections:
        try:
            signature = plex.section_signature(section)
        except Exception as e:
            logger.warning("library table: could not check '{}' ({}: {})", section.title, type(e).__name__, e)
            result.failed += 1
            continue
        if not is_stale(table, str(section.key), signature):
            result.unchanged += 1
            continue
        count = refresh_section(table, plex, section, signature)
        if count is None:
            result.failed += 1
        else:
            result.rebuilt += 1
            result.titles += count
    return result
