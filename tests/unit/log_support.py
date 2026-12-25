"""Capture what loguru logs during a test. ``caplog`` sees none of it: loguru does not go through stdlib logging."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from loguru import logger

if TYPE_CHECKING:
    from loguru import Record


@contextmanager
def captured_logs(level: str = "DEBUG") -> Iterator[list[Record]]:
    """Every record logged at ``level`` or above inside the block, for tests that read ``level`` or ``extra``."""
    records: list[Record] = []
    sink_id = logger.add(lambda message: records.append(message.record), level=level)
    try:
        yield records
    finally:
        logger.remove(sink_id)


@contextmanager
def captured_messages(level: str = "WARNING") -> Iterator[list[str]]:
    """The text of every message logged at ``level`` or above inside the block."""
    messages: list[str] = []
    sink_id = logger.add(messages.append, level=level, format="{message}")
    try:
        yield messages
    finally:
        logger.remove(sink_id)
