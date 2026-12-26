"""Run and event retention: what pruning removes and what it must keep."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from shortlist.server.db.models import User
from tests.integration.api.api_runs_support import add_run, pick_row


class TestRunRetention:
    def test_retention_prunes_runs_older_than_configured_months_but_keeps_picks(self, client: TestClient):
        """prune_runs deletes runs older than retention_months but keeps their picks (nulls run_id)
        so the dashboard's lifetime metrics survive. Runs inside the window are untouched."""

        from shortlist.server.db.models import PickRow, Run, RunUser
        from shortlist.server.services.retention import prune_runs

        with client.app.state.sessions() as session:
            uid = session.query(User).first().id
            now = datetime.now(UTC)
            stale = Run(trigger="manual", status="ok", started_at=now - timedelta(days=100))  # beyond 3 months
            recent = Run(trigger="manual", status="ok", started_at=now - timedelta(days=2))  # inside
            session.add_all([stale, recent])
            session.flush()
            stale_id, recent_id = stale.id, recent.id
            for i, run in enumerate((stale, recent)):
                session.add(RunUser(run_id=run.id, user_id=uid, status="ok"))
                session.add(pick_row(run, uid, i, title="X"))
            session.commit()

            prune_runs(session, retention_months=3)
            session.commit()

            kept_runs = {r.id for r in session.query(Run).all()}
            assert stale_id not in kept_runs  # old run pruned
            assert recent_id in kept_runs  # recent run kept
            assert session.query(RunUser).filter(RunUser.run_id == stale_id).count() == 0  # detail gone
            # Picks survive with a null run_id (dashboard metrics preserved).
            assert session.query(PickRow).count() == 2
            orphaned = session.query(PickRow).filter(PickRow.run_id.is_(None)).first()
            assert orphaned is not None and orphaned.tmdb_id == 0  # stale run's pick, now detached

    def test_pruning_a_run_never_touches_the_delivery_ledger(self, client: TestClient):
        """`deliveries` says which Plex collection IS which row for which person.

        It is keyed by SLUG rather than by foreign key precisely so it outlives runs and rows.
        Pruning it would strand real collections on real users' servers with nothing left that knows
        to clean them up — a silent, unrecoverable leak of other people's rows onto their screens.
        """
        from shortlist.server.db.models import Delivery, PickRow, Run
        from shortlist.server.services.retention import prune_runs

        with client.app.state.sessions() as session:
            uid = session.query(User).first().id
            now = datetime.now(UTC)
            stale = add_run(session, started_at=now - timedelta(days=100))
            session.add(pick_row(stale, uid, 1, title="X"))
            session.add(Delivery(collection_slug="picked", user_slug="sarah", library_key="1", rating_key=4242))
            session.commit()

            prune_runs(session, retention_months=3)
            session.commit()

            assert session.query(Run).count() == 0, "the old run should have gone"
            assert session.query(Delivery).count() == 1, "the delivery ledger must survive a prune"
            assert session.query(PickRow).count() == 1, "the impact ledger must survive a prune"

    def test_pruning_a_run_takes_its_activity_log_with_it(self, client: TestClient):
        """Narration is the storage hog and is meaningless without the run it describes."""
        from shortlist.server.db.models import Run, RunLogLine
        from shortlist.server.services.retention import prune_runs

        with client.app.state.sessions() as session:
            now = datetime.now(UTC)
            stale = Run(trigger="manual", status="ok", started_at=now - timedelta(days=100))
            recent = Run(trigger="manual", status="ok", started_at=now - timedelta(days=2))
            session.add_all([stale, recent])
            session.flush()
            session.add_all(
                [
                    RunLogLine(run_id=stale.id, seq=0, stage="history", user_slug="sarah"),
                    RunLogLine(run_id=recent.id, seq=0, stage="history", user_slug="sarah"),
                ]
            )
            recent_id = recent.id
            session.commit()

            prune_runs(session, retention_months=3)
            session.commit()

            remaining = session.query(RunLogLine).all()
            assert [line.run_id for line in remaining] == [recent_id]

    def test_events_retention_is_off_by_default_and_prunes_when_set(self, client: TestClient):
        """The audit trail answers "what changed on whose share at 03:31" (plex-safety rule 10), so
        it is the one record kept forever unless the owner asks otherwise."""
        from shortlist.server.db.models import Event
        from shortlist.server.services.retention import prune_events

        with client.app.state.sessions() as session:
            now = datetime.now(UTC)
            session.add_all(
                [
                    Event(scope="privacy.sync", level="info", message={}, ts=now - timedelta(days=400)),
                    Event(scope="privacy.sync", level="info", message={}, ts=now - timedelta(days=2)),
                ]
            )
            session.commit()

            prune_events(session, retention_months=0)  # the default
            session.commit()
            assert session.query(Event).count() == 2, "0 must mean keep forever"

            prune_events(session, retention_months=3)
            session.commit()
            assert session.query(Event).count() == 1

    def test_pruning_every_event_forgets_how_far_the_errors_were_cleared(self, client: TestClient):
        """An emptied table is numbered from 1 again, so a kept mark would hide the next errors."""
        from shortlist.server.db.models import Event
        from shortlist.server.services.retention import prune_events

        with client.app.state.sessions() as session:
            session.add(Event(scope="requests.failed", level="error", message={}, ts=datetime.now(UTC)))
            session.commit()
            (only,) = session.query(Event.id).one()
        client.post("/api/events/errors/clear", json={"through_id": only})
        with client.app.state.sessions() as session:
            session.query(Event).update({Event.ts: datetime.now(UTC) - timedelta(days=400)})
            prune_events(session, retention_months=3)
            session.add(Event(scope="requests.failed", level="error", message={}, ts=datetime.now(UTC)))
            session.commit()

        assert len(client.get("/api/events/log", params={"errors": True}).json()) == 1
