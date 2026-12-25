"""What recurring paid AI work needs approved, and the cancelling of jobs left from retired assistant generation."""

from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime

from sqlalchemy import text

from shortlist.engine.clients.search import EXA_DESTINATION, KEENABLE_DESTINATION
from shortlist.engine.curator import provider_configured
from shortlist.server.assistant.operation_models import AssistantChange, AssistantOperation
from shortlist.server.assistant_auth import Capability
from shortlist.server.assistant_auth.destinations import provider_destination
from shortlist.server.db.models import Job


def _search_destination(settings) -> str | None:
    """The host AI web search sends queries to, or None when the AI provider does its own searching."""
    backend = settings.get("llm_web.search_provider")
    if backend == "exa":
        return EXA_DESTINATION
    if backend == "keenable":
        return KEENABLE_DESTINATION
    if backend == "searxng" and settings.get("searxng.url"):
        return str(settings.get("searxng.url")).rstrip("/")
    return None


def destinations_in_use(settings) -> set[str]:
    """The hosts the saved AI choices send prompts and search queries to.

    Args:
        settings: Anything with ``get(key)``.

    Returns:
        The AI provider's address, when one is usable, and the chosen search service's.
    """
    destinations = {_search_destination(settings)} - {None}
    if provider_configured(settings.get("curator.provider")):
        with suppress(ValueError):  # a provider missing its address sends nothing anywhere yet
            destinations.add(provider_destination(settings))
    return destinations


def paid_generation_access(settings, *, web_search: bool, reads_history: bool = False) -> tuple[set[str], set[str]]:
    """What recurring paid AI work needs approved, the same whether one row or every row starts doing it.

    Args:
        settings: Anything with ``get(key)`` that answers as the settings will once the change is applied.
        web_search: The work includes AI web search, which sends watch history to a search backend too.
        reads_history: The work sends watch history to the provider without searching the web.

    Returns:
        The capabilities and the destinations the change needs.
    """
    capabilities = {Capability.AI_GENERATE.value}
    destinations: set[str] = set()
    if provider_configured(settings.get("curator.provider")):
        destinations.add(provider_destination(settings))
    if web_search or reads_history:
        capabilities.update({Capability.HISTORY_USE.value, Capability.HISTORY_PROVIDERS.value})
    if web_search and (search := _search_destination(settings)):
        destinations.add(search)
    return capabilities, destinations


def dispatch_generation(state, payload: dict, *, job_id: int) -> dict:
    """Cancel historical queued MCP generation before any provider or metadata I/O."""
    del payload
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        job = session.get(Job, job_id)
        if job is None or not job.operation_id:
            raise RuntimeError("Generation requires a correlated approved operation.")
        operation = session.get(AssistantOperation, job.operation_id)
        change = session.get(AssistantChange, operation.change_id) if operation else None
        if operation is None or change is None or change.kind != "generation":
            raise RuntimeError("Generation has no valid saved plan.")
        if operation.status in {"completed", "failed", "cancelled", "outcome_unknown"}:
            return {"status": operation.status, "detail": "Generation already reached a terminal outcome"}
        prior_stage = operation.result.get("generation_stage")
        if prior_stage in {"external_started", "provider_returned"}:
            operation.status = "outcome_unknown"
            operation.result = {**operation.result, "generation_retired": True}
            detail = "Historical provider dispatch may have occurred; no replay is allowed"
        else:
            operation.status = "cancelled"
            operation.result = {**operation.result, "generation_stage": "cancelled_before_dispatch"}
            detail = "Standalone assistant generation is no longer available"
        operation.finished_at = datetime.now(UTC)
        session.commit()
        return {"status": operation.status, "detail": detail}
