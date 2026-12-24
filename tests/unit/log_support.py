"""Capture what loguru logs during a test."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from loguru import Record


@contextmanager
def captured_logs(level: str = "DEBUG") -> Iterator[list[Record]]:
    """Every record logged at ``level`` or above inside the block.

    loguru does not route through stdlib logging, so ``caplog`` sees nothing. A test reads each record's
    ``message``, ``level`` or ``extra``.
    """
    records: list[Record] = []
    sink_id = logger.add(lambda message: records.append(message.record), level=level)
    try:
        yield records
    finally:
        logger.remove(sink_id)
