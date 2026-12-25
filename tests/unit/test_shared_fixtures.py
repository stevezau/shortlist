"""The shared fixtures in tests/conftest.py stand in for the real objects."""

from __future__ import annotations

from unittest.mock import patch

from shortlist.engine.clients.plex_pms import PlexClient


def test_mock_plex_has_every_field_the_constructor_sets(mock_plex) -> None:
    with patch("shortlist.engine.clients.plex_pms.PlexServer"):
        real = PlexClient("http://pms:32400", "token")

    assert vars(mock_plex).keys() == vars(real).keys()
