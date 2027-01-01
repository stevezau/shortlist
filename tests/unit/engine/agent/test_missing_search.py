"""`search_missing`: what TMDB is asked, and what of its answer the model is shown."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

import pytest

from shortlist.engine.agent.missing_search import MISSING_SEARCHES_MAX, PAGES_MAX, Absent
from shortlist.engine.agent.tools import LINES_MAX, Toolbox
from shortlist.engine.breaker import TRIP_AFTER
from shortlist.engine.models import MediaType, RowLimits
from tests.unit.engine.agent.support import library_table

GENRES = {
    MediaType.MOVIE: {28: "Action", 18: "Drama"},
    MediaType.SHOW: {10759: "Action & Adventure", 18: "Drama"},
}


def hit(tmdb_id: int, title: str = "Heat", **more) -> dict:
    found = {"id": tmdb_id, "title": title, "release_date": "1995-05-01", "vote_count": 900, "vote_average": 7.9}
    return found | {"genre_ids": [18], "overview": "A plot.", "original_language": "en"} | more


def tmdb(*pages: list[dict]) -> MagicMock:
    client = MagicMock()
    client.genre_names.side_effect = lambda media: GENRES[media]
    client.match_keywords.side_effect = lambda word: {
        "heist": [{"id": 1, "name": "bank heist"}, {"id": 2, "name": "Heist"}],
        "jail": [{"id": 3, "name": "jailbreak"}, {"id": 4, "name": "jailer"}],
    }.get(word, [])
    client.discover_pages.side_effect = lambda *_args, **_more: iter(pages)
    return client


def look(tmp_path, client, arguments: dict, *, absent=None, limits=None):
    tools = Toolbox(
        library_table(tmp_path), media=tuple(MediaType), tmdb=client, limits=limits, absent=absent or Absent(300)
    )
    return tools.call("search_missing", {"kind": "film"} | arguments)


def test_themes_genres_years_and_the_owners_limits_are_what_tmdb_is_asked(tmp_path):
    client = tmdb([])
    asked = {"themes": ["heist", "jail"], "genres": ["drama"], "year_from": 1990, "year_to": 2030, "sort": "best rated"}

    look(tmp_path, client, asked, absent=Absent(300, ("en", "ko")), limits=RowLimits(min_year=2000, min_rating=7.0))

    client.discover_pages.assert_called_once_with(
        MediaType.MOVIE,
        {
            # The theme by that very name, and the nearest one when there is none.
            "with_keywords": "2|3",
            "with_genres": "18",
            "with_original_language": "en|ko",
            "vote_count.gte": 300,
            "vote_average.gte": 6.95,
            "primary_release_date.gte": "2000-01-01",
            "primary_release_date.lte": date.today().isoformat(),
            "sort_by": "vote_average.desc",
        },
        pages=PAGES_MAX,
    )


def test_one_word_in_place_of_a_list_is_still_looked_for(tmp_path):
    client = tmdb([])
    look(tmp_path, client, {"themes": "heist", "genres": "Action"})
    query = client.discover_pages.call_args.args[1]
    assert (query["with_keywords"], query["with_genres"]) == ("2", "28")


def test_a_shows_genre_may_be_half_of_tmdbs_and_its_dates_are_the_first_episodes(tmp_path):
    client = tmdb([])
    look(tmp_path, client, {"kind": "show", "genres": ["Action"], "year_from": 0, "year_to": 1999})

    media, query = client.discover_pages.call_args.args
    assert media is MediaType.SHOW
    assert query == {
        "with_genres": "10759",
        "vote_count.gte": 300,
        "first_air_date.lte": "1999-12-31",
        "sort_by": "popularity.desc",
    }


@pytest.mark.parametrize(
    ("more", "limits"),
    [
        ({"id": 3}, None),
        ({"release_date": ""}, None),
        ({"vote_count": 12}, None),
        ({"release_date": "1970-01-01"}, RowLimits(min_year=1980)),
        ({"vote_average": 5.0}, RowLimits(min_rating=6.0)),
        ({"id": 902}, None),
    ],
    ids=["in the library", "no date", "too few votes", "too old", "rated too low", "not for this person"],
)
def test_only_titles_they_can_ask_for_are_shown(tmp_path, more, limits):
    def refuse(titles):
        return {(t.tmdb_id, t.media_type): "known" for t in titles if t.tmdb_id == 902}

    client = tmdb([hit(901), hit(950, "Other") | more])
    answer = look(tmp_path, client, {}, absent=Absent(300, refuse=refuse), limits=limits)

    assert answer.names == ("Heat (1995)",)
    assert "Heat (1995) | Drama | 7.9 by 900 people | A plot." in answer.text and "Other" not in answer.text


def test_it_reads_on_until_it_has_a_full_answer_and_no_further(tmp_path):
    read = []

    def pages(*_args, **_more):
        for number in range(PAGES_MAX):
            read.append(number)
            yield [hit(1000 + number * 20 + n, f"T{number}-{n}") for n in range(20)]

    client = tmdb()
    client.discover_pages.side_effect = pages
    answer = look(tmp_path, client, {})

    assert answer.found == LINES_MAX
    assert read == [0, 1]


def test_a_theme_tmdb_does_not_have_is_said_and_never_answered_with_just_anything(tmp_path):
    client = tmdb([hit(901)])
    answer = look(tmp_path, client, {"themes": ["zzz"]})
    assert answer.is_error and "zzz" in answer.text
    client.discover_pages.assert_not_called()

    answer = look(tmp_path, client, {"themes": ["zzz", "heist"]})
    assert answer.names == ("Heat (1995)",) and "nothing called zzz" in answer.text


def test_a_run_has_only_so_many_searches(tmp_path):
    client = tmdb([hit(901)])
    tools = Toolbox(library_table(tmp_path), media=tuple(MediaType), tmdb=client, absent=Absent(300))
    answers = [tools.call("search_missing", {"kind": "film"}) for _ in range(MISSING_SEARCHES_MAX + 3)]
    assert [answer.is_error for answer in answers] == [False] * MISSING_SEARCHES_MAX + [True] * 3
    assert client.discover_pages.call_count == MISSING_SEARCHES_MAX


def test_tmdb_is_left_alone_once_it_stops_answering_also_in_the_runs_that_follow(tmp_path):
    client, absent = tmdb(), Absent(300)
    client.discover_pages.side_effect = RuntimeError("no answer")
    client.search_all.side_effect = RuntimeError("no answer")
    answers = [look(tmp_path, client, {}, absent=absent) for _ in range(TRIP_AFTER - 1)]
    assert all(answer.is_error and "TMDB did not answer" in answer.text for answer in answers)

    tools = Toolbox(library_table(tmp_path), media=tuple(MediaType), tmdb=client, absent=absent)
    named = [tools.absent({"title": "Heat", "year": 1995, "kind": "film"}) for _ in range(3)]
    assert named == ["could not be checked"] * 3
    assert client.search_all.call_count == 1
    look(tmp_path, client, {}, absent=absent)
    assert client.discover_pages.call_count == TRIP_AFTER - 1


def test_nothing_missing_is_said(tmp_path):
    assert look(tmp_path, tmdb([hit(3)]), {}).text == "The library lacks none of those."
