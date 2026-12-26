"""Preparing a person change reads; only applying it writes, to that person and anyone it releases."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker

from shortlist.server.api.users import UserPatch
from shortlist.server.db.models import Event, User
from shortlist.server.services.people.person_changes import apply_person_in_session, prepare_person_in_session

LEFT_AT = datetime(2026, 8, 4, tzinfo=UTC)
IDENTITY = {"created_at": "2026-01-01T00:00:00Z", "plex_id": 11}


@pytest.fixture
def people(sessions: sessionmaker) -> sessionmaker:
    with sessions() as session:
        session.add(
            User(
                id=1,
                plex_account_id=10,
                username="gone",
                slug="gone",
                user_type="shared",
                departed_at=LEFT_AT,
                seerr_user_id=7,
                seerr_identity=IDENTITY,
            )
        )
        session.add(User(id=2, plex_account_id=20, username="sarah", slug="sarah", user_type="shared"))
        session.commit()
    return sessions


def test_preparing_leaves_the_departed_persons_link_alone(people):
    with people() as session:
        mutation = prepare_person_in_session(session, 2, UserPatch(seerr_user_id=7), seerr_identity=IDENTITY)
        session.commit()

    assert mutation.released == ((1, "gone", 7),)
    with people() as session:
        assert session.get(User, 1).seerr_user_id == 7
        assert session.get(User, 2).seerr_user_id == 0


def test_applying_moves_the_account_and_records_the_release(people):
    with people() as session:
        mutation = prepare_person_in_session(session, 2, UserPatch(seerr_user_id=7), seerr_identity=IDENTITY)
        apply_person_in_session(session, mutation)
        session.commit()

    with people() as session:
        departed = session.get(User, 1)
        assert (departed.seerr_user_id, departed.seerr_identity) == (0, None)
        assert session.get(User, 2).seerr_user_id == 7
        released = [e.message for e in session.query(Event) if e.message["user_id"] == 1]
        assert [(m["before"], m["after"], m["released_for"]) for m in released] == [(7, 0, "sarah")]


def test_a_current_persons_account_is_refused_while_preparing(people):
    with people() as session:
        session.get(User, 1).departed_at = None
        session.commit()

        with pytest.raises(HTTPException) as refused:
            prepare_person_in_session(session, 2, UserPatch(seerr_user_id=7), seerr_identity=IDENTITY)

    assert refused.value.status_code == 409
