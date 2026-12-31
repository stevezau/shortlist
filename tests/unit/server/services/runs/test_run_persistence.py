from dataclasses import fields
from datetime import UTC, datetime
from typing import ClassVar

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from shortlist.engine.models import (
    MediaType,
    MissingTitle,
    Pick,
    RequestOutcome,
    RequestReport,
    RunReport,
    ShelfRecord,
    SlowSmartCollection,
    UserRunReport,
)
from shortlist.server.db.models import Delivery, Event, RequestCandidate, Run, RunUser, User
from shortlist.server.services import write_audit
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.runs.persistence import (
    _cost_blob,
    _finalize_run,
    _persist_user_report,
    _record_deliveries,
    persist_report,
    persist_request_queue,
)
from shortlist.server.services.runs.pick_outcomes import reconcile_watched
from shortlist.server.services.sse import EventBus
from shortlist.server.services.write_audit import WriteRecorder
from tests.watch_fixtures import live_row, personal_delivery
from tests.write_events import writes_of


class TestCostBlob:
    def test_seconds_become_integer_milliseconds(self):
        report = UserRunReport(username="alex", slug="alex")
        report.setup_s = 421.0
        report.row_timing = {"picked-for-you": {"duration_s": 12.04, "blocked_s": 0.31}}
        report.pool_costs = [
            {
                "label": "movie · tmdb, llm_web",
                "tokens": 15917,
                "exa_searches": 3,
                "duration_s": 398.0,
                "rows": ["picked-for-you"],
            }
        ]
        blob = _cost_blob(report)
        assert blob["setup_ms"] == 421000
        assert blob["rows"]["picked-for-you"] == {"duration_ms": 12040, "blocked_ms": 310}
        assert blob["pools"][0]["duration_ms"] == 398000
        assert blob["pools"][0]["tokens"] == 15917
        assert "duration_s" not in blob["pools"][0]

    def test_a_report_that_measured_nothing_persists_null(self):
        """Not `{}`: an empty blob would render as a real measurement of zero. A user who never
        reached the gather (no rows due) genuinely has nothing recorded."""
        assert _cost_blob(UserRunReport(username="alex", slug="alex")) is None


class TestARealFailureOutlivesAThresholdReason:
    """A queued title always carries a reason, so the merge has to know which one matters: the record that
    Sonarr was broken must not be overwritten by the next night's threshold note."""

    FAILURE = "Sonarr GET /lookup returned HTTP 503"
    NOTE = "max_per_run (3) already filled"
    NEWER_NOTE = "rating below auto_min_rating (7.5)"

    @pytest.mark.parametrize(
        ("first", "second", "kept"),
        [
            (FAILURE, NOTE, FAILURE),
            (FAILURE, "Radarr POST /movie returned HTTP 500", "Radarr POST /movie returned HTTP 500"),
            (NOTE, NEWER_NOTE, NEWER_NOTE),
            ("", NOTE, NOTE),
        ],
    )
    def test_the_stored_reason_after_two_passes(self, sessions, first, second, kept):
        for run_id, detail in enumerate((first, second), start=1):
            title = MissingTitle(
                tmdb_id=5,
                title="Heat",
                media_type=MediaType.MOVIE,
                year=1995,
                rating=8.0,
                vote_count=500,
                demand=2,
                detail=detail,
                send_failed="HTTP" in detail,  # the two failures here; the rest are threshold notes
            )
            report = RunReport(started_at=datetime.now(UTC), dry_run=False, requests=RequestReport(queued=[title]))
            with sessions() as session:
                persist_request_queue(session, run_id, report)
                session.commit()

        with sessions() as session:
            assert session.query(RequestCandidate).one().detail == kept


def test_nothing_else_writes_between_a_reports_first_read_and_its_commit(threaded_sessions):
    """A title rejected in between was put back on the list, and one filed in between lost the whole report."""
    with threaded_sessions() as session:
        session.add(RequestCandidate(tmdb_id=1, media_type="movie", title="Film", status="suggested"))
        run = Run(trigger="manual", status="running", stats={})
        session.add(run)
        session.commit()
        run_id = run.id
    refused: list[bool] = []

    class _Users(list):
        """The report's people, read after the first query: where the owner presses Reject."""

        def __iter__(self):
            with threaded_sessions() as session:
                session.execute(text("PRAGMA busy_timeout=0"))
                try:
                    session.query(RequestCandidate).update({"status": "rejected"})
                    session.commit()
                    refused.append(False)
                except OperationalError:
                    refused.append(True)
            return super().__iter__()

    persist_report(threaded_sessions, run_id, RunReport(started_at=datetime.now(UTC), users=_Users()))

    assert refused and all(refused)


