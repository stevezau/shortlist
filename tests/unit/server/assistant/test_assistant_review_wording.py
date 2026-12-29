"""The words an owner reads before approving an assistant change."""

from __future__ import annotations

import json
from pathlib import Path
from typing import get_args

import pytest
from sqlalchemy.orm import Session

from shortlist.server.assistant.generation import NO_LIMIT_NOTICE
from shortlist.server.assistant.review_wording import _ROW_VALUES, _ROW_WORDS, CAPABILITY_WORDS, review_lines
from shortlist.server.assistant_auth import Capability
from shortlist.server.db.models import Collection, PickRow, RequestCandidate, User
from shortlist.server.services.rows.models import AgentTool, CollectionIn

#: What the Rows page calls each schedule. `web/src/test/lib/cron.test.ts` reads the same list.
_SCHEDULE_WORDS = json.loads((Path(__file__).parents[4] / "web/src/test/lib/schedule-words.json").read_text())


@pytest.fixture
def session(seeded_session: Session):
    session = seeded_session
    session.add(Collection(id=7, slug="weekend", name="Weekend picks"))
    session.add(User(id=3, username="sarah", slug="sarah", plex_account_id=1001))
    session.add(RequestCandidate(id=4, tmdb_id=603, media_type="movie", title="The Matrix", rating=8.0, vote_count=10))
    session.flush()
    return session


def test_every_permission_has_words():
    assert set(CAPABILITY_WORDS) == set(Capability)


def test_a_change_is_described_with_names_and_setting_labels(session):
    lines = review_lines(
        session,
        {
            "description": "Update selected settings and apply what follows from them.",
            "configuration_diff": {"runs.retention": {"from": 50, "to": 17}},
            "affected_row_ids": [7],
            "person_id": 3,
        },
        {"capabilities": ["config.write"], "row_ids": [7], "dynamic_libraries": True, "requires_approval": True},
        [{"kind": "assistant.converge", "payload": {"steps": [{"kind": "privacy.sync", "payload": {}}]}}],
    )

    assert any(line.endswith("from 50 to 17.") and "runs.retention" not in line for line in lines["change"])
    assert "Rows: Weekend picks" in lines["change"]
    assert "Person: sarah" in lines["change"]
    assert lines["access"] == [
        "Lets the assistant: change settings",
        "Rows: Weekend picks",
        "Libraries you add later, too.",
    ]
    assert lines["after"] == ["Updates share filters so each person sees the right rows."]


def test_a_new_row_lists_only_what_differs_from_a_plain_one(session):
    values = CollectionIn(name="Christmas picks", build="shared", media="movie", library_keys=["1"]).model_dump()
    values["seasons"] = ["christmas"]
    session.add(
        PickRow(user_id=3, tmdb_id=1, media_type="movie", rating_key=1, rank=1, section_key="1", library="Movies")
    )
    session.flush()

    lines = review_lines(
        session,
        {"configuration_diff": {key: {"before": None, "after": value} for key, value in values.items()}},
        {"library_keys": ["1", "9"]},
        [],
    )

    assert lines["change"] == [
        "Name: Christmas picks",
        "Made for: everyone together",
        "Switched on: yes",
        "Kind of title: movies",
        "Libraries: Movies",
        "Seasons: christmas",
        "Every other setting is the default for a new row.",
    ]
    assert lines["access"] == ["Plex libraries: Movies, library 9"]


def test_what_a_new_row_does_later_is_said_once(session):
    lines = review_lines(session, {"future_effects": {"plex_delivery": True, "first_delivery": True}}, {}, [])

    assert [line for section in lines.values() for line in section] == ["Writes the row to Plex when it runs."]


def test_every_row_setting_has_words():
    already_plain = {"name", "description", "poster", "seasons"}
    assert set(CollectionIn.model_fields) - _ROW_WORDS.keys() == already_plain


