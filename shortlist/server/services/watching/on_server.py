"""What a person's libraries hold now, for the watch cache to tell an un-watch from a title that left."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.models import MediaType
from shortlist.server.db.adapters import DbCache
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.themes.library_index import LibraryReader, section_index

if TYPE_CHECKING:
    from plexapi.library import LibrarySection


@dataclass(frozen=True)
class OnServer:
    """What a person's libraries hold now, for deciding which unreturned cached watches are un-watches.

    Attributes:
        titles: TMDB ids of the titles that have a real item (not only an Agregarr placeholder).
        placeholders: Rating keys of the Agregarr placeholders. The read drops plays of these on purpose,
            so a cached row under one of them is a trailer play.
    """

    titles: frozenset[int]
    placeholders: frozenset[int]


def on_server(
    plex: LibraryReader,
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
            if plex.placeholder_keys(section.key, media_type) is None:
                return None
            section_placeholders = plex.stand_in_keys(section.key, media_type)
            placeholders.update(section_placeholders)
            titles.update(
                tmdb_id
                for tmdb_id, key in section_index(plex, cache, section).items()
                if key not in section_placeholders
            )
    except Exception as e:
        log_failure("watch cache: the library index could not be read", e, "WARNING")
        return None
    return OnServer(titles=frozenset(titles), placeholders=frozenset(placeholders))
