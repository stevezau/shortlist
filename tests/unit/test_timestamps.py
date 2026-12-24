"""A time with no zone is read as UTC; one that has a zone keeps it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from shortlist.engine.timestamps import as_utc


def test_a_naive_time_is_read_as_utc():
    assert as_utc(datetime(2026, 1, 2, 3)) == datetime(2026, 1, 2, 3, tzinfo=UTC)


def test_a_zoned_time_keeps_its_zone():
    zoned = datetime(2026, 1, 2, 3, tzinfo=timezone(timedelta(hours=10)))
    assert as_utc(zoned).utcoffset() == timedelta(hours=10)


def test_none_passes_through():
    assert as_utc(None) is None