def _persist(sessions, report: RunReport, *, scope: str | None = None) -> tuple[int, list]:
    """Persist `report` onto a new running run, and read back its events (all of them, or one scope's).

    Its writes are announced first, one at a time, as the engine does while it runs."""
    with sessions() as session:
        run = Run(trigger="manual", status="running", dry_run=report.dry_run, stats={})
        session.add(run)
        session.commit()
        run_id = run.id

    recorder = WriteRecorder(sessions, dry_run=report.dry_run, run_id=run_id)
    for write in writes_of(report):
        recorder(write)
    persist_report(sessions, run_id, report)

    with sessions() as session:
        events = session.query(Event).order_by(Event.id)
        return run_id, (events.filter_by(scope=scope) if scope else events).all()


class TestTheShelfEventsANightlyRunEmits:
    """`audit_hub_orderings` for a persisted RUN; `jobs._audit_hub_orderings` calls it without one for the
    on-demand handlers.

    Tested separately from the jobs path because the two write under separate scope
    names, and `docs/guides.md` tells owners to read THIS one back after a nightly run
    (`/api/events/log?scope=run.hub_unplaced` — the change log has no screen yet). The jobs-path
    tests in `test_jobs.py` cannot see a regression here.
    """

    @staticmethod
    def _emit(entries: list[dict], *, dry_run: bool = False) -> list[tuple]:
        from types import SimpleNamespace
        from unittest.mock import patch

        seen: list[tuple] = []
        report = SimpleNamespace(hub_orderings=entries)
        with patch.object(write_audit, "add_audit", lambda session, scope, level, **f: seen.append((scope, level, f))):
            write_audit.audit_hub_orderings(None, report, dry_run=dry_run, run_id=7)
        return seen

    def test_a_placement_that_could_not_be_applied_gets_its_own_scope_and_no_verified(self):
        """`verified` answers "we asked Plex and it stuck". Nothing was asked here, so answering it
        would be a fabrication — and the separate scope is what keeps `_shelf_contention`'s bounded
        window holding only the repeated moves it counts."""
        seen = self._emit([ShelfRecord("Movies", 0, placed=False, reason="anchor not found")])

        assert [(a[0], a[1]) for a in seen] == [("run.hub_unplaced", "warning")]
        fields = seen[0][2]
        assert fields["reason"] == "anchor not found" and fields["verified"] is None
        assert fields["library"] == "Movies" and fields["run_id"] == 7

    def test_a_row_with_nothing_built_in_a_library_is_recorded_without_a_warning(self):
        seen = self._emit([ShelfRecord("TV", 0, placed=False, nothing_built=True)])

        assert [(a[0], a[1]) for a in seen] == [("run.hub_unplaced", "info")]
        assert seen[0][2]["nothing_built"] is True

    def test_a_move_still_uses_the_ordinary_scope(self):
        seen = self._emit([ShelfRecord("Movies", 1, moved=["Picked for You"], verified=True)])

        assert [(a[0], a[1]) for a in seen] == [("run.hub_order", "info")]

    def test_an_unverified_move_is_a_warning(self):
        """A shelf we asked for and did not get — the large-server case the whole audit was rebuilt around."""
        seen = self._emit([ShelfRecord("Movies", 1, moved=["Picked for You"], verified=False)])

        assert [(a[0], a[1]) for a in seen] == [("run.hub_order", "warning")]

    def test_a_dry_run_is_never_a_warning_on_either_scope(self):
        """A preview asked Plex for nothing, so neither kind is an alarm."""
        seen = self._emit(
            [
                ShelfRecord("Movies", 0, placed=False, reason="anchor not found"),
                ShelfRecord("TV", 1, moved=["row"], verified=False),
            ],
            dry_run=True,
        )

        assert [(a[0], a[1]) for a in seen] == [("run.hub_unplaced", "info"), ("run.hub_order", "info")]


class TestARunAuditsEveryShareFilterWrite:
    """`run.privacy_sync` from the RUN path — the record the runless jobs now share (`test_jobs.py`
    `TestRunlessPrivacyPassesAuditFilterWrites`). Pinned so sharing the emitter cannot change what a run
    has always written: rows already in the table and in support bundles read this exact shape."""

    def test_a_persisted_run_records_each_accounts_before_and_after(self, sessions):
        report = RunReport(started_at=datetime.now(UTC), dry_run=False)
        report.filter_writes = {
            300: {"username": "dave", "fields": {"filterMovies": ("", "label!=shortlist_sarah")}, "at": 12.5}
        }

        run_id, events = _persist(sessions, report, scope="run.privacy_sync")

        assert [(e.level, e.message) for e in events] == [
            (
                "info",
                {
                    "run_id": run_id,
                    "dry_run": False,
                    "plex_account_id": 300,
                    "username": "dave",
                    "fields": {"filterMovies": {"before": "", "after": "label!=shortlist_sarah"}},
                },
            )
        ]
        assert list(events[0].message) == ["run_id", "dry_run", "plex_account_id", "username", "fields"]


