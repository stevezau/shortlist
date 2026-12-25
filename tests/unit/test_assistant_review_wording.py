"""The words an owner reads before approving an assistant change."""

from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from shortlist.server.assistant.review_wording import CAPABILITY_WORDS, review_lines
from shortlist.server.assistant_auth import Capability
from shortlist.server.db.models import Collection, RequestCandidate, User
from shortlist.server.db.session import make_engine, run_migrations
from tests.db_helpers import disposing_engine


@pytest.fixture
def session(tmp_path):
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine, Session(engine) as session:
        session.add(Collection(id=7, slug="weekend", name="Weekend picks"))
        session.add(User(id=3, username="sarah", slug="sarah", plex_account_id=1001))
        session.add(
            RequestCandidate(id=4, tmdb_id=603, media_type="movie", title="The Matrix", rating=8.0, vote_count=10)
        )
        session.flush()
        yield session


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
