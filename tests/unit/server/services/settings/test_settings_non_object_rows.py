"""A settings row hand-edited to a non-object reads as unset for the readers that only ask whether it is there."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shortlist.server.assistant.connections import ConnectionService
from shortlist.server.db.models import Setting
from shortlist.server.services.watching.sync import plex_is_connected


@pytest.fixture
def rows(sessions):
    with sessions() as session:
        for key in ("plex.url", "plex.token", "tmdb.apikey", "llm_web.search_provider"):
            session.merge(Setting(key=key, value="a bare string"))
        session.commit()
    return SimpleNamespace(sessions=sessions)


def test_the_playback_listener_reads_them_as_not_connected(rows):
    assert plex_is_connected(rows.sessions) is False


@pytest.mark.parametrize("service", ["tmdb", "plex", "keenable"])
def test_an_assistant_connection_reads_them_as_not_configured(rows, service):
    with rows.sessions() as session:
        _revision, configured = ConnectionService._snapshot(session, service)

    assert configured is False
