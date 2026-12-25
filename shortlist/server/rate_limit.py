"""A "no more than this many in this long" counter, for the endpoints a caller can hammer."""

from __future__ import annotations

import threading
import time
from collections import deque


class SlidingWindow:
    """The times of the latest hits, never more than ``limit`` of them.

    Held in memory: one process, and a restart forgetting the window is harmless. Locked, because some callers
    run in the thread pool. ``len()`` is the number of hits still inside the window.
    """

    def __init__(self, limit: int, seconds: float) -> None:
        self._limit = limit
        self._seconds = seconds
        self._hits: deque[float] = deque(maxlen=limit)
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return self._live()

    def full(self) -> bool:
        """Whether the window already holds its limit."""
        return len(self) >= self._limit

    def record(self) -> None:
        """Count a hit, full or not."""
        with self._lock:
            self._hits.append(time.monotonic())

    def try_record(self) -> bool:
        """Count a hit if there is room for one, as a single step."""
        with self._lock:
            if self._live() >= self._limit:
                return False
            self._hits.append(time.monotonic())
            return True

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()

    def _live(self) -> int:
        now = time.monotonic()
        while self._hits and now - self._hits[0] > self._seconds:
            self._hits.popleft()
        return len(self._hits)
