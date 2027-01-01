"""Titles an AI finds for one person: what may be used of its answer, and how the search ends."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

import pytest

from shortlist.engine.agent.loop import run_agent
from shortlist.engine.agent.missing_search import Absent
from shortlist.engine.agent.missing_titles import (
    TITLES_TOOL,
    titles_finish,
    titles_message,
    titles_prompt,
    titles_tool,
)
from shortlist.engine.agent.tools import Toolbox
from shortlist.engine.curator.base import CuratorError, ToolResult
from shortlist.engine.models import MediaType, RowLimits
from tests.unit.engine.agent.support import ScriptedCurator, calls, library_table

#: What TMDB has: id -> (title, year, votes, rating). Film 3 is in the library.
KNOWN = {
    901: ("Heat", 1995, 7000, 7.9),
    902: ("Ran", 1985, 1500, 8.1),
    903: ("Nobody Saw It", 2020, 40, 9.0),
    904: ("Vertigo", 1958, 6000, 8.2),
    905: ("Cats", 2019, 1200, 4.4),
    906: ("Heat", 1986, 400, 6.1),
    3: ("Film 3", 2003, 900, 7.0),
}


def tmdb() -> MagicMock:
    client = MagicMock()
    client.genre_names.return_value = {18: "Drama"}
    client.search_all.side_effect = lambda name, _media: [
        {
            "id": i,
            "title": title,
            "release_date": f"{year}-05-01",
            "vote_count": votes,
            "vote_average": rating,
            "genre_ids": [18, 99],
            "poster_path": "/p.jpg",
            "overview": "A plot.",
            "original_language": "en",
        }
        for i, (title, year, votes, rating) in KNOWN.items()
        if title == name
    ]
    return client


def film(title: str, year: int, **more) -> dict:
    return {"title": title, "year": year, "kind": "film"} | more


HEAT, RAN, VERTIGO = film("Heat", 1995), film("Ran", 1985), film("Vertigo", 1958)


def give(*titles: dict):
    return calls((TITLES_TOOL, {"titles": list(titles)}))


NO_MORE = give()


def find(tmp_path, *script, wanted=2, watched=(), refuse=lambda _titles: {}, limits=None, max_steps=9):
    finish, found = titles_finish(wanted, watched=watched, refuse=refuse)
    curator = ScriptedCurator(*script)
    tools = Toolbox(
        library_table(tmp_path),
        media=tuple(MediaType),
        tmdb=tmdb(),
        limits=limits,
        finish=titles_tool(),
        absent=Absent(300),
    )
    result = run_agent(curator, tools, system="s", message="m", max_steps=max_steps, max_tokens=10_000, finish=finish)
    return result, found, curator


@pytest.mark.parametrize("because", ["ronin (1998)", "Ronin"])
def test_a_title_is_kept_as_tmdb_has_it(tmp_path, because):
    answer = give(HEAT | {"because": because})
    result, [heat], _ = find(tmp_path, answer, wanted=1, watched=("Ronin (1998)",))

    assert result.status == "ok"
    assert (heat.tmdb_id, heat.media_type, heat.title, heat.year) == (901, MediaType.MOVIE, "Heat", 1995)
    assert (heat.votes, heat.rating, heat.genres, heat.language) == (7000, 7.9, ("Drama",), "en")
    assert (heat.poster_path, heat.overview, heat.seed_title) == ("/p.jpg", "A plot.", "Ronin")


def test_a_watched_title_it_made_up_is_left_out(tmp_path):
    _, [heat], _ = find(tmp_path, give(HEAT | {"because": "The Godfather (1972)"}), wanted=1, watched=("Ronin (1998)",))
    assert heat.seed_title == ""


@pytest.mark.parametrize(
    ("bad", "limits", "why"),
    [
        (film("Film 3", 2003), None, "On the server already"),
        (film("Nobody Saw It", 2020), None, "Rated by fewer than 300 people"),
        (film("No Such Film", 2020), None, "Not on TMDB under that name, year and kind"),
        (film("Heat", 2012), None, "Not on TMDB under that name, year and kind"),
        (film("Vertigo", 1958), RowLimits(min_year=1980), "Outside the limits"),
        (film("Cats", 2019), RowLimits(min_rating=6.0), "Outside the limits"),
        ({"title": "Heat"}, None, "Not on TMDB under that name, year and kind"),
    ],
    ids=["in the library", "too few votes", "not real", "another year", "too old", "rated too low", "no year"],
)
def test_a_title_that_cannot_be_asked_for_is_never_kept_and_the_ai_is_told_why(tmp_path, bad, limits, why):
    _, found, curator = find(tmp_path, give(bad), give(bad, RAN), wanted=1, limits=limits)

    assert [title.tmdb_id for title in found] == [902]
    [answer] = curator.seen[1][1][-1]
    assert isinstance(answer, ToolResult) and answer.is_error
    assert f"{why}: {bad['title']}." in answer.text


def test_it_is_asked_until_it_has_enough(tmp_path):
    result, found, curator = find(tmp_path, give(HEAT), give(RAN), give(VERTIGO), wanted=3)

    assert (result.status, len(curator.seen)) == ("ok", 3)
    assert [title.tmdb_id for title in found] == [901, 902, 904]
    assert "2 of your titles can be used so far, out of 3." in curator.seen[2][1][-1][0].text


def test_with_no_more_that_suit_them_it_may_stop_early(tmp_path):
    result, found, curator = find(tmp_path, give(HEAT), NO_MORE, wanted=6)
    assert (result.status, len(curator.seen)) == ("ok", 2)
    assert [title.tmdb_id for title in found] == [901]


def test_five_answers_are_the_most_it_may_give(tmp_path):
    result, found, curator = find(tmp_path, give(HEAT), *[give(film("Film 3", 2003))] * 6, wanted=6)
    assert (result.status, len(curator.seen)) == ("ok", 5)
    assert [title.tmdb_id for title in found] == [901]


def test_it_is_never_given_the_tools_that_look_through_the_library(tmp_path):
    _, _, curator = find(tmp_path, give(HEAT), wanted=1)
    assert curator.offered == [["trending", "search_missing", TITLES_TOOL]]


def test_trending_names_only_what_no_library_holds(tmp_path):
    client = tmdb()
    client.trending.return_value = [
        {"id": 3, "title": "Film 3", "release_date": "2003-01-01"},
        {"id": 901, "title": "Heat", "release_date": "1995-01-01"},
    ]
    tools = Toolbox(
        library_table(tmp_path), media=tuple(MediaType), tmdb=client, finish=titles_tool(), absent=Absent(300)
    )
    answer = tools.call("trending", {"kind": "film"}).text
    assert "Heat (1995)" in answer and "Film 3" not in answer


def test_no_more_than_was_asked_for_is_kept(tmp_path):
    result, found, curator = find(tmp_path, give(HEAT, RAN, VERTIGO), wanted=2)
    assert (result.status, len(curator.seen)) == ("ok", 1)
    assert [title.tmdb_id for title in found] == [901, 902]


def test_the_same_title_twice_is_one_and_is_not_turned_down(tmp_path):
    _, found, curator = find(tmp_path, give(HEAT, HEAT), give(HEAT, RAN), NO_MORE, wanted=4)

    assert [title.tmdb_id for title in found] == [901, 902]
    assert "Heat" not in curator.seen[1][1][-1][0].text


def test_two_titles_of_one_name_are_two(tmp_path):
    _, found, curator = find(tmp_path, give(HEAT, film("Heat", 1986)), give(RAN), NO_MORE, wanted=6)

    assert [title.tmdb_id for title in found] == [901, 906, 902]
    assert "Heat" not in curator.seen[1][1][-1][0].text


def test_what_the_caller_may_not_offer_is_turned_down_by_name(tmp_path):
    def refuse(titles):
        return {(t.tmdb_id, t.media_type): "known for this person already" for t in titles if t.tmdb_id == 901}

    _, found, curator = find(tmp_path, give(HEAT), give(RAN), wanted=1, refuse=refuse)

    assert [title.tmdb_id for title in found] == [902]
    assert "Known for this person already: Heat." in curator.seen[1][1][-1][0].text


def test_a_search_that_breaks_off_keeps_what_it_had(tmp_path):
    result, found, _ = find(tmp_path, give(HEAT), CuratorError("down"), wanted=6)
    assert result.status == "failed"
    assert [title.tmdb_id for title in found] == [901]


def test_nothing_usable_in_five_answers_ends_the_search(tmp_path):
    result, found, curator = find(tmp_path, *[give(), give({"title": 3})] * 3)
    assert len(curator.seen) == 5
    assert (result.status, result.error, found) == ("failed", "None of the AI's titles could be used.", [])


def test_the_message_has_the_owners_words_and_what_they_were_shown():
    message = titles_message("Nothing scary.", had=[f"Film {n}" for n in range(100)], facts="You have 9 replies.")

    assert "The owner says what to look for: Nothing scary." in message
    assert "Film 59" in message and "Film 60" not in message
    assert message.endswith("You have 9 replies.")
    assert "shown these already" not in titles_message("", had=[], facts="")


def test_the_message_names_the_languages_only_when_there_is_a_limit():
    assert "original language" not in titles_message("", had=[], facts="")
    assert "one of these can be used: en, ko." in titles_message("", had=[], languages=("en", "ko"), facts="")


def test_the_prompt_names_the_day_and_how_many():
    prompt = titles_prompt(today=date(2027, 1, 1), wanted=20)
    assert "Friday 1 January 2027" in prompt
    assert "until 20 can be used" in prompt
