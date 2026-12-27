from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType


def row(rating_key: int, title: str, **kwargs) -> TitleRow:
    defaults = {"section_key": "1", "tmdb_id": rating_key + 1000, "media": MediaType.MOVIE}
    return TitleRow(rating_key=rating_key, title=title, **{**defaults, **kwargs})


def titles(rows: list[TitleRow]) -> list[str]:
    return [r.title for r in rows]


@pytest.fixture
def table(tmp_path: Path) -> LibraryTable:
    built = LibraryTable(tmp_path / "library.db")
    built.replace_section(
        "1",
        "a",
        [
            row(1, "Quiet Harbour", summary="A heist goes wrong.", genres="Drama", year=1999, minutes=95, rating=9.0),
            row(2, "The Heist", summary="A crew.", genres="Crime\nComedy", year=2010, minutes=130, rating=5.0),
            row(3, "Untimed", genres="Comedy", people="Ana Example"),
        ],
    )
    return built


class TestSearch:
    def test_a_title_hit_ranks_above_a_plot_hit(self, table: LibraryTable):
        assert titles(table.search("heist")) == ["The Heist", "Quiet Harbour"]

    def test_any_word_may_match_and_more_matches_rank_higher(self, table: LibraryTable):
        # What an AI types: several words, stemmed, one of which no title has.
        assert titles(table.search("clever heists crew"))[0] == "The Heist"

    def test_common_words_do_not_match_everything(self, table: LibraryTable):
        assert titles(table.search("a film about the heist")) == titles(table.search("heist"))

    def test_a_title_made_of_common_words_is_still_found(self, table: LibraryTable):
        table.replace_section("9", "s", [row(9, "It")])
        assert "It" in titles(table.search("it"))

    def test_people_are_searched(self, table: LibraryTable):
        assert titles(table.search("ana example")) == ["Untimed"]

    def test_no_words_lists_by_rating(self, table: LibraryTable):
        assert titles(table.search("")) == ["Quiet Harbour", "The Heist", "Untimed"]

    @pytest.mark.parametrize(
        ("filters", "expected"),
        [
            ({"genres": ["comedy"]}, ["The Heist", "Untimed"]),
            ({"genres": ["com"]}, []),
            ({"year_from": 2000}, ["The Heist"]),
            ({"year_to": 2000}, ["Quiet Harbour"]),
            ({"max_minutes": 100}, ["Quiet Harbour"]),
            ({"media": MediaType.SHOW}, []),
            ({"limit": 1}, ["Quiet Harbour"]),
            ({"limit": 0}, []),
        ],
    )
    def test_filters(self, table: LibraryTable, filters: dict, expected: list[str]):
        assert titles(table.search(**filters)) == expected

    @pytest.mark.parametrize(
        "words",
        ['"', 'heist"', "*", "NEAR(", "title:heist", "a AND (", "-crew", "é 映画", "🎬", "\x00", "\udcff", "x " * 500],
    )
    def test_odd_words_never_raise(self, table: LibraryTable, words: str):
        assert isinstance(table.search(words), list)

    def test_punctuation_alone_matches_nothing(self, table: LibraryTable):
        assert table.search("*") == []

    def test_a_title_in_two_libraries_is_listed_once(self, table: LibraryTable):
        table.replace_section("2", "b", [row(50, "The Heist", section_key="2", tmdb_id=1002)])

        assert titles(table.search("heist")).count("The Heist") == 1


class TestFiltersAndSorts:
    def test_without_genres_and_a_lowest_rating(self, table: LibraryTable):
        assert titles(table.search(without_genres=["comedy"])) == ["Quiet Harbour"]
        assert titles(table.search(min_rating=6)) == ["Quiet Harbour"]

    def test_added_since_leaves_out_older_and_undated(self, table: LibraryTable):
        table.replace_section("2", "s", [row(5, "Fresh", added_at=2000), row(6, "Stale", added_at=10)])

        assert titles(table.search(added_since=1000)) == ["Fresh"]

    @pytest.mark.parametrize(
        ("sort", "first"),
        [
            ("newest added", "Fresh"),
            ("newest release", "The Heist"),
            ("highest rated", "Quiet Harbour"),
            ("shortest", "Quiet Harbour"),
            ("nonsense", "Quiet Harbour"),
        ],
    )
    def test_each_sort(self, table: LibraryTable, sort: str, first: str):
        table.replace_section("2", "s", [row(5, "Fresh", added_at=2000)])

        assert titles(table.search(sort=sort))[0] == first

    def test_a_title_passed_over_does_not_count_towards_the_limit(self, table: LibraryTable):
        found = table.search(limit=1, keep=lambda r: r.title != "Quiet Harbour")

        assert titles(found) == ["The Heist"]


