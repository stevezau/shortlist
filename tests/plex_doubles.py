"""A real `PlexClient` for tests that stand in for the server behind it."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.plex_shelf import ShelfPlacement


def plex_client(server: object | None = None, *, timeout: int = 20) -> PlexClient:
    """A client built by its own constructor, talking to ``server`` (a MagicMock by default) instead of a PMS."""
    with patch("shortlist.engine.clients.plex_pms.PlexServer", return_value=server or MagicMock()):
        return PlexClient("http://pms:32400", "token", timeout=timeout)


def placement(**fields: object) -> ShelfPlacement:
    """What `place_rows` returns, with only the fields a test cares about spelled out."""
    defaults: dict = {"anchor": "top", "moved": [], "repositioned": 0, "skipped": False, "refused": []}
    return ShelfPlacement(**{**defaults, **fields})
