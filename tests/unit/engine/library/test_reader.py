from __future__ import annotations

from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from xml.etree import ElementTree as ET

import pytest

from shortlist.engine.library import reader
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import MediaType
from tests.unit.engine.library.reader_support import listing, plex_client, section

FIXTURES = Path(__file__).parents[3] / "fixtures"


class TestTitleRows:
    def test_a_film_listing_gives_every_field(self):
        rows = {r.title: r for r in reader.title_rows(listing("films"), "1", MediaType.MOVIE)}

        film = rows["Aftersun"]
        assert (film.tmdb_id, film.rating_key, film.year, film.slug) == (965150, 2, 2022, "aftersun-2022")
        assert film.genres == "Drama"
        assert film.people.split("\n")[:2] == ["Charlotte Wells", "Paul Mescal"]
        assert film.summary.startswith("Sophie reflects")
        assert (film.rating, film.added_at) == (8.1, 1798281338)

    def test_a_show_listing_gives_the_episode_length(self):
        rows = {r.title: r for r in reader.title_rows(listing("shows"), "2", MediaType.SHOW)}

        assert rows["Pachinko"].minutes == 55
        assert rows["Pachinko"].genres == "Drama\nHistory"

    def test_stand_in_trailers_are_left_out(self):
        rows = reader.title_rows(listing("films"), "1", MediaType.MOVIE, skip=frozenset({2}))

        assert len(rows) == len(listing("films")) - 1
        assert 2 not in {r.rating_key for r in rows}

    def test_items_of_another_type_are_left_out(self):
        assert reader.title_rows(listing("shows"), "1", MediaType.MOVIE) == []


class TestRefresh:
    @pytest.fixture
    def table(self, tmp_path: Path) -> LibraryTable:
        return LibraryTable(tmp_path / "library.db")

    def test_an_unchanged_signature_is_not_listed_again(self, table: LibraryTable):
        films, plex = section(listing("films")), plex_client()

        first = reader.refresh_library(table, plex, [films])
        second = reader.refresh_library(table, plex, [films])

        assert (first.rebuilt, second.rebuilt, second.unchanged) == (1, 0, 1)
        films.all.assert_called_once()

    def test_a_changed_signature_rebuilds(self, table: LibraryTable):
        films = section(listing("films"))
        reader.refresh_library(table, plex_client("4:100"), [films])

        assert reader.refresh_library(table, plex_client("5:200"), [films]).rebuilt == 1

    def test_one_title_swapped_for_another_while_nobody_listened_rebuilds(self, table: LibraryTable):
        """Real answers: the count and the date Shortlist compares stay the same, Plex's change count moves."""
        recorded = ET.fromstring((FIXTURES / "pms_sections_change_count.xml.txt").read_bytes())
        before, after = recorded.find("before/Directory"), recorded.find("after/Directory")
        assert before.get("updatedAt") == after.get("updatedAt")
        films = section(listing("films"))
        plex = plex_client(f"12:{before.get('updatedAt')}")
        films._data = before
        reader.refresh_library(table, plex, [films])
        assert reader.refresh_library(table, plex, [films], by_changes=True).unchanged == 1

        films._data = after

        assert reader.refresh_library(table, plex, [films], by_changes=True).rebuilt == 1

    def test_a_page_does_not_wait_for_a_library_read_because_a_row_was_written(self, table: LibraryTable):
        films = section(listing("films"))
        films._data = {"contentChangedAt": "181"}
        reader.refresh_library(table, plex_client("4:100"), [films])
        films._data = {"contentChangedAt": "187"}

        assert reader.refresh_library(table, plex_client("4:100"), [films]).unchanged == 1

    def test_a_run_does_not_list_a_library_again_because_a_row_was_written_in_it(self, table: LibraryTable):
        films = section(listing("films"))
        films._data = {"contentChangedAt": "181"}
        reader.refresh_library(table, plex_client("4:100"), [films])

        assert not reader.is_stale(table, "1", "4:100")
        assert reader.is_stale(table, "1", "4:100", changes="187")

    def test_a_library_that_will_not_list_keeps_its_rows(self, table: LibraryTable):
        films = section(listing("films"))
        reader.refresh_library(table, plex_client("4:100"), [films])
        films.all.side_effect = RuntimeError("Plex is down")

        result = reader.refresh_library(table, plex_client("5:200"), [films])

        assert (result.failed, table.signature("1")) == (1, "4:100")
        assert table.search("aftersun")


class TestBuiltWithTheRunIndexes:
    """`plex.indexes` builds the table from the listing it reads for the index."""

    def build(self, table: LibraryTable, films: MagicMock, cache: dict) -> MagicMock:
        from shortlist.engine.plex import indexes

        plex = plex_client()

        def build_library_index(section, *, genre_counts: Counter | None = None, listing: list | None = None):
            items = section.all()
            if listing is not None:
                listing.extend(items)
            return {965150: 2}

        plex.build_library_index.side_effect = build_library_index
        ctx = SimpleNamespace(plex=plex, index_cache=MagicMock(), progress=None)
        ctx.index_cache.get.side_effect = cache.get
        ctx.index_cache.set.side_effect = lambda key, value, ttl: cache.__setitem__(key, value)
        indexes._library_index(ctx, films, table=table)
        return plex

    def test_a_library_is_listed_once_for_both(self, tmp_path: Path):
        table, films = LibraryTable(tmp_path / "library.db"), section(listing("films"))

        self.build(table, films, {})

        films.all.assert_called_once()
        assert table.search("aftersun")

    def test_a_cached_index_still_fills_a_missing_table(self, tmp_path: Path):
        table, films, cache = LibraryTable(tmp_path / "library.db"), section(listing("films")), {}
        self.build(table, films, cache)
        table.path.unlink()

        plex = self.build(table, films, cache)

        plex.build_library_index.assert_not_called()
        assert table.search("aftersun")

    def test_a_table_that_cannot_be_written_does_not_fail_the_index(self, tmp_path: Path):
        table = LibraryTable(tmp_path / "no-such-folder" / "library.db")

        self.build(table, section(listing("films")), {})

        assert table.search("aftersun") == []