class TestLookups:
    def test_get_keeps_the_order_asked_and_leaves_out_unknown_keys(self, table: LibraryTable):
        assert titles(table.get([3, 99, 1])) == ["Untimed", "Quiet Harbour"]


class TestRebuild:
    def test_a_rebuild_replaces_only_its_own_library(self, table: LibraryTable):
        table.replace_section("2", "b", [row(50, "Elsewhere", section_key="2")])
        table.replace_section("1", "c", [row(4, "New Arrival")])

        assert sorted(titles(table.search())) == ["Elsewhere", "New Arrival"]
        assert table.signature("1") == "c"
        assert table.search("heist") == []

    def test_a_rebuild_that_dies_half_way_leaves_the_old_rows(self, table: LibraryTable):
        with pytest.raises(sqlite3.Error):
            table.replace_section("1", "c", [row(4, "New Arrival"), row(5, None)])

        assert table.signature("1") == "a"
        assert len(table.search()) == 3
        assert titles(table.search("heist")) == ["The Heist", "Quiet Harbour"]

    def test_dropping_a_library_the_server_no_longer_has(self, table: LibraryTable):
        table.drop_sections(["2"])

        assert table.section_keys() == set()
        assert table.search("heist") == []

    def test_a_missing_file_reads_as_empty(self, tmp_path: Path):
        table = LibraryTable(tmp_path / "library.db")

        assert table.search("heist") == []
        assert table.signature("1") is None
        assert not table.path.exists()

    @pytest.mark.parametrize("read_first", [True, False])
    def test_a_corrupt_file_is_rebuilt(self, tmp_path: Path, read_first: bool):
        table = LibraryTable(tmp_path / "library.db")
        table.path.write_bytes(b"not a database at all " * 200)
        if read_first:
            assert table.search("heist") == []

        table.replace_section("1", "a", [row(1, "The Heist")])

        assert titles(table.search("heist")) == ["The Heist"]

    def test_searching_from_two_threads_during_a_swap_sees_one_whole_library(self, table: LibraryTable):
        done = threading.Event()
        seen: list[int] = []

        def search() -> None:
            while not done.is_set():
                seen.append(len(table.search(limit=100)))

        threads = [threading.Thread(target=search) for _ in range(2)]
        for thread in threads:
            thread.start()
        for turn in range(20):
            size = 3 if turn % 2 else 30
            table.replace_section("1", str(turn), [row(n, f"Title {n}") for n in range(size)])
        done.set()
        for thread in threads:
            thread.join()

        assert set(seen) <= {3, 30}


def test_a_name_is_found_among_many_titles_that_only_mention_it(tmp_path):
    table = LibraryTable(tmp_path / "names.db")
    crowd = [
        TitleRow(str(n), 1, n, MediaType.MOVIE, f"Film {n}", summary="home home home", rating=9.0) for n in range(2, 90)
    ]
    named = [
        TitleRow("1", 1, 1, MediaType.MOVIE, "Home", rating=2.0),
        TitleRow("90", 1, 90, MediaType.SHOW, "Home Again", rating=9.0),
    ]
    table.replace_section("1", "sig", [*crowd, *named])

    assert [row.title for row in table.by_name("home")] == ["Home", "Home Again"]
    assert [row.title for row in table.by_name("HOME again")] == ["Home Again"]
    assert [row.title for row in table.by_name("home", MediaType.MOVIE)] == ["Home"]
    assert table.by_name('"* (') == []
