"""AI names similar titles: what the provider is told, what is saved and who pays for it. No network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType, Seed
from shortlist.engine.picking.ai_similar import SimilarBudget, SimilarLists, telling_words

SOURCE = Seed(tmdb_id=1, title="Heat", media_type=MediaType.MOVIE)


class Curator:
    """Names two titles, then chooses whichever ids it is told to."""

    can_complete = True
    last_tokens = 50
    last_output_tokens = 10

    def __init__(self, chosen: list[int]) -> None:
        self.prompts: list[str] = []
        self.chosen = chosen

    def complete(self, system: str, user: str, *, max_tokens=None) -> str:
        self.prompts.append(f"{system}\n{user}")
        if user.startswith("Name "):
            return json.dumps([{"title": "Ronin", "year": 1998}, {"title": "Not Here", "year": 2001}])
        return json.dumps([{"id": i, "reason": "A *tense* heist."} for i in self.chosen])


class Tmdb:
    def suggestions(self, tmdb_id, media_type):
        return [({"id": 3}, 1.0)]

    def search_all(self, title, media_type):
        return [{"id": 77, "title": "Not Here", "release_date": "2001-01-01"}] if title == "Not Here" else []


class Store:
    def __init__(self) -> None:
        self.saved: dict[tuple[int, MediaType], list[dict]] = {}

    def get(self, tmdb_id, media):
        return self.saved.get((tmdb_id, media))

    def save(self, tmdb_id, media, model, titles, tokens):
        self.saved[(tmdb_id, media)] = titles


@pytest.fixture
def table(tmp_path: Path) -> LibraryTable:
    table = LibraryTable(tmp_path / "library.db")
    films = [(1, "Heat", 1995), (2, "Ronin", 1998), (3, "Thief", 1981)]
    table.replace_section(
        "1",
        "sig",
        [TitleRow("1", 100 + i, i, MediaType.MOVIE, t, year=y, genres="Crime\nScience Fiction") for i, t, y in films],
    )
    return table


def lists(table, curator, store=None, **kwargs) -> SimilarLists:
    return SimilarLists(
        store=store or Store(),
        curator=curator,
        tmdb=Tmdb(),
        table=table,
        section_keys={"1"},
        budget=kwargs.pop("budget", SimilarBudget()),
        **kwargs,
    )


def test_a_title_with_many_genres_is_still_searched_for_by_its_people_and_plot():
    genres = "\n".join(f"Genre{n}" for n in range(30))
    film = TitleRow("1", 1, 1, MediaType.MOVIE, "Film", genres=genres, people="Ana Example", summary="A lighthouse.")

    assert telling_words(film) == "Genre0 Genre1 Example lighthouse"


def test_a_list_holds_the_chosen_library_titles_and_the_missing_ones_named(table):
    store = Store()

    got = lists(table, Curator([2, 3, 999]), store).for_title(SOURCE)

    assert [(e["tmdb_id"], e["reason"]) for e in got] == [(2, "A tense heist."), (3, "A tense heist."), (77, "")]
    assert store.saved[(1, MediaType.MOVIE)] == got


def test_the_provider_is_sent_the_title_and_library_titles_only(table):
    curator = Curator([2])

    lists(table, curator).for_title(SOURCE)

    assert '"Heat (1995)"' in curator.prompts[0]
    assert "Ronin" not in curator.prompts[0] and "Thief" not in curator.prompts[0]
    assert '2 | "Ronin (1998)" | Crime, Science Fiction' in curator.prompts[1]
    for prompt in curator.prompts:
        assert "watched" not in prompt.lower() and "history" not in prompt.lower()


def test_a_saved_list_is_reused_without_asking(table):
    store = Store()
    store.saved[(1, MediaType.MOVIE)] = [{"tmdb_id": 2}]
    curator = Curator([])

    assert lists(table, curator, store).for_title(SOURCE) == [{"tmdb_id": 2}]
    assert curator.prompts == []


def test_a_refresh_after_a_watch_never_asks(table):
    curator = Curator([2])

    assert lists(table, curator, make=False).for_title(SOURCE) == []
    assert curator.prompts == []


def test_a_run_makes_no_more_lists_than_its_budget(table):
    curator = Curator([2])
    shared = lists(table, curator, budget=SimilarBudget(remaining=1))

    shared.for_title(SOURCE)

    assert shared.for_title(Seed(tmdb_id=2, title="Ronin", media_type=MediaType.MOVIE)) == []
    assert len(curator.prompts) == 2


def test_a_title_with_nothing_chosen_is_not_asked_about_again(table):
    store, curator = Store(), Curator([])

    lists(table, curator, store).for_title(SOURCE)
    again = lists(table, curator, store).for_title(SOURCE)

    assert [e["tmdb_id"] for e in again] == [77]
    assert len(curator.prompts) == 2


def test_an_unreadable_reply_is_asked_again(table):
    class Unreadable(Curator):
        def complete(self, system, user, *, max_tokens=None):
            self.prompts.append(user)
            return "Sorry, I can't."

    store, curator = Store(), Unreadable([])

    lists(table, curator, store).for_title(SOURCE)
    lists(table, curator, store).for_title(SOURCE)

    assert store.saved == {}
    assert len(curator.prompts) == 2
