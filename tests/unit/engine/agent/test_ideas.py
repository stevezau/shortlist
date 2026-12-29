"""Row ideas: what may be used of the model's answer, and how the search ends."""

from __future__ import annotations

from datetime import date

import pytest

from shortlist.engine.agent.ideas import (
    IDEAS_TOOL,
    IDEAS_WANTED,
    Fact,
    ideas_finish,
    ideas_message,
    ideas_prompt,
    ideas_tool,
)
from shortlist.engine.agent.loop import run_agent
from shortlist.engine.agent.tools import Toolbox
from shortlist.engine.curator.base import ToolResult
from shortlist.engine.library.table import TitleRow
from shortlist.engine.models import MediaType
from tests.unit.engine.agent.support import ScriptedCurator, calls, library_table, search

FACTS = (Fact("f1", "Rows are built for 4 people."), Fact("f2", "Drama films are 5% of the films here."))
FIVE = ["m1", "m2", "m3", "m4", "m5"]


def idea(name: str = "🎭 Quiet Dramas", **values) -> dict:
    return {
        "name": name,
        "for": "everyone",
        "why": "People here like a slow drama.",
        "facts": ["f2"],
        "how": "Slow, well rated dramas.",
        "titles": FIVE,
        "kind": "film",
    } | values


def give(*ideas: dict):
    return calls((IDEAS_TOOL, {"ideas": list(ideas)}))


def three(first: dict) -> tuple[dict, dict, dict]:
    """``first`` with two more that are always good, so it alone decides nothing about the run."""
    return first, idea("Second"), idea("Third")


def ask(tmp_path, *script, taken=(), max_steps=6, **toolbox):
    finish, ideas = ideas_finish(FACTS, taken)
    tools = Toolbox(library_table(tmp_path), media=tuple(MediaType), trending=False, finish=ideas_tool(), **toolbox)
    curator = ScriptedCurator(*script)
    result = run_agent(curator, tools, system="s", message="m", max_steps=max_steps, max_tokens=100_000, finish=finish)
    return result, ideas, curator


def test_ideas_come_back_with_the_apps_own_facts_and_titles(tmp_path):
    result, ideas, curator = ask(tmp_path, search(), give(*three(idea(facts=["f2", "f9", "f2"]))))

    assert result.status == "ok"
    assert [i.name for i in ideas] == ["🎭 Quiet Dramas", "Second", "Third"]
    assert ideas[0].facts == ("Drama films are 5% of the films here.",)
    assert [t.title for t in ideas[0].titles] == [f"Film {n}" for n in range(1, 6)]
    assert (ideas[0].scope, ideas[0].media, ideas[0].prompt) == ("everyone", "movie", "Slow, well rated dramas.")
    # It is offered this in place of build_row.
    assert curator.offered[0][-1] == IDEAS_TOOL and "build_row" not in curator.offered[0]


@pytest.mark.parametrize(
    "bad",
    [
        idea(name=""),
        idea(name="🎭"),
        idea(name="A name that is far too long to fit on a home screen"),
        idea(name="second"),
        idea(name="✨ Movies Picks"),
        idea(facts=["f9"]),
        idea(facts="f2"),
        idea(titles=["m1", "m2", "m3", "m4", "m99"]),
        idea(titles=["m1", "m1", "m1", "m1", "m1"]),
        idea(why=""),
        idea(how="Dramas"),
        idea(kind="music"),
        idea(**{"for": "somebody"}),
        # Nothing holds it, so it is the row they already have.
        idea(**{"for": "each person"}),
        # Every title is from after 2000.
        idea(year_to=1999),
        "not an idea",
    ],
)
def test_an_idea_that_cannot_be_used_is_left_out(tmp_path, bad):
    good = [idea("Second"), idea("Third"), idea("Fourth")]
    result, ideas, _ = ask(tmp_path, search(), give(good[0], bad, *good[1:]), taken=["✨ Movies picks"])

    assert result.status == "ok"
    assert [i.name for i in ideas] == ["Second", "Third", "Fourth"]


def test_too_few_are_asked_for_once_more_and_then_what_there_is_is_used(tmp_path):
    result, ideas, curator = ask(tmp_path, search(), give(idea(), idea("Two", facts=[])), give(idea()))

    assert result.status == "ok" and [i.name for i in ideas] == ["🎭 Quiet Dramas"]
    [answer] = curator.seen[-1][1][-1]
    assert isinstance(answer, ToolResult) and answer.is_error
    assert "Two: name at least one fact by its id." in answer.text


def test_good_ideas_from_the_first_answer_are_kept(tmp_path):
    first = give(idea(), idea("Two"), idea("Three", facts=[]))

    same, ideas, _ = ask(tmp_path, search(), first, give(idea("Three", facts=["f99"])))
    assert same.status == "ok" and [i.name for i in ideas] == ["🎭 Quiet Dramas", "Two"]

    # Sent again under its own name it is the same idea, not one that is taken.
    _, ideas, _ = ask(tmp_path, search(), first, give(idea(why="Said better."), idea("Three")))
    assert [i.name for i in ideas] == ["🎭 Quiet Dramas", "Two", "Three"]
    assert ideas[0].why == "Said better."


