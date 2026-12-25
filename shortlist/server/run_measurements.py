"""Reading what past runs measured, from the stats each run stores."""

from __future__ import annotations

from sqlalchemy import func
from sqlalchemy.orm import Session

from shortlist.server.db.models import Run


def newest_run_with(session: Session, key: str) -> Run | None:
    """The newest finished run whose stats carry ``key``: the latest run that actually MEASURED it.

    Not merely the latest that finished: a run that failed early or never reached the privacy phase
    carries no key at all, and reading its absence as "nothing found" would let one bad run clear a
    real finding while the exposure is untouched. There is no look-back limit for the same reason: any
    number of unmeasured runs leaves the finding standing, and run retention bounds the table.

    Args:
        session: A database session.
        key: A top-level key of `Run.stats`.

    Returns:
        The run, or None when no kept run measured it.
    """
    return (
        session.query(Run)
        # `json_type` is NULL only for a missing key; a stored null reads as the string "null".
        .filter(Run.finished_at.isnot(None), func.json_type(Run.stats, f"$.{key}").isnot(None))
        .order_by(Run.finished_at.desc())
        .first()
    )
