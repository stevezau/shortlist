"""What a queued job does by the time it runs: what it skips, what it records and what it reports."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from shortlist.engine.models import EngineConfig
from shortlist.server.db.models import (
    Collection,
    CollectionAudience,
    CollectionUserOverride,
    Event,
    Job,
    Run,
    RunUser,
    User,
    WatchStateSnapshot,
)
from shortlist.server.services import jobs
from shortlist.server.services.people.watching_account import TransferReport
from shortlist.server.services.rows import collection_reconcile
from shortlist.server.services.runs import pick_history

LONG_AGO = datetime.now(UTC) - timedelta(days=200)


def _user(app_sessions, slug: str, account: int, **overrides) -> int:
    with app_sessions() as session:
        user = User(
            plex_account_id=account,
            username=slug,
            slug=slug,
            user_type="shared",
            **{"enabled": True, "prefs": {}, **overrides},
        )
        session.add(user)
        session.commit()
        return user.id


def _row(app_sessions, **values) -> int:
    with app_sessions() as session:
        row = Collection(**{"slug": "picked", "name": "Picked", "media": "both", **values})
        session.add(row)
        session.commit()
        return row.id


def _events(app_sessions, scope: str) -> list[tuple[str, dict]]:
    with app_sessions() as session:
        return [(e.level, e.message) for e in session.query(Event).filter_by(scope=scope)]


class Plex:
    """Two libraries, one collection each. `fail_on` makes the write to that library raise."""

    def __init__(self, *, fail_on: int | None = None):
        self.fail_on = fail_on
        self.touched: list[str] = []

    def sections(self):
        return [SimpleNamespace(key=1, title="Movies", type="movie"), SimpleNamespace(key=2, title="TV", type="show")]

    def find_owned_collections(self, section, label):
        return [SimpleNamespace(title=f"Row in {section.title}", ratingKey=section.key, section=section.key)]

    def _write(self, collection):
        if collection.section == self.fail_on:
            raise ConnectionError("Plex went away")
        self.touched.append(collection.title)
        return True

    def demote_all(self, collection):
        return self._write(collection)

    def delete_owned_collection(self, collection):
        self._write(collection)


def _state(app_sessions, plex: Plex | None = None, *, forced_dry_run: bool = False, **run_service):
    def build_context(dry_run, plex_only=False):
        return SimpleNamespace(plex=plex or Plex(), config=EngineConfig(dry_run=forced_dry_run or dry_run))

    return SimpleNamespace(
        sessions=app_sessions,
        secrets=None,
        run_service=SimpleNamespace(build_context=build_context, **run_service),
    )


class TestTheContextGovernsTheDryRun:
    @pytest.mark.parametrize(("payload", "forced", "expected"), [(False, True, True), (True, False, True)])
    def test_either_side_can_force_a_preview_and_neither_can_lift_it(self, app_sessions, payload, forced, expected):
        state = _state(app_sessions, forced_dry_run=forced)

        assert jobs._job_context(state, {"dry_run": payload})[1] is expected


class TestARemovalQueuedForSomeoneWhoIsBack:
    def test_cleanup_leaves_a_person_who_was_switched_on_again(self, app_sessions):
        _user(app_sessions, "sarah", 555000101)
        plex = Plex()

        result = jobs._HANDLERS["user.cleanup"](_state(app_sessions, plex), {"slug": "sarah"})

        assert result["removed"] == [] and plex.touched == []

    @pytest.mark.parametrize("overrides", [{"enabled": False}, {"removed_at": LONG_AGO}])
    def test_cleanup_still_removes_the_rows_of_a_person_who_is_off(self, app_sessions, overrides):
        _user(app_sessions, "sarah", 555000101, **overrides)
        plex = Plex()

        jobs._HANDLERS["user.cleanup"](_state(app_sessions, plex), {"slug": "sarah"})

        assert plex.touched == ["Row in Movies", "Row in TV"]

    def test_a_late_hide_leaves_an_unpaused_person_alone(self, app_sessions):
        _user(app_sessions, "sarah", 555000101)
        plex = Plex()

        result = jobs._HANDLERS["user.hide"](_state(app_sessions, plex), {"slug": "sarah"})

        assert result["hidden"] == [] and plex.touched == []


class TestARowRemovalIsReadAgainWhenItRuns:
    @pytest.fixture
    def removals(self, monkeypatch) -> list[tuple]:
        asked: list[tuple] = []

        def reconcile(state, *, only_user_ids, in_sections, dry_run, **kwargs):
            asked.append((only_user_ids, in_sections))
            return dry_run

        monkeypatch.setattr(collection_reconcile, "reconcile_row_removal", reconcile)
        return asked

    def _run(self, app_sessions, **payload) -> None:
        jobs._HANDLERS["row.reconcile"](
            _state(app_sessions), {"slug": "picked", "build": "per_person", "scope": "collection.disable", **payload}
        )

    def test_a_row_switched_back_on_keeps_its_collections(self, app_sessions, removals):
        _user(app_sessions, "sarah", 555000101)
        _row(app_sessions)

        self._run(app_sessions, scope="collection.disable")

        assert removals == []

    def test_a_row_that_is_still_off_is_removed(self, app_sessions, removals):
        _row(app_sessions, enabled=False)

        self._run(app_sessions, scope="collection.disable")

        assert removals == [(None, None)]

    @pytest.mark.parametrize("scope", ["collection.cleanup", "collection.delete"])
    def test_a_removal_asked_for_outright_happens_on_a_row_that_is_on(self, app_sessions, removals, scope):
        _row(app_sessions)

        self._run(app_sessions, scope=scope)

        assert removals == [(None, None)]

    def test_only_the_people_the_row_no_longer_builds_for_lose_it(self, app_sessions, removals):
        back = _user(app_sessions, "sarah", 555000101)
        dropped = _user(app_sessions, "kenji", 555000102)
        muted = _user(app_sessions, "priya", 555000103)
        row = _row(app_sessions, audience="subset")
        with app_sessions() as session:
            session.add(CollectionAudience(collection_id=row, user_id=back))
            session.add(CollectionAudience(collection_id=row, user_id=muted))
            session.add(CollectionUserOverride(collection_id=row, user_id=muted, muted=True))
            session.commit()

        self._run(app_sessions, only_user_ids=[back, dropped, muted])

        assert removals == [({dropped, muted}, None)]

    def test_a_library_the_row_builds_in_again_is_left_alone(self, app_sessions, removals):
        _user(app_sessions, "sarah", 555000101)
        _row(app_sessions, media="movie")

        self._run(app_sessions, in_sections=["1", "2"])

        assert removals == [(None, {"2"})]

    def test_a_trailer_row_switched_back_on_keeps_its_trailer_libraries(self, app_sessions, removals, monkeypatch):
        _user(app_sessions, "sarah", 555000101)
        _row(app_sessions, media="movie", trailer_row=True)
        state = _state(app_sessions)
        plex = state.run_service.build_context(dry_run=True, plex_only=True).plex
        trailers = SimpleNamespace(key="3", type="movie", title="Trailers", shortlist_trailers=True)
        libraries = [*plex.sections(), trailers]
        monkeypatch.setattr(type(plex), "sections", lambda _self: libraries)

        jobs._HANDLERS["row.reconcile"](
            state, {"slug": "picked", "build": "per_person", "scope": "collection.disable", "in_sections": ["1", "3"]}
        )

        assert removals == [(None, {"1"})]


class TestWritesAreAuditedWhenTheJobFailsPartWay:
    def test_cleanup_records_the_library_it_already_emptied(self, app_sessions):
        with pytest.raises(ConnectionError):
            jobs._HANDLERS["user.cleanup"](_state(app_sessions, Plex(fail_on=2)), {"slug": "sarah"})

        [(level, message)] = _events(app_sessions, "user.disable.cleanup")
        assert level == "warning"
        assert message["removed"] == ["Row in Movies"]
        assert "Plex went away" in message["error"]

    def test_hide_records_what_it_already_hid(self, app_sessions):
        with pytest.raises(ConnectionError):
            jobs._HANDLERS["user.hide"](_state(app_sessions, Plex(fail_on=2)), {"slug": "sarah"})

        [(level, message)] = _events(app_sessions, "user.pause.hide")
        assert level == "warning" and message["hidden"] == 1

    def test_a_failed_row_removal_records_what_went(self, app_sessions, monkeypatch):
        def reconcile(state, *, removed, **kwargs):
            removed.append("Row in Movies")
            raise ConnectionError("Plex went away")

        monkeypatch.setattr(collection_reconcile, "reconcile_row_removal", reconcile)

        with pytest.raises(ConnectionError):
            jobs._HANDLERS["row.reconcile"](_state(app_sessions), {"slug": "picked", "scope": "collection.delete"})

        [(_, message)] = _events(app_sessions, "collection.delete")
        assert message["removed"] == ["Row in Movies"] and "error" in message

    @pytest.fixture
    def half_promoted(self, monkeypatch) -> None:
        """A promotion that lands one collection and then loses Plex."""
        from shortlist.engine import pipeline

        def promote(ctx, user, *args, into, **kwargs):
            into.add(42)
            raise ConnectionError("Plex went away")

        monkeypatch.setattr(jobs, "_merge_filters", lambda *args: None)
        monkeypatch.setattr(pipeline, "promote_user_rows", promote)
        monkeypatch.setattr(pipeline, "built_seasons", lambda ctx: {})

    def test_restore_records_what_it_already_showed(self, app_sessions, half_promoted):
        _user(app_sessions, "sarah", 555000101)

        with pytest.raises(ConnectionError):
            jobs._HANDLERS["user.restore"](_state(app_sessions), {"slug": "sarah"})

        [(level, message)] = _events(app_sessions, "user.unpause.restore")
        assert level == "warning" and message["restored"] == 1

    def test_a_days_schedule_records_what_it_already_showed(self, app_sessions, half_promoted):
        _row(app_sessions)
        person = SimpleNamespace(slug="sarah", plex_account_id=555000101)
        state = _state(app_sessions, enabled_profiles=lambda session: [person])

        with pytest.raises(ConnectionError):
            jobs._HANDLERS["rows.visibility"](state, {"row": "picked"})

        [(level, message)] = _events(app_sessions, "rows.visibility")
        assert level == "warning" and message["collections"] == 1


class TestOutcomesTheJobsPageShows:
    def test_a_history_sync_with_plex_not_connected_says_it_was_skipped(self, app_sessions):
        state = SimpleNamespace(sessions=app_sessions, run_service=None)

        result = asyncio.run(jobs._HANDLERS["sync.history"](state, {}))

        assert result["skipped"] is True and result["detail"].startswith("Skipped")

    @pytest.mark.parametrize(
        ("counts", "detail"),
        [
            ((3, 0, 0), "Watch history re-read for 3 of 3 people"),
            (
                (1, 1, 1),
                "Watch history re-read for 1 of 3 people; 1 only partly, because a library could not be read; "
                "could not read 1",
            ),
            ((0, 0, 0), "Nobody's watch history to re-read"),
            (None, "Skipped. Plex is not connected yet"),
        ],
    )
    def test_a_history_sync_says_who_it_read(self, app_sessions, monkeypatch, counts, detail):
        from shortlist.server.services.watching import sync as watch_sync

        async def sync_watched():
            return None if counts is None else watch_sync.WatchSyncCounts(*counts)

        monkeypatch.setattr(watch_sync, "plex_is_connected", lambda sessions: True)
        state = SimpleNamespace(sessions=app_sessions, run_service=SimpleNamespace(sync_watched=sync_watched))

        result = asyncio.run(jobs._HANDLERS["sync.history"](state, {}))

        assert result["detail"] == detail

    def test_a_theme_pass_names_failures_first(self):
        detail = jobs._themes_detail({"failed": 2, "authored_current": 1, "promoted": 3}, 0, dry_run=False)

        assert detail == (
            "2 themes could not be written (Activity has the reasons), 1 theme written, 3 moved on to their next theme"
        )

    def test_a_history_copy_reports_what_was_written_not_what_was_planned(self):
        report = TransferReport(planned=1200, applied=1100, marks=1200, failed=12, unreachable=88)

        detail = jobs._transfer_detail(report, dry_run=False)

        assert detail == (
            "Copied 1,100 of 1,200 changes onto that account. 12 failed. 88 skipped: libraries it can't see."
        )

    def test_a_history_copy_preview_reports_the_plan(self):
        report = TransferReport(planned=5, marks=4, unmarks=1)

        assert jobs._transfer_detail(report, dry_run=True) == (
            "Would copy 4 titles onto that account, removing 1 (preview)"
        )


class TestAClearOutsSentence:
    def test_only_what_was_cleared_is_named(self):
        detail = jobs._prune_detail((4, "run"), (0, "finished job"), (1, "change log entry", "change log entries"))

        assert detail == "Cleared out 4 runs and 1 change log entry"

    def test_nothing_cleared_says_so(self):
        assert jobs._prune_detail((0, "run"), (0, "finished job")) == "Nothing to clear out"


class TestFinishedJobsAgeOut:
    def _job(self, session, kind="privacy.sync", status="done", when=LONG_AGO, **values) -> int:
        job = Job(kind=kind, status=status, finished_at=when if status in ("done", "failed") else None, **values)
        session.add(job)
        session.flush()
        return job.id

    def test_old_finished_jobs_go_and_the_ones_something_reads_stay(self, app_sessions):
        with app_sessions() as session:
            old_done = self._job(session)
            old_failed = self._job(session, status="failed")
            newest_failed = self._job(session, status="failed")
            newest_done = self._job(session)
            queued = self._job(session, status="queued")
            of_an_operation = self._job(session, operation_id="op-1", effect_key="a")
            self._job(session, operation_id="op-2", effect_key="a")
            snapshotted = self._job(session)
            user = User(plex_account_id=555000101, username="sarah", slug="sarah", user_type="shared")
            session.add(user)
            session.flush()
            session.add(WatchStateSnapshot(user_id=user.id, job_id=snapshotted, state=[]))
            last = self._job(session)
            recent = self._job(session, kind="sync.users", when=datetime.now(UTC))
            session.commit()

            pruned = jobs.prune_jobs(session, 3)
            session.commit()

            kept = {job_id for (job_id,) in session.query(Job.id)}
        assert {old_done, old_failed, newest_done} & kept == set()
        assert {newest_failed, queued, of_an_operation, snapshotted, last, recent} <= kept
        assert pruned == 3

    def test_a_zero_limit_keeps_everything(self, app_sessions):
        with app_sessions() as session:
            self._job(session)
            self._job(session)

            assert jobs.prune_jobs(session, 0) == 0


class TestTheTitlesRealRunsDelivered:
    def test_a_dry_run_and_a_one_row_run_do_not_hide_an_earlier_delivery(self, app_sessions):
        person = _user(app_sessions, "sarah", 555000101)

        def entry(row: str, title: str) -> dict:
            return {"row_slug": row, "library_key": "1", "row_title": title}

        with app_sessions() as session:
            for dry_run, breakdown in (
                (False, [entry("picked", "Old pick"), entry("because", "Because of Heat")]),
                (False, [entry("picked", "New pick")]),
                (True, [entry("because", "Never delivered")]),
            ):
                run = Run(status="ok", dry_run=dry_run, trigger="manual")
                session.add(run)
                session.flush()
                session.add(RunUser(run_id=run.id, user_id=person, status="ok", breakdown=breakdown))
            session.commit()

            titles = [e["row_title"] for e in pick_history.latest_delivered(session, person)]

        assert titles == ["New pick", "Because of Heat"]