def test_ideas_that_are_never_usable_end_in_a_sentence(tmp_path):
    result, ideas, _ = ask(tmp_path, search(), give(), give(idea(facts=[])))

    assert (result.status, ideas) == ("failed", [])
    assert result.error == "The AI's ideas could not be used. Try again."


def test_only_the_finishing_tool_is_left_at_the_end(tmp_path):
    result, _ideas, curator = ask(tmp_path, search("a"), search("b"), give(*three(idea())), max_steps=3)

    assert result.status == "ok"
    assert curator.offered[-1] == [IDEAS_TOOL]
    assert "Call suggest_rows now" in curator.seen[-1][1][-1].text


def test_a_row_for_each_person_keeps_its_limits(tmp_path):
    entry = idea(**{"for": "each person"}, max_minutes=100, year_from=2001, year_to=2009, days=["Friday", "Monday"])

    _, ideas, _ = ask(tmp_path, search(), give(*three(entry)))

    assert (ideas[0].scope, ideas[0].max_runtime, ideas[0].min_year, ideas[0].max_year) == ("person", 100, 2001, 2009)
    assert ideas[0].show_days == (1, 5)


def test_titles_outside_the_ideas_own_limits_are_not_shown(tmp_path):
    entry = idea(titles=[f"m{n}" for n in range(1, 9)], year_from=2003)

    _, ideas, _ = ask(tmp_path, search(), give(*three(entry)))

    assert [t.year for t in ideas[0].titles] == [2003, 2004, 2005, 2006, 2007, 2008]


@pytest.mark.parametrize(
    "filler",
    [
        {"max_minutes": 0, "year_from": 0, "year_to": 0, "days": []},
        {"max_minutes": True, "year_from": "2000", "year_to": None, "days": "Monday"},
        # The other way round, and every day there is.
        {
            "year_from": 2010,
            "year_to": 1990,
            "days": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
        },
        {"max_minutes": 5000, "year_from": 1800, "year_to": 3000, "days": ["Someday"]},
    ],
)
def test_fields_a_small_model_only_fills_in_are_no_limit(tmp_path, filler):
    _, ideas, _ = ask(tmp_path, search(), give(*three(idea(**filler))))

    first = ideas[0]
    assert (first.max_runtime, first.min_year, first.max_year, first.show_days) == (None, None, None, ())


def test_a_shows_length_is_never_a_limit(tmp_path):
    table = library_table(tmp_path)
    shows = [TitleRow("2", 2000 + n, n, MediaType.SHOW, f"Show {n}", year=2010, minutes=60) for n in range(1, 6)]
    table.replace_section("2", "sig", shows)
    entry = idea(kind="show", max_minutes=45, titles=[f"s{n}" for n in range(1, 6)])

    _, ideas, _ = ask(tmp_path, search(), give(*three(entry)))

    assert ideas[0].media == "show" and ideas[0].max_runtime is None and len(ideas[0].titles) == 5


def test_links_dashes_and_braces_do_not_reach_the_page(tmp_path):
    entry = idea("Quiet \u2014 {Dramas}", why="See [this](https://example.com) \u2013 it is slow.")

    _, ideas, _ = ask(tmp_path, search(), give(*three(entry)))

    assert ideas[0].name == "Quiet Dramas"
    assert ideas[0].why == "See this, it is slow."


def test_no_more_ideas_than_asked_for(tmp_path):
    many = [idea(f"Row {n}") for n in range(12)]

    _, ideas, _ = ask(tmp_path, search(), give(*many))

    assert len(ideas) == IDEAS_WANTED


def test_a_search_says_how_many_people_have_watched_a_title(tmp_path):
    _, _, curator = ask(
        tmp_path, search(), give(*three(idea())), watched_by={(MediaType.MOVIE, 1): 4, (MediaType.SHOW, 2): 9}
    )

    [answer] = curator.seen[-1][1][-1]
    lines = {line.split(" ", 1)[0].rstrip(":|"): line for line in answer.text.splitlines()}
    assert "watched by 4 here" in lines["m1"]
    assert "few or none here have watched it" in lines["m2"]


def test_the_first_message_holds_every_part_that_has_something(tmp_path):
    text = ideas_message(FACTS, ["Picks (each person their own, films)"], ["Watch it again: Rewatches"], ["Old Idea"])

    assert "f2: Drama films are 5% of the films here." in text
    assert "- Picks (each person their own, films)" in text
    assert "- Watch it again: Rewatches" in text
    assert "- Old Idea" in text
    empty = ideas_message(FACTS, [], [], [])
    assert "They have no rows yet." in empty and "You suggested these before" not in empty


def test_the_prompt_says_what_the_row_will_be_able_to_see():
    today = date(2026, 12, 29)
    shown = ideas_prompt(today=today, counts_shown=True)
    hidden = ideas_prompt(today=today, counts_shown=False, name_language="Dutch")

    assert "Tuesday 29 December 2026" in shown
    assert "It sees how many people here have watched each title" in shown and "Write the names in" not in shown
    assert "It can't see what has been watched" in hidden and "Write the names in Dutch." in hidden
