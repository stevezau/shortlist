"""The client every "is someone waiting?" Plex read is built with."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from shortlist.server.services.settings import connection_choices


def _store(values: dict) -> MagicMock:
    store = MagicMock()
    store.get.side_effect = values.get
    return store


class TestSavedPlexClient:
    def test_it_is_built_from_the_saved_address_with_the_short_timeout(self, monkeypatch):
        client = MagicMock()
        monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient", client)

        built = connection_choices.saved_plex_client(_store({"plex.url": "http://pms:32400", "plex.token": "t"}))

        assert built is client.return_value
        client.assert_called_once_with("http://pms:32400", "t", timeout=connection_choices.INTERACTIVE_TIMEOUT_S)

    @pytest.mark.parametrize("values", [{"plex.url": "http://pms:32400"}, {"plex.token": "t"}, {}])
    def test_it_is_none_when_plex_is_not_connected(self, values: dict):
        assert connection_choices.saved_plex_client(_store(values)) is None
