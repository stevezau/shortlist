"""The roster sync writes its audit events the one way every audit event is written."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from shortlist.server.db.models import Event
from shortlist.server.services.people import user_sync


@pytest.fixture
def sessions(threaded_sessions):
    return threaded_sessions


def test_a_refused_departure_sweep_is_recorded_without_a_second_timestamp(sessions):
    with sessions() as s:
        user_sync._refusal_event(s, "mark", ["sam", "kim"], 3)
        s.commit()
        event = s.scalars(select(Event)).one()

        assert (event.scope, event.level) == ("user.departed.refused", "error")
        assert event.message == {"half": "mark", "users": ["sam", "kim"], "population": 3}
