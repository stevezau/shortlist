"""Explicit delivery records for tests that build picks directly instead of running Plex.

Call these at the simulated delivery boundary. Merely inserting a diagnostic run
or pick does not establish that Plex received it.
"""

from sqlalchemy import select

from shortlist.engine.timestamps import as_utc
from shortlist.server.db.models import Collection, Delivery, PickRow, RowDeliverySnapshot, Run, RunSharedRow, User
from shortlist.server.services.delivery_snapshots import record_snapshots


def live_row(session, user_id, slug, library):
    """Declare that the simulated delivery created a current Plex row."""
    user = session.get(User, user_id)
    if session.scalar(select(Collection).where(Collection.slug == slug)) is None:
        session.add(Collection(slug=slug, name=slug, enabled=True))
    if session.get(Delivery, (slug, user.slug, library)) is None:
        session.add(Delivery(user_slug=user.slug, collection_slug=slug, library_key=library, rating_key=1))
    session.flush()


def personal_delivery(session, run_id, *, user_id=1, slug="picked", library="1"):
    """One person's delivery of a row to a library, written by the production ledger.

    Call it once per run and library, after that run's picks are added, and in delivery order: a second call for
    the same delivery is ignored, and each delivery closes the one before it. Delivery time is the earliest
    pick's, or the run's start when it has none.
    """
    session.flush()
    run = session.get(Run, run_id) if run_id is not None else None
    picks = list(
        session.scalars(
            select(PickRow).where(
                PickRow.run_id == run_id,
                PickRow.user_id == user_id,
                PickRow.collection_slug == slug,
                PickRow.section_key == library,
            )
        )
    )
    if run is None:
        if run_id is None or not picks:
            return
        # A delivery happens inside a run, and the ledger records none without it.
        run = Run(id=run_id, trigger="schedule", status="ok", started_at=min(as_utc(p.created_at) for p in picks))
        session.add(run)
    when = min((as_utc(p.created_at) for p in picks), default=as_utc(run.started_at))
    user_slug = session.get(User, user_id).slug
    _record(
        session,
        run_id,
        user_slug,
        slug,
        library,
        user_id=user_id,
        delivered_at=when,
        picks=[
            {"tmdb_id": p.tmdb_id, "media_type": p.media_type, "rating_key": p.rating_key, "title": p.title or ""}
            for p in picks
        ],
    )


def shared_delivery(session, run_id, *, slug="staff", library="1"):
    """A shared row's delivery, from the run's report of it.

    A report with no `delivered_at` is dated to the run's start. That is a convenience for tests, not a
    production rule: nothing in the app infers a delivery time from the run that reported it.
    """
    session.flush()
    report = session.get(RunSharedRow, (run_id, slug))
    run = session.get(Run, run_id)
    _record(
        session,
        run_id,
        f"shared_{slug}",
        slug,
        library,
        user_id=None,
        delivered_at=as_utc(report.delivered_at or run.started_at),
        picks=[dict(p) for p in report.picks],
        audience=report.audience,
        muted=report.muted or [],
    )


def _record(session, run_id, owner, slug, library, *, user_id, delivered_at, **entry):
    """Hand `record_snapshots` the breakdown entry a successful delivery of one library would report."""
    ledger = session.get(Delivery, (slug, owner, library))
    breakdown = {
        "row_slug": slug,
        "library_key": library,
        "rating_key": ledger.rating_key if ledger else 1,
        "delivered_at": delivered_at.isoformat(),
        **entry,
    }
    breakdown["delivery_id"] = f"fixture:{run_id}:{owner}:{slug}:{library}"
    declared = session.scalar(
        select(RowDeliverySnapshot.picks).where(RowDeliverySnapshot.source_key == breakdown["delivery_id"])
    )
    record_snapshots(session, run_id, owner, [breakdown], user_id=user_id)
    if declared is not None:
        # The ledger keeps the first record of a delivery, so picks added after it would silently be on no row.
        assert {(p["tmdb_id"], p["media_type"]) for p in declared} == {
            (p["tmdb_id"], p["media_type"]) for p in breakdown["picks"]
        }, f"declare {breakdown['delivery_id']} once, after all of its picks are added"
