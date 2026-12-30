"""A search of the library that the owner's AI reads first."""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from shortlist.engine.curator.base import CuratorError
from shortlist.engine.library.table import LibraryTable, TitleRow, TitleScores
from shortlist.engine.models import MediaType
from shortlist.server.services.agents.owner_ai import NoOwnerAI
from shortlist.server.services.library import ai_read
from shortlist.server.services.library.find import Filters

FILM, SHOW = MediaType.MOVIE, MediaType.SHOW


def _row(key: int, title: str, *, media=FILM, genres="Drama", summary="", year=2023, minutes=100) -> TitleRow:
    return TitleRow(
        section_key="1",
        rating_key=key,
        tmdb_id=key,
        media=media,
        title=title,
        genres=genres,
        summary=summary,
        year=year,
        minutes=minutes,
        countries="France" if key == 2 else "Japan",
    )


ROWS = [
    _row(1, "Harbour", genres="Thriller", summary="A lighthouse keeper goes missing."),
    _row(2, "Jetty", genres="Thriller", summary="Gore on the jetty."),
    _row(3, "Old Pier", genres="Thriller", year=1980),
    _row(4, "Undertow", genres="Drama"),
    _row(5, "Undertow", genres="War & Politics", media=SHOW, minutes=50),
    _row(6, "The Undertow", genres="Drama"),
    _row(7, "Trench", genres="War"),
]


class Reader:
    """An AI that gives one answer."""

    name = "reader"

    def __init__(self, answer, model="small"):
        self.answer, self.model, self.asked = answer, model, []

    def complete(self, system, user, *, max_tokens=None):
        self.asked.append((system, user))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer if isinstance(self.answer, str) else f"Here it is:\n{json.dumps(self.answer)}"


class Similar:
    """Likeness as given, through the caller's ``media`` and ``keep`` as the real one does."""

    def __init__(self, near=(), about=()):
        self.near, self.about, self.anchors = near, about, None

    def nearest(self, to, *, keep, media=None, limit=20):
        self.anchors = [row.title for row in to]
        return self._kept(self.near, media, keep)

    def matching(self, words, *, keep, media=None, limit=20):
        return self._kept(self.about, media, keep)

    def _kept(self, rows, media, keep):
        return [row for row in rows if media in (None, row.media) and (keep is None or keep(row))]


@pytest.fixture
def ask(tmp_path, monkeypatch):
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section("1", "sig", ROWS)
    table.save_ratings([(row.rating_key, row.tmdb_id, TitleScores(imdb=5 + row.rating_key / 2)) for row in ROWS])
    monkeypatch.setattr(ai_read, "_readings", type(ai_read._readings)())
    monkeypatch.setattr(ai_read, "_asking", {})

    def search(answer, words="a storm at sea", *, media=None, filters=None, sort="best", off=(), similar=None):
        reader = answer if isinstance(answer, Reader) else Reader(answer)
        monkeypatch.setattr(ai_read, "owner_curator", lambda _state: reader)
        service = SimpleNamespace(library_table=table, similar_titles=lambda: similar)
        return ai_read.search(SimpleNamespace(run_service=service), words, media, filters or Filters(), sort, off)

    return search


def _keys(answer: dict) -> list[int]:
    return [title["rating_key"] for title in answer["found"]]


def _names(answer: dict) -> list[str]:
    return [part["name"] for part in answer["read"]]


def test_what_the_ai_thought_of_comes_first_then_what_both_lists_rank_high(ask):
    similar = Similar(near=[ROWS[2], ROWS[0], ROWS[1]], about=[ROWS[3], ROWS[0]])

    answer = ask({"words": "a storm", "titles": ["Trench", "Not Held"]}, similar=similar)

    assert _keys(answer) == [7, 1, 3, 4, 2]
    assert similar.anchors == ["Trench"]


def test_every_filter_it_reads_is_used_and_named(ask):
    said = {"genre": "thriller", "country": "France", "media": "movie", "from": 2021, "to": 2026, "min_rating": 5.5}
    similar = Similar(about=ROWS)

    answer = ask({**said, "max_minutes": 110, "words": "a storm"}, similar=similar)

    assert _keys(answer) == [2]
    assert _names(answer) == [
        "Films",
        "Thriller",
        "From France",
        "2021 to 2026",
        "IMDb 5.5 or higher",
        "110 minutes or shorter",
    ]


