"""What a run's external work came to, read from the durable ledgers of paid calls and acquisition claims.

Here and not in `assistant/`, because run retention records an assistant run's outcome whether or not the
assistant is on.
"""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select

from shortlist.server.db.assistant_models import AssistantOperation, AssistantRequestDispatch, AssistantRunCall
from shortlist.server.db.models import Run


def run_usage(session, run_id, operation_id) -> dict:
    """Safe aggregate counts from durable ledgers, independent of mutable progress JSON."""
    return run_usages(session, {run_id: operation_id})[run_id]


def run_usages(session, operation_ids: dict[int, str | None]) -> dict[int, dict]:
    """:func:`run_usage` for many runs at once, keyed by run id, from one read of each ledger."""
    operations = [operation_id for operation_id in operation_ids.values() if operation_id]
    calls: defaultdict[int, list] = defaultdict(list)
    for call in session.execute(
        select(AssistantRunCall.run_id, AssistantRunCall.kind, AssistantRunCall.status).where(
            AssistantRunCall.run_id.in_(operation_ids)
        )
    ):
        calls[call.run_id].append(call)
    requests: defaultdict[str, list] = defaultdict(list)
    for request in session.execute(
        select(AssistantRequestDispatch.operation_id, AssistantRequestDispatch.status).where(
            AssistantRequestDispatch.operation_id.in_(operations),
            AssistantRequestDispatch.origin == "assistant_run",
        )
    ):
        requests[request.operation_id].append(request)
    operation_statuses = dict(
        session.execute(
            select(AssistantOperation.id, AssistantOperation.status).where(AssistantOperation.id.in_(operations))
        ).all()
    )
    run_statuses = dict(session.execute(select(Run.id, Run.status).where(Run.id.in_(operation_ids))).all())
    usages = {}
    for run_id, operation_id in operation_ids.items():
        run_calls, run_requests = calls[run_id], requests[operation_id]
        ledger = [*run_calls, *run_requests]
        status = operation_statuses.get(operation_id)
        abandoned = run_statuses.get(run_id) not in {"queued", "running"} and any(
            entry.status == "external_started" for entry in ledger
        )
        usages[run_id] = {
            "provider_calls_started": len(run_calls),
            "images_started": sum(call.kind == "image" for call in run_calls),
            "acquisitions_started": len(run_requests),
            "outcome_unknown": abandoned
            or status == "outcome_unknown"
            or any(entry.status == "outcome_unknown" for entry in ledger),
            "stopped": status in {"failed", "cancelled", "outcome_unknown"},
        }
    return usages


def run_outcome_status(run: Run, usage: dict) -> str:
    """A run's status as an assistant may see it: its own, unless its external work says otherwise."""
    stats = run.stats or {}
    if stats.get("assistant_outcome_unknown") or usage["outcome_unknown"]:
        return "outcome_unknown"
    if stats.get("assistant_stop_reason") or usage["stopped"]:
        return "partially_applied"
    return run.status
