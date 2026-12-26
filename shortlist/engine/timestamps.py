"""Timestamps: shared helpers for parsing an ISO 8601 time and converting between times with and without a zone.

It lives in the engine so the server can share it: the engine may not import the server.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import overload


@overload
def as_utc(value: datetime) -> datetime: ...


@overload
def as_utc(value: None) -> None: ...


def as_utc(value: datetime | None) -> datetime | None:
    """Read a naive time as UTC; an aware one keeps its zone, and None passes through."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def naive_utc(value: datetime) -> datetime:
    """The reverse of `as_utc`, for a database column stored with no zone: an aware time becomes naive UTC,
    a naive one is taken to be UTC already."""
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def parse_iso_utc(value: object) -> datetime | None:
    """An ISO 8601 string as an aware time, or None for anything else."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # Every source stamps UTC; a bare timestamp would make a sort raise on comparison.
    return as_utc(parsed)
