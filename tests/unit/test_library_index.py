"""`section_index` keeps a finished scan even when the run's cache cannot take it."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

from shortlist.server.services import library_index

SECTIONS = [
    SimpleNamespace(key="1", type="movie", title="Movies"),
    SimpleNamespace(key="2", type="show", title="TV Shows"),
]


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


def test_two_previews_arriving_together_scan_a_library_once():
    scanning, second_scan, release = threading.Event(), threading.Event(), threading.Event()
    plex = MagicMock()
    plex.section_signature.return_value = "together"

    def scan(section, *, genre_counts):
        (second_scan if scanning.is_set() else scanning).set()
        release.wait(5)
        return {1: 101}

    plex.build_library_index.side_effect = scan
    section = SimpleNamespace(key="together", title="Movies")
    results: list[dict[int, int]] = []

    def ask() -> None:
        results.append(library_index.section_index(plex, _LockedCache(), section))

    first, second = threading.Thread(target=ask), threading.Thread(target=ask)
    first.start()
    assert scanning.wait(5)
    second.start()
    # Without the lock the second scan starts at once; with it, this wait runs out.
    second_scan.wait(0.5)
    release.set()
    first.join(5)
    second.join(5)

    assert plex.build_library_index.call_count == 1
    assert results == [{1: 101}, {1: 101}]
