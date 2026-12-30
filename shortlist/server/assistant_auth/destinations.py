"""The configured service endpoints an assistant may reach."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from shortlist.engine.clients.mdblist import API as MDBLIST_API
from shortlist.engine.clients.search import EXA_DESTINATION, KEENABLE_DESTINATION
from shortlist.engine.clients.tmdb import API as TMDB_API
from shortlist.engine.clients.trakt import TRAKT_API
from shortlist.engine.curator import provider_configured
from shortlist.engine.curator.anthropic import BASE_URL as ANTHROPIC_API
from shortlist.engine.curator.google import BASE_URL as GOOGLE_API
from shortlist.engine.curator.openai import BASE_URL as OPENAI_API
from shortlist.server.net_guard import is_plain_http_url

if TYPE_CHECKING:
    from shortlist.server.settings_store import SettingsStore


def provider_destination(store: SettingsStore) -> str:
    """Pin the configured endpoint, including when an SDK supports environment overrides."""
    from shortlist.server.settings_store import PLAN_PROVIDER

    provider = str(store.get("curator.provider") or "")
    if provider == PLAN_PROVIDER:
        return plan_destination(store).rstrip("/")
    destinations = {"anthropic": ANTHROPIC_API, "openai": OPENAI_API, "google": GOOGLE_API}
    if provider == "openai_compatible":
        from shortlist.engine.curator.openai_compatible import normalize_base_url

        destination = normalize_base_url(str(store.get("curator.openai_base_url") or ""))
    else:
        destination = destinations.get(provider, "")
    if not is_plain_http_url(destination):
        raise ValueError("Configure a supported provider with an explicit credential-free endpoint first.")
    return destination.rstrip("/")


def plan_destination(store: SettingsStore) -> str:
    """Where the owner's AI plan sends what it is asked.

    Raises:
        ValueError: they are not signed in to one.
    """
    from shortlist.server.services.plans.plan import CHATGPT, chosen_id
    from shortlist.server.services.plans.programs import PROGRAMS

    chosen = chosen_id(store)
    if not chosen:
        raise ValueError("Sign in to an AI plan first.")
    # ChatGPT's plan answers at the same address as an OpenAI API key.
    return OPENAI_API if chosen == CHATGPT else PROGRAMS[chosen].destination


def configured_destinations(session: Session) -> frozenset[str]:
    """The exact endpoints of the supported services that are configured now."""
    from shortlist.server.services.requests.actions import service_destination
    from shortlist.server.settings_store import PLAN_PROVIDER, SettingsStore

    store = SettingsStore(session)
    destinations: set[str] = set()

    def add(destination: str) -> None:
        if is_plain_http_url(destination):
            destinations.add(destination)

    provider = str(store.get("curator.provider") or "")
    keyed = provider in ("openai_compatible", PLAN_PROVIDER) or store.has_secret("curator.api_key")
    if provider_configured(provider) and keyed:
        with suppress(ValueError):
            add(provider_destination(store))
    for secret, destination in (
        ("exa.apikey", EXA_DESTINATION),
        ("tmdb.apikey", TMDB_API),
        ("trakt.client_id", TRAKT_API),
        ("requests.mdblist.apikey", MDBLIST_API),
    ):
        if store.has_secret(secret):
            add(destination)
    for url_key, credential in (
        ("plex.url", "plex.token"),
        ("tautulli.url", "tautulli.apikey"),
        ("requests.radarr.url", "requests.radarr.apikey"),
        ("requests.sonarr.url", "requests.sonarr.apikey"),
        ("requests.overseerr.url", "requests.overseerr.apikey"),
    ):
        url = str(store.get(url_key) or "")
        if url and store.has_secret(credential):
            with suppress(ValueError):
                add(service_destination(url))
    if store.get("llm_web.search_provider") == "keenable":
        add(KEENABLE_DESTINATION)
    if store.get("searxng.url"):
        with suppress(ValueError):
            add(service_destination(str(store.get("searxng.url"))))
    return frozenset(destinations)
