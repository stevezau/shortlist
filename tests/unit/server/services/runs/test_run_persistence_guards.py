"""What persisting a run must hold to: the claiming row, masked errors, one way to delete runs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event

from shortlist.engine.models import MediaType, MissingTitle, RequestWhy, RunReport, UserRunReport
from shortlist.server.db.models import Event, PickRow, Run, RunLogLine, RunSharedRow, RunUser, User
from shortlist.server.services import retention
from shortlist.server.services.runs import persistence as run_persistence
from shortlist.server.services.runs import pick_outcomes


@pytest.fixture
def sessions(threaded_sessions):
    with threaded_sessions() as session:
        session.add(User(id=1, plex_account_id=10, username="sarah", slug="sarah", user_type="shared"))
        session.commit()
    return threaded_sessions


def _run(sessions) -> int:
    with sessions() as session:
        run = Run(trigger="manual", status="running", dry_run=False, stats={})
        session.add(run)
        session.commit()
        return run.id


def test_a_queued_title_is_filed_under_the_row_that_claimed_it():
    title = MissingTitle(tmdb_id=1, title="t", media_type=MediaType.MOVIE, year=2020, rating=8.0, vote_count=500)
    title.why = [RequestWhy(user="sarah", row="First", row_slug="first")]
    title.row_slug = "claimed"

    assert run_persistence._row_slug(title) == "claimed"


def test_the_account_that_wanted_a_title_is_stored_beside_the_name():
    why = [RequestWhy(user="sarah", row="First", row_slug="first", account_id=4242)]

    assert run_persistence._why_json(why)[0]["account_id"] == 4242


def test_a_tokened_url_in_a_persons_failure_is_never_stored(sessions):
    run_id = _run(sessions)
    failure = UserRunReport(username="sarah", slug="sarah", status="error")
    failure.error = "HTTPError: http://plex.invalid/library?X-Plex-Token=madeuptoken123"
    report = RunReport(started_at=datetime.now(UTC), users=[failure])
    report.error = failure.error

    run_persistence.persist_report(sessions, run_id, report)

    with sessions() as session:
        stored = [session.query(RunUser).one().error, session.get(Run, run_id).stats["error"]]
        stored += [str(row.message) for row in session.query(Event).all()]
    assert any("REDACTED" in text for text in stored)
    assert not any("madeuptoken123" in text for text in stored)


@pytest.mark.parametrize(("which", "left"), [("one", 1), ("all", 0)])
def test_deleting_runs_takes_their_records_and_keeps_picks(sessions, which: str, left: int):
    ids = [_run(sessions), _run(sessions)]
    with sessions() as session:
        for run_id in ids:
            session.add(RunUser(run_id=run_id, user_id=1, status="ok"))
            session.add(RunLogLine(run_id=run_id, seq=1, user_slug="sarah", stage="done"))
            session.add(RunSharedRow(run_id=run_id, collection_slug="staff", status="ok"))
            session.add(PickRow(run_id=run_id, user_id=1, tmdb_id=run_id, media_type="movie", rating_key=1, rank=1))
        session.commit()

    with sessions() as session:
        gone = retention.delete_runs(session, [ids[0]] if which == "one" else ids)
        session.commit()

        assert gone == len(ids) - left
        for model in (Run, RunUser, RunLogLine, RunSharedRow):
            assert session.query(model).count() == left, model.__name__
        assert session.query(PickRow).count() == len(ids)
        assert session.query(PickRow).filter(PickRow.run_id.isnot(None)).count() == left


def test_another_write_gets_in_between_two_runs(sessions, monkeypatch):
    """All the picks in one write held the lock for longer than other writers wait."""
    ids = [_run(sessions), _run(sessions)]
    with sessions() as session:
        for run_id in ids:
            session.add(PickRow(run_id=run_id, user_id=1, tmdb_id=run_id, media_type="movie", rating_key=1, rank=1))
        session.commit()

    ids.append(_run(sessions))  # no picks, so nothing to wait for
    detached: list[int] = []
    pauses: list[float] = []
    monkeypatch.setattr(retention.time, "sleep", pauses.append)

    def others_see(conn, cursor, statement, *_):
        if statement.startswith("UPDATE picks"):
            with sessions() as other:
                detached.append(other.query(PickRow).filter(PickRow.run_id.is_(None)).count())

    with sessions() as session:
        event.listen(session.get_bind(), "before_cursor_execute", others_see)
        try:
            retention.delete_runs(session, ids)
        finally:
            event.remove(session.get_bind(), "before_cursor_execute", others_see)

    assert detached == [0, 1, 2]
    assert pauses == [retention._LET_OTHERS_WRITE_S] * 2


@pytest.mark.parametrize(("age", "withdrawn"), [(0, ["Kept"]), (1, [])], ids=["at-the-cutoff", "past-it"])
def test_only_a_credit_inside_the_window_is_withdrawn(sessions, age: int, withdrawn: list[str]):
    now = datetime.now(UTC)
    watched = now - timedelta(days=pick_outcomes.UNWATCH_WITHDRAW_DAYS, seconds=age)
    with sessions() as session:
        session.add(
            PickRow(user_id=1, tmdb_id=5, media_type="movie", rating_key=1, rank=1, title="Kept", watched_at=watched)
        )
        session.commit()

        user = session.get(User, 1)

        assert pick_outcomes._withdraw_unwatched(session, user, {}, set(), now=now) == withdrawn
