"""Every stored time reads back aware, in UTC: SQLite keeps no zone, so the column type puts it back."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from sqlalchemy import DateTime, func, select

from shortlist.server.db.models import Base, Run

TEN_AHEAD = timezone(timedelta(hours=10))
MOMENT = datetime(2026, 3, 1, 9, 30, tzinfo=UTC)


def test_every_time_column_in_the_schema_reads_back_aware():
    import shortlist.server.assistant_auth.models
    import shortlist.server.db.assistant_models  # noqa: F401 — registers its tables on Base

    zoneless = [
        f"{table.name}.{column.name}"
        for table in Base.metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, DateTime)  # a `UtcDateTime` wraps one rather than being one
    ]

    assert zoneless == []


def test_a_time_written_in_another_zone_reads_back_as_the_same_moment_in_utc(sessions):
    with sessions() as session:
        session.add_all(
            [
                Run(trigger="manual", status="ok", started_at=MOMENT.astimezone(TEN_AHEAD)),
                Run(trigger="manual", status="ok", started_at=MOMENT + timedelta(hours=1), finished_at=None),
            ]
        )
        session.commit()

    with sessions() as session:
        stored = session.scalars(select(Run).order_by(Run.id)).first().started_at
        first, last, either = session.execute(
            select(
                func.min(Run.started_at),
                func.max(Run.started_at),
                func.min(func.coalesce(Run.finished_at, Run.started_at)),
            )
        ).one()
        later = session.scalars(select(Run.id).where(Run.started_at > MOMENT.astimezone(TEN_AHEAD))).all()

    assert [t.utcoffset() for t in (stored, first, last, either)] == [timedelta(0)] * 4
    assert (stored, first, last, either) == (MOMENT, MOMENT, MOMENT + timedelta(hours=1), MOMENT)
    assert len(later) == 1
