"""The owner's search of the library table."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from shortlist.engine.library.meaning import text_key, title_text
from shortlist.engine.library.similar import SimilarTitles
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.server.services.library import find
from tests.unit.engine.library.meaning_support import vector


@pytest.mark.parametrize(
    ("words", "shape"),
    [("heist", {"how": "words"}), ("", {"how": "filters", "total": 0})],
)
def test_with_no_table_the_answer_keeps_its_shape(words, shape):
    state = SimpleNamespace(run_service=SimpleNamespace(library_table=None, similar_titles=lambda: None))

    found = find.search(state, words, None, find.Filters(), "best")

    assert found == {"named": [], "close": [], "found": [], **shape}


def _row(key: int, name: str, **kwargs) -> TitleRow:
    defaults = {"section_key": "1", "tmdb_id": key, "media": MediaType.MOVIE, "summary": ""}
    return TitleRow(rating_key=key, title=name, **{**defaults, **kwargs})


#: Nearest to Heat first: Collateral, The Town, Kin (a show), Ronin.
HEAT = (_row(1, "Heat", year=1995), vector(1, 0, 0))
COLLATERAL = (_row(2, "Collateral", year=2004), vector(0.9, 0.1, 0))
TOWN = (_row(3, "The Town", year=2010), vector(0.8, 0.2, 0))
KIN = (_row(4, "Kin", year=2021, media=MediaType.SHOW), vector(0.7, 0.3, 0))
RONIN = (_row(5, "Ronin", year=1998), vector(0.5, 0.5, 0))
HELD = [HEAT, COLLATERAL, TOWN, KIN, RONIN]


def _state(tmp_path: Path, held: list[tuple[TitleRow, bytes]], *, compared: bool = True) -> SimpleNamespace:
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section("1", "sig", [row for row, _ in held])
    table.save_vectors([(text_key(title_text(row)), numbers) for row, numbers in held])
    similar = SimilarTitles(table, None) if compared else None
    return SimpleNamespace(run_service=SimpleNamespace(library_table=table, similar_titles=lambda: similar))


def _search(state, words: str, media: MediaType | None = None, sort: find.Sort = "best", **filters) -> dict:
    return find.search(state, words, media, find.Filters(**filters), sort)


def _names(titles: list[dict]) -> list[str]:
    return [title["title"] for title in titles]


def test_a_title_typed_by_its_name_brings_the_ones_like_it(tmp_path: Path):
    found = _search(_state(tmp_path, HELD), "  HEAT ")

    assert _names(found["named"]) == ["Heat"]
    assert _names(found["alike"]) == ["Collateral", "The Town", "Kin", "Ronin"]
    assert found["alike_to"] == {"title": "Heat", "year": 1995}


@pytest.mark.parametrize("words", ["hea", "heat wave", "a quiet week"])
def test_part_of_a_name_brings_none(tmp_path: Path, words: str):
    found = _search(_state(tmp_path, HELD), words)

    assert (found["alike"], found["alike_to"]) == ([], None)


def test_no_similarity_brings_none(tmp_path: Path):
    found = _search(_state(tmp_path, HELD, compared=False), "Heat")

    assert (found["alike"], found["alike_to"]) == ([], None)


def test_filters_kind_sort_and_what_was_ruled_out_apply(tmp_path: Path):
    state = _state(tmp_path, HELD)

    assert _names(_search(state, "Heat", year_from=2000)["alike"]) == ["Collateral", "The Town", "Kin"]
    assert _names(_search(state, "Heat", MediaType.SHOW)["alike"]) == ["Kin"]
    assert _names(_search(state, "Heat", sort="newest")["alike"]) == ["Kin", "The Town", "Collateral", "Ronin"]
    assert _names(_search(state, "Heat, without Ronin")["alike"]) == ["Collateral", "The Town", "Kin"]


def test_of_two_titles_with_one_name_the_sort_never_changes_which_they_are_like(tmp_path: Path):
    held = [(replace(HEAT[0], rating=8.0), HEAT[1]), *HELD[1:]]
    held.append((_row(6, "Heat", year=2013, rating=6.0), vector(0.95, 0.05, 0)))
    state = _state(tmp_path, held)

    for sort in ("best", "newest"):
        found = _search(state, "Heat", sort=sort)

        assert found["alike_to"] == {"title": "Heat", "year": 1995}
        assert "Heat" not in _names(found["alike"])


def test_no_title_is_listed_twice_and_no_more_than_the_limit_are_alike(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(find, "ALIKE_LIMIT", 2)
    # Both say the word, so the search by words finds them too.
    held = [
        HEAT,
        (replace(COLLATERAL[0], summary="Heat in Los Angeles."), COLLATERAL[1]),
        TOWN,
        (replace(RONIN[0], summary="The heat is on."), RONIN[1]),
    ]

    found = _search(_state(tmp_path, held), "Heat")

    assert _names(found["alike"]) == ["Collateral", "The Town"]
    assert _names(found["found"]) == ["Ronin"]
