"""Which titles the libraries hold, for the season editor's counts (issue #137).

A run keeps each library's ``tmdb_id -> ratingKey`` index in the cache under the library's change signature,
and the editor reads it from there when it is current. It rarely is: any title added since the last run
changes the signature (measured on a real server, every section missed). A scan of a 10,000-film library
takes 7.5s, so a scan made here is held in this process for ten minutes, per library and signature, for the
next preview to reuse.

A scan of a library with a change signature is also written to the run's cache, genre tally included (the
listing gives it for free), so the run that follows reads it instead of scanning again.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Collection
from typing import TYPE_CHECKING, Protocol

from loguru import logger
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.delivery import section_kind, target_sections
from shortlist.engine.models import MediaType, RowSpec
from shortlist.engine.pipeline import (
    INDEX_CACHE_TTL_S,
    decode_index_entry,
    encode_index_entry,
    index_cache_key,
)
from shortlist.server.db.adapters import DbCache
from shortlist.server.services.watch_cache import OnServer

if TYPE_CHECKING:
    from plexapi.library import LibrarySection

#: How long a scan made here is reused.
MEMO_TTL_S = 600.0

_memo: dict[tuple[str, str | None], tuple[float, dict[int, int]]] = {}
_memo_lock = threading.Lock()
#: One per library: ten presets previewed at once must cost one scan of it, not ten.
_scan_locks: dict[str, threading.Lock] = {}


def forget_scans() -> None:
    """Drop every scan this process holds, so the next read scans again."""
    with _memo_lock:
        _memo.clear()


class _LibraryReader(Protocol):
    def sections(self) -> list[LibrarySection]: ...

    def section_signature(self, section: LibrarySection) -> str | None: ...

    def placeholder_keys(self, section_key: str, media_type: MediaType) -> frozenset[int] | None: ...

    def build_library_index(
        self, section: LibrarySection, *, genre_counts: Counter[str] | None = None
    ) -> dict[int, int]: ...


def library_index(
    plex: _LibraryReader,
    sessions: sessionmaker[Session],
    *,
    media: str = "both",
    library_keys: Collection[str] = (),
) -> dict[MediaType, dict[int, int]]:
    """``tmdb_id -> ratingKey`` per media type, across the libraries one row builds in.

    A row draws only from its own libraries of its own media type, so a count over every library would
    overstate what it can use (#137 I-1). Which libraries those are is `delivery.target_sections`'s answer,
    the very rule a run delivers by.

    Args:
        plex: The owner's server.
        sessions: For the run's cached index.
        media: The row's ``media``: "movie", "show" or "both".
        library_keys: The row's ``library_keys``; empty is every library of its media type.

    Returns:
        The index, in the shape `seasons.load_titles` and `seasons.preview` take.
    """
    cache = DbCache(sessions, kind="library_index")
    index: dict[MediaType, dict[int, int]] = {MediaType.MOVIE: {}, MediaType.SHOW: {}}
    for section in row_sections(plex, media=media, library_keys=library_keys):
        index[section_kind(section)].update(section_index(plex, cache, section))
    return index


def row_sections(plex: _LibraryReader, *, media: str, library_keys: Collection[str]) -> list[LibrarySection]:
    """The libraries a row with this ``media`` and ``library_keys`` builds in, by `delivery.target_sections`."""
    row = RowSpec(slug="", name_template="", size=0, media=media, library_keys=[str(key) for key in library_keys])
    return target_sections(plex.sections(), row)


def section_index(plex: _LibraryReader, cache: DbCache, section: LibrarySection) -> dict[int, int]:
    """``tmdb_id -> ratingKey`` for one library, from the run's cache, this process's memo or a scan."""
    signature = plex.section_signature(section)
    # The run's key (`pipeline._library_index`). With no signature a run never caches, so there is nothing to read.
    cache_key = index_cache_key(section.key, signature) if signature else None
    if cache_key and (cached := cache.get(cache_key)):
        return decode_index_entry(cached)[0]

    key = (str(section.key), signature)
    if (held := _held(key)) is not None:
        return held
    with _memo_lock:
        scan_lock = _scan_locks.setdefault(key[0], threading.Lock())
    with scan_lock:
        # Whoever this waited behind has just scanned it.
        if (held := _held(key)) is not None:
            return held
        genres: Counter[str] = Counter()
        index = plex.build_library_index(section, genre_counts=genres)
        if cache_key:
            try:
                cache.set(cache_key, encode_index_entry(index, genres, tallied=True), INDEX_CACHE_TTL_S)
            except Exception as e:
                # The scan is finished and costs seconds; a locked database must not throw it away.
                logger.warning("library index: could not cache library '{}' ({})", section.title, type(e).__name__)
        logger.debug("season editor: scanned library '{}' ({} titles with a TMDB id)", section.title, len(index))
        now = time.monotonic()
        with _memo_lock:
            for stale in [k for k, (expires, _index) in _memo.items() if expires <= now]:
                del _memo[stale]
            _memo[key] = (now + MEMO_TTL_S, index)
        return index


def _held(key: tuple[str, str | None]) -> dict[int, int] | None:
    with _memo_lock:
        entry = _memo.get(key)
    if entry and entry[0] > time.monotonic():
        return entry[1]
    return None


def on_server(
    plex: _LibraryReader,
    sessions: sessionmaker[Session],
    readable_sections: list[LibrarySection],
    media_type: MediaType,
) -> OnServer | None:
    """What this person's libraries of this media type hold now; None if that could not be read.

    Only libraries this person could read are asked: a title deleted from one they can read but still
    in one only the owner has is gone for them, and their watch of it is kept.

    A title in a library only as an Agregarr placeholder is not in `titles`: `build_library_index`
    already gives a title with a real copy and a trailer the real copy's key, so a key that is a
    placeholder's means there is no real copy.

    Args:
        plex: The owner's server.
        sessions: For the run's cached index.
        readable_sections: The libraries this person can read.
        media_type: Which of them to ask.
    """
    cache = DbCache(sessions, kind="library_index")
    titles: set[int] = set()
    placeholders: set[int] = set()
    try:
        for section in readable_sections:
            if section_kind(section) is not media_type:
                continue
            section_placeholders = plex.placeholder_keys(section.key, media_type)
            if section_placeholders is None:
                return None
            placeholders.update(section_placeholders)
            titles.update(
                tmdb_id
                for tmdb_id, key in section_index(plex, cache, section).items()
                if key not in section_placeholders
            )
    except Exception as e:
        logger.warning("watch cache: the library index could not be read ({})", type(e).__name__)
        return None
    return OnServer(titles=frozenset(titles), placeholders=frozenset(placeholders))
