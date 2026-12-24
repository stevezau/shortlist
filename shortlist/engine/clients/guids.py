"""The ``tmdb://`` guid grammar, shared by the PMS and plex.tv clients."""

from __future__ import annotations


def parse_tmdb_guid(guid: str) -> int | None:
    """The TMDB id a guid names, or None for another agent's guid or a malformed one.

    Never raises: one bad guid must not fail a whole read.
    """
    if not guid.startswith("tmdb://"):
        return None
    try:
        return int(guid.removeprefix("tmdb://"))
    except ValueError:
        return None
