from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest

from shortlist.engine.library.table import LibraryTable, TitleRow, TitleScores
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


def test_titles_lists_each_once_however_many_libraries_hold_it(table: LibraryTable):
    table.replace_section("2", "b", [row(11, "Quiet Harbour", section_key="2", tmdb_id=1001), row(12, "Second")])
    assert sorted(titles(table.titles())) == ["Quiet Harbour", "Second", "The Heist", "Untimed"]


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
        table.save_ratings([(1, 1001, TitleScores(imdb=8.0)), (2, 1002, TitleScores(imdb=5.0))])

        assert titles(table.search(without_genres=["comedy"])) == ["Quiet Harbour"]
        assert titles(table.search(min_rating=6)) == ["Quiet Harbour"]

    def test_critics_and_audience_ranges(self, table: LibraryTable):
        scores = [(1, 1001, TitleScores(rt_critic=9.0, rt_audience=5.0)), (2, 1002, TitleScores(rt_critic=4.0))]
        table.save_ratings(scores)

        assert table.passing(critics=(8.0, None)) == {1}
        assert table.passing(critics=(None, 4.0)) == {2}
        assert table.passing(critics=(4.0, 9.0)) == {1, 2}
        assert table.passing(audience=(None, 10.0)) == {1}
        assert table.passing(critics=(None, 9.0), audience=(6.0, None)) == set()

    def test_a_close_spelling_is_looked_for_past_the_names_a_filter_drops(self, table: LibraryTable):
        near = [row(n, f"The Lantern{letter}", tmdb_id=n, year=1950) for n, letter in enumerate("abcd", start=60)]
        table.replace_section("2", "s", [*near, row(70, "The Lantornne", tmdb_id=70, year=2020)])

        assert titles(table.by_close_name("the lantern", year_from=2000)) == ["The Lantornne"]

    @pytest.mark.parametrize("typed", ["heits", "the heits", "Heits "])
    def test_a_close_spelling_is_found_without_its_first_the(self, table: LibraryTable, typed: str):
        assert titles(table.by_close_name(typed)) == ["The Heist"]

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


#: The tables as the release before scores made them: no added columns and no `ratings`.
_VERSION_2 = """
CREATE TABLE sections (section_key TEXT PRIMARY KEY, signature TEXT NOT NULL, listed_at INTEGER NOT NULL);
CREATE TABLE vectors (text_key TEXT PRIMARY KEY, vector BLOB NOT NULL, used_at INTEGER NOT NULL);
CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE titles (
    id INTEGER PRIMARY KEY, section_key TEXT NOT NULL, rating_key INTEGER NOT NULL, tmdb_id INTEGER NOT NULL,
    media TEXT NOT NULL, title TEXT NOT NULL, year INTEGER, minutes INTEGER, summary TEXT NOT NULL,
    genres TEXT NOT NULL, people TEXT NOT NULL, rating REAL, added_at INTEGER, slug TEXT NOT NULL,
    directors TEXT NOT NULL, "cast" TEXT NOT NULL, tagline TEXT NOT NULL, genre_keys TEXT NOT NULL,
    text_key TEXT NOT NULL
);
CREATE VIRTUAL TABLE titles_fts USING fts5(title, summary, genres, people, tokenize='porter unicode61');
INSERT INTO sections VALUES ('1', '4:100', 1);
INSERT INTO titles VALUES (1, '1', 1, 1001, 'movie', 'Harbour', 1999, 95, '', '', '', 7.0, 1, '', '', '', '',
    char(10) || char(10), 'k');
INSERT INTO titles_fts (rowid, title, summary, genres, people) VALUES (1, 'Harbour', '', '', '');
INSERT INTO vectors VALUES ('k', x'00', 1);
PRAGMA user_version = 2;
"""


def test_a_version_2_file_keeps_search_and_vectors_and_asks_for_a_relist(tmp_path: Path):
    path = tmp_path / "library.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(_VERSION_2)
    table = LibraryTable(path)

    assert titles(table.search("harbour")) == ["Harbour"]
    assert table.vectors_for(["k"]) == {"k": b"\x00"}
    assert table.signature("1") == ""
    table.replace_section("1", "4:100", [row(1, "Harbour", countries="France")])
    assert titles(table.search(countries=["france"])) == ["Harbour"]