class TestGroupLabelAudit:
    """Group label writes, trims, undos and verifications are audited like every other write to Plex (rule 10)."""

    def test_trims_undos_and_label_writes_are_each_audited(self, sessions):
        report = RunReport(started_at=datetime.now(UTC), dry_run=False)
        report.trim_ran = True
        report.group_label_writes = [
            {
                "action": "add",
                "section_key": "1",
                "label": "shortlistgroup_0_1",
                "rating_keys": [5, 6],
                "applied": True,
            },
            {
                "action": "remove",
                "section_key": "1",
                "label": "shortlistgroup_1_0",
                "rating_keys": [7],
                "applied": False,
                "error": "boom",
            },
            {
                "action": "delete_sentinel",
                "section_key": "2",
                "label": "Shortlist privacy check x",
                "rating_keys": [9],
                "applied": True,
            },
            {"action": "conflict", "code": 4, "slugs": ["a", "b"], "applied": False},
        ]
        report.filter_trims = {
            300: {
                "username": "dave",
                "fields": {"filterMovies": ("label!=shortlist_a", "label!=shortlistgroup_0_0")},
                "removed": ["shortlist_a"],
                "removed_by_field": {"filterMovies": ["shortlist_a"]},
                "verified": True,
                "undone": False,
            },
            301: {
                "username": "erin",
                "fields": {"filterMovies": ("label!=shortlist_a", "")},
                "removed": ["shortlist_a"],
                "removed_by_field": {"filterMovies": ["shortlist_a"]},
                "verified": False,
                "undone": True,
            },
        }

        run_id, events = _persist(sessions, report)

        labels = [e for e in events if e.scope == "run.group_labels"]
        assert [(e.level, e.message["action"]) for e in labels] == [
            ("info", "add"),
            ("warning", "remove"),
            ("info", "delete_sentinel"),
            ("error", "conflict"),
        ]
        assert labels[0].message == {
            "run_id": run_id,
            "dry_run": False,
            "action": "add",
            "section_key": "1",
            "label": "shortlistgroup_0_1",
            "rating_keys": [5, 6],
            "applied": True,
            "error": None,
        }
        assert labels[3].message["slugs"] == ["a", "b"] and labels[3].message["code"] == 4
        trims = [e for e in events if e.scope == "run.privacy_sync" and e.message.get("step")]
        assert [(e.level, e.message["step"], e.message["username"]) for e in trims] == [
            ("info", "trim", "dave"),
            ("error", "trim_undo", "erin"),
        ]
        assert trims[0].message["fields"] == {
            "filterMovies": {"before": "label!=shortlist_a", "after": "label!=shortlistgroup_0_0"}
        }
        assert trims[0].message["removed"] == ["shortlist_a"] and trims[0].message["verified"] is True
        assert trims[1].message["verified"] is False

    def test_a_trim_that_could_not_be_put_back_is_an_error_event_naming_why(self, sessions):
        report = RunReport(started_at=datetime.now(UTC), dry_run=False)
        report.filter_flushed = True
        report.filter_trims = {
            301: {
                "username": "erin",
                "fields": {"filterMovies": ("label!=shortlist_a", "")},
                "removed": ["shortlist_a"],
                "removed_by_field": {"filterMovies": ["shortlist_a"]},
                "verified": False,
                "undone": False,
                "undo_error": "RuntimeError: plex.tv 503",
            }
        }

        _, events = _persist(sessions, report)

        trim = next(e for e in events if e.scope == "run.privacy_sync" and e.message.get("step"))
        assert (trim.level, trim.message["step"], trim.message["undo_error"]) == (
            "error",
            "trim_undo_failed",
            "RuntimeError: plex.tv 503",
        )
        check = next(e for e in events if e.scope == "run.privacy_check")
        assert check.message["flushed"] is True

    def test_the_run_stats_count_trims_skips_and_undos_only_when_a_trim_ran(self, sessions):
        quiet = RunReport(started_at=datetime.now(UTC), dry_run=False)
        run_id, _ = _persist(sessions, quiet)
        with sessions() as session:
            assert "privacy_trim" not in session.get(Run, run_id).stats

        ran = RunReport(started_at=datetime.now(UTC), dry_run=False)
        ran.trim_ran = True
        ran.filter_trims = {
            1: {"username": "a", "fields": {}, "removed": [], "verified": True, "undone": False},
            2: {"username": "b", "fields": {}, "removed": [], "verified": False, "undone": True},
        }
        ran.trim_skipped = {"c": "no_token"}
        run_id, _ = _persist(sessions, ran)
        with sessions() as session:
            assert session.get(Run, run_id).stats["privacy_trim"] == {
                "trimmed": 2,
                "skipped": {"c": "no_token"},
                "undone": 1,
            }

    def test_verifications_are_stored_cleared_and_audited(self, sessions):
        with sessions() as session:
            session.add_all(
                [
                    User(plex_account_id=1, username="a", slug="a", group_code=3),
                    User(plex_account_id=2, username="b", slug="b", group_code=4, group_verified_code=4),
                    User(plex_account_id=3, username="c", slug="c"),
                ]
            )
            session.commit()
        report = RunReport(started_at=datetime.now(UTC), dry_run=False)
        report.group_verifications = {1: 3, 3: -1}
        report.group_verifications_cleared = [2]

        _, events = _persist(sessions, report)

        with sessions() as session:
            got = {u.plex_account_id: u.group_verified_code for u in session.query(User)}
            assert got == {1: 3, 2: None, 3: -1}
        cleared, check = [e for e in events if e.scope == "run.privacy_check"]
        assert cleared.message["cleared"] == [2]
        assert check.message["verified"] == {"1": 3, "3": -1}

    def test_a_dry_run_stores_no_verification_and_labels_its_events(self, sessions):
        with sessions() as session:
            session.add(User(plex_account_id=1, username="a", slug="a", group_code=3))
            session.commit()
        report = RunReport(started_at=datetime.now(UTC), dry_run=True)
        report.group_verifications = {1: 3}
        report.group_label_writes = [
            {"action": "add", "section_key": "1", "label": "shortlistgroup_0_1", "rating_keys": [5], "applied": False}
        ]

        _, events = _persist(sessions, report)

        with sessions() as session:
            assert session.query(User).one().group_verified_code is None
        assert [e.message["dry_run"] for e in events if e.scope == "run.group_labels"] == [True]


