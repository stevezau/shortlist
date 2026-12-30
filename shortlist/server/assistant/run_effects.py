"""Pure projection of the provider and acquisition effects one run may invoke."""

from dataclasses import asdict

from shortlist.engine.clients.search import (
    DEFAULT_EXA_SEARCH_TYPE,
    EXA_DESTINATION,
    EXA_SEARCH_TYPES,
    KEENABLE_DESTINATION,
)
from shortlist.engine.curator import provider_configured
from shortlist.engine.picking.candidates import EXTERNAL_SEARCH_MODES
from shortlist.engine.provider_calls import ProviderCall
from shortlist.engine.requests.config import resolve_request_config
from shortlist.engine.rows.settings import effective_row_sources
from shortlist.server.assistant.policy import ChangeError
from shortlist.server.assistant_auth.destinations import provider_destination
from shortlist.server.services.requests.actions import service_destination, target_snapshot
from shortlist.server.settings_store import DEFAULTS, PLAN_PROVIDER


def _default_model(provider: str) -> str:
    """The model a provider's client asks when none is configured; "" for one that has no fixed default."""
    from shortlist.engine.curator.anthropic import DEFAULT_MODEL as ANTHROPIC_MODEL
    from shortlist.engine.curator.google import DEFAULT_MODEL as GOOGLE_MODEL
    from shortlist.engine.curator.openai import DEFAULT_MODEL as OPENAI_MODEL

    return {"openai": OPENAI_MODEL, "anthropic": ANTHROPIC_MODEL, "google": GOOGLE_MODEL}.get(provider, "")


def _external_search(store, mode: str) -> dict | None:
    """The descriptor for one search on the owner's web search provider, or None without a usable one."""
    if mode == "exa" and store.get("exa.apikey"):
        search_type = str(store.get("exa.search_type") or DEFAULT_EXA_SEARCH_TYPE)
        search_type = search_type if search_type in EXA_SEARCH_TYPES else DEFAULT_EXA_SEARCH_TYPE
        return asdict(ProviderCall("external_search", "exa", EXA_DESTINATION, search_type))
    if mode == "keenable":
        return asdict(ProviderCall("external_search", "keenable", KEENABLE_DESTINATION))
    if mode == "searxng" and (url := str(store.get("searxng.url") or "")):
        return asdict(ProviderCall("external_search", "searxng", service_destination(url)))
    return None


def paid_effect_contract(config, store, *, config_hash):
    """Resolve saved effect descriptors without constructing any network client."""
    provider = str(store.get("curator.provider") or DEFAULTS["curator.provider"])
    mode = str(store.get("llm_web.search_provider") or DEFAULTS["llm_web.search_provider"])
    selected = [row for row in config.rows if config.should_build(row)]
    looking = [row for row in selected if row.looks_for_titles]
    web = any("llm_web" in effective_row_sources(row, config.candidate_sources) for row in looking)
    agents = [row for row in selected if getattr(row, "agent", None) is not None]
    matches = any("ai_similar" in effective_row_sources(row, config.candidate_sources) for row in looking)
    images = not config.dry_run and any(row.poster and row.poster.mode == "ai" for row in selected)
    descriptors = []
    managed_search = False
    if provider == PLAN_PROVIDER and (web or matches or agents):
        raise ChangeError(
            "invalid_selection",
            "A paid run can't be limited on an AI plan. Choose an API key, OpenRouter or your own AI server.",
        )

    def append(kind, name, destination, model=None):
        descriptors.append(asdict(ProviderCall(kind, name, destination, model)))

    if web:
        if mode in EXTERNAL_SEARCH_MODES:
            if mode == "exa":
                if not store.get("exa.apikey"):
                    raise ChangeError("invalid_selection", "Configure the selected Exa connection before a paid run.")
                search_type = str(store.get("exa.search_type") or DEFAULT_EXA_SEARCH_TYPE)
                search_type = search_type if search_type in EXA_SEARCH_TYPES else DEFAULT_EXA_SEARCH_TYPE
                append("external_search", "exa", EXA_DESTINATION, search_type)
            elif mode == "keenable":
                append("external_search", "keenable", KEENABLE_DESTINATION)
                if not provider_configured(provider):
                    raise ChangeError("invalid_selection", "Keenable recommendations also require a configured model.")
            elif mode == "searxng":
                append("external_search", "searxng", service_destination(str(store.get("searxng.url") or "")))
                if not provider_configured(provider):
                    raise ChangeError("invalid_selection", "SearXNG recommendations also require a configured model.")
            else:
                raise ChangeError("invalid_selection", f"A paid run cannot be previewed for the {mode} search.")
        elif not provider_configured(provider):
            raise ChangeError("invalid_selection", "Configure a native-search provider before a paid run.")
        if provider_configured(provider):
            if provider != "openai_compatible" and not store.get("curator.api_key"):
                raise ChangeError("invalid_selection", "Configure the selected provider credential before a paid run.")
            model = str(store.get("curator.model") or "")
            if provider == "openai_compatible" and not model:
                raise ChangeError(
                    "invalid_selection", "Configure an explicit compatible-provider model before a paid run."
                )
            model = model or _default_model(provider)
            if not model:
                raise ChangeError("invalid_selection", "The configured provider has no bounded model contract.")
            kind = "completion" if mode in EXTERNAL_SEARCH_MODES else "native_search"
            if kind == "native_search" and provider == "openai_compatible":
                raise ChangeError(
                    "invalid_selection", "Compatible providers require a configured external search backend."
                )
            if kind == "native_search" and provider == "google":
                managed_search = True
            append(kind, provider, provider_destination(store), model)
    if matches and provider_configured(provider):
        model = str(store.get("curator.model") or "") or _default_model(provider)
        completion = asdict(ProviderCall("completion", provider, provider_destination(store), model or None))
        if completion not in descriptors:
            descriptors.append(completion)
    if agents and provider_configured(provider):
        from shortlist.server.services.runs.context_builder import curator_kwargs

        model = str(curator_kwargs(store.get, agent=True).get("model") or "") or _default_model(provider)
        append("agent_turn", provider, provider_destination(store), model or None)
        searches = any("web" in row.agent_tools for row in agents)
        if searches and (search := _external_search(store, mode)) and search not in descriptors:
            descriptors.append(search)
    if images:
        from shortlist.server.services.rows.poster_service import image_model

        if provider not in {"openai", "google"}:
            raise ChangeError("invalid_selection", "The configured provider cannot generate bounded AI posters.")
        if not store.get("curator.api_key"):
            raise ChangeError("invalid_selection", "Configure the image provider credential before a paid run.")
        append("image", provider, provider_destination(store), image_model(store, provider))

    acquisitions = []
    queue_requests = False
    if not config.dry_run and config.requests is not None and config.requests.enabled:
        for row in looking:
            queue_requests = True
            cfg = resolve_request_config(config.requests, row.request_overrides)
            if not cfg.auto_send or cfg.max_per_run <= 0 or cfg.max_per_row == 0:
                continue
            for media in ("movie", "show") if row.media == "both" else (row.media,):
                target = target_snapshot(cfg, media)
                if target["configured"]:
                    acquisitions.append(
                        {
                            "row_slug": row.slug,
                            "media": media,
                            "destination": target["destination"],
                            "config_hash": config_hash(cfg),
                        }
                    )
    return {
        "providers": descriptors,
        "acquisitions": acquisitions,
        "queue_requests": queue_requests,
        "provider_managed_search": managed_search,
    }
