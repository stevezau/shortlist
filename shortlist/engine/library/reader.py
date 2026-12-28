"""A library's section listing, as rows of the library table.

Nothing here asks Plex for more than the listing. The one `section.all()` a run makes already carries genres,
cast, director, summary, year and length inline (tests/fixtures/pms_library_listing_films.xml.txt). They are read
from each item's XML, because reading an empty plexapi attribute re-fetches that one item.
"""

from __future__ import annotations

import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from loguru import logger

from shortlist.engine.clients.guids import parse_tmdb_guid
from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plex_pms import PlexClient, section_kind
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType, TitleScores

if TYPE_CHECKING:
    from xml.etree.ElementTree import Element

    from plexapi.library import LibrarySection

#: An edit moves no library-level stamp in Plex, so only a full listing catches one the live events missed.
_RELIST_AFTER_S = 24 * 3600
#: Scores move slowly, and one read covers only `_RATINGS_BATCH` titles.
_RATINGS_AGE_S = 30 * 86_400
_RATINGS_BATCH = 50
#: Saved where Plex's change count goes when a library's rows may be missing something. Plex never sends it.
_UNSETTLED = "?"


@dataclass
class RefreshResult:
    """What one pass over some libraries did: how many were rebuilt, left alone or could not be built."""

    rebuilt: int = 0
    unchanged: int = 0
    failed: int = 0
    titles: int = 0


@dataclass
class RatingsResult:
    """One pass of score reading: titles read, titles still due, and whether a request failed."""

    read: int = 0
    left: int = 0
    failed: bool = False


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
        directors, cast = _tags(element, "Director"), _tags(element, "Role")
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
                people="\n".join(dict.fromkeys(directors + cast)),
                directors="\n".join(dict.fromkeys(directors)),
                cast="\n".join(dict.fromkeys(cast)),
                tagline=element.get("tagline") or "",
                rating=_number(element.get("audienceRating") or element.get("rating"), float),
                added_at=_number(element.get("addedAt")),
                slug=element.get("slug") or "",
                content_rating=(element.get("contentRating") or "").strip(),
                countries="\n".join(_tags(element, "Country")),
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


def _change_count(section: LibrarySection) -> str:
    """Plex's own count of changes to a library, or "" when it gives none.

    A title deleted and another added while nothing was listening move this and neither half of `section_signature`
    (tests/fixtures/pms_sections_change_count.xml.txt). An edited plot moves nothing at all.
    """
    data = getattr(section, "_data", None)
    count = data.get("contentChangedAt") if data is not None else None
    return count if isinstance(count, str) else ""


def _stand_ins(signature: str) -> str:
    """The part of a `PlexClient.section_signature` that changes with which titles are stand-in trailers."""
    return signature.partition(":ph")[2]


def is_stale(
    table: LibraryTable,
    section_key: str | int,
    signature: str | None,
    *,
    changes: str | None = None,
    followed: bool = False,
    now: float | None = None,
) -> bool:
    """Whether a library's rows need building.

    Its contents changed, it has no signature to tell by, or it was last listed over a day before ``now`` (Unix
    time, the clock's when not given). ``changes`` is `_change_count` where that is to be compared too: only the index
    job does, because every row a run writes moves the count and the whole library would be listed again.
    ``followed`` says every change Plex reported is in the rows already. A stand-in trailer gets its label after Plex
    reports the title, so a change in those still counts, and so do rows saved as `_UNSETTLED`.
    """
    saved, _, counted = (table.signature(section_key) or "").partition("|")
    if signature is None:
        return True
    if followed:
        if counted == _UNSETTLED or _stand_ins(saved) != _stand_ins(signature):
            return True
    elif saved != signature or (changes is not None and counted != changes):
        return True
    listed = table.listed_at(section_key)
    return listed is None or (time.time() if now is None else now) - listed > _RELIST_AFTER_S


