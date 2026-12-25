"""Capturing loguru output in tests. ``caplog`` sees none of it: loguru does not go through stdlib logging."""

from collections.abc import Iterator
from contextlib import contextmanager

from loguru import logger


@contextmanager
def captured_logs(level: str = "WARNING") -> Iterator[list[str]]:
    """Yield a list that fills with each message logged at ``level`` or above, and remove the sink on exit."""
    lines: list[str] = []
    sink = logger.add(lines.append, level=level, format="{message}")
    try:
        yield lines
    finally:
        logger.remove(sink)
