"""What the context builder makes of the rows an API test has just saved."""

from __future__ import annotations

from fastapi.testclient import TestClient

from shortlist.engine.models import EngineConfig, RowSpec
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.sse import EventBus
from shortlist.server.services.themes.season_catalogue import load_catalogue
from shortlist.server.settings_store import SettingsStore


def _builder(client: TestClient) -> ContextBuilder:
    return ContextBuilder(client.app.state.sessions, client.app.state.secrets, EventBus())


def build_rows(client: TestClient) -> list[RowSpec]:
    """The rows a run would build."""
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        return _builder(client)._build_rows(session, store, catalogue=load_catalogue(session))


def row_spec(client: TestClient, slug: str) -> RowSpec:
    return next(spec for spec in build_rows(client) if spec.slug == slug)


def retired_rows(client: TestClient) -> list[RowSpec]:
    """The rows a run would remove from Plex."""
    with client.app.state.sessions() as session:
        return _builder(client)._retired_rows(session, SettingsStore(session, client.app.state.secrets))


def engine_config(client: TestClient, **kwargs) -> EngineConfig:
    """The `EngineConfig` a run would be given; `kwargs` go to `ContextBuilder.engine_config`."""
    with client.app.state.sessions() as session:
        return _builder(client).engine_config(session, SettingsStore(session, client.app.state.secrets), **kwargs)
