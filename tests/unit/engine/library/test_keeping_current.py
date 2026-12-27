"""The reader's daily relist and its read of a few titles."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from shortlist.engine.library import reader
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import MediaType
from tests.unit.engine.library.reader_support import listing, plex_client, section

DAY = 86_400


@pytest.fixture
def table(tmp_path: Path) -> LibraryTable:
    return LibraryTable(tmp_path / "library.db")


@pytest.fixture
def held(table: LibraryTable) -> LibraryTable:
    reader.refresh_library(table, plex_client(), [section(listing("films"))])
    return table


def test_the_new_fields_are_read_apart():
    film = {r.title: r for r in reader.title_rows(listing("films"), "1", MediaType.MOVIE)}["Aftersun"]

    assert film.directors == "Charlotte Wells"
    assert film.cast.split("\n")[0] == "Paul Mescal"
    element = next(i._data for i in listing("films") if i._data.get("title") == "Aftersun")
    assert film.tagline == (element.get("tagline") or "")


def test_a_library_is_stale_a_day_after_its_last_listing(held: LibraryTable):
    listed = held.listed_at("1")

    assert not reader.is_stale(held, "1", "4:100", now=listed + DAY)
    assert reader.is_stale(held, "1", "4:100", now=listed + DAY + 1)
    assert not reader.is_stale(held, "1", "4:100", now=time.time())


def test_a_few_titles_are_updated_and_the_missing_ones_removed(held: LibraryTable):
    films, plex = section(listing("films")), plex_client()
    returned = [i for i in listing("films") if i._data.get("ratingKey") == "2"]
    returned[0]._data.set("summary", "Edited.")
    plex.library_items.return_value = returned
    gone = next(int(i._data.get("ratingKey")) for i in listing("films") if i._data.get("ratingKey") != "2")

    assert reader.refresh_titles(held, plex, films, [2, gone]) == 2

    assert held.get([2])[0].summary == "Edited."
    assert held.get([gone]) == []
    films.all.assert_not_called()


def test_a_stand_in_is_removed(held: LibraryTable):
    plex = plex_client(trailers=frozenset({2}))
    plex.library_items.return_value = [i for i in listing("films") if i._data.get("ratingKey") == "2"]

    reader.refresh_titles(held, plex, section([]), [2])

    assert held.get([2]) == []


def test_a_failed_read_changes_nothing_and_raises(held: LibraryTable):
    plex = plex_client()
    plex.library_items.side_effect = RuntimeError("Plex is down")
    before = held.revision()

    with pytest.raises(RuntimeError):
        reader.refresh_titles(held, plex, section([]), [2])

    assert held.revision() == before


def test_a_library_the_table_does_not_hold_is_not_read(table: LibraryTable):
    plex = MagicMock()

    assert reader.refresh_titles(table, plex, section([]), [2]) == 0
    plex.library_items.assert_not_called()