def test_a_part_taken_off_no_longer_filters_and_the_ai_is_not_asked_again(ask):
    reader = Reader({"genre": "Thriller", "from": 2021, "without": ["gore"], "words": "a storm"})
    similar = Similar(about=ROWS[:4])

    assert _keys(ask(reader, similar=similar)) == [1]
    answer = ask(reader, similar=similar, off=["without:gore", "years"])

    assert (_keys(answer), _names(answer)) == ([1, 2, 3], ["Thriller"])
    assert len(reader.asked) == 1


@pytest.mark.parametrize(
    ("key", "said", "fits"),
    [
        ("media", {"media": "show"}, [5]),
        ("genre", {"genre": "Thriller"}, [1, 2, 3]),
        ("country", {"country": "France"}, [2]),
        ("years", {"to": 1990}, [3]),
        ("min_rating", {"min_rating": 8}, [6, 7]),
        ("max_minutes", {"max_minutes": 60}, [5]),
        ("like:Harbour", {"like": ["Harbour"]}, [2, 3, 4, 5, 6, 7]),
        ("without:gore", {"without": ["gore"]}, [1, 3, 4, 5, 6, 7]),
    ],
)
def test_each_part_can_be_taken_off_by_its_key(ask, key, said, fits):
    reader, similar = Reader({**said, "words": "a storm"}), Similar(about=ROWS)

    read = ask(reader, similar=similar)
    left = ask(reader, similar=similar, off=[key])

    assert ([part["key"] for part in read["read"]], _keys(read)) == ([key], fits)
    assert (left["read"], _keys(left)) == ([], [1, 2, 3, 4, 5, 6, 7])


def test_what_the_owner_chose_wins_and_is_not_listed_as_read(ask):
    similar = Similar(about=ROWS)
    reader = Reader({"genre": "Drama", "media": "show", "from": 2021, "min_rating": 9, "words": "a storm"})

    answer = ask(reader, media=FILM, filters=Filters(genre="Thriller", year_to=1990, min_rating=6), similar=similar)

    assert (_keys(answer), _names(answer)) == ([3], [])
    assert "Films, Thriller, 1990 or earlier, IMDb 6 or higher" in reader.asked[0][1]


def test_a_genre_it_read_does_not_hide_what_it_thought_of_but_other_filters_do(ask):
    said = {"genre": "Thriller", "from": 2000, "titles": ["Trench", "Old Pier"]}

    assert _keys(ask(said, similar=Similar())) == [7]


def test_a_genre_covers_the_name_shows_have_for_it(ask):
    assert _keys(ask({"genre": "War", "words": "a storm"}, similar=Similar(about=ROWS))) == [5, 7]


def test_a_title_like_another_is_not_an_answer_to_itself(ask):
    similar = Similar(near=[ROWS[0], ROWS[1]])

    answer = ask({"like": ["Harbour"], "words": None}, similar=similar)

    assert (_keys(answer), _names(answer), similar.anchors) == ([2], ["Like Harbour"], ["Harbour"])


def test_a_name_with_and_without_the_is_not_the_same_title(ask):
    assert sorted(_keys(ask({"titles": ["Undertow"]}, similar=Similar()))) == [4, 5]


def test_words_are_searched_for_when_titles_cannot_be_compared(ask):
    assert _keys(ask({"words": "lighthouse keeper"}, similar=None)) == [1]


@pytest.mark.parametrize("similar", [None, Similar()])
@pytest.mark.parametrize(
    "said",
    [
        {"like": ["Not Held"]},
        {"like": ["Not Held"], "genre": "Thriller"},
        {"titles": ["Not Held", "Nor This"]},
        {"media": "movie"},
    ],
)
def test_an_answer_with_nothing_held_to_go_by_lists_nothing(ask, said, similar):
    assert _keys(ask(said, similar=similar)) == []


def test_filters_alone_list_the_best_titles_that_fit(ask):
    assert _keys(ask({"genre": "Thriller", "from": 2000}, similar=Similar())) == [2, 1]


