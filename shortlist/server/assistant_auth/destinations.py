"""Owner-browser choices pinned to configured assistant effect destinations."""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from shortlist.engine.clients.mdblist import API as MDBLIST_API
from shortlist.engine.clients.search import EXA_DESTINATION, KEENABLE_DESTINATION
from shortlist.engine.clients.tmdb import API as TMDB_API
from shortlist.engine.clients.trakt import TRAKT_API
from shortlist.engine.curator import provider_configured
from shortlist.engine.curator.anthropic import BASE_URL as ANTHROPIC_API
from shortlist.engine.curator.google import BASE_URL as GOOGLE_API
from shortlist.engine.curator.openai import BASE_URL as OPENAI_API
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel

if TYPE_CHECKING:
    from shortlist.server.settings_store import SettingsStore


class ConfiguredDestination(PassthroughModel):
    """A credential-free, currently configured service endpoint."""

    service_id: str
    label: str
    purposes: list[str]
    destination_id: str
    host: str


class DestinationSelection(StrictRequestModel):
    """The exact catalog choice the owner saw before saving."""

    service_id: str
    destination_id: str


class DestinationSelectionConflict(ValueError):
    """A selected service changed since the owner reviewed its endpoint."""


def provider_destination(store: SettingsStore) -> str:
    """Pin the configured endpoint, including when an SDK supports environment overrides."""
    provider = str(store.get("curator.provider") or "")
    destinations = {"anthropic": ANTHROPIC_API, "openai": OPENAI_API, "google": GOOGLE_API}
    if provider in ("openai_compatible", "ollama"):
        from shortlist.engine.curator.openai_compatible import normalize_base_url

        destination = normalize_base_url(
            str(store.get("curator.openai_base_url") or store.get("curator.ollama_url") or "")
        )
    else:
        destination = destinations.get(provider, "")
    parsed = urlsplit(destination)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Configure a supported provider with an explicit credential-free endpoint first.")
    return destination.rstrip("/")


def configured_destinations(session: Session) -> list[ConfiguredDestination]:
    """List only supported services with exact current authorization destinations."""
    from shortlist.server.services.request_actions import service_destination
    from shortlist.server.settings_store import SettingsStore

    store = SettingsStore(session)
    choices: list[ConfiguredDestination] = []

    def add(service_id: str, label: str, purposes: list[str], destination: str) -> None:
        parsed = urlsplit(destination)
        host = parsed.hostname
        if (
            host
            and parsed.scheme in {"http", "https"}
            and not (parsed.username or parsed.password or parsed.query or parsed.fragment)
        ):
            choices.append(
                ConfiguredDestination(
                    service_id=service_id,
                    label=label,
                    purposes=purposes,
                    destination_id=destination,
                    host=host,
                )
            )

    provider = str(store.get("curator.provider") or "")
    if provider_configured(provider) and (
        provider in {"ollama", "openai_compatible"} or store.has_secret("curator.api_key")
    ):
        with suppress(ValueError):
            add("curator", "AI provider", ["ai", "image", "search"], provider_destination(store))
    if store.has_secret("exa.apikey"):
        add("exa", "Exa search", ["search"], EXA_DESTINATION)
    if store.has_secret("tmdb.apikey"):
        add("tmdb", "TMDB", ["connection check"], TMDB_API)
    if store.has_secret("trakt.client_id"):
        add("trakt", "Trakt", ["connection check"], TRAKT_API)
    if store.has_secret("requests.mdblist.apikey"):
        add("mdblist", "MDBList", ["connection check"], MDBLIST_API)
    for service_id, label in (("plex", "Plex"), ("tautulli", "Tautulli")):
        url = str(store.get(f"{service_id}.url") or "")
        credential = "plex.token" if service_id == "plex" else "tautulli.apikey"
        if url and store.has_secret(credential):
            with suppress(ValueError):
                add(service_id, label, ["connection check"], service_destination(url))
    if store.get("llm_web.search_provider") == "keenable":
        add("keenable", "Keenable search", ["search"], KEENABLE_DESTINATION)
    if store.get("searxng.url"):
        with suppress(ValueError):
            add("searxng", "SearXNG search", ["search"], service_destination(str(store.get("searxng.url"))))
    for service_id, label in (("radarr", "Radarr"), ("sonarr", "Sonarr"), ("overseerr", "Seerr")):
        prefix = f"requests.{service_id}"
        url = str(store.get(f"{prefix}.url") or "")
        if url and store.has_secret(f"{prefix}.apikey"):
            with suppress(ValueError):
                add(service_id, label, ["requests"], service_destination(url))
    return choices


def validate_selected_destinations(
    session: Session,
    selections: list[DestinationSelection],
    added_ids: set[str],
) -> None:
    """Reject only stale newly selected endpoints, never historical approvals."""
    if not selections:
        return
    current = {choice.service_id: choice.destination_id for choice in configured_destinations(session)}
    for selection in selections:
        if selection.destination_id not in added_ids or current.get(selection.service_id) != selection.destination_id:
            raise DestinationSelectionConflict("A selected service changed. Reload and review its current endpoint.")
