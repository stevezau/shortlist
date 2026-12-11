"""`section_index` keeps a finished scan even when the run's cache cannot take it."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shortlist.server.services import library_index


@pytest.fixture(autouse=True)
def _forget_scanned_libraries():
    library_index._memo.clear()
    yield
    library_index._memo.clear()


class _LockedCache:
    def get(self, key):
        return None

    def set(self, key, value, ttl):
        raise RuntimeError("database is locked")


def test_a_cache_write_that_fails_still_returns_and_holds_the_scan():
    plex = MagicMock()
    plex.section_signature.return_value = "sig"
    plex.build_library_index.return_value = {1: 101}
    section = SimpleNamespace(key="1", title="Movies")

    first = library_index.section_index(plex, _LockedCache(), section)
    second = library_index.section_index(plex, _LockedCache(), section)

    assert first == second == {1: 101}
    assert plex.build_library_index.call_count == 1
