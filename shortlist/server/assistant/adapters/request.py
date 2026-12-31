"""Bounded request inbox changes and non-replayable acquisition dispatch."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal

from loguru import logger
from pydantic import Field, model_validator
from sqlalchemy import select, text

from shortlist.server.assistant.changes import AccessRequirements, DomainPlan, DomainResult, EffectIntent, fingerprint
from shortlist.server.assistant.contracts import StrictModel
from shortlist.server.assistant.policy import AuthGrantPolicy, ChangeError, dispatch_enabled
from shortlist.server.assistant.snapshots import settings_revision, table_snapshot
from shortlist.server.assistant_auth import Capability
from shortlist.server.assistant_auth.repository import StoredGrantIdentity, require_current_grant_in_session
from shortlist.server.db.assistant_models import AssistantChange, AssistantOperation, AssistantRequestDispatch
from shortlist.server.db.models import Job, RequestCandidate
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.requests.actions import (
    MAX_ASSISTANT_REQUESTS,
    apply_request_action_in_session,
    build_request_send_payload,
    candidate_resources,
    config_for_row,
    ensure_request_claims_available,
    finish_request_dispatch,
    inbox_outcome,
    normalize_candidate_ids,
    request_candidates_in_session,
    request_configs_by_row,
    reserve_request_dispatches,
    settle_unfinished_claims,
)
from shortlist.server.services.requests.send import send_entry
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.setup.linked_server import linked_server
from shortlist.server.services.trailers import overseerr
from shortlist.server.settings_store import SettingsStore

#: What the plan shows as a title's "after" for each inbox outcome.
_OUTCOME_TEXT = {
    "pending": "pending",
    "rejected": "rejected",
    "hidden": "hidden from the send log (still recorded as sent)",
    "deleted": "deleted (can be suggested again)",
}


class RequestIntent(StrictModel):
    action: Literal["reject", "restore", "archive", "delete", "send"]
    candidate_ids: list[int] = Field(min_length=1, max_length=MAX_ASSISTANT_REQUESTS)

    @model_validator(mode="after")
    def validate_ids(self) -> RequestIntent:
        normalize_candidate_ids(self.candidate_ids)
        return self


def _candidate_snapshot(session, ids: list[int]) -> str:
    return table_snapshot(session, RequestCandidate, where=RequestCandidate.id.in_(ids))


def _request_config(state, session):
    return ContextBuilder.build_requests(SettingsStore(session, state.secrets))


class RequestAdapter:
    kind = "requests"

    def __init__(self, state) -> None:
        self.state = state

    def prepare(self, session, intent: dict) -> DomainPlan:
        body = RequestIntent.model_validate(intent)
        dependencies = {"candidates": _candidate_snapshot(session, body.candidate_ids)}
        if body.action == "send":
            cfg = _request_config(self.state, session)
            if cfg is None:
                raise ValueError("requests are not configured")
            ensure_request_claims_available(session, request_candidates_in_session(session, body.candidate_ids))
            payload, resources = build_request_send_payload(session, body.candidate_ids, cfg)
            payload["settings_revision"] = settings_revision(session)
            for entry in payload["entries"]:
                entry["candidate_revision"] = _candidate_snapshot(session, [entry["candidate_id"]])
            dependencies["dispatch"] = fingerprint(payload)
            effects = (EffectIntent("assistant.request_send", payload, "request-send", max_attempts=1),)
            capabilities = (Capability.REQUESTS_SEND.value,)
            summary = {
                "description": f"Send {payload['count']} waiting title(s) to be requested.",
                "configuration_diff": {},
                "candidate_ids": list(body.candidate_ids),
                "destinations": payload["destinations"],
                "count": payload["count"],
                "titles": [
                    {"candidate_id": entry["candidate_id"], "title": entry["title"], "target": entry["target"]}
                    for entry in payload["entries"]
                ],
                "retry_policy": (
                    "Each title is recorded before dispatch. An interrupted or uncertain external call is never "
                    "sent again automatically."
                ),
            }
        else:
            rows = session.query(RequestCandidate).filter(RequestCandidate.id.in_(body.candidate_ids)).all()
            if len(rows) != len(body.candidate_ids):
                raise ValueError("one or more request candidates do not exist")
            resources = candidate_resources(session, rows)
            effects = ()
            capabilities = (Capability.REQUESTS_MANAGE.value,)
            outcomes = {row.id: outcome for row in rows if (outcome := inbox_outcome(body.action, row)) is not None}
            summary = {
                "description": (f"{body.action.title()} {len(outcomes)} of the {len(rows)} named request(s)."),
                "configuration_diff": {
                    str(row.id): {"before": row.status, "after": _OUTCOME_TEXT[outcomes[row.id]]}
                    for row in rows
                    if row.id in outcomes
                },
                "candidate_ids": list(body.candidate_ids),
                "unchanged_candidate_ids": [value for value in body.candidate_ids if value not in outcomes],
            }
        return DomainPlan(
            normalized_intent=body.model_dump(mode="json"),
            dependencies=dependencies,
            requirements=AccessRequirements(
                capabilities=capabilities,
                row_ids=resources["row_ids"],
                person_ids=resources["person_ids"],
                destination_ids=resources["destination_ids"],
                library_keys=resources["library_keys"],
                dynamic_libraries=resources["dynamic_libraries"],
                requires_approval=resources["unresolved_provenance"],
            ),
            effects=effects,
            summary=summary,
        )

    def apply(self, session, intent: dict) -> DomainResult:
        body = RequestIntent.model_validate(intent)
        if body.action == "send":
            return DomainResult(
                result={"candidate_ids": body.candidate_ids, "dispatch_pending": True},
                audit_diff={"send_reserved": body.candidate_ids},
            )
        result = apply_request_action_in_session(session, body.action, body.candidate_ids)
        return DomainResult(result=result, audit_diff={body.action: body.candidate_ids})

    def stage_operation(self, session, operation: AssistantOperation, intent: dict) -> None:
        body = RequestIntent.model_validate(intent)
        if body.action != "send":
            return
        rows = request_candidates_in_session(session, body.candidate_ids)
        ensure_request_claims_available(session, rows)
        payload, _ = build_request_send_payload(session, body.candidate_ids, _request_config(self.state, session))
        for entry in payload["entries"]:
            entry["candidate_revision"] = _candidate_snapshot(session, [entry["candidate_id"]])
        reserve_request_dispatches(session, rows, payload["entries"], operation_id=operation.id)


def _authorized_operation(session, job_id: int) -> tuple[Job, AssistantOperation]:
    job = session.get(Job, job_id)
    if job is None or not job.operation_id:
        raise RuntimeError("Request dispatch has no correlated operation.")
    operation = session.get(AssistantOperation, job.operation_id)
    change = session.get(AssistantChange, operation.change_id) if operation else None
    if operation is None or change is None or change.kind != "requests":
        raise RuntimeError("Request dispatch has no saved request plan.")
    server = linked_server(session)
    owner = server.owner_account_id if server else None
    if owner is None:
        raise PermissionError("The verified owner is no longer available.")
    identity = StoredGrantIdentity(
        grant_id=change.grant_id,
        owner_account_id=change.owner_account_id,
        client_id=change.client_id,
        revision=change.grant_revision,
    )
    exact = operation.authorization_basis == "operation_approval"
    grant = require_current_grant_in_session(session, identity, check_revision=exact, current_owner_account_id=owner)
    original_scopes = frozenset(Capability(value) for value in operation.result.get("_effective_capabilities", []))
    grant = replace(grant, capabilities=grant.capabilities & original_scopes)
    if not exact:
        AuthGrantPolicy().authorize(grant, AccessRequirements.from_stored(change.requirements))
    return job, operation


def _begin_dispatch(state, job_id: int, entry: dict, planned_settings: str):
    """Freeze authority, credentials and target in the same SQLite snapshot as the dispatch marker."""
    from shortlist.server.services.runs.service import force_dry_run

    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        job = session.get(Job, job_id)
        dispatch = session.scalar(
            select(AssistantRequestDispatch).where(
                AssistantRequestDispatch.operation_id == (job.operation_id if job else None),
                AssistantRequestDispatch.candidate_id == entry["candidate_id"],
            )
        )
        if dispatch is None or dispatch.request_body != entry:
            raise RuntimeError("Request dispatch has no matching committed title reservation.")
        if dispatch.status in {"succeeded", "refused", "outcome_unknown"}:
            return dispatch.id, dispatch.status, None, None
        if dispatch.status == "external_started":
            dispatch.status = "outcome_unknown"
            dispatch.result = {"detail": "An earlier acquisition may have completed; it will not be repeated."}
            dispatch.finished_at = datetime.now(UTC)
            session.commit()
            return dispatch.id, dispatch.status, None, None
        try:
            _, operation = _authorized_operation(session, job_id)
            if not dispatch_enabled(state, operation.client_id):
                raise PermissionError("Assistant integration is disabled.")
            if force_dry_run():
                raise ValueError("Acquisition is disabled by deployment safe mode.")
            if settings_revision(session) != planned_settings:
                raise ValueError("Request configuration changed after approval.")
            if _candidate_snapshot(session, [entry["candidate_id"]]) != entry["candidate_revision"]:
                raise ValueError("Request candidate changed after approval.")
            cfg = _request_config(state, session)
            if cfg is None:
                raise ValueError("Requests are no longer configured.")
            current, _ = build_request_send_payload(session, [entry["candidate_id"]], cfg)
            frozen = {key: value for key, value in entry.items() if key != "candidate_revision"}
            if current["entries"][0] != frozen:
                raise ValueError("The approved request target or title changed.")
            effective = config_for_row(request_configs_by_row(session, cfg), entry.get("row_slug"))
            metadata_key = str(SettingsStore(session, state.secrets).get("tmdb.apikey") or "")
        except (PermissionError, ChangeError, ValueError):
            dispatch.status = "refused"
            dispatch.result = {
                "detail": "Current ownership, authority, safe mode or saved configuration prevents dispatch."
            }
            dispatch.finished_at = datetime.now(UTC)
            session.commit()
            return dispatch.id, dispatch.status, None, None
        dispatch.status = "external_started"
        dispatch.external_started_at = datetime.now(UTC)
        session.commit()
        return dispatch.id, "external_started", effective, metadata_key


def _send_once(cfg, metadata_key: str, entry: dict, batch=None):
    """Send one title under the target frozen for it, through the same step as the owner's inbox."""
    from shortlist.engine.clients.tmdb import TmdbClient

    tmdb = TmdbClient(metadata_key) if metadata_key else None
    return send_entry({entry.get("row_slug") or "": cfg}, tmdb, entry, dry_run=False, batch=batch)


