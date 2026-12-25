"""A time with no zone is read as UTC; one that has a zone keeps it. ISO text parses the same way."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from shortlist.engine.timestamps import as_utc, naive_utc, parse_iso_utc


def test_a_naive_time_is_read_as_utc():
    assert as_utc(datetime(2026, 1, 2, 3)) == datetime(2026, 1, 2, 3, tzinfo=UTC)


def test_a_zoned_time_keeps_its_zone():
    zoned = datetime(2026, 1, 2, 3, tzinfo=timezone(timedelta(hours=10)))
    assert as_utc(zoned).utcoffset() == timedelta(hours=10)


def test_none_passes_through():
    assert as_utc(None) is None


def test_a_zoned_time_is_stored_as_naive_utc_and_a_naive_one_is_left_alone():
    zoned = datetime(2026, 1, 2, 13, tzinfo=timezone(timedelta(hours=10)))
    assert naive_utc(zoned) == datetime(2026, 1, 2, 3)
    assert naive_utc(datetime(2026, 1, 2, 3)) == datetime(2026, 1, 2, 3)


@pytest.mark.parametrize("text", ["2026-09-03T01:02:03.000Z", "2026-09-03T01:02:03", "2026-09-03T11:02:03+10:00"])
def test_a_date_reads_as_the_same_aware_moment(text):
    assert parse_iso_utc(text) == datetime(2026, 9, 3, 1, 2, 3, tzinfo=UTC)


@pytest.mark.parametrize("value", [None, "", "yesterday", 5])
def test_anything_else_is_no_date(value):
    assert parse_iso_utc(value) is None
