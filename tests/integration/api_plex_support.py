"""Fakes and waits shared by the API tests that follow a request through to Plex and plex.tv."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import respx
from fastapi.testclient import TestClient

from shortlist.engine.models import EngineConfig
from shortlist.server.services import jobs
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
    """Point `run_service.build_context` at a fake PMS that records removals.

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
    plex.delete_owned_collection.side_effect = lambda c, prefix: deleted.append((c.title, c.library_key))
    ctx = SimpleNamespace(plex=plex, config=EngineConfig())

    def build(**kw):
        if build_error:
            raise build_error
        return ctx

    monkeypatch.setattr(client.app.state.run_service, "build_context", build)
    return deleted


def wait_for_drains(client: TestClient, timeout_s: float = 30) -> None:
    """Wait for the job drains a request started in the background: its response does not wait for them."""
    deadline = time.monotonic() + timeout_s
    while jobs._drain_lifecycle(client.app.state).tasks:
        if time.monotonic() > deadline:
            raise AssertionError("a job drain was still running")
        time.sleep(0.02)


def mock_plextv_reads(users_xml: str) -> SimpleNamespace:
    """Answer both reads a user sync makes of plex.tv. Call inside `respx.mock`."""
    return SimpleNamespace(
        roster=respx.get("https://plex.tv/api/users").mock(return_value=httpx.Response(200, text=users_xml)),
        whoami=respx.get("https://plex.tv/api/v2/user").mock(return_value=httpx.Response(200, json=dict(OWNER_JSON))),
    )
