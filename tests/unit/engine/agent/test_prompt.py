"""What a run's facts tell the model about the row's limits."""

from __future__ import annotations

import pytest

from shortlist.engine.agent.prompt import run_facts
from shortlist.engine.models import RowLimits


def facts(**given) -> str:
    return run_facts([], max_steps=8, max_searches=3, size=10, **given)


@pytest.mark.parametrize(
    ("limits", "line"),
    [
        (RowLimits(min_year=1990), "Only titles released in 1990 or later fit this row."),
        (RowLimits(max_year=2010), "Only titles released in 2010 or earlier fit this row."),
        (RowLimits(min_year=1990, max_year=2010), "Only titles released from 1990 to 2010 fit this row."),
        (RowLimits(max_runtime=100), "Only titles that run 100 minutes or less fit this row."),
        (RowLimits(min_rating=7.0), "Only titles rated 7 or higher out of 10 on TMDB fit this row."),
    ],
)
def test_run_facts_states_each_limit(limits, line):
    assert line in facts(limits=limits).splitlines()


def test_run_facts_says_nothing_without_limits():
    assert facts(limits=RowLimits(min_rating=0)) == facts()


@pytest.mark.parametrize(
    ("recency", "line"),
    [
        (0.2, "Lean a little towards newer titles"),
        (0.5, "Prefer newer titles"),
        (1.0, "Strongly prefer newer titles"),
        (-0.33, "Lean a little towards older titles"),
        (-0.66, "Prefer older titles"),
        (-0.8, "Strongly prefer older titles"),
    ],
)
def test_run_facts_scales_the_recency_line(recency, line):
    assert f"{line}, unless the request says otherwise." in facts(recency=recency).splitlines()


def test_run_facts_leaves_age_out_at_zero():
    assert facts(recency=0.0) == facts()


@pytest.mark.parametrize("recency", [0.2, 1.0, -0.8])
def test_a_lean_on_release_date_is_not_a_year_limit(recency):
    line = "This is no reason to set year_from or year_to. Set those only for years named in the request or above."

    assert line in facts(recency=recency).splitlines()
    assert line not in facts().splitlines()
