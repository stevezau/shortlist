"""The agent's two searches when the library can also be searched by meaning."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from shortlist.engine.agent.history import Viewer
from shortlist.engine.agent.tools import THEIR_TASTE, Toolbox
from shortlist.engine.library.table import LibraryTable, TitleRow, TitleScores
from shortlist.engine.models import MediaType

NOW = int(datetime.now(UTC).timestamp())


def film(n: int, title: str, **kw) -> TitleRow:
    fields = {"year": 2000, "minutes": 100, "genres": "Drama", "rating": 7.0, "added_at": NOW, **kw}
    return TitleRow("1", n, n, MediaType.MOVIE, title, **fields)


ANCHOR = film(1, "Anchor", summary="A lighthouse keeper.")
WORDY = film(2, "Echo", summary="Another lighthouse keeper.")
FITS = film(3, "Quiet")
# Each fails exactly one filter of `FILTERS`.
MISFITS = [
    film(4, "Wrong genre", genres="Comedy"),
    film(5, "Left out genre", genres="Drama\nHorror"),
    film(6, "Too old", year=1950),
    film(7, "Too new", year=2030),
    film(8, "Too long", minutes=300),
    film(9, "Too poor", rating=2.0),
    film(10, "Added long ago", added_at=0),
    film(11, "No year", year=None),
    film(12, "No length", minutes=None),
    film(13, "No rating", rating=None),
    film(14, "No added date", added_at=None),
]
FILTERS = {
    "genres": ["drama"],
    "without_genres": ["Horror"],
    "year_from": 1990,
    "year_to": 2010,
    "max_minutes": 120,
    "min_rating": 5,
    "added_within_days": 30,
}


class FakeSimilar:
    """``SimilarTitles`` whose matches are ``rows``, after ``keep``; None when it cannot answer."""

    def __init__(self, rows: list[TitleRow] | None) -> None:
        self.rows = rows
        self.asked: list[dict] = []

    def _answer(self, kwargs):
        self.asked.append(kwargs)
        keep = kwargs.get("keep")
        return None if self.rows is None else [row for row in self.rows if keep is None or keep(row)]

    def matching(self, words, **kwargs):
        return self._answer(kwargs)

    def nearest(self, to, **kwargs):
        return self._answer({"to": to, **kwargs})


def tools(tmp_path, meaning, **kwargs) -> Toolbox:
    table = LibraryTable(tmp_path / "library.db")
    rows = [ANCHOR, WORDY, FITS, *MISFITS]
    table.replace_section("1", "sig", rows)
    table.save_ratings([(r.rating_key, r.tmdb_id, TitleScores(imdb=r.rating)) for r in rows])
    return Toolbox(table, media=(MediaType.MOVIE,), similar_titles=meaning, **kwargs)


def ids(tools: Toolbox, name: str, **arguments) -> list[str]:
    lines = tools.call(name, arguments).text.splitlines()
    return [line.split(" | ")[0] for line in lines if not line.startswith("Columns:")]


def test_every_search_filter_applies_to_the_matches_by_meaning(tmp_path):
    box = tools(tmp_path, FakeSimilar([*MISFITS, FITS]))

    assert ids(box, "search_library", words="lighthouse", **FILTERS) == ["m1", "m3", "m2"]


def test_an_answer_by_meaning_alone_says_the_words_were_not_found(tmp_path):
    box = tools(tmp_path, FakeSimilar([FITS]))

    answer = box.call("search_library", {"words": "submarines"}).text.splitlines()

    assert answer[0] == "No title has those words. The closest by description:"
    assert [line.split(" | ")[0] for line in answer[2:]] == ["m3"]
    assert "No title has" not in box.call("search_library", {"words": "lighthouse"}).text


def test_words_and_meaning_take_turns(tmp_path):
    box = tools(tmp_path, FakeSimilar([FITS]))

    assert ids(box, "search_library", words="Echo", sort="best match") == ["m2", "m3"]
    assert "slow, sad film" in box.specs()[0].description


@pytest.mark.parametrize(
    "arguments", [{"words": "lighthouse", "sort": "highest rated"}, {"genres": ["Drama"]}], ids=["sorted", "no words"]
)
def test_a_sorted_or_wordless_search_is_not_searched_by_meaning(tmp_path, arguments):
    similar = FakeSimilar([FITS])

    tools(tmp_path, similar).call("search_library", arguments)

    assert similar.asked == []


def test_similar_titles_takes_turns_with_tmdb(tmp_path):
    tmdb = MagicMock()
    tmdb.suggestions.return_value = [({"id": 2}, 1.0)]
    similar = FakeSimilar([FITS, film(20, "A show", summary="")])
    box = tools(tmp_path, similar, tmdb=tmdb, trending=False, similar=True)

    assert ids(box, "similar_titles", like="Anchor") == ["m2", "m3", "m20"]


def test_both_searches_use_words_when_meaning_cannot_answer(tmp_path):
    similar = FakeSimilar(None)
    box = tools(tmp_path, similar, similar=True)

    assert ids(box, "search_library", words="lighthouse") == ids(
        tools(tmp_path, None), "search_library", words="lighthouse"
    )
    assert ids(box, "similar_titles", like="Anchor")[0] == "m2"
    assert len(similar.asked) == 2


SHOW = TitleRow("1", 20, 20, MediaType.SHOW, "A show", year=2000)
#: What the person liked: a film, a show, and a film the library no longer holds.
LIKED = Viewer(liked=((1, MediaType.MOVIE), (20, MediaType.SHOW), (999, MediaType.MOVIE)))


def sort_of(box: Toolbox) -> dict:
    return box.specs()[0].schema["properties"]["sort"]


@pytest.mark.parametrize("sort", [THEIR_TASTE, "best match", ""])
def test_one_persons_search_without_words_is_in_order_of_their_taste(tmp_path, sort):
    similar = FakeSimilar([*MISFITS, FITS, WORDY])
    box = tools(tmp_path, similar, viewer=LIKED)

    answer = box.call("search_library", {"sort": sort, **FILTERS})

    assert answer.names == ("Quiet (2000)", "Echo (2000)")
    assert [row.title for row in similar.asked[0]["to"]] == ["Anchor"]


def test_their_taste_puts_only_titles_with_the_words_in_order(tmp_path):
    box = tools(tmp_path, FakeSimilar([FITS, WORDY]), viewer=LIKED)

    answer = box.call("search_library", {"words": "lighthouse", "sort": THEIR_TASTE})

    assert answer.names == ("Echo (2000)",)
    assert answer.asked == f"lighthouse, {THEIR_TASTE}"


def test_an_order_alone_is_recorded_as_the_order(tmp_path):
    answer = tools(tmp_path, FakeSimilar([FITS]), viewer=LIKED).call("search_library", {})

    assert (answer.asked, answer.order) == ("", THEIR_TASTE)


@pytest.mark.parametrize("arguments", [{"sort": "highest rated"}, {"words": "lighthouse"}], ids=["sorted", "words"])
def test_a_search_in_another_order_or_for_words_alone_does_not_ask_what_they_like(tmp_path, arguments):
    similar = FakeSimilar([FITS])

    tools(tmp_path, similar, viewer=LIKED).call("search_library", arguments)

    assert all("to" not in asked for asked in similar.asked)


def test_a_title_that_may_not_be_offered_is_not_in_the_order_of_their_taste(tmp_path):
    viewer = Viewer(liked=LIKED.liked, hidden=frozenset({(3, MediaType.MOVIE)}))

    assert ids(tools(tmp_path, FakeSimilar([FITS, WORDY]), viewer=viewer), "search_library") == ["m2"]


def test_a_search_for_both_kinds_matches_each_to_what_they_liked_of_it(tmp_path):
    similar = FakeSimilar([])
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section("1", "sig", [ANCHOR, SHOW])
    both = (MediaType.MOVIE, MediaType.SHOW)

    Toolbox(table, media=both, similar_titles=similar, viewer=LIKED).call("search_library", {})

    assert [(asked["media"], [row.title for row in asked["to"]]) for asked in similar.asked] == [
        (MediaType.MOVIE, ["Anchor"]),
        (MediaType.SHOW, ["A show"]),
    ]


def test_a_library_not_read_for_meaning_yet_falls_back_and_does_not_claim_their_taste(tmp_path):
    box = tools(tmp_path, FakeSimilar(None), viewer=LIKED)

    answer = box.call("search_library", {"sort": THEIR_TASTE})

    assert answer.found == len([ANCHOR, WORDY, FITS, *MISFITS])
    assert THEIR_TASTE not in answer.asked + answer.order


@pytest.mark.parametrize(
    ("similar", "viewer", "offered"),
    [
        (FakeSimilar([]), LIKED, True),
        (FakeSimilar([]), Viewer(), False),
        (FakeSimilar([]), None, False),
        (None, LIKED, False),
    ],
    ids=["a person", "nothing liked", "everyone", "switched off"],
)
def test_the_order_of_their_taste_is_offered_only_when_it_can_be_worked_out(tmp_path, similar, viewer, offered):
    sort = sort_of(tools(tmp_path, similar, viewer=viewer))

    assert (THEIR_TASTE in sort["enum"]) is offered
    assert ("default" in sort.get("description", "")) is offered


def test_similar_titles_on_a_show_row_can_start_from_a_film(tmp_path):
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section("1", "sig", [ANCHOR, SHOW])
    box = Toolbox(table, media=(MediaType.SHOW,), similar=True, similar_titles=FakeSimilar([SHOW]))

    assert ids(box, "similar_titles", like="Anchor (2000)") == ["s20"]
    assert box.call("check_titles", {"names": ["Anchor (2000)"]}).found == 0


@pytest.mark.parametrize("name", ["Rivals (2024)", "Rivals (2024) (2024)", "rivals 2024 (2024)"])
def test_a_title_with_its_year_in_its_own_name_is_found(tmp_path, name):
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section("1", "sig", [film(1, "Rivals (2024)", year=2024), film(2, "Rivals", year=1950)])

    answer = Toolbox(table, media=(MediaType.MOVIE,)).call("check_titles", {"names": [name]})

    assert answer.names == ("Rivals (2024)",)