def refresh_section(
    table: LibraryTable,
    plex: PlexClient,
    section: LibrarySection,
    signature: str | None,
    *,
    listing: Sequence | None = None,
    since: int | None = None,
) -> int | None:
    """Rebuild one library's rows. Never raises: on failure the old rows stay.

    A library that changed while it was listed stays `_UNSETTLED`. The listing may have replaced what a live update
    had just corrected, and Plex hands it out in pages, so a title deleted part-way makes it miss another. Only the
    index job and a caller that trusts live events list it again for that: a row being written looks the same.

    Args:
        table: The library table.
        plex: The owner's server.
        section: The library.
        signature: `PlexClient.section_signature` for it.
        listing: Its items when the caller has just listed them, so they are not listed twice.
        since: `LibraryTable.revision` from before that ``listing`` was read.

    Returns:
        How many titles it now holds, or None when it could not be built.
    """
    try:
        if listing is None or since is None:
            since = table.revision()
        items = section.all() if listing is None else listing
        media = section_kind(section)
        skip = plex.placeholder_keys(str(section.key), media) or frozenset()
        rows = title_rows(items, str(section.key), media, skip=skip)
        count = table.replace_section(str(section.key), f"{signature or ''}|{_UNSETTLED}", rows)
        # Plex first: it can take long enough for a live update to be written. 0 is a new file, with nothing to replace.
        if plex.library_moved(section) or (since and table.revision() != since + 1):
            logger.info("library table: '{}' changed while it was listed", section.title)
        else:
            saved = "|".join(part for part in (signature or "", _change_count(section)) if part)
            table.set_signature(str(section.key), saved)
    except Exception as e:
        logger.warning(
            "library table: could not rebuild '{}', keeping what it had ({}: {})", section.title, type(e).__name__, e
        )
        return None
    logger.info("library table: '{}' rebuilt with {} titles", section.title, count)
    return count


def refresh_titles(table: LibraryTable, plex: PlexClient, section: LibrarySection, rating_keys: Collection[int]) -> int:
    """Bring a few of one library's titles up to date without listing all of it.

    A title Plex no longer returns, or that is now a stand-in trailer, is removed. When the stand-ins could not be
    read, one may be among the rows, so the library becomes `_UNSETTLED`.

    Args:
        table: The library table.
        plex: The owner's server.
        section: The library.
        rating_keys: The titles that may have changed.

    Returns:
        How many rows changed. 0 for a library the table does not hold, which is not read.

    Raises:
        Exception: The read or the write failed. Nothing changed.
    """
    keys = {int(key) for key in rating_keys}
    section_key = str(section.key)
    if not keys or section_key not in table.section_keys():
        return 0
    media = section_kind(section)
    items = plex.library_items(section, sorted(keys))
    skip = plex.placeholder_keys(section_key, media)
    rows = title_rows(items, section_key, media, skip=skip or frozenset())
    changed = table.update_titles(section_key, rows, keys - {row.rating_key for row in rows})
    if skip is None:
        contents = (table.signature(section_key) or "").partition("|")[0]
        table.set_signature(section_key, f"{contents}|{_UNSETTLED}")
    return changed


def refresh_library(
    table: LibraryTable,
    plex: PlexClient,
    sections: Sequence[LibrarySection],
    *,
    relist: Collection[str] = (),
    by_changes: bool = False,
    followed: bool = False,
) -> RefreshResult:
    """Rebuild each of these libraries whose contents changed. Never raises.

    Args:
        table: The library table.
        plex: The owner's server.
        sections: The libraries to bring up to date.
        relist: Keys of libraries known to have changed, listed even when nothing Plex reports about them moved.
        by_changes: Also list a library when only Plex's change count moved. Each row Shortlist writes moves it, so
            this is for the index job, never for a caller somebody is waiting on.
        followed: Every change Plex reported is in the table already, so a library that only changed is left alone.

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
        key = str(section.key)
        changes = _change_count(section) if by_changes else None
        if key not in relist and not is_stale(table, key, signature, changes=changes, followed=followed):
            result.unchanged += 1
            continue
        count = refresh_section(table, plex, section, signature)
        if count is None:
            result.failed += 1
        else:
            result.rebuilt += 1
            result.titles += count
    return result


def read_ratings(
    table: LibraryTable,
    plex: PlexClient,
    *,
    stop_after_s: float,
    limit: int = 5000,
    only: Collection[int] | None = None,
) -> RatingsResult:
    """Read the scores that are due, saving each batch as it arrives. A failed request stops the pass.

    Args:
        table: The library table.
        plex: The owner's server.
        stop_after_s: Start no new request after this long.
        limit: Most titles read.
        only: Read exactly these ratingKeys, however lately they were read.

    Returns:
        What was read.

    Raises:
        sqlite3.Error: The table could not be written.
    """
    started = time.monotonic()
    older_than = float("inf") if only is not None else time.time() - _RATINGS_AGE_S
    due = table.unrated(older_than, only=only)
    result = RatingsResult(left=len(due))
    wanted = due[:limit]
    for start in range(0, len(wanted), _RATINGS_BATCH):
        if time.monotonic() - started >= stop_after_s:
            break
        batch = wanted[start : start + _RATINGS_BATCH]
        try:
            scores = plex.title_ratings([rating_key for rating_key, _ in batch])
        except Exception as e:
            logger.warning("library table: could not read ratings ({}: {})", type(e).__name__, redact(str(e)))
            result.failed = True
            break
        # A title Plex left out is stored with no scores, so it is not asked for again at once.
        table.save_ratings([(key, tmdb_id, scores.get(key, TitleScores())) for key, tmdb_id in batch])
        result.read += len(batch)
        result.left -= len(batch)
    return result
