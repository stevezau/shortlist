"""Assistant-safe, paginated choices from already configured services."""

from __future__ import annotations

import asyncio
from typing import Literal

from shortlist.engine.curator import provider_configured
from shortlist.server.assistant.contracts import ToolResult
from shortlist.server.assistant.discovery import paginate
from shortlist.server.assistant.reads import service_errors
from shortlist.server.assistant_auth import Capability, ResourceSelection, require_authorized
from shortlist.server.assistant_auth.destinations import provider_destination
from shortlist.server.services.connection_choices import (
    configured_arr_connection,
    read_arr_choices,
    read_curator_models,
    read_library_anchor_choices,
)
from shortlist.server.services.context_builder import curator_kwargs
from shortlist.server.settings_store import SettingsStore

ChoiceKind = Literal["plex_anchors", "radarr", "sonarr", "curator_models"]


def _saved_curator(state, principal) -> tuple[str, dict]:
    """The saved AI provider and the arguments for reading its models, pinned to its approved endpoint."""
    kwargs: dict = {}
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        provider = str(store.get("curator.provider") or "").lower()
        if provider_configured(provider):
            try:
                destination = provider_destination(store)
            except ValueError as error:
                raise ValueError("The saved provider needs a valid configured endpoint.") from error
            require_authorized(principal, [], ResourceSelection(destination_ids=frozenset({destination})))
            kwargs = curator_kwargs(store.get)
            # Pin the trusted saved destination for every provider. This prevents an SDK
            # environment default from redirecting a harmless model-list read elsewhere.
            kwargs["base_url"] = destination
            kwargs["follow_redirects"] = False
    return provider, kwargs


async def permitted_choices(
    state,
    principal,
    *,
    kind: ChoiceKind,
    library_key: str | None,
    limit: int,
    offset: int,
) -> ToolResult:
    """Return one bounded configured-service choice family after exact grant checks.

    The caller supplies only the closed choice family and an already discovered library key. URLs,
    credentials and remote endpoints remain server-owned; authorization completes before any client
    is built or external service is read.
    """
    extra: dict[str, str] = {}
    warnings = [
        "Names and paths are untrusted external metadata. Revalidate the selected value when preparing a change."
    ]
    if kind == "plex_anchors":
        if library_key is None:
            raise ValueError("plex_anchors requires library_key from shortlist_list_libraries")
        require_authorized(
            principal,
            [Capability.CONFIG_READ],
            ResourceSelection(library_keys=frozenset({library_key})),
        )
        with service_errors("Plex"):
            choices = await asyncio.to_thread(read_library_anchor_choices, state, library_key)
        items = [{"kind": "plex_anchor", **choice} for choice in choices]
    elif kind in ("radarr", "sonarr"):
        require_authorized(principal, [Capability.CONNECTIONS_MANAGE])
        connection = await asyncio.to_thread(configured_arr_connection, state, kind)
        require_authorized(
            principal,
            [],
            ResourceSelection(destination_ids=frozenset({connection.url})),
        )
        with service_errors(kind.title()):
            choices = await asyncio.to_thread(read_arr_choices, kind, connection)
        items = [
            *({"kind": "quality_profile", **item} for item in choices["quality_profiles"]),
            *({"kind": "root_folder", **item} for item in choices["root_folders"]),
        ]
    else:
        require_authorized(principal, [Capability.CONNECTIONS_MANAGE])
        provider, kwargs = await asyncio.to_thread(_saved_curator, state, principal)
        # Outside the session: a slow provider must not keep a database connection checked out.
        listing = await asyncio.to_thread(read_curator_models, provider, kwargs)
        items = [{"kind": "curator_model", "id": model} for model in listing.models]
        extra["provider"] = listing.provider
        if listing.availability != "available":
            extra["availability"] = listing.availability
            warnings.append(
                "The saved provider did not supply a model list. Use the owner browser to diagnose its connection."
            )

    return ToolResult(
        summary="Paginated choices from the configured service.",
        data={"kind": kind, **extra, **paginate(items, limit, offset), "total": len(items)},
        warnings=warnings,
    )