def test_ratings_survive_a_relist(table: LibraryTable):
    table.save_ratings([(1, 1001, TitleScores(imdb=8.1, rt_critic=8.7, rt_audience=9.2, tmdb=7.4))])

    table.replace_section("1", "b", [row(1, "Quiet Harbour"), row(2, "The Heist", tmdb_id=5)])

    held = table.get([1])[0]
    assert (held.imdb, held.rt_critic, held.rt_audience, held.tmdb_rating) == (8.1, 8.7, 9.2, 7.4)


def _full(*genres: str, countries: tuple[str, ...] = ()) -> TitleScores:
    return TitleScores(imdb=7.0, genres=genres, countries=countries)


class TestGenresAListingLeavesOut:
    """A listing gives the first two genres and countries; the read that brings the scores gives them all."""

    LISTED = "Action\nAdventure"

    @pytest.fixture
    def table(self, tmp_path: Path) -> LibraryTable:
        built = LibraryTable(tmp_path / "library.db")
        built.replace_section("1", "a", [row(1, "Old Tomb", genres=self.LISTED, countries="France\nSpain")])
        built.save_ratings(
            [(1, 1001, _full("Action", "Adventure", "Horror", countries=("France", "Spain", "Malta")))],
        )
        return built

    def test_every_filter_and_a_word_search_use_them(self, table: LibraryTable):
        assert titles(table.search(genres=["horror"])) == ["Old Tomb"]
        assert titles(table.search(countries=["malta"])) == ["Old Tomb"]
        assert titles(table.search(without_genres=["Horror"])) == []
        assert titles(table.search("horror")) == ["Old Tomb"]
        assert table.count(genres=["Horror"]) == 1
        assert table.facets(None).genres == ["Action", "Adventure", "Horror"]
        assert table.genre_counts("1") == {"Action": 1, "Adventure": 1, "Horror": 1}

    def test_they_survive_a_relist_and_an_update(self, table: LibraryTable):
        listed = row(1, "Old Tomb", genres=self.LISTED, countries="France\nSpain")

        table.replace_section("1", "b", [listed])
        assert titles(table.search(genres=["horror"])) == ["Old Tomb"]
        assert table.unrated(0) == []
        assert table.update_titles("1", [listed], gone=[]) == 0, "nothing the listing shows has changed"
        assert titles(table.search(genres=["horror"])) == ["Old Tomb"]
        assert table.unrated(1) == [(1, 1001)], "a later genre may have, and the read after this can fail"

    @pytest.mark.parametrize(
        ("genres", "countries"),
        [("Comedy\nAction", "France\nSpain"), ("Action", "France\nSpain"), ("", "France\nSpain"), (LISTED, "Peru")],
    )
    def test_an_edit_in_plex_drops_them_and_asks_again(self, table: LibraryTable, genres: str, countries: str):
        table.replace_section("1", "b", [row(1, "Old Tomb", genres=genres, countries=countries)])

        held = table.get([1])[0]
        assert (held.genres, held.countries) == (genres, countries)
        assert table.unrated(0) == [(1, 1001)]

    @pytest.mark.parametrize("genres", [("Action", "Adventure", "Family"), ("Comedy", "Family"), ("Action",), ()])
    def test_a_later_read_wins_over_the_older_listing(self, table: LibraryTable, genres: tuple[str, ...]):
        table.save_ratings([(1, 1001, _full(*genres, countries=("France",)))])

        held = table.get([1])[0]
        assert (held.genres, held.countries) == ("\n".join(genres), "France")
        assert titles(table.search("horror")) == []
        assert table.unrated(0) == []

    def test_they_go_with_the_title(self, table: LibraryTable):
        table.replace_section("1", "b", [])
        table.replace_section("1", "c", [row(1, "Old Tomb", genres=self.LISTED, countries="France\nSpain")])

        assert table.get([1])[0].genres == self.LISTED

    def test_the_vector_stays_the_same(self, table: LibraryTable, tmp_path: Path):
        """It is made from the first two genres, so reading the rest must not send every title to be read again."""
        before = LibraryTable(tmp_path / "listed.db")
        before.replace_section("1", "a", [row(1, "Old Tomb", genres=self.LISTED, countries="France\nSpain")])

        assert table.missing_texts(-1) == before.missing_texts(-1)

    def test_a_title_plex_left_out_keeps_the_listed_ones_and_is_not_asked_again(self, tmp_path: Path):
        table = LibraryTable(tmp_path / "left-out.db")
        table.replace_section("1", "a", [row(1, "Old Tomb", genres=self.LISTED)])

        table.save_ratings([(1, 1001, TitleScores())])

        assert table.get([1])[0].genres == self.LISTED
        assert table.unrated(0) == []

    def test_a_later_read_that_leaves_the_title_out_does_not_wipe_them(self, table: LibraryTable):
        table.save_ratings([(1, 1001, TitleScores())])
        table.replace_section("1", "b", [row(1, "Old Tomb", genres=self.LISTED, countries="France\nSpain")])

        assert titles(table.search(genres=["horror"], countries=["malta"])) == ["Old Tomb"]

    def test_another_title_given_the_same_rating_key_does_not_get_them(self, table: LibraryTable):
        table.replace_section("1", "b", [row(1, "New Tomb", tmdb_id=5, genres=self.LISTED)])

        assert table.get([1])[0].genres == self.LISTED
        assert table.unrated(0) == [(1, 5)]

        table.save_ratings([(1, 5, TitleScores())])
        assert table.unrated(0) == [], "left out of the read, so it waits its turn"

    def test_a_file_from_before_they_were_kept_reads_them_without_a_relist(self, table: LibraryTable):
        with closing(sqlite3.connect(table.path)) as conn:
            conn.execute("DROP TABLE full_tags")
            conn.commit()
        opened = LibraryTable(table.path)

        assert opened.unrated(0) == [(1, 1001)]
        assert opened.signature("1") == "a", "listing every library again would cost minutes for nothing"