def _finish_dispatch(state, dispatch_id: int, outcome) -> str:
    """Finish a claim the way every other send path does, and note it on the connection's activity.

    ``outcome`` is the engine's, or None when the call ended without one. Returns the claim's status.
    """
    with state.sessions() as session:
        if outcome is not None:
            finish_request_dispatch(session, dispatch_id, outcome)
        dispatch = session.get(AssistantRequestDispatch, dispatch_id)
        if dispatch is None:
            raise RuntimeError("Request dispatch disappeared.")
        if outcome is None:
            dispatch.status = "outcome_unknown"
            dispatch.result = {"detail": "The acquisition may have completed. No retry is authorized."}
            dispatch.finished_at = datetime.now(UTC)
        add_audit(
            session,
            "assistant.requests.send",
            "warning" if dispatch.status == "outcome_unknown" else "info",
            operation_id=dispatch.operation_id,
            candidate_id=dispatch.candidate_id,
            status=dispatch.status,
        )
        session.commit()
        return dispatch.status


@jobs.handler("assistant.request_send")
async def dispatch_assistant_requests(state, payload: dict, *, job_id: int) -> dict:
    """Recover durable title claims; never repeat an uncertain external attempt."""
    import asyncio

    from shortlist.engine.requests.missing import RequestBatch

    batch = RequestBatch()

    async def send(entry):
        dispatch_id, status, cfg, metadata_key = await asyncio.to_thread(
            _begin_dispatch, state, job_id, entry, payload["settings_revision"]
        )
        if cfg is None:
            return {"candidate_id": entry["candidate_id"], "status": status}
        try:
            outcome = await asyncio.to_thread(_send_once, cfg, metadata_key, entry, batch)
            status = await asyncio.to_thread(_finish_dispatch, state, dispatch_id, outcome)
        except Exception as exc:
            logger.warning("Assistant acquisition outcome unknown ({})", type(exc).__name__)
            status = await asyncio.to_thread(_finish_dispatch, state, dispatch_id, None)
        return {"candidate_id": entry["candidate_id"], "status": status}

    def release_unreached() -> None:
        with state.sessions() as session:
            job = session.get(Job, job_id)
            if job is not None and job.operation_id:
                settle_unfinished_claims(
                    session,
                    AssistantRequestDispatch.operation_id == job.operation_id,
                    detail="The send stopped before a final outcome was recorded.",
                )
                session.commit()

    def record_outcomes(outcomes: list[dict]) -> str:
        with state.sessions() as session:
            job = session.get(Job, job_id)
            operation = session.get(AssistantOperation, job.operation_id)
            status = (
                "outcome_unknown"
                if any(item["status"] == "outcome_unknown" for item in outcomes)
                else ("completed" if outcomes and all(item["status"] == "succeeded" for item in outcomes) else "failed")
            )
            operation.status = status
            operation.result = {**operation.result, "dispatch_pending": False, "request_outcomes": outcomes}
            operation.finished_at = datetime.now(UTC)
            session.commit()
        return status

    keys = {
        entry["candidate_id"]: (entry["title"]["media_type"], entry["title"]["tmdb_id"])
        for entry in payload.get("entries", [])
    }
    await asyncio.to_thread(overseerr.put_right, state, keys.values())
    outcomes = []
    try:
        for entry in payload.get("entries", []):
            outcomes.append(await send(entry))
    except Exception:
        # The job gets no second attempt, so the titles it never reached must not stay reserved. A cancellation
        # (shutdown) is left out: the restart requeues the job, which then sends them.
        await asyncio.to_thread(release_unreached)
        raise
    status = await asyncio.to_thread(record_outcomes, outcomes)
    sent = [keys[item["candidate_id"]] for item in outcomes if item["status"] == "succeeded"]
    await asyncio.to_thread(overseerr.drop_clips, state, sent)
    return {"status": status, "outcomes": outcomes, "detail": f"Processed {len(outcomes)} explicit acquisitions."}


__all__ = ["RequestAdapter", "RequestIntent", "dispatch_assistant_requests"]
