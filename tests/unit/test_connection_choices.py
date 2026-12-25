"""Interactive Plex reads that arrive together cost one read."""

from __future__ import annotations

import threading
from types import SimpleNamespace

from shortlist.server.services.connection_choices import cached_plex_read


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