SWEEP_REASON = (
    "row was broken beyond repair in place: no share filter could hide it (wrong type for its library, or no "
    "shortlist label at all, an orphan from an interrupted run), or it shared a collection tag with other people's "
    "rows and held their picks. Keys starting 'freed-name helper:' are not rows: a helper a stopped run left "
    "behind while freeing a row's name"
)


class TestARunAuditsItsSweep:
    """`run.sweep` from the RUN path — the record the runless jobs now share (`test_jobs.py`
    `TestRunlessPrivacyPassesAuditTheirSweep`). Pinned so sharing the emitter cannot change what a run has
    always written: rows already in the table and in support bundles read this exact shape."""

    SWEPT: ClassVar[dict[str, list[str]]] = {
        "sarah": ["Picked for Sarah"],
        "freed-name helper:mike": ["Picked for Mike ~freeing"],
    }

    def _sweep(self, sessions, *, dry_run: bool, swept_rows: dict) -> tuple[int, list]:
        report = RunReport(started_at=datetime.now(UTC), dry_run=dry_run)
        report.swept_rows = swept_rows
        return _persist(sessions, report, scope="run.sweep")

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_a_persisted_run_records_every_row_and_helper_it_deleted(self, sessions, dry_run):
        run_id, events = self._sweep(sessions, dry_run=dry_run, swept_rows=dict(self.SWEPT))

        assert [(e.level, e.message) for e in events] == [
            (
                "warning",
                {"run_id": run_id, "dry_run": dry_run, "reason": SWEEP_REASON, "deleted": self.SWEPT},
            )
        ]
        assert list(events[0].message) == ["run_id", "dry_run", "reason", "deleted"]

    def test_a_run_that_swept_nothing_adds_no_event(self, sessions):
        _, events = self._sweep(sessions, dry_run=False, swept_rows={})

        assert events == []


def _persist_converge(sessions, *, dry_run: bool, scope: str, **lists) -> tuple[int, list]:
    """Persist a run whose converge phase recorded `lists`, and read back every event of `scope`."""
    return _persist(sessions, RunReport(started_at=datetime.now(UTC), dry_run=dry_run, **lists), scope=scope)


class TestARunAuditsItsConvergeDemotions:
    """`run.demote` — converge takes rows off Home (a paused person, a shared row switched off, an unknown owner
    it may not delete, a row on the owner's Home that should not be). It wrote only a sorted list of labels to
    the run log, so nothing said which collection, in which library, or why (plex-safety rule 10)."""

    DEMOTED: ClassVar[list[dict]] = [
        {
            "label": "Shortlist_sarah",
            "title": "Picked for Sarah",
            "rating_key": 4101,
            "library_key": "1",
            "library": "Movies",
            "reason": "paused",
        },
        {
            "label": "Shortlist_mike",
            "title": "Picked for Mike",
            "rating_key": 4102,
            "library_key": "2",
            "library": "TV Shows",
            "reason": "on_owner_home",
        },
    ]

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_a_persisted_run_records_every_row_it_took_off_home(self, sessions, dry_run):
        """Info, not warning: each is the intended effect of a setting (a pause, a switched-off row) or a
        correction that only ever hides more — nothing the owner has to act on."""
        demoted = [dict(entry) for entry in self.DEMOTED]
        run_id, events = _persist_converge(sessions, dry_run=dry_run, scope="run.demote", converge_demotions=demoted)

        assert [(e.level, e.message) for e in events] == [
            ("info", {"run_id": run_id, "dry_run": dry_run, "demoted": self.DEMOTED})
        ]
        assert list(events[0].message) == ["run_id", "dry_run", "demoted"]

    def test_a_run_that_demoted_nothing_adds_no_event(self, sessions):
        _, events = _persist_converge(sessions, dry_run=False, scope="run.demote", converge_demotions=[])

        assert events == []


