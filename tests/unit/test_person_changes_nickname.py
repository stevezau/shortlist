"""Whose display name blocks a nickname."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from shortlist.server.db.models import User
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.person_changes import reject_display_name_clash
from tests.db_helpers import disposing_engine

GONE = datetime(2026, 8, 4, 10, 0, tzinfo=UTC)


@pytest.fixture
def session(tmp_path: Path) -> Iterator[Session]:
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine, make_session_factory(engine)() as session:
        yield session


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
