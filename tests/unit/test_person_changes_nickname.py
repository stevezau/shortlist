"""Whose display name blocks a nickname."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from shortlist.server.db.models import User
from shortlist.server.services.person_changes import reject_display_name_clash

GONE = datetime(2026, 8, 4, 10, 0, tzinfo=UTC)


@pytest.fixture
def session(seeded_session: Session) -> Session:
    return seeded_session


@pytest.mark.parametrize(
    ("other_state", "refused"),
    [({}, True), ({"departed_at": GONE}, False), ({"removed_at": GONE}, False)],
    ids=["present", "departed", "removed"],
)
def test_only_someone_still_here_holds_their_display_name(session: Session, other_state: dict, refused: bool):
    me = User(plex_account_id=1, username="sarah", slug="sarah", user_type="shared")
    other = User(
        plex_account_id=2, username="mike", friendly_name="Sam", slug="mike", user_type="shared", **other_state
    )
    session.add_all([me, other])
    session.flush()

    if not refused:
        reject_display_name_clash(session, me, "sam")
        return
    with pytest.raises(HTTPException) as error:
        reject_display_name_clash(session, me, "sam")
    assert error.value.status_code == 409