ORPHAN_REASON = (
    "its label names no one Shortlist knows (the person was removed from the server or from Shortlist) and the "
    "roster read was complete, so the collection was deleted"
)


class TestARunAuditsItsOrphanDeletes:
    """`run.orphan_delete` — converge DELETES a collection whose label names nobody on the roster, the one
    irreversible thing it does. It recorded only `orphans_removed`, a list of labels no event carried
    (plex-safety rule 10)."""

    DELETED: ClassVar[list[dict]] = [
        {
            "label": "Shortlist_ghost",
            "title": "Picked for Ghost",
            "rating_key": 4103,
            "library_key": "1",
            "library": "Movies",
        }
    ]

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_a_persisted_run_records_every_collection_it_deleted(self, sessions, dry_run):
        deleted = [dict(entry) for entry in self.DELETED]
        run_id, events = _persist_converge(
            sessions, dry_run=dry_run, scope="run.orphan_delete", orphan_deletions=deleted
        )

        assert [(e.level, e.message) for e in events] == [
            ("warning", {"run_id": run_id, "dry_run": dry_run, "reason": ORPHAN_REASON, "deleted": self.DELETED})
        ]
        assert list(events[0].message) == ["run_id", "dry_run", "reason", "deleted"]

    def test_a_run_that_deleted_nothing_adds_no_event(self, sessions):
        _, events = _persist_converge(sessions, dry_run=False, scope="run.orphan_delete", orphan_deletions=[])

        assert events == []

    def test_a_demotion_is_never_filed_as_a_delete_or_the_reverse(self, sessions):
        """Two scopes so "what was destroyed at 03:31" is answerable on its own, as `orphans_removed` promised."""
        demoted = [dict(entry) for entry in TestARunAuditsItsConvergeDemotions.DEMOTED]
        _, deletes = _persist_converge(sessions, dry_run=False, scope="run.orphan_delete", converge_demotions=demoted)

        assert deletes == []


class TestTheZeroRequestedEventSaysWhetherItWasReachable:
    """`_emit_request_events` — "0 requested" has two shapes and only one is about the owner's
    settings. `min_demand` counts DISTINCT wanters, so a run covering fewer people than the floor
    could never have filled the pool, whatever the settings were. Six such events on a
    real server (2026-09-03, every one a one-user manual run) raised "Nothing is being
    requested — loosen your floors" while the nightly 46-user run was requesting normally."""

    @staticmethod
    def _emit(*, users: int, demand_floor: int) -> dict:
        from types import SimpleNamespace
        from unittest.mock import patch

        from shortlist.server.services.runs import persistence as rp

        seen: list[tuple] = []
        requests = RequestReport(wanted=650, pool_size=0, demand_floor=demand_floor)
        report = SimpleNamespace(
            requests=requests,
            dry_run=False,
            mdblist_rate_limited=False,
            users=[UserRunReport(username=f"u{i}", slug=f"u{i}") for i in range(users)],
        )
        with patch.object(write_audit, "add_audit", lambda session, scope, level, **f: seen.append((scope, level, f))):
            rp._emit_request_events(None, 7, report)
        return next(f | {"_level": level} for scope, level, f in seen if scope == "requests.none_qualified")

    def test_a_run_smaller_than_its_own_demand_floor_is_info_and_flagged(self):
        fields = self._emit(users=1, demand_floor=2)

        assert fields["_level"] == "info", "arithmetically guaranteed, so not an alarm"
        assert fields["demand_unreachable"] is True
        assert (fields["users"], fields["demand_floor"]) == (1, 2)

    def test_a_full_roster_that_cleared_nothing_is_still_a_warning(self):
        """The shape the alert exists for: plenty of people, plenty missing, floors too tight."""
        fields = self._emit(users=46, demand_floor=2)

        assert fields["_level"] == "warning"
        assert fields["demand_unreachable"] is False

    def test_a_floor_of_one_is_never_unreachable(self):
        """The default. One person wanting a title is one wanter, so a single-user run clears it."""
        assert self._emit(users=1, demand_floor=1)["demand_unreachable"] is False


