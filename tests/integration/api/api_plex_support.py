"""Fakes and waits shared by the API tests that follow a request through to Plex and plex.tv."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import respx
from fastapi.testclient import TestClient

from shortlist.engine.models import EngineConfig
from tests.integration.conftest import OWNER_JSON

MOVIES = SimpleNamespace(title="Movies", key="1", type="movie")
TV = SimpleNamespace(title="TV", key="2", type="show")


def fake_collection_plex(
    monkeypatch,
    client: TestClient,
    collections: list[tuple[str, ...]],
    *,
    libraries: tuple[SimpleNamespace, ...] = (MOVIES,),
    build_error: Exception | None = None,
    sections_error: Exception | None = None,
) -> list[tuple[str, str]]:
    """Point `runs.service.build_context` at a fake PMS that records removals.

    Args:
        collections: `(title, label)` for a collection in library "1", or `(title, label, library key)`.
        libraries: The sections the server has.
        build_error: Raised instead of building the context.
        sections_error: Raised when the libraries are listed.

    Returns:
        The `(title, library key)` of every collection removed, in order.
    """
    deleted: list[tuple[str, str]] = []
    plex = MagicMock()
    plex.sections.return_value = list(libraries)
    plex.sections.side_effect = sections_error
    plex.find_owned_collections.side_effect = lambda section, label: [
        SimpleNamespace(title=title, library_key=section.key)
        for title, owner, *key in collections
        if owner == label and (key or [MOVIES.key]) == [section.key]
    ]
    plex.delete_owned_collection.side_effect = lambda c: deleted.append((c.title, c.library_key))
    ctx = SimpleNamespace(plex=plex, config=EngineConfig())

    def build(**kw):
        if build_error:
            raise build_error
        return ctx

    monkeypatch.setattr(client.app.state.run_service, "build_context", build)
    return deleted


def stand_in_plex_client(
    monkeypatch, *sections, read: Callable[[], list] | None = None, machine_id: str | None = "m1"
) -> list[dict]:
    """Replace `PlexClient` with one serving `sections`; returns the arguments of each construction.

    Args:
        sections: The libraries the server has.
        read: Answers every listing instead, so a test can count reads, fail them or name the collections.
        machine_id: The server's id; the default is the linked one. None makes it unreachable.
    """
    built: list[dict] = []

    class StandIn:
        def __init__(self, url, token, **kwargs):
            built.append({"url": url, "token": token, **kwargs})
            if machine_id is None:
                raise RuntimeError("connection refused")
            self.machine_id = machine_id

        def sections(self):
            return read() if read else list(sections)

        def list_owned_collections(self):
            return read() if read else []

    monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient", StandIn)
    return built


def mock_plextv_reads(users_xml: str) -> SimpleNamespace:
    """Answer both reads a user sync makes of plex.tv. Call inside `respx.mock`."""
    return SimpleNamespace(
        roster=respx.get("https://plex.tv/api/users").mock(return_value=httpx.Response(200, text=users_xml)),
        whoami=respx.get("https://plex.tv/api/v2/user").mock(return_value=httpx.Response(200, json=dict(OWNER_JSON))),
    )
