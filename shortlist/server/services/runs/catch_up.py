"""Start a scheduled run again when it failed because Plex was away, once Plex is back.

The next scheduled run is usually a day off, and until then everyone keeps yesterday's rows. What is owed is read
from the `runs` table on every tick, so a restart of Shortlist or the whole machine in between loses nothing.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy.orm import Session

from shortlist.server.db.models import Job, Run
from shortlist.server.db.scopes import FULL_RUN
from shortlist.server.services.setup.plex_reachability import plex_answers
from shortlist.server.settings_store import SettingsStore

#: How long after it started a failed run is still made up for. Long enough for Plex being down all night, short
#: enough that the rows never change in the middle of someone's evening.
CATCH_UP_FOR = timedelta(hours=8)

#: How many times one failed run is started again, in case it failed for a reason of its own.
REPEATS = 2

#: These choose and make what a Titles to ask for row holds. They wait for Plex too, and the run comes after them.
_BEFORE_A_RUN = ("trailers.choose", "trailers.prepare")


def owed(session: Session, now: datetime) -> list[int] | None:
    """The rows of a scheduled run to start again, or None when there is nothing to make up for."""
    if SettingsStore(session).get("paused_all"):
        return None
    recent = (
        session.query(Run)
        .filter(FULL_RUN, Run.dry_run.is_(False), Run.started_at >= now - CATCH_UP_FOR)
        .order_by(Run.id.desc())
        .all()
    )
    for run in recent:
        rows = _rows_of(run)
        if run.trigger != "schedule" or run.status != "error" or not rows:
            continue
        if sum(other.status == "error" and _rows_of(other) == rows for other in recent) > REPEATS:
            continue
        # Anything since that is not a failure of its own counts, one still going included.
        if not any(other.id > run.id and other.status != "error" and _covers(other, rows) for other in recent):
            return None if _titles_being_chosen(session) else rows
    return None


def _rows_of(run: Run) -> list[int]:
    return list(((run.stats or {}).get("requested") or {}).get("collection_ids") or [])


def _covers(run: Run, rows: list[int]) -> bool:
    """Whether ``run`` built at least ``rows`` for everyone."""
    asked = (run.stats or {}).get("requested")
    if not asked or asked.get("user_ids"):
        return False
    return asked.get("collection_ids") is None or set(rows) <= set(asked["collection_ids"])


def _titles_being_chosen(session: Session) -> bool:
    waiting = session.query(Job.id).filter(Job.kind.in_(_BEFORE_A_RUN), Job.status.in_(("queued", "running")))
    return waiting.first() is not None


async def tick(app, now: datetime | None = None) -> None:
    """Start the run that is owed, if Plex answers. ``now`` is for tests."""
    state = app.state
    if state.run_service.is_running():
        return

    def look() -> list[int] | None:
        with state.sessions() as session:
            return owed(session, now or datetime.now(UTC))

    rows = await asyncio.to_thread(look)
    if rows is None or not await asyncio.to_thread(plex_answers, state):
        return
    logger.info("starting the scheduled run that failed again, now that Plex answers ({} row(s))", len(rows))
    await state.run_service.start_run(trigger="schedule", dry_run=False, collection_ids=rows)