class TestRunLevelFailuresAreRecorded:
    @staticmethod
    def _emit(emitter: str, **report_fields) -> list[tuple[str, str, dict]]:
        from unittest.mock import patch

        from shortlist.server.services.runs import persistence as rp

        seen: list[tuple] = []
        report = RunReport(started_at=datetime.now(UTC), **report_fields)
        with patch.object(write_audit, "add_audit", lambda session, scope, level, **f: seen.append((scope, level, f))):
            if emitter == "requests":
                rp._emit_request_events(None, 7, report)
            else:
                getattr(rp, emitter)(None, report, dry_run=False, run_id=7)
        return seen

    def test_a_failed_request_pass_is_an_error_event_with_no_made_up_title(self):
        events = self._emit("requests", requests=RequestReport(error="RuntimeError: no client"))

        assert [(scope, level, f["detail"]) for scope, level, f in events] == [
            ("requests.failed", "error", "RuntimeError: no client")
        ]

    def test_the_run_stats_say_why_beside_the_settings_warnings(self):
        from shortlist.server.services.runs.persistence import _requests_warnings

        report = RequestReport(warnings=["Sonarr not configured"], error="RuntimeError: no client")

        assert _requests_warnings(report) == [
            "Sonarr not configured",
            "The request pass failed: RuntimeError: no client",
        ]

    def test_a_spent_quota_is_reported_with_requests_off(self):
        events = self._emit("requests", mdblist_rate_limited=True)

        assert [(scope, level) for scope, level, _ in events] == [("requests.rate_limited", "warning")]

    def test_a_converge_pass_that_could_not_finish_is_recorded(self):
        events = self._emit("audit_converge_failures", converge_failures=2)

        assert [(scope, level, f["failed"]) for scope, level, f in events] == [
            ("run.converge_incomplete", "warning", 2)
        ]

    def test_a_converge_pass_that_finished_records_nothing(self):
        assert self._emit("audit_converge_failures") == []


class TestTheRequestsEventIsWrittenWheneverThePassDidAnything:
    """`run.requests` used to be written only when something was auto-SENT, and `outcomes` holds only
    sends — so a night that queued 51 titles for the owner's approval left no audit event at all."""

    @staticmethod
    def _emit(requests, **kwargs) -> list[tuple[str, dict]]:
        from types import SimpleNamespace
        from unittest.mock import patch

        from shortlist.server.services.runs import persistence as rp

        seen: list[tuple] = []
        report = SimpleNamespace(requests=requests, dry_run=False, users=[], mdblist_rate_limited=False)
        with patch.object(write_audit, "add_audit", lambda session, scope, level, **f: seen.append((scope, level, f))):
            rp._emit_request_events(None, 7, report, **kwargs)
        return [(level, fields) for scope, level, fields in seen if scope == "run.requests"]

    @staticmethod
    def _title(tmdb_id: int):
        return MissingTitle(
            tmdb_id=tmdb_id, title=f"T{tmdb_id}", media_type=MediaType.MOVIE, year=2020, rating=7.5, vote_count=900
        )

    def test_a_pass_that_only_queued_still_leaves_the_event_with_its_counts(self):
        requests = RequestReport(considered=5, wanted=40, pool_size=12, queued=[self._title(i) for i in range(3)])

        events = self._emit(requests)

        assert len(events) == 1, "a queued-only night left no audit event"
        level, fields = events[0]
        assert level == "info"
        assert (fields["considered"], fields["queued"], fields["sent"]) == (5, 3, 0)
        assert fields["outcomes"] == []
        assert fields["run_id"] == 7

    def test_the_event_records_how_many_queued_titles_really_wait_in_the_inbox(self):
        requests = RequestReport(considered=5, queued=[self._title(i) for i in range(3)])

        ((_, fields),) = self._emit(requests, waiting=1)

        assert (fields["queued"], fields["waiting"]) == (3, 1)

    def test_a_pass_that_sent_carries_the_sent_count_beside_its_outcomes(self):
        sent = self._title(1)
        requests = RequestReport(
            considered=2,
            wanted=10,
            pool_size=4,
            sent=[sent],
            queued=[self._title(2)],
            outcomes=[RequestOutcome(tmdb_id=1, title="T1", media_type=MediaType.MOVIE, status="requested")],
        )

        (_, fields), *rest = self._emit(requests)

        assert rest == []
        assert (fields["considered"], fields["queued"], fields["sent"]) == (2, 1, 1)
        assert [o["tmdb_id"] for o in fields["outcomes"]] == [1]

    def test_a_pass_that_neither_queued_nor_sent_writes_no_event(self):
        assert self._emit(RequestReport(wanted=40, pool_size=12, considered=0)) == []
        assert self._emit(None) == []