def _scored(table: LibraryTable) -> list[int]:
    with closing(sqlite3.connect(table.path)) as conn:
        return [key for (key,) in conn.execute("SELECT rating_key FROM ratings ORDER BY rating_key")]


def test_a_title_no_library_holds_loses_its_scores(tmp_path: Path):
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section("1", "a", [row(1, "Quiet Harbour"), row(3, "The Heist")])
    table.replace_section("2", "a", [row(20, "Night Bus", section_key="2")])
    table.save_ratings([(key, 1000 + key, TitleScores(imdb=8.0)) for key in (1, 3, 20)])

    table.replace_section("1", "b", [row(1, "Quiet Harbour")])
    assert _scored(table) == [1, 20]

    table.drop_sections(["1"])
    assert _scored(table) == [1]


def test_the_first_read_of_a_current_file_does_not_wait_for_a_writer(table: LibraryTable):
    """A relist of a big library holds the write lock for a while, and a search must still answer."""
    opened_again = LibraryTable(table.path)
    with closing(sqlite3.connect(table.path, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        started = time.monotonic()

        assert titles(opened_again.search("harbour")) == ["Quiet Harbour"]
        assert time.monotonic() - started < 5


def test_a_title_with_no_imdb_score_fails_rated_at_least(table: LibraryTable):
    table.save_ratings([(1, 1001, TitleScores(imdb=8.0)), (2, 1002, TitleScores(tmdb=9.9))])

    assert titles(table.search(min_rating=1)) == ["Quiet Harbour"]
    assert table.passing(min_rating=1) == {1}


def test_age_rating_country_and_years_filter(table: LibraryTable):
    table.replace_section(
        "1",
        "b",
        [
            row(1, "Fits", year=2000, content_rating="PG", countries="France\nSpain"),
            row(2, "Older", year=1980, content_rating="PG", countries="Spain"),
            row(3, "Adult", year=2000, content_rating="R", countries="Spain"),
            row(4, "Elsewhere", year=2000, content_rating="PG", countries="Japan"),
        ],
    )

    found = table.search(age_ratings=["PG"], countries=["spain"], year_from=1990, year_to=2010)

    assert titles(found) == ["Fits"]
