"""What a real engine hands `ctx.on_write` for the writes a hand-built `RunReport` records.

Server tests stand in for the engine with a report they fill themselves, so they have to announce its writes too:
the audit of a sweep, a filter write, a demotion or an orphan delete comes from the announcement, not the report.
"""

from __future__ import annotations

from collections.abc import Iterator

from shortlist.engine.models import (
    FilterWritten,
    OrphanDeleted,
    RowDemoted,
    RowSwept,
    RunReport,
    TrimChanged,
    VerificationCleared,
    WriteEvent,
)


def writes_of(report: RunReport) -> Iterator[WriteEvent]:
    for slug, titles in report.swept_rows.items():
        yield from (RowSwept(slug, title) for title in titles)
    for account_id, write in report.filter_writes.items():
        yield FilterWritten(account_id, write["username"], write["fields"], unconfirmed=write.get("unconfirmed", False))
    yield from (TrimChanged(account_id, trim) for account_id, trim in report.filter_trims.items())
    yield from (RowDemoted(entry) for entry in report.converge_demotions)
    yield from (OrphanDeleted(entry) for entry in report.orphan_deletions)
    yield from (VerificationCleared(account_id) for account_id in report.group_verifications_cleared)


def announce(ctx, report: RunReport) -> None:
    for write in writes_of(report):
        ctx.on_write(write)
