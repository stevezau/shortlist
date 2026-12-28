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


@pytest.mark.parametrize(
    ("signature", "stale"),
    [("5:200", False), ("4:100:phabc", True), (None, True)],
    ids=["changed", "a stand-in was labelled", "nothing to tell by"],
)
def test_a_followed_library_is_listed_again_only_for_a_stand_in(held: LibraryTable, signature, stale):
    assert reader.is_stale(held, "1", "5:200")

    assert reader.is_stale(held, "1", signature, followed=True) is stale


def test_a_followed_library_is_still_listed_once_a_day_and_when_it_is_new(held: LibraryTable):
    assert reader.is_stale(held, "1", "4:100", followed=True, now=held.listed_at("1") + DAY + 1)
    assert reader.is_stale(held, "2", "4:100", followed=True)


def test_followed_libraries_that_changed_are_not_listed(held: LibraryTable):
    films = section(listing("films"))

    assert reader.refresh_library(held, plex_client("5:200"), [films], followed=True).unchanged == 1

    films.all.assert_not_called()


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


class TestALibraryThatChangedWhileItWasListed:
    """The listing is kept, but a caller that trusts live events lists the library again."""

    def listed(self, held: LibraryTable, *, during=None, moved: bool = False) -> bool:
        """List the library, with ``during`` happening before the listing is saved. Whether it is due again."""
        films, plex = section(listing("films")), plex_client()
        plex.library_moved.return_value = moved

        def read() -> list:
            items = listing("films")
            if during:
                during()
            return items

        films.all.side_effect = read
        assert reader.refresh_section(held, plex, films, "4:100") == held.counts().titles
        return reader.is_stale(held, "1", "4:100", followed=True)

    def test_a_quiet_listing_is_trusted(self, held: LibraryTable):
        assert not self.listed(held)

    def test_a_live_update_it_wrote_over_makes_it_due(self, held: LibraryTable):
        assert self.listed(held, during=lambda: held.update_titles("1", [], [2]))
        assert held.get([2]), "the listing began before the title was deleted"

    def test_a_change_plex_reports_makes_it_due(self, held: LibraryTable):
        assert self.listed(held, moved=True)

    def test_a_row_written_meanwhile_makes_nobody_else_list_it_again(self, held: LibraryTable):
        assert self.listed(held, moved=True)

        assert not reader.is_stale(held, "1", "4:100")
        assert reader.is_stale(held, "1", "4:100", changes="")  # the index job settles it

    def test_it_is_not_trusted_while_plex_is_still_being_asked(self, held: LibraryTable):
        films, plex, during = section(listing("films")), plex_client(), []

        def library_moved(_section) -> bool:
            during.append(reader.is_stale(held, "1", "4:100", followed=True))
            return False

        plex.library_moved.side_effect = library_moved
        reader.refresh_section(held, plex, films, "4:100")

        assert during == [True]
        assert not reader.is_stale(held, "1", "4:100", followed=True)

    def test_a_live_update_written_while_plex_is_asked_leaves_it_due(self, held: LibraryTable):
        films, plex = section(listing("films")), plex_client()

        def library_moved(_section) -> bool:
            held.update_titles("1", [], [2])
            return False

        plex.library_moved.side_effect = library_moved
        reader.refresh_section(held, plex, films, "4:100")

        assert reader.is_stale(held, "1", "4:100", followed=True)

    def test_the_first_listing_of_all_is_trusted(self, table: LibraryTable):
        assert not self.listed(table)

    def test_a_listing_read_by_the_caller_is_checked_from_before_it_was_read(self, held: LibraryTable):
        films, plex, since = section(listing("films")), plex_client(), held.revision()
        items = listing("films")
        held.update_titles("1", [], [2])

        reader.refresh_section(held, plex, films, "4:100", listing=items, since=since)

        assert reader.is_stale(held, "1", "4:100", followed=True)


@pytest.mark.parametrize(("stand_ins", "stale"), [(None, True), (frozenset(), False)])
def test_an_update_that_could_not_read_the_stand_ins_makes_the_library_due(held: LibraryTable, stand_ins, stale):
    plex = plex_client(trailers=stand_ins)
    plex.library_items.return_value = [i for i in listing("films") if i._data.get("ratingKey") == "2"]

    reader.refresh_titles(held, plex, section(listing("films")), [2])

    assert reader.is_stale(held, "1", "4:100", followed=True) is stale