class TestAPickSurvivesTheSaveAndTheReadBack:
    """A field dropped on the way in or out reads as "unknown" the next night and fails silently: no `recipe`
    means a settings change no longer rebuilds the row, no `built_at` leaves the idle hold inert, no lead seed
    carries an old watch's picks under a new name (#133)."""

    #: rating_key is remapped at delivery; the order rating is display only and never stored.
    NOT_CARRIED: ClassVar[set[str]] = {"rating_key", "order_rating", "order_rating_source"}

    def test_every_stored_field_comes_back(self, sessions):
        pick = Pick(
            tmdb_id=100,
            rating_key=1,
            title="T100",
            rank=3,
            reason="because",
            media_type=MediaType.SHOW,
            seed_tmdb_id=900,
            seed_title="Fargo",
            collection_slug="because",
            section_key="2",
            library="TV Shows",
            sources=["tmdb", "llm_web"],
            affinity=0.5,
            rating=7.5,
            year=1999,
            recipe="abc123",
            built_at=datetime(2026, 8, 20, 3, 30, tzinfo=UTC),
            lead_seed_tmdb_id=901,
            lead_seed_title="Barry",
        )
        carried = [f for f in fields(Pick) if f.name not in self.NOT_CARRIED]
        # A field left at its default would pass this test while being dropped.
        assert [f.name for f in carried if getattr(pick, f.name) == f.default] == []
        with sessions() as session:
            user = User(plex_account_id=1, username="sarah", slug="sarah", enabled=True)
            run = Run(trigger="manual", status="ok", dry_run=False, stats={})
            session.add_all([user, run])
            session.commit()
            report = UserRunReport(username="sarah", slug="sarah", status="ok", picks=[pick])
            _persist_user_report(session, run.id, user, report, dry_run=False)
            live_row(session, user.id, "because", "2")
            personal_delivery(session, run.id, user_id=user.id, slug="because", library="2")
            session.commit()

        builder = ContextBuilder(sessions, secrets=None, bus=EventBus())
        with sessions() as session:
            previous = builder._previous_picks(session)

        key = ("sarah", "because", "2")
        [read_back] = previous[key]
        assert {f.name: getattr(read_back, f.name) for f in carried} == {f.name: getattr(pick, f.name) for f in carried}
        assert builder._previous_recipes(previous) == {key: "abc123"}


class TestTheLedgerRecordsWhatWasWrittenToASummaryAndSortTitle:
    """Issue #120. The ledger's record is what lets clearing a row's field hand back ONLY what Shortlist
    wrote — so the persist must forget a record the run cleared, and must keep one a run never reached."""

    def _entry(self, **details) -> dict:
        return {"row_slug": "gems", "library_key": "1", "rating_key": 42, "row_title": "Gems", **details}

    def test_a_record_the_run_wrote_is_stored_and_one_it_cleared_is_forgotten(self, sessions):
        with sessions() as session:
            _record_deliveries(session, "sarah", [self._entry(summary_written="Hi", title_sort_written="!1_Gems")])
            row = session.get(Delivery, ("gems", "sarah", "1"))
            assert (row.summary_written, row.title_sort_written) == ("Hi", "!1_Gems")

            _record_deliveries(session, "sarah", [self._entry(summary_written=None, title_sort_written=None)])
            assert (row.summary_written, row.title_sort_written) == (None, None)

    def test_an_entry_without_the_keys_keeps_the_record(self, sessions):
        """A legacy breakdown, or a library delivery never reached the description step for, says
        nothing about what Plex holds — forgetting would strand a value Shortlist really wrote."""
        with sessions() as session:
            _record_deliveries(session, "sarah", [self._entry(summary_written="Hi", title_sort_written=None)])
            _record_deliveries(session, "sarah", [self._entry()])
            assert session.get(Delivery, ("gems", "sarah", "1")).summary_written == "Hi"


class TestTheLedgerRecordsTheSeasonACollectionWasBuiltFor:
    """#137 C-1: promotion keeps a seasonal collection built for another season hidden, and reads which season
    from here. "" (not seasonal) is a record too; a breakdown without the key says nothing."""

    def _entry(self, **season) -> dict:
        return {"row_slug": "seasonal", "library_key": "1", "rating_key": 42, "row_title": "Picks", **season}

    def test_each_delivery_records_its_season_and_a_plain_build_records_none(self, sessions):
        with sessions() as session:
            _record_deliveries(session, "sarah", [self._entry(season="christmas@2026-12-25")])
            row = session.get(Delivery, ("seasonal", "sarah", "1"))
            assert row.season == "christmas@2026-12-25"

            _record_deliveries(session, "sarah", [self._entry(season="")])
            assert row.season == ""

    def test_an_entry_without_the_key_keeps_the_record(self, sessions):
        with sessions() as session:
            _record_deliveries(session, "sarah", [self._entry(season="pat@2027-03-17")])
            _record_deliveries(session, "sarah", [self._entry()])
            assert session.get(Delivery, ("seasonal", "sarah", "1")).season == "pat@2027-03-17"


