"""shortlist/server/services/watching_account.py — what a transfer and its undo leave behind.

The write lock, the audit trail of an interrupted copy, the watched cache after an undo, and the
undo's read-back. The fake PMS and the fixtures are the ones in `test_watching_account.py`.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import pytest

from shortlist.server.db.models import Event, WatchedTitle, WatchEvent, WatchStateSnapshot, utcnow
from shortlist.server.services.watching_account import undo_transfer
from tests.unit import test_watching_account as base
from tests.unit.test_watching_account import FakePlex, leaf, replicate

sessions = base.sessions
session = base.session

WATCHED_AT = int(datetime(2024, 3, 1, tzinfo=UTC).timestamp())


def episode(key: int, *, show: int = 9, at: int = WATCHED_AT):
    return leaf(key, count=1, show=show, kind="episode", at=at)


def cached(session, key: int, media_type: str) -> None:
    """A `watched_titles` row as the next watch sync creates it: dated today, not yet stamped."""
    session.add(
        WatchedTitle(
            user_id=2,
            section_key="1",
            rating_key=key,
            tmdb_id=key,
            media_type=media_type,
            title=f"title {key}",
            year=2020,
            watch_count=1,
            viewed_at=utcnow(),
        )
    )


def cache_of(session) -> dict[int, bool]:
    """Rating key -> whether it still carries a copied date, for the watching account."""
    session.expire_all()
    rows = session.query(WatchedTitle).filter(WatchedTitle.user_id == 2)
    return {row.rating_key: row.source_viewed_at is not None for row in rows}


def undo(session, plex, snapshot_id: int, **kw):
    report = undo_transfer(
        session,
        sessions=base._factory_for(session),
        snapshot_id=snapshot_id,
        plex=plex,
        target_token="TARGET",
        **kw,
    )
    session.commit()
    return report


class TestTheWriteLockIsNeverHeldAcrossAPlexRead:
    def test_another_writer_gets_in_during_every_library_and_log_read(self, session):
        database = session.get_bind().url.database
        blocked: list[str] = []

        class Probing(FakePlex):
            def _probe(self, read: str) -> None:
                with closing(sqlite3.connect(database, timeout=0, isolation_level=None)) as other:
                    try:
                        other.execute("BEGIN IMMEDIATE")
                        other.execute("ROLLBACK")
                    except sqlite3.OperationalError:
                        blocked.append(read)

            def read_watch_state(self, sections, token):
                self._probe(f"state:{token}")
                return super().read_watch_state(sections, token)

            def play_history(self, since=None):
                self._probe("history")
                return super().play_history(since)

        report = replicate(session, Probing({"ADMIN": {100: leaf(100, count=1, at=WATCHED_AT)}}))
        session.commit()

        assert report.events_copied == 1
        assert blocked == []


class TestAFailureAfterTheWritesStillLeavesItsAudit:
    class VerifyFailsOnce(FakePlex):
        """The read that follows the writes answers HTTP 500 once."""

        failed_once = False

        def read_watch_state(self, sections, token):
            if token == "TARGET" and self.writes and not self.failed_once:
                self.failed_once = True
                raise TimeoutError("boom")
            return super().read_watch_state(sections, token)

    def _plex(self):
        return self.VerifyFailsOnce({"ADMIN": {100: leaf(100, count=1)}, "TARGET": {77: leaf(77, count=1)}})

    def test_the_audit_row_records_what_was_written(self, session):
        with pytest.raises(TimeoutError):
            replicate(session, self._plex(), job_id=1)

        row = session.query(Event).filter(Event.scope == "watching_account.transfer").one()
        snapshot = session.query(WatchStateSnapshot).one()
        assert row.level == "error"
        assert row.message["error"] == "TimeoutError"
        assert (row.message["marks"], row.message["unmarks"], row.message["applied"]) == (1, 1, 2)
        assert (row.message["snapshot_id"], row.message["from_user_id"], row.message["to_user_id"]) == (
            snapshot.id,
            1,
            2,
        )
        assert session.query(WatchEvent).count() == 0

    def test_the_retry_names_the_first_attempts_snapshot(self, session):
        plex = self._plex()
        with pytest.raises(TimeoutError):
            replicate(session, plex, job_id=1)

        retry = replicate(session, plex, job_id=1)

        assert retry.planned == 0
        assert retry.snapshot_id == session.query(WatchStateSnapshot).one().id

    def test_a_dry_run_names_no_snapshot(self, session):
        plex = self._plex()
        with pytest.raises(TimeoutError):
            replicate(session, plex, job_id=1)

        assert replicate(session, plex, job_id=1, dry_run=True).snapshot_id is None