def test_only_what_was_left_out_is_named(ask):
    answer = ask({"without": ["jump scares", "gore"], "words": "a storm"}, similar=Similar(about=ROWS[:2]))

    assert (_keys(answer), _names(answer)) == ([1], ["Without gore"])


def test_the_order_chosen_is_kept(ask):
    scored = [replace(row, imdb=score) for row, score in zip(ROWS, (6.1, 7.2, 8.3), strict=False)]

    answer = ask({"words": "a storm"}, similar=Similar(about=scored), sort="imdb")

    assert _keys(answer) == [3, 2, 1]


@pytest.mark.parametrize(
    "said",
    [
        {"genre": "Polka", "country": "Atlantis", "media": "opera"},
        {"from": 2026, "to": 1990, "min_rating": 70, "max_minutes": "long"},
        {"from": True, "genre": ["Drama"], "media": ["movie"], "like": 7, "without": {"a": 1}},
    ],
)
def test_what_the_library_cannot_be_searched_by_is_dropped(ask, said):
    answer = ask({**said, "words": "a storm"}, similar=Similar(about=ROWS[:2]))

    assert (_keys(answer), _names(answer)) == ([1, 2], [])


def test_no_title_or_person_is_sent(ask):
    reader = Reader({"words": "a storm"})
    ask(reader, "something with waves", similar=Similar())

    ((system, user),) = reader.asked
    assert user == "something with waves"
    assert "Thriller" in system and "France" in system
    assert not [row.title for row in ROWS if row.title in system]


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ("I can't help with that.", ai_read.UNREADABLE),
        ("[1, 2]", ai_read.UNREADABLE),
        (CuratorError("Timeout", "The AI took too long."), "The AI took too long."),
    ],
)
def test_an_answer_that_cannot_be_used_is_said_and_asked_for_again(ask, answer, message):
    reader = Reader(answer)
    for _ in range(2):
        with pytest.raises(NoOwnerAI) as refused:
            ask(reader)
        assert str(refused.value) == message
    assert len(reader.asked) == 2


def test_another_model_reads_the_search_for_itself(ask):
    readers = [Reader({"words": "a storm"}, model) for model in ("small", "large")]
    for reader in readers:
        ask(reader)

    assert [len(reader.asked) for reader in readers] == [1, 1]


def test_the_same_search_in_another_order_waits_for_the_one_answer(ask, monkeypatch):
    asking, waiting = threading.Event(), threading.Event()

    class Watched(Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout)

    class Slow(Reader):
        def complete(self, system, user, *, max_tokens=None):
            asking.set()
            waiting.wait(5)
            return super().complete(system, user, max_tokens=max_tokens)

    monkeypatch.setattr(ai_read, "Future", Watched)
    first, second = Slow({"titles": ["Trench", "Harbour"]}), Reader({"titles": ["Old Pier"]})
    with ThreadPoolExecutor(2) as searches:
        one = searches.submit(ask, first)
        assert asking.wait(5)
        two = searches.submit(ask, second, sort="imdb")
        found = [_keys(one.result(10)), _keys(two.result(10))]

    assert found == [[7, 1], [7, 1]]
    assert (len(first.asked), len(second.asked)) == (1, 0)


def test_too_many_searches_at_once_are_refused_and_not_sent(ask, monkeypatch):
    monkeypatch.setattr(ai_read, "_asking", {str(place): Future() for place in range(3)})
    reader = Reader({"words": "a storm"})

    with pytest.raises(NoOwnerAI) as refused:
        ask(reader)

    assert (str(refused.value), reader.asked) == (ai_read.BUSY, [])


def test_new_and_highly_rated_mean_the_same_here_and_in_the_search_box():
    source = (Path(__file__).parents[5] / "web/src/lib/library-query.ts").read_text(encoding="utf-8")
    theirs = dict(re.findall(r'^const (HIGHLY_RATED|NEW_YEARS) = "?(\d+)"?;$', source, re.MULTILINE))

    assert theirs == {"HIGHLY_RATED": str(ai_read.HIGHLY_RATED), "NEW_YEARS": str(ai_read.NEW_YEARS)}
