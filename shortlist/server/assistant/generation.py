"""What recurring paid AI work needs approved, and where the saved AI choices send data."""

from __future__ import annotations

from contextlib import suppress

from shortlist.engine.clients.http_retry import without_url_credentials
from shortlist.engine.clients.search import EXA_DESTINATION, KEENABLE_DESTINATION
from shortlist.engine.curator import provider_configured
from shortlist.engine.curator.openai import BASE_URL as OPENAI_API
from shortlist.server.assistant_auth import Capability
from shortlist.server.assistant_auth.destinations import provider_destination

#: Said on every change that starts or keeps recurring paid work.
NO_LIMIT_NOTICE = "It repeats on a schedule, with no overall limit on AI use or requests."


def _search_destination(settings) -> str | None:
    """The host AI web search sends queries to, or None when the AI provider does its own searching."""
    backend = settings.get("llm_web.search_provider")
    if backend == "exa":
        return EXA_DESTINATION
    if backend == "keenable":
        return KEENABLE_DESTINATION
    if backend == "searxng" and settings.get("searxng.url"):
        return without_url_credentials(str(settings.get("searxng.url"))).rstrip("/")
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


def paid_generation_access(
    settings, *, web_search: bool, reads_history: bool = False, provider: bool = True, plan: bool = False
) -> tuple[set[str], set[str]]:
    """What recurring paid AI work needs approved, the same whether one row or every row starts doing it.

    Args:
        settings: Anything with ``get(key)`` that answers as the settings will once the change is applied.
        web_search: The work includes AI web search, which sends watch history to a search backend too.
        reads_history: The work sends watch history to the provider without searching the web.
        provider: The saved AI provider does some of the work.
        plan: The owner's ChatGPT plan does some of the work.

    Returns:
        The capabilities and the destinations the change needs.
    """
    capabilities = {Capability.AI_GENERATE.value}
    destinations: set[str] = set()
    if plan:
        destinations.add(OPENAI_API)
    if provider and provider_configured(settings.get("curator.provider")):
        destinations.add(provider_destination(settings))
    if web_search or reads_history:
        capabilities.update({Capability.HISTORY_USE.value, Capability.HISTORY_PROVIDERS.value})
    if web_search and (search := _search_destination(settings)):
        destinations.add(search)
    return capabilities, destinations