def test_a_new_ai_row_is_described_in_plain_words(session):
    values = CollectionIn(name="✨ Quick Laughs", build="shared").model_dump()
    values |= {"theme_mode": "agent", "agent_prompt": "Quick comedies", "agent_scope": "everyone"}
    values |= {"agent_tools": ["trending", "popular"], "theme_days": 3}

    lines = review_lines(
        session,
        {
            "configuration_diff": {key: {"before": None, "after": value} for key, value in values.items()},
            "future_effects": {
                "provider_generation": False,
                "chatgpt_plan": True,
                "destinations": ["https://api.openai.com/v1"],
                "budget_notice": NO_LIMIT_NOTICE,
            },
        },
        {},
        [],
    )

    assert "Kind of AI row: the AI makes a new list every few days" in lines["change"]
    assert "What the AI can look at: trending charts, what people here watch" in lines["change"]
    assert "Days each list or theme lasts: 3" in lines["change"]
    assert lines["after"] == [
        "Uses your ChatGPT plan when it runs.",
        "Sends to: https://api.openai.com/v1",
        NO_LIMIT_NOTICE,
    ]


@pytest.mark.parametrize("field", ["theme_mode", "agent_scope"])
def test_every_choice_an_ai_row_has_is_in_words(field):
    choices = get_args(CollectionIn.model_fields[field].annotation)
    assert set(_ROW_VALUES[field]) == set(choices)


def test_everything_an_ai_row_can_look_at_is_in_words():
    assert set(_ROW_VALUES["agent_tools"]) == set(get_args(AgentTool))


def test_a_new_rows_people_rows_and_days_are_named(session):
    values = CollectionIn(name="Together").model_dump()
    values |= {"audience": "subset", "audience_user_ids": [3], "avoid_rows": ["weekend"], "show_days": [6, 7]}
    values["unstarted_only"] = True

    lines = review_lines(
        session, {"configuration_diff": {k: {"before": None, "after": v} for k, v in values.items()}}, {}, []
    )

    assert lines["change"] == [
        "Name: Together",
        "Who gets it: chosen people",
        "Chosen people: sarah",
        "Switched on: yes",
        "Only series they haven't started: yes",
        "Days it shows: Saturday, Sunday",
        "Keep out titles already in: Weekend picks",
        "Every other setting is the default for a new row.",
    ]


def test_an_edited_row_uses_the_same_words(session):
    diff = {
        "build": {"before": "per_person", "after": "shared"},
        "audience_user_ids": {"before": [], "after": [3]},
        "min_titles": {"before": None, "after": 5},
    }

    lines = review_lines(session, {"configuration_diff": diff}, {}, [])

    assert lines["change"] == [
        "Made for: from each person separately to everyone together.",
        "Chosen people: from none to sarah.",
        "Fewest titles to show the row with: from none to 5.",
    ]


def test_a_request_send_names_each_title_and_where_it_goes(session):
    lines = review_lines(
        session,
        {
            "count": 1,
            "candidate_ids": [4],
            "destinations": ["http://radarr:7878"],
            "titles": [
                {"title": {"title": "The Matrix"}, "target": {"service": "radarr", "destination": "http://radarr:7878"}}
            ],
        },
        {},
        [{"kind": "assistant.request_send", "payload": {}}],
    )

    assert lines["change"] == ["Sends The Matrix to Radarr at http://radarr:7878."]


def test_a_field_with_no_wording_is_still_listed(session):
    lines = review_lines(
        session,
        {"brand_new_field": {"row_id": 7, "value": True}},
        {"brand_new_limit": 4},
        [{"kind": "brand.new", "payload": {"a": 1}}],
    )

    assert lines["change"] == ["Brand new field: row Weekend picks, value yes"]
    assert lines["access"] == ["Brand new limit: 4"]
    assert lines["after"] == ["Brand new: a 1"]


@pytest.mark.parametrize(
    ("cron", "words"),
    [
        *((cron, f"Runs {words}.") for cron, words in _SCHEDULE_WORDS.items()),
        ("*/15 * * * *", "Runs on the schedule: */15 * * * *"),
        ("0 24 * * *", "Runs on the schedule: 0 24 * * *"),
        ("75 3 * * *", "Runs on the schedule: 75 3 * * *"),
        ("0 9 * * 2-4", "Runs on the schedule: 0 9 * * 2-4"),
    ],
)
def test_a_schedule_is_said_as_a_time(session, cron, words):
    lines = review_lines(session, {"future_scope": {"recurring_schedule": cron}}, {}, [])

    assert lines["after"] == [words]


def test_a_changed_schedule_is_said_as_times(session):
    diff = {"schedule": {"before": "30 3 * * *", "after": "0 4 * * 5"}}

    lines = review_lines(session, {"configuration_diff": diff}, {}, [])

    assert lines["change"] == ["Schedule: from every day at 3:30 AM to every Friday at 4:00 AM."]
