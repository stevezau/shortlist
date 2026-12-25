"""Reading what past runs measured, from the stats each run stores."""

from __future__ import annotations

from typing import NamedTuple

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
