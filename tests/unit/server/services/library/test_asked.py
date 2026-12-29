"""Reading "like X" and "without X" out of a search of the library."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.server.services.library.asked import GENRE_ALIASES, read

FILM, SHOW = MediaType.MOVIE, MediaType.SHOW


def _row(key: int, title: str, *, media=FILM, genres="Drama", summary="", people="", year=2001) -> TitleRow:
    return TitleRow(
        section_key="1",
        rating_key=key,
        tmdb_id=key,
        media=media,
        title=title,
        genres=genres,
        summary=summary,
        people=people,
        year=year,
    )


@pytest.fixture
def table(tmp_path) -> LibraryTable:
    held = LibraryTable(tmp_path / "library.db")
    held.replace_section(
        "1",
        "sig",
        [
            _row(1, "The Matrix", genres="Science Fiction", year=1999),
            _row(2, "The Matrix Reloaded", genres="Science Fiction", year=2003),
            _row(3, "Inception", genres="Science Fiction"),
            _row(4, "Star Wars: Episode IV - A New Hope", genres="Science Fiction"),
            _row(5, "Star Wars: Episode V - The Empire Strikes Back", genres="Science Fiction"),
            _row(6, "Humans", media=SHOW),
            _row(7, "Not Another Teen Movie", genres="Comedy"),
            _row(8, "Home Alone", genres="Comedy"),
            _row(9, "Big", genres="Comedy", people="Tom Hanks\nPenny Marshall"),
            _row(10, "Graveyard Shift", genres="Horror", summary="A town is overrun by zombies."),
            _row(11, "Dune", year=1984),
            _row(12, "Dune", year=2021),
            _row(13, "Up", genres="Animation"),
            _row(14, "Step Up", genres="Drama"),
            _row(15, "Wizards: Tales of Arcadia", genres="Animation"),
            _row(16, "The Old Tower", summary="Two wizards fall out."),
            _row(22, "Bad Boys"),
            _row(23, "Bad Boys II"),
            _row(18, "As Good as It Gets"),
            _row(19, "So Long, Marianne", media=SHOW),
            _row(20, "The Fall", genres="Family"),
            _row(21, "Pond", genres="Children"),
            _row(17, "The Orchard", summary="The last humans plant a tree."),
        ],
    )
    return held


def _read(table: LibraryTable, words: str) -> tuple[str, list[tuple[str, str]]]:
    asked = read(table, words)
    return asked.words, [(part.kind, part.name) for part in asked.parts]


@pytest.mark.parametrize(
    ("words", "left", "parts"),
    [
        ("like the matrix", "", [("like", "The Matrix")]),
        ("not the matrix", "", [("without", "The Matrix")]),
        (
            "films like the matrix but not inception",
            "",
            [("like", "The Matrix"), ("without", "Inception"), ("media", "Films")],
        ),
        ("something similar to matrix?", "", [("like", "The Matrix")]),
        ("comedies like home alone", "comedies", [("like", "Home Alone")]),
        ("space battles, like star wars", "space battles", [("like", "star wars")]),
        ("like inception and the matrix", "", [("like", "Inception"), ("like", "The Matrix")]),
        ("not like inception", "", [("without", "Inception")]),
        ("like dune 2021", "", [("like", "Dune")]),
        ("comedies without tom hanks", "comedies", [("without", "tom hanks")]),
        ("movies without horror", "", [("without", "Horror"), ("media", "Films")]),
        ("like the matrix without sci-fi", "", [("like", "The Matrix"), ("without", "Science Fiction")]),
        ("small towns, no zombies", "small towns", [("without", "zombies")]),
        ("small towns, no wizards", "small towns", [("without", "wizards")]),
        ("small towns, but not overrun", "small towns", [("without", "overrun")]),
        ("films, no cartoons", "", [("without", "Animation"), ("media", "Films")]),
        ("films like up without the horror", "", [("like", "Up"), ("without", "Horror"), ("media", "Films")]),
        ("like the matrix but not as scary", "", [("like", "The Matrix")]),
        ("like the matrix but not as good", "", [("like", "The Matrix")]),
        ("like the matrix but not as scary and set in space", "set in space", [("like", "The Matrix")]),
        ("like the matrix, set in a city with no law", "set in a city with no law", [("like", "The Matrix")]),
        ("like inception but nothing like the matrix", "", [("like", "Inception"), ("without", "The Matrix")]),
        # Two genres go, so it is called what was typed.
        ("films without kids", "", [("without", "kids"), ("media", "Films")]),
        ("like the matrix but not as scary, set in space", "set in space", [("like", "The Matrix")]),
        ("show me something like the matrix", "", [("like", "The Matrix")]),
        ("show me horror without zombies", "horror", [("without", "zombies")]),
        ("a show like humans", "", [("like", "Humans"), ("media", "Shows")]),
        ("talk show comedies like home alone", "talk show comedies", [("like", "Home Alone")]),
        ("like the matrx", "", [("like", "The Matrix")]),
    ],
)
def test_what_is_read_out_of_a_search(table, words, left, parts):
    assert _read(table, words) == (left, parts)


@pytest.mark.parametrize(
    "words",
    [
        "not another teen movie",  # A title of its own.
        "robots talking like humans",  # A story, though Humans is a show.
        "a man without a past",
        "people who are not up to it",
        "films like nothing you have seen",
        "funny but not scary",  # No title says it is scary, so nothing could be left out.
        "small towns, but not too overrun",
        "small towns not overrun",
        "films, no longer than 2 hours",
        "without a trace",
        "films, not so long",
        "no zombies",  # As "no escape" is: a title they don't have, more likely than a whole library but for one.
        "heist",
        "like",
        "not ",
    ],
)
def test_anything_unsure_stays_as_words(table, words):
    asked = read(table, words)

    assert (asked.words, asked.parts) == (words, [])
    assert not asked.like and not asked.titles and not asked.rating_keys


def test_the_title_named_is_not_an_answer_to_what_is_like_it(table):
    asked = read(table, "like the matrix")

    assert [row.title for row in asked.like] == ["The Matrix"]
    assert (FILM, 1) in asked.titles


def test_a_plain_no_leaves_out_the_thing_as_well_as_the_title_called_that(table):
    asked = read(table, "small towns, no humans")
    assert asked.titles == {(SHOW, 6)} and asked.rating_keys == {6, 17}


def test_a_thing_ruled_out_goes_by_what_titles_say_and_not_by_one_titles_name(table):
    assert read(table, "small towns, no wizards").rating_keys == {15, 16}


def test_leaving_a_title_out_leaves_out_the_ones_that_continue_it(table):
    assert read(table, "films without the matrix").titles == {(FILM, 1), (FILM, 2)}
    assert read(table, "films without up").titles == {(FILM, 13)}, "Step Up is another film"


def test_without_a_title_that_starts_with_a_word_like_bad_leaves_out_its_sequels(table):
    assert read(table, "films without bad boys").titles == {(FILM, 22), (FILM, 23)}


def test_a_year_picks_one_of_two_titles_with_the_same_name(table):
    assert [row.year for row in read(table, "like dune (1984)").like] == [1984]


def test_taking_a_part_off_leaves_a_search_that_reads_the_same_way(table):
    view = read(table, "funny films like the matrix but not inception").view()
    rests = {part["name"]: part["rest"] for part in view["parts"]}

    assert rests["The Matrix"] == "funny, without inception, films"
    assert _read(table, rests["The Matrix"]) == ("funny", [("without", "Inception"), ("media", "Films")])
    assert _read(table, rests["Inception"]) == ("funny", [("like", "The Matrix"), ("media", "Films")])
    assert _read(table, rests["Films"]) == ("funny", [("like", "The Matrix"), ("without", "Inception")])


def test_taking_off_the_only_part_leaves_nothing(table):
    assert read(table, "not the matrix").view()["parts"][0]["rest"] == ""


def test_a_genre_has_the_same_other_names_here_and_in_the_search_box():
    source = (Path(__file__).parents[5] / "web/src/lib/library-query.ts").read_text(encoding="utf-8")
    listed = re.search(r"const ALIASES: .*? = (\[.*?\n\]);", source, re.DOTALL)
    assert listed is not None
    theirs = json.loads(re.sub(r",(\s*\])", r"\1", listed[1]))

    assert theirs == [[list(typed), list(names)] for typed, names in GENRE_ALIASES]
