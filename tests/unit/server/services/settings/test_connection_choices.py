"""Interactive Plex reads that arrive together cost one read."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shortlist.server.services.settings.connection_choices import (
    AppNotConfigured,
    cached_plex_read,
    configured_seerr_connection,
)
from shortlist.server.settings_store import SettingsStore


def test_two_reads_arriving_together_call_plex_once():
    state = SimpleNamespace()
    first_reading, second_reading, release = threading.Event(), threading.Event(), threading.Event()
    calls: list[int] = []
    results: list[str] = []

    def read() -> str:
        calls.append(1)
        (first_reading if len(calls) == 1 else second_reading).set()
        release.wait(5)
        return "libraries"

    def ask() -> None:
        results.append(cached_plex_read(state, "libraries", read))

    first, second = threading.Thread(target=ask), threading.Thread(target=ask)
    first.start()
    assert first_reading.wait(5)
    second.start()
    # Without the lock the second read starts at once; with it, this wait runs out.
    second_reading.wait(0.5)
    release.set()
    first.join(5)
    second.join(5)

    assert len(calls) == 1
    assert results == ["libraries", "libraries"]


def test_the_saved_overseerr_connection_is_normalised_like_the_arrs(app_sessions):
    secrets = MagicMock(encrypt=lambda value: value, decrypt=lambda value: value)
    state = SimpleNamespace(sessions=app_sessions, secrets=secrets)
    with pytest.raises(AppNotConfigured, match="Overseerr isn't connected yet"):
        configured_seerr_connection(state)

    with app_sessions() as session:
        store = SettingsStore(session, secrets)
        store.set("requests.overseerr.url", " http://seerr.example/ ")
        store.set("requests.overseerr.apikey", "seerr-key")

    connection = configured_seerr_connection(state)

    assert (connection.url, connection.api_key) == ("http://seerr.example", "seerr-key")
