"""Each Plex write the engine makes is in the database as soon as it is made (plex-safety rule 10)."""

from __future__ import annotations

import pytest

from shortlist.engine.models import FilterWritten, RowSwept, TrimChanged, VerificationCleared
from shortlist.server.db.models import Event, User
from shortlist.server.services.run_persistence import WriteRecorder


def _events(sessions, scope: str) -> list[dict]:
    with sessions() as session:
        return [e.message for e in session.query(Event).filter_by(scope=scope).order_by(Event.id)]


def test_each_write_is_stored_at_once_on_one_event_per_kind(sessions):
    recorder = WriteRecorder(sessions, dry_run=False, job="privacy.sync")

    recorder(RowSwept("sarah", "Picked for Sarah"))
    assert [e["deleted"] for e in _events(sessions, "run.sweep")] == [{"sarah": ["Picked for Sarah"]}]
    recorder(RowSwept("mike", "Picked for Mike"))

    [event] = _events(sessions, "run.sweep")
    assert event["deleted"] == {"sarah": ["Picked for Sarah"], "mike": ["Picked for Mike"]}
    assert (event["run_id"], event["job"]) == (None, "privacy.sync")


def test_a_second_write_to_one_account_keeps_what_it_started_as(sessions):
    recorder = WriteRecorder(sessions, dry_run=False)

    recorder(FilterWritten(7, "sarah", {"filterMovies": ("", "label!=a")}, unconfirmed=True))
    assert _events(sessions, "run.privacy_sync")[0]["verified"] is False
    recorder(FilterWritten(7, "sarah", {"filterMovies": ("label!=a", "label!=a,b")}))
    recorder(FilterWritten(8, "mike", {"filterMovies": ("", "label!=c")}))

    first, second = _events(sessions, "run.privacy_sync")
    assert first["fields"] == {"filterMovies": {"before": "", "after": "label!=a,b"}}
    assert "verified" not in first
    assert second["username"] == "mike"


def test_a_trim_event_says_how_the_trim_stands_now(sessions):
    recorder = WriteRecorder(sessions, dry_run=False)
    trim = {"username": "sarah", "fields": {}, "removed": ["shortlist_a"], "verified": False, "undone": False}

    recorder(TrimChanged(7, dict(trim)))
    recorder(TrimChanged(7, {**trim, "undone": True}))

    [event] = _events(sessions, "run.privacy_sync")
    assert event["step"] == "trim_undo"


def test_a_cleared_verification_is_forgotten_at_once(sessions):
    with sessions() as session:
        session.add(User(plex_account_id=7, username="sarah", slug="sarah", group_code=3, group_verified_code=3))
        session.add(User(plex_account_id=8, username="mike", slug="mike"))
        session.commit()
    recorder = WriteRecorder(sessions, dry_run=False)

    recorder(VerificationCleared(7))
    recorder(VerificationCleared(8))

    with sessions() as session:
        assert session.query(User).filter_by(plex_account_id=7).one().group_verified_code is None
    assert [e["cleared"] for e in _events(sessions, "run.privacy_check")] == [[7]]


def test_a_write_the_database_refuses_is_kept_and_stored_later(sessions):
    refusing = [True]

    def factory():
        if refusing[0]:
            raise OSError("database is locked")
        return sessions()

    recorder = WriteRecorder(factory, dry_run=False)
    recorder(RowSwept("sarah", "Picked for Sarah"))
    assert _events(sessions, "run.sweep") == []
    with pytest.raises(OSError):
        recorder.save()

    refusing[0] = False
    recorder.save()

    assert [e["deleted"] for e in _events(sessions, "run.sweep")] == [{"sarah": ["Picked for Sarah"]}]
