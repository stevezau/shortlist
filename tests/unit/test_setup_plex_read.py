"""Finishing setup while Plex cannot be read says so, and logs why."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from shortlist.server.assistant.changes import ChangeError
from shortlist.server.db.models import Server, Setting, User
from shortlist.server.services import setup_workflow


@pytest.fixture
def linked(threaded_sessions):
    """A linked server with a TMDB key and one person, so only the library read is in question."""
    with threaded_sessions() as session:
        session.add(Server(name="Home", machine_id="abc", url="http://plex.invalid", token_enc="x", owner_account_id=1))
        session.add(Setting(key="plex.token", value={"v": "stored"}))
        session.add(Setting(key="tmdb.apikey", value={"v": "stored"}))
        session.add(User(plex_account_id=10, username="sarah", slug="sarah", user_type="shared"))
        session.commit()
    return threaded_sessions


def _secrets() -> MagicMock:
    secrets = MagicMock()
    secrets.decrypt.return_value = "token"
    return secrets


@pytest.mark.parametrize(
    ("sections", "message"),
    [
        ({"side_effect": ConnectionError("http://plex.invalid?X-Plex-Token=madeup")}, "could not read your Plex"),
        ({"return_value": []}, "at least one movie or show library"),
    ],
    ids=["unreadable", "no-libraries"],
)
def test_the_refusal_names_what_actually_went_wrong(linked, monkeypatch, sections: dict, message: str):
    plex = MagicMock()
    plex.sections.configure_mock(**sections)
    monkeypatch.setattr(setup_workflow, "PlexClient", lambda *_: plex)
    warnings = MagicMock()
    monkeypatch.setattr(setup_workflow, "logger", warnings)

    with linked() as session, pytest.raises(ChangeError) as refused:
        libraries = setup_workflow.read_setup_libraries(session, _secrets())
        setup_workflow.require_completion_ready_in_session(session, _secrets(), libraries)

    assert message in str(refused.value)
    assert warnings.warning.called is ("side_effect" in sections)
    assert "madeup" not in str(warnings.mock_calls)
