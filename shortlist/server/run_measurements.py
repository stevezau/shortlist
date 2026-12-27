"""Reading what past runs measured, from the stats each run stores, and what the privacy sync measured between them."""

from __future__ import annotations

from datetime import datetime
from typing import NamedTuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from shortlist.engine.timestamps import parse_iso_utc
from shortlist.server.db.models import Delivery, Job, Run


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


class Measurement(NamedTuple):
    """One privacy reading, from whichever of a run or a privacy sync took it last."""

    #: The measured keys as `Run.stats` stores them (`runs.persistence.privacy_measurements`).
    stats: dict
    measured_at: datetime
    #: Which of the two took it: exactly one is set.
    run_id: int | None
    job_id: int | None


def newest_measurement(session: Session, key: str) -> Measurement | None:
    """The newest privacy reading that carries ``key``, from a run's stats or a privacy sync's result.

    The privacy sync looks every half hour and saves no run, so a run alone can be a day or a week behind it,
    both ways: an account newly exposed, or one the owner has since fixed. As with `newest_run_with`, only a
    pass that measured ``key`` counts, and a dry run of the sync records nothing.

    Args:
        session: A database session.
        key: A privacy key of `Run.stats`.

    Returns:
        The measurement, or None when nothing kept has measured it.
    """
    found: list[Measurement] = []
    if run := newest_run_with(session, key):
        found.append(Measurement(run.stats, run.finished_at, run.id, None))
    job = (
        session.query(Job)
        .filter(Job.kind == "privacy.sync", Job.status == "done")
        .filter(func.json_type(Job.result, f"$.privacy.{key}").isnot(None))
        .order_by(Job.finished_at.desc(), Job.id.desc())
        .first()
    )
    if job:
        stats = job.result["privacy"]
        found.append(Measurement(stats, parse_iso_utc(stats["measured_at"]), None, job.id))
    return max(found, key=lambda m: m.measured_at, default=None)


class Finding(NamedTuple):
    """One account's entry in `unhideable_rows`, `filters_not_enforced` or `unreadable_filters`."""

    #: None on a run recorded before these were keyed by account.
    account_id: int | None
    username: str
    #: The ratingKeys it can see, or for an unreadable filter the reason.
    found: list[int] | str


def privacy_findings(stored: dict | None) -> list[Finding]:
    """Every account's entry in one stored privacy finding, ordered by name.

    Args:
        stored: ``{account id: {"username", "found"}}``, or ``{username: found}`` from an older run.
    """
    findings = [
        Finding(int(key), value["username"], value["found"]) if isinstance(value, dict) else Finding(None, key, value)
        for key, value in (stored or {}).items()
    ]
    return sorted(findings, key=lambda f: (f.username.casefold(), f.username, f.account_id or 0))


def findings_by_username(stored: dict | None) -> dict[str, list[int] | str]:
    """`privacy_findings` for a reader that answers by name. Accounts sharing a name are merged, so neither
    one's finding hides the other's."""
    merged: dict = {}
    for _, name, found in privacy_findings(stored):
        if name not in merged:
            merged[name] = found
        elif isinstance(found, list):
            merged[name] = sorted({*merged[name], *found})
        else:
            merged[name] = f"{merged[name]}; {found}"
    return merged


def rows_seen(session: Session, found: list[int]) -> int:
    """How many rows the collections an account can see add up to, counted as the Dashboard, Users and Privacy
    pages count them: a person's rows are one, however many libraries they are in.

    Args:
        session: A database session.
        found: The ratingKeys a run saw. One the delivery ledger doesn't know counts by itself.
    """
    owners = dict(session.query(Delivery.rating_key, Delivery.user_slug).filter(Delivery.rating_key.in_(found)).all())
    return len({owners.get(key, key) for key in found})
