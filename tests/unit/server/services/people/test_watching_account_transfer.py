"""shortlist/server/services/people/watching_account.py — what a transfer and its undo leave behind.

The write lock, the audit trail of an interrupted copy, the watched cache after an undo, and the
undo's read-back. The fake PMS and the fixtures are the ones in `watching_account_support.py`.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import httpx
import pytest
from sqlalchemy import event

from shortlist.engine.watching.replica import WatchState
from shortlist.server.db.models import Event, WatchedTitle, WatchEvent, WatchStateSnapshot, utcnow
from shortlist.server.services.people import watching_account
from shortlist.server.services.people.watching_account import PlexStoppedAnswering, stamp_true_dates
from tests.unit.server.services.people import watching_account_support as base
from tests.unit.server.services.people.watching_account_support import FakePlex, FakeSection, leaf, replicate, undo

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


class TestAShowClearThatDoesNotHappen:
    class Refuses(FakePlex):
        def unscrobble_as(self, rating_key, token, *, dry_run=False):
            return False

    class Raises(FakePlex):
        def unscrobble_as(self, rating_key, token, *, dry_run=False):
            raise TimeoutError("boom")

    @pytest.mark.parametrize(("fake", "unreachable", "failed"), [(Refuses, 1, 0), (Raises, 0, 1)])
    def test_it_is_counted_and_never_reported_as_cleared(self, session, fake, unreachable, failed):
        report = replicate(
            session,
            fake({"ADMIN": {100: leaf(100, count=1)}, "TARGET": {100: leaf(100, count=1), 11: episode(11)}}),
        )

        assert (report.unreachable, report.failed, report.shows_cleared) == (unreachable, failed, 0)

    @pytest.mark.parametrize("fake", [Refuses, Raises])
    def test_an_undo_that_could_not_clear_the_show_stays_available(self, session, fake):
        plex = FakePlex({"ADMIN": {11: episode(11)}})
        transfer = replicate(session, plex)
        session.commit()

        undo(session, fake(plex.state), transfer.snapshot_id)

        assert session.get(WatchStateSnapshot, transfer.snapshot_id).restored_at is None


class TestUndoChecksWhatItRestored:
    class IgnoresWrites(FakePlex):
        """Answers 200 to every write and changes nothing."""

        def apply_watch_op(self, op, token, *, dry_run=False):
            return True

        def unscrobble_as(self, rating_key, token, *, dry_run=False):
            return True

    def _transferred(self, session):
        plex = FakePlex({"ADMIN": {100: leaf(100, count=1, at=WATCHED_AT)}})
        transfer = replicate(session, plex)
        session.commit()
        return plex, transfer

    def test_an_accepted_write_that_did_nothing_keeps_the_snapshot(self, session):
        plex, transfer = self._transferred(session)

        report = undo(session, self.IgnoresWrites(plex.state), transfer.snapshot_id)

        assert report.verify_mismatched == 1
        assert report.errors[0] == "The restore did not complete, so this transfer can still be undone."
        assert session.get(WatchStateSnapshot, transfer.snapshot_id).restored_at is None
        assert session.query(WatchEvent).count() == 1

    def test_a_check_that_could_not_be_read_keeps_the_snapshot_and_returns_the_report(self, session):
        plex, transfer = self._transferred(session)

        class CheckFails(FakePlex):
            def read_watch_state(self, sections, token):
                if self.writes:
                    raise TimeoutError("boom")
                return super().read_watch_state(sections, token)

        report = undo(session, CheckFails(plex.state), transfer.snapshot_id)

        assert report.applied == 1
        assert report.errors[0] == "The restore did not complete, so this transfer can still be undone."
        assert session.get(WatchStateSnapshot, transfer.snapshot_id).restored_at is None


class TestUndoTakesCopiedShowsOutOfTheCache:
    def _stamped(self, session, plex, *rows: tuple[int, str]):
        transfer = replicate(session, plex)
        session.commit()
        for key, media_type in rows:
            cached(session, key, media_type)
        stamp_true_dates(session, 2)
        session.commit()
        assert all(cache_of(session).values())
        return transfer

    def test_a_copied_show_is_removed_by_its_show_key(self, session):
        plex = FakePlex({"ADMIN": {11: episode(11), 100: leaf(100, count=1, at=WATCHED_AT)}})
        transfer = self._stamped(session, plex, (9, "show"), (100, "movie"))

        report = undo(session, plex, transfer.snapshot_id)

        assert cache_of(session) == {}
        assert report.titles_cached == -2

    def test_a_title_the_account_already_had_is_only_unstamped(self, session):
        had = {12: episode(12), 100: leaf(100, count=1)}
        plex = FakePlex(
            {"ADMIN": {11: episode(11), 12: episode(12), 100: leaf(100, count=1, at=WATCHED_AT)}, "TARGET": dict(had)}
        )
        transfer = self._stamped(session, plex, (9, "show"), (100, "movie"))

        report = undo(session, plex, transfer.snapshot_id)

        assert cache_of(session) == {9: False, 100: False}
        assert report.titles_cached == 0

    def test_a_snapshot_without_show_keys_unstamps_every_show(self, session):
        plex = FakePlex({"ADMIN": {11: episode(11), 100: leaf(100, count=1, at=WATCHED_AT)}})
        transfer = self._stamped(session, plex, (9, "show"), (100, "movie"))
        snapshot = session.get(WatchStateSnapshot, transfer.snapshot_id)
        snapshot.state = [[77, 1, 0, "episode"]]
        session.commit()

        undo(session, plex, transfer.snapshot_id)

        assert cache_of(session) == {9: False}

    def test_it_binds_no_variable_per_copied_title(self, session):
        plex = FakePlex({"ADMIN": {k: leaf(k, count=1, at=WATCHED_AT) for k in range(1000, 1300)}})
        transfer = self._stamped(session, plex, *[(k, "movie") for k in range(1000, 1300)])
        engine = session.get_bind()
        session.close()

        def lower_the_limit(dbapi_conn, *_):
            dbapi_conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 200)

        event.listen(engine, "checkout", lower_the_limit)
        try:
            report = undo(session, plex, transfer.snapshot_id)
        finally:
            event.remove(engine, "checkout", lower_the_limit)

        assert report.titles_cached == -300


class TestAnEmptySourceWritesNothing:
    @pytest.mark.parametrize("dry_run", [False, True])
    def test_the_targets_watches_are_left_alone(self, session, dry_run):
        had = {11: episode(11), 100: leaf(100, count=1)}
        plex = FakePlex({"ADMIN": {}, "TARGET": dict(had)})

        report = replicate(session, plex, dry_run=dry_run)

        assert (report.source_empty, report.planned, report.unmarks, report.snapshot_id) == (True, 0, 0, None)
        assert plex.writes == []
        assert plex.state["TARGET"] == had
        assert session.query(WatchStateSnapshot).count() == 0


class TestASourceThatCouldNotBeReadInFull:
    def test_the_refusal_does_not_claim_it_is_only_a_sharing_problem(self, session):
        class Partial(FakePlex):
            def read_watch_state(self, sections, token):
                return WatchState(items={}, unreadable=("2",))

        with pytest.raises(ValueError, match="incomplete list"):
            replicate(session, Partial())


def _refused() -> Exception:
    return httpx.ConnectError("connection refused")


def _server_error() -> Exception:
    request = httpx.Request("GET", "http://plex.invalid/:/scrobble")
    return httpx.HTTPStatusError("boom", request=request, response=httpx.Response(503, request=request))


class Dies(FakePlex):
    """Takes `answers` writes, then every further one raises `error()`."""

    def __init__(self, *args, answers: int = 0, error=_refused, **kwargs):
        super().__init__(*args, **kwargs)
        self.answers = answers
        self.error = error
        self.attempted = 0

    def _attempt(self) -> None:
        self.attempted += 1
        if self.attempted > self.answers:
            raise self.error()

    def apply_watch_op(self, op, token, *, dry_run=False):
        self._attempt()
        return super().apply_watch_op(op, token, dry_run=dry_run)

    def unscrobble_as(self, rating_key, token, *, dry_run=False):
        self._attempt()
        return super().unscrobble_as(rating_key, token, dry_run=dry_run)


LIMIT = watching_account.UNANSWERED_LIMIT


class TestACopyStopsWhenPlexStopsAnswering:
    FILMS: ClassVar[dict] = {key: leaf(key, count=1) for key in range(100, 130)}

    @pytest.mark.parametrize("error", [_refused, _server_error])
    def test_it_gives_up_after_a_run_of_unanswered_writes(self, session, error):
        plex = Dies({"ADMIN": dict(self.FILMS)}, answers=2, error=error)

        with pytest.raises(PlexStoppedAnswering):
            replicate(session, plex)

        assert plex.attempted == 2 + LIMIT
        row = session.query(Event).filter(Event.scope == "watching_account.transfer").one()
        assert (row.level, row.message["error"]) == ("error", "PlexStoppedAnswering")
        assert (row.message["applied"], row.message["failed"]) == (2, LIMIT)
        assert row.message["snapshot_id"] == session.query(WatchStateSnapshot).one().id

    def test_an_answer_in_between_starts_the_count_again(self, session):
        class Patchy(Dies):
            def _attempt(self):
                self.attempted += 1
                if self.attempted % LIMIT:
                    raise self.error()

        report = replicate(session, Patchy({"ADMIN": dict(self.FILMS)}))

        assert report.applied + report.failed == len(self.FILMS)

    def test_errors_about_one_title_never_stop_it(self, session):
        plex = Dies({"ADMIN": dict(self.FILMS)}, error=lambda: ValueError("bad row"))

        report = replicate(session, plex)

        assert report.failed == len(self.FILMS)

    def test_it_also_stops_while_clearing_shows(self, session):
        episodes = {key: episode(key, show=key + 1000) for key in range(10, 30)}
        plex = Dies({"ADMIN": {100: leaf(100, count=1)}, "TARGET": dict(episodes)}, answers=21)

        with pytest.raises(PlexStoppedAnswering):
            replicate(session, plex)

        assert plex.attempted == 21 + LIMIT

    def test_a_stopped_undo_is_audited_and_stays_available(self, session):
        plex = FakePlex({"ADMIN": dict(self.FILMS)})
        transfer = replicate(session, plex)
        session.commit()
        dying = Dies(plex.state)

        with pytest.raises(PlexStoppedAnswering):
            undo(session, dying, transfer.snapshot_id)

        assert dying.attempted == LIMIT
        assert session.get(WatchStateSnapshot, transfer.snapshot_id).restored_at is None
        row = session.query(Event).filter(Event.scope == "watching_account.undo").one()
        assert (row.level, row.message["restored_snapshot_id"], row.message["failed"]) == (
            "error",
            transfer.snapshot_id,
            LIMIT,
        )


class TestACopiedDateHoldsOnlyForTheCopiesOwnWrite:
    def _copy(self, session):
        plex = FakePlex({"ADMIN": {100: leaf(100, count=1, at=WATCHED_AT)}})
        replicate(session, plex)
        session.commit()
        return plex

    def _row(self, session, viewed_at: datetime) -> WatchedTitle:
        cached(session, 100, "movie")
        row = session.query(WatchedTitle).filter(WatchedTitle.user_id == 2).one()
        row.viewed_at = viewed_at
        session.commit()
        return row

    @pytest.mark.parametrize(("after_the_copy", "stamped"), [(timedelta(minutes=2), 1), (timedelta(days=1), 0)])
    def test_a_later_watch_keeps_its_own_date(self, session, after_the_copy, stamped):
        self._copy(session)
        self._row(session, utcnow() + after_the_copy)

        assert stamp_true_dates(session, 2) == stamped

    def test_a_repeat_copy_dates_the_events_from_this_copy(self, session):
        plex = self._copy(session)
        session.query(WatchEvent).update({WatchEvent.created_at: utcnow() - timedelta(days=30)})
        session.commit()
        self._row(session, utcnow() - timedelta(days=1))

        again = replicate(session, plex)
        session.commit()

        assert again.titles_cached == 1
        assert session.query(WatchEvent).count() == 1


def test_a_trailer_library_is_never_read_or_required(session):
    """It holds nothing anyone watched, and one that isn't shared would make the copy refuse or never undo."""

    class WithTrailers(FakePlex):
        def sections(self, types=("movie", "show")):
            trailers = FakeSection("3", "movie")
            trailers.shortlist_trailers = True
            return [*super().sections(types), trailers]

        def read_watch_state(self, sections, token):
            assert [key for key, _kind in sections] == ["1", "2"]
            return super().read_watch_state(sections, token)

    replicate(session, WithTrailers({"ADMIN": {11: episode(11)}}))
