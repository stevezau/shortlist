"""Whose display name blocks a nickname."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from shortlist.server.db.models import User
from shortlist.server.services.people.person_changes import reject_display_name_clash

GONE = datetime(2026, 8, 4, 10, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("other_state", "refused"),
    [({}, True), ({"departed_at": GONE}, False), ({"removed_at": GONE}, False)],
    ids=["present", "departed", "removed"],
)
def test_only_someone_still_here_holds_their_display_name(seeded_session: Session, other_state: dict, refused: bool):
    me = User(plex_account_id=1, username="sarah", slug="sarah", user_type="shared")
    other = User(
        plex_account_id=2, username="mike", friendly_name="Sam", slug="mike", user_type="shared", **other_state
    )
    seeded_session.add_all([me, other])
    seeded_session.flush()

    if not refused:
        reject_display_name_clash(seeded_session, me, "sam")
        return
    with pytest.raises(HTTPException) as error:
        reject_display_name_clash(seeded_session, me, "sam")
    assert error.value.status_code == 409
