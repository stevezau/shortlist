"""The ``tmdb://`` guid parser."""

from __future__ import annotations

import pytest

from shortlist.engine.clients.guids import parse_tmdb_guid


@pytest.mark.parametrize(
    ("guid", "tmdb_id"),
    [("tmdb://603", 603), ("imdb://tt0133093", None), ("tmdb://", None), ("tmdb://603a", None), ("", None)],
)
def test_only_a_well_formed_tmdb_guid_names_an_id(guid: str, tmdb_id: int | None):
    assert parse_tmdb_guid(guid) == tmdb_id
