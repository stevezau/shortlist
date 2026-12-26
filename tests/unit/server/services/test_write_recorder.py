"""Each Plex write the engine makes is in the database as soon as it is made (plex-safety rule 10)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from shortlist.engine.models import (
    FilterWritten,
    RowSwept,
    RunReport,
    SharedRowChanged,
    ShelfChanged,
    ShelfRecord,
    TrimChanged,
    UserRunReport,
    VerificationCleared,
)
from shortlist.server.db.models import Event, Run, User
from shortlist.server.services.runs import persistence as run_persistence
from shortlist.server.services.write_audit import WriteRecorder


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


def test_a_shared_row_and_a_shelf_move_are_stored_at_once(sessions):
    recorder = WriteRecorder(sessions, dry_run=False, run_id=7)
    row = UserRunReport(username="Shared", slug="shared_popular", status="ok")

    recorder(SharedRowChanged(row))
    recorder(ShelfChanged(ShelfRecord("Movies", 2, moved=["Popular"], verified=True)))

    [shared] = _events(sessions, "run.shared")
    assert (shared["row"], shared["status"], shared["run_id"]) == ("shared_popular", "ok", 7)
    assert [(e["library"], e["moved"], e["run_id"]) for e in _events(sessions, "run.hub_order")] == [
        ("Movies", ["Popular"], 7)
    ]


def test_a_shared_row_that_then_fails_keeps_one_event_that_says_so(sessions):
    recorder = WriteRecorder(sessions, dry_run=False, run_id=7)
    row = UserRunReport(username="Shared", slug="shared_popular", status="ok")
    recorder(SharedRowChanged(row))

    row.status, row.error = "error", "promote: refused"
    recorder(SharedRowChanged(row))

    [event] = _events(sessions, "run.shared")
    assert (event["status"], event["error"]) == ("error", "promote: refused")
    with sessions() as session:
        assert session.query(Event).filter_by(scope="run.shared").one().level == "error"


@pytest.mark.parametrize("finish", ["saved", "raised"])
def test_the_end_of_the_run_does_not_audit_again_what_was_recorded(sessions, finish):
    with sessions() as session:
        session.add(Run(id=7, trigger="manual", status="running", dry_run=False, started_at=datetime.now(UTC)))
        session.commit()
    row = UserRunReport(username="Shared", slug="shared_popular", status="ok")
    shelf = ShelfRecord("Movies", 2, moved=["Popular"], verified=True)
    report = RunReport(started_at=datetime.now(UTC), users=[row], hub_orderings=[shelf])
    recorder = WriteRecorder(sessions, dry_run=False, run_id=7)
    recorder(SharedRowChanged(row))
    recorder(ShelfChanged(shelf))

    if finish == "saved":
        run_persistence.persist_report(sessions, 7, report)
    else:
        run_persistence.audit_failed_run(sessions, 7, report)

    assert len(_events(sessions, "run.shared")) == 1
    assert len(_events(sessions, "run.hub_order")) == 1


def test_a_jobs_shelf_move_is_filed_under_the_shelf_scopes(sessions):
    recorder = WriteRecorder(sessions, dry_run=False, job="sync.check")

    recorder(ShelfChanged(ShelfRecord("Movies", 2, moved=["Popular"], verified=True)))
    recorder(ShelfChanged(ShelfRecord("TV", 0, placed=False, reason="anchor not found")))

    assert [e["job"] for e in _events(sessions, "shelf.order")] == ["sync.check"]
    assert [e["library"] for e in _events(sessions, "shelf.unplaced")] == ["TV"]