class TestExclusionsSkippedAreAudited:
    """A row that set its no-repeat / keep-out rules aside for someone (#138) says so in the change log."""

    def _events(self, sessions, *, skipped: list[str], dry_run: bool = False) -> tuple[int, list]:
        with sessions() as session:
            session.add(User(plex_account_id=1, username="ann", slug="ann", enabled=True))
            session.commit()
        report = RunReport(started_at=datetime.now(UTC), dry_run=dry_run)
        report.users.append(UserRunReport(username="ann", slug="ann", exclusions_skipped=skipped))
        return _persist(sessions, report, scope="row.exclusions_skipped")

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_one_event_per_person_and_row_with_the_run_and_dry_run_flag(self, sessions, dry_run):
        run_id, events = self._events(sessions, skipped=["quiet-nights", "loud-nights"], dry_run=dry_run)

        assert [
            (e.level, e.message["run_id"], e.message["dry_run"], e.message["user"], e.message["row"]) for e in events
        ] == [
            ("info", run_id, dry_run, "ann", "quiet-nights"),
            ("info", run_id, dry_run, "ann", "loud-nights"),
        ]

    def test_nothing_is_written_when_no_row_skipped_its_rules(self, sessions):
        _, events = self._events(sessions, skipped=[])

        assert events == []

    @pytest.mark.parametrize("dry_run", [False, True])
    def test_the_rows_are_kept_on_the_persons_stored_trace_for_the_run_page(self, sessions, dry_run):
        run_id, _ = self._events(sessions, skipped=["quiet-nights"], dry_run=dry_run)

        with sessions() as session:
            assert session.query(RunUser).filter_by(run_id=run_id).one().trace["exclusions_skipped"] == ["quiet-nights"]

    def test_the_stored_trace_has_no_key_when_no_row_skipped_its_rules(self, sessions):
        run_id, _ = self._events(sessions, skipped=[])

        with sessions() as session:
            assert "exclusions_skipped" not in (session.query(RunUser).filter_by(run_id=run_id).one().trace or {})


class TestReconcileCommitsPerPerson:
    def test_reconcile_watched_commits_once_per_person_so_the_write_lock_is_not_held_for_the_whole_pass(
        self, seeded_sessions: sessionmaker
    ):
        from sqlalchemy import event

        with seeded_sessions() as session:
            for n in range(3):
                session.add(User(plex_account_id=700 + n, username=f"u{n}", slug=f"u{n}", enabled=True))
            session.commit()
        commits: list[int] = []
        event.listen(seeded_sessions.kw["bind"], "commit", lambda conn: commits.append(1))
        profiles = [type("P", (), {"slug": f"u{n}", "history": [], "history_complete": False})() for n in range(3)]

        reconcile_watched(seeded_sessions, profiles, {})

        assert len(commits) >= 3


class TestFinalizeKeepsTheRunScope:
    def test_scope_survives_finalize_but_expected_rosters_do_not(self):
        scope = {"user_slugs": ["u0"], "row_slugs": ["reqs"]}
        run = Run(
            trigger="manual",
            status="running",
            stats={"scope": scope, "expected_users": [{"slug": "u0"}], "expected_rows": [{"slug": "reqs"}]},
        )
        _finalize_run(run, RunReport(started_at=datetime.now(UTC)), "ok", ok=1, errors=0)
        assert run.stats["scope"] == scope
        assert "expected_users" not in run.stats and "expected_rows" not in run.stats

    def test_what_the_run_was_asked_for_survives_finalize(self):
        requested = {"user_ids": None, "collection_ids": [3], "dry_run": True}
        run = Run(trigger="manual", status="running", stats={"requested": requested})

        _finalize_run(run, RunReport(started_at=datetime.now(UTC)), "ok", ok=1, errors=0)

        assert run.stats["requested"] == requested


class TestSlowSmartCollectionsAreStored:
    def _stats(self, found) -> dict:
        report = RunReport(started_at=datetime.now(UTC))
        report.slow_smart_collections = found
        run = Run(trigger="schedule", status="running")
        _finalize_run(run, report, None, ok=1, errors=0)
        return run.stats

    def test_slow_smart_collections_are_stored_when_measured(self):
        stats = self._stats([SlowSmartCollection("2", "TV Shows", "577250", "New Shows")])

        assert stats["slow_smart_collections"] == [
            {"section_key": "2", "section_title": "TV Shows", "rating_key": "577250", "title": "New Shows"}
        ]

    def test_the_key_is_absent_when_not_measured(self):
        assert "slow_smart_collections" not in self._stats(None)

    def test_an_empty_measurement_is_stored_as_an_empty_list(self):
        assert self._stats([])["slow_smart_collections"] == []


class TestPrivacyFindingsKeepARunOk:
    """A privacy finding is reported in the run's stats, never as a status: every reader that filters on
    `status in ("ok", "error")` would drop a run with any other value."""

    def test_a_run_with_every_kind_of_finding_is_stored_ok_with_the_findings(self, sessions):
        report = RunReport(started_at=datetime.now(UTC), dry_run=False)
        report.unhideable_measured = True
        report.unhideable_rows = {5: {"username": "kid", "found": [1]}}
        report.unreadable_filters = {6: {"username": "lisa", "found": "label contains &"}}
        report.filters_enforcement_measured = True
        report.filters_not_enforced = {7: {"username": "mike", "found": [5]}}

        run_id, _events = _persist(sessions, report)

        with sessions() as session:
            stored = session.get(Run, run_id)
            assert stored.status == "ok"
            assert stored.stats["unhideable_rows"] == {"5": {"username": "kid", "found": [1]}}
            assert stored.stats["unreadable_filters"] == {"6": {"username": "lisa", "found": "label contains &"}}
            assert stored.stats["filters_not_enforced"] == {"7": {"username": "mike", "found": [5]}}
