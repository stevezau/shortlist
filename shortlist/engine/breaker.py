"""Stop asking something that has stopped answering."""

from __future__ import annotations

import threading

#: Failures in a row that mean an outage, not a blip.
TRIP_AFTER = 5


class Breaker:
    """Opens after ``TRIP_AFTER`` failures in a row and stays open: the next run or pass gets a new one.

    The caller decides what counts as a failure, and stops calling once ``open``. Thread-safe.
    """

    def __init__(self) -> None:
        self._streak = 0
        self._lock = threading.Lock()

    @property
    def open(self) -> bool:
        return self._streak >= TRIP_AFTER

    def succeeded(self) -> None:
        """The service answered. An open breaker stays open: that reply was asked for before it opened."""
        with self._lock:
            if not self.open:
                self._streak = 0

    def trip(self) -> bool:
        """Open at once, for an answer no retry will change. True for the one call that opens the breaker."""
        with self._lock:
            opened = not self.open
            self._streak = max(self._streak, TRIP_AFTER)
            return opened

    def failed(self) -> bool:
        """Count a call that got no answer. True for the one call that opens the breaker."""
        with self._lock:
            self._streak += 1
            return self._streak == TRIP_AFTER
