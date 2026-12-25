"""Permission-scoped configured-service choices for the assistant."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from shortlist.engine.delivery import row_marker
from shortlist.server.assistant.choices import permitted_choices
from shortlist.server.assistant.reads import permitted_libraries, search_titles
from shortlist.server.assistant.tools import ChoicesInput
from shortlist.server.assistant_auth import (
    AuthorizationDenied,
    Capability,
    GrantConstraints,
    GrantContext,
    GrantPreset,
)
from shortlist.server.services.connection_choices import read_curator_models
from shortlist.server.settings_store import SettingsStore

pytestmark = pytest.mark.integration


def _principal(
    *,
    libraries: frozenset[str] = frozenset({"1"}),
    destinations: frozenset[str] = frozenset(),
    capabilities: frozenset[Capability] = frozenset({Capability.CONFIG_READ, Capability.CONNECTIONS_MANAGE}),
) -> GrantContext:
    return GrantContext(
        grant_id="choices-grant",
        owner_account_id=1,
        client_id="choices-client",
        name="Choices test",
        preset=GrantPreset.OWNER_AUTOMATION,
        capabilities=capabilities,
        constraints=GrantConstraints(
            library_keys=libraries,
            destination_ids=destinations,
            include_future_people=True,
        ),
        revision=1,
    )


def _collection_hub(title: str, *, on_shelf: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        title=title,
        identifier="custom.collection.1.42",
        promotedToSharedHome=on_shelf,
        promotedToOwnHome=False,
        promotedToRecommended=False,
    )


def test_choices_input_requires_the_matching_selection_shape():
    assert ChoicesInput.model_validate({"kind": "plex_anchors", "library_key": "1"}).library_key == "1"
    for value in (
        {"kind": "plex_anchors"},
        {"kind": "radarr", "library_key": "1"},
        {"kind": "unknown"},
    ):
        with pytest.raises(ValidationError):
            ChoicesInput.model_validate(value)


def test_plex_anchor_choices_page_foreign_collections_after_library_authorization(client: TestClient, monkeypatch):
    """Plex's managed-hub list never exposes marker-titled Shortlist rows as anchors."""

    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("plex.url", "http://pms:32400")
        store.set("plex.token", "token")
        session.commit()

    section = SimpleNamespace(
        key=1,
        managedHubs=lambda: [
            _collection_hub("Popular"),
            _collection_hub("Shared row" + row_marker(9)),
            _collection_hub("Recently Added", on_shelf=False),
        ],
    )
    constructed = []

    class FakePlex:
        def __init__(self, *args, **kwargs):
            constructed.append((args, kwargs))

        def sections(self):
            return [section]

    monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient", FakePlex)

    result = asyncio.run(
        permitted_choices(client.app.state, _principal(), kind="plex_anchors", library_key="1", limit=1, offset=1)
    )

    assert result.data == {
        "kind": "plex_anchors",
        "items": [{"kind": "plex_anchor", "title": "Recently Added", "on_shelf": False}],
        "next_offset": None,
        "total": 2,
    }
    assert constructed == [(("http://pms:32400", "token"), {"timeout": 8})]
    assert "untrusted" in result.warnings[0].lower()


def test_plex_anchor_choices_reject_an_unapproved_library_before_constructing_a_client(client: TestClient, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Plex was read before the library constraint was authorized")

    monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient", forbidden)

    with pytest.raises(AuthorizationDenied):
        asyncio.run(
            permitted_choices(
                client.app.state,
                _principal(libraries=frozenset({"2"})),
                kind="plex_anchors",
                library_key="1",
                limit=25,
                offset=0,
            )
        )


def test_plex_anchor_choices_reject_missing_capability_before_constructing_a_client(client: TestClient, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Plex was read before config.read was authorized")

    monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient", forbidden)

    with pytest.raises(AuthorizationDenied):
        asyncio.run(
            permitted_choices(
                client.app.state,
                _principal(capabilities=frozenset({Capability.CONNECTIONS_MANAGE})),
                kind="plex_anchors",
                library_key="1",
                limit=25,
                offset=0,
            )
        )


@pytest.mark.parametrize("service", ["radarr", "sonarr"])
def test_arr_choices_page_configured_profiles_and_folders_after_destination_authorization(
    client: TestClient, monkeypatch, service: str
):
    url = f"https://{service}.example.test/api/"
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set(f"requests.{service}.url", url)
        store.set(f"requests.{service}.apikey", "secret")
        session.commit()

    fake = SimpleNamespace(
        quality_profiles=lambda: [{"id": 1, "name": "HD"}, {"id": 2, "name": "UHD"}],
        root_folders=lambda: [{"id": 3, "path": "/movies"}],
    )
    calls = []

    def make_client(actual_service, target):
        calls.append((actual_service, target))
        return fake

    monkeypatch.setattr("shortlist.engine.clients.arr.make_arr_client", make_client)

    result = asyncio.run(
        permitted_choices(
            client.app.state,
            _principal(destinations=frozenset({url.removesuffix("/")})),
            kind=service,
            library_key=None,
            limit=2,
            offset=1,
        )
    )

    assert result.data == {
        "kind": service,
        "items": [
            {"kind": "quality_profile", "id": 2, "name": "UHD"},
            {"kind": "root_folder", "id": 3, "path": "/movies"},
        ],
        "next_offset": None,
        "total": 3,
    }
    assert [(actual_service, target.url, target.api_key) for actual_service, target in calls] == [
        (service, url.removesuffix("/"), "secret")
    ]


@pytest.mark.parametrize("service", ["radarr", "sonarr"])
def test_arr_choices_reject_an_unapproved_destination_before_constructing_a_client(
    client: TestClient, monkeypatch, service: str
):
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set(f"requests.{service}.url", f"https://{service}.example.test/")
        store.set(f"requests.{service}.apikey", "secret")
        session.commit()

    def forbidden(*args, **kwargs):
        pytest.fail("Arr was read before the saved destination was authorized")

    monkeypatch.setattr("shortlist.engine.clients.arr.make_arr_client", forbidden)

    with pytest.raises(AuthorizationDenied):
        asyncio.run(
            permitted_choices(
                client.app.state,
                _principal(destinations=frozenset({"https://other.example.test"})),
                kind=service,
                library_key=None,
                limit=25,
                offset=0,
            )
        )


def test_arr_choices_hide_vendor_failure_details(client: TestClient, monkeypatch):
    secret = "private-vendor-detail"
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("requests.radarr.url", "https://radarr.example.test")
        store.set("requests.radarr.apikey", "key")
        session.commit()

    def broken(*args, **kwargs):
        raise RuntimeError(secret)

    monkeypatch.setattr("shortlist.engine.clients.arr.make_arr_client", broken)

    with pytest.raises(ValueError, match="configured Radarr service") as error:
        asyncio.run(
            permitted_choices(
                client.app.state,
                _principal(destinations=frozenset({"https://radarr.example.test"})),
                kind="radarr",
                library_key=None,
                limit=25,
                offset=0,
            )
        )

    assert secret not in str(error.value)


def _saved_curator(client: TestClient, provider: str = "openai_compatible") -> None:
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("curator.provider", provider)
        store.set("curator.openai_base_url", "https://models.example.test/")
        store.set("curator.api_key", "synthetic-model-key")
        store.set("curator.model", "saved-model")
        session.commit()


@pytest.mark.parametrize(
    ("provider", "destination"),
    [
        ("openai_compatible", "https://models.example.test/v1"),
        ("ollama", "https://models.example.test/v1"),
        ("openai", "https://api.openai.com/v1"),
        ("anthropic", "https://api.anthropic.com"),
        ("google", "https://generativelanguage.googleapis.com"),
    ],
)
def test_curator_model_choices_use_saved_authorized_provider_and_paginate(client, monkeypatch, provider, destination):
    _saved_curator(client, provider)
    calls = []

    def factory(actual_provider, **kwargs):
        calls.append((actual_provider, kwargs))
        return SimpleNamespace(list_models=lambda: ["small", "medium", "large"])

    monkeypatch.setattr("shortlist.engine.curator.make_curator", factory)
    result = asyncio.run(
        permitted_choices(
            client.app.state,
            _principal(destinations=frozenset({destination})),
            kind="curator_models",
            library_key=None,
            limit=1,
            offset=1,
        )
    )
    assert result.data == {
        "kind": "curator_models",
        "provider": provider,
        "items": [{"kind": "curator_model", "id": "medium"}],
        "next_offset": 2,
        "total": 3,
    }
    assert len(calls) == 1 and calls[0][0] == provider
    assert calls[0][1]["api_key"] == "synthetic-model-key"
    assert calls[0][1]["base_url"] == destination
    assert calls[0][1]["model"] == "saved-model"
    assert calls[0][1]["follow_redirects"] is False
    assert "untrusted" in str(result.warnings).lower()
    assert "synthetic-model-key" not in str(result)


@pytest.mark.parametrize("denial", ["destination", "capability"])
def test_curator_model_choices_authorize_before_constructing_provider(client, monkeypatch, denial):
    _saved_curator(client)

    def forbidden(*args, **kwargs):
        pytest.fail("model provider was constructed before authorization")

    monkeypatch.setattr("shortlist.engine.curator.make_curator", forbidden)
    principal = _principal(
        destinations=frozenset(
            {"https://elsewhere.example.test" if denial == "destination" else "https://models.example.test/v1"}
        ),
        capabilities=frozenset({Capability.CONFIG_READ})
        if denial == "capability"
        else frozenset({Capability.CONNECTIONS_MANAGE}),
    )
    with pytest.raises(AuthorizationDenied):
        asyncio.run(
            permitted_choices(client.app.state, principal, kind="curator_models", library_key=None, limit=25, offset=0)
        )


def _lister(result):
    def list_models():
        if isinstance(result, Exception):
            raise result
        return result

    return SimpleNamespace(list_models=list_models, complete=lambda *a, **k: pytest.fail("a model list generated"))


def test_curator_model_choices_hide_vendor_failure_and_never_generate(client, monkeypatch):
    _saved_curator(client)

    curator = _lister(RuntimeError("synthetic-model-key PRIVATE_REMOTE_BODY"))
    monkeypatch.setattr("shortlist.engine.curator.make_curator", lambda *args, **kwargs: curator)
    result = asyncio.run(
        permitted_choices(
            client.app.state,
            _principal(destinations=frozenset({"https://models.example.test/v1"})),
            kind="curator_models",
            library_key=None,
            limit=25,
            offset=0,
        )
    )
    assert result.data["items"] == [] and result.data["next_offset"] is None
    assert result.data["total"] == 0
    assert "PRIVATE_REMOTE_BODY" not in str(result) and "synthetic-model-key" not in str(result)


@pytest.mark.parametrize(
    ("provider", "curator", "availability", "models"),
    [
        ("none", _lister(["unused"]), "disabled", []),
        ("openai", SimpleNamespace(), "unsupported", []),
        ("openai", _lister(RuntimeError("PRIVATE_REMOTE_BODY")), "unavailable", []),
        ("openai", _lister([""]), "unavailable", []),
        ("openai", _lister(["m" * 201]), "unavailable", []),
        ("openai", _lister([]), "available", []),
        ("openai", _lister(["small", "large"]), "available", ["small", "large"]),
    ],
    ids=["no-provider", "cannot-list", "listing-raises", "empty-id", "over-long-id", "no-models", "models"],
)
def test_a_model_list_says_why_it_is_empty(monkeypatch, provider, curator, availability, models):
    monkeypatch.setattr("shortlist.engine.curator.make_curator", lambda *args, **kwargs: curator)

    result = read_curator_models(provider, {})

    assert (result.availability, result.models) == (availability, models)


def test_curator_model_choices_schema_accepts_only_saved_provider_selection():
    assert ChoicesInput.model_validate({"kind": "curator_models"}).kind == "curator_models"
    for extra in (
        {"library_key": "1"},
        {"url": "https://unapproved.test"},
        {"api_key": "secret"},
        {"provider": "openai"},
        {"limit": 101},
    ):
        with pytest.raises(ValidationError):
            ChoicesInput.model_validate({"kind": "curator_models", **extra})


def test_curator_models_are_listed_with_no_database_session_open(client, monkeypatch):
    _saved_curator(client)
    state = client.app.state
    real_sessions = state.sessions
    open_sessions = []

    @contextmanager
    def counted_sessions():
        with real_sessions() as session:
            open_sessions.append(session)
            try:
                yield session
            finally:
                open_sessions.remove(session)

    held_during_call = []

    def factory(*args, **kwargs):
        held_during_call.append(len(open_sessions))
        return SimpleNamespace(list_models=lambda: ["small"])

    monkeypatch.setattr(state, "sessions", counted_sessions)
    monkeypatch.setattr("shortlist.engine.curator.make_curator", factory)

    asyncio.run(
        permitted_choices(
            state,
            _principal(destinations=frozenset({"https://models.example.test/v1"})),
            kind="curator_models",
            library_key=None,
            limit=25,
            offset=0,
        )
    )

    assert held_during_call == [0]


@pytest.mark.parametrize(
    ("target", "call", "message"),
    [
        (
            "shortlist.server.services.connection_choices.read_libraries",
            lambda state: asyncio.run(permitted_libraries(state, _principal())),
            "The configured Plex service could not be read",
        ),
        (
            "shortlist.server.services.run_service.RunService.build_tmdb_only",
            lambda state: search_titles(state, query="Film", media="movie", year=None, limit=5),
            "The configured TMDB service could not be read",
        ),
    ],
    ids=["plex", "tmdb"],
)
def test_a_library_or_title_lookup_names_the_service_that_failed(client, monkeypatch, target, call, message):
    def broken(*args, **kwargs):
        raise RuntimeError("PRIVATE_REMOTE_BODY")

    if target.endswith("build_tmdb_only"):
        monkeypatch.setattr(target, lambda self: SimpleNamespace(search_all=broken))
    else:
        monkeypatch.setattr(target, broken)

    with pytest.raises(ValueError, match=message) as error:
        call(client.app.state)

    assert "PRIVATE_REMOTE_BODY" not in str(error.value)


def test_libraries_without_a_connected_plex_say_so(client, monkeypatch):
    def not_connected(state):
        raise HTTPException(status_code=409, detail="Plex isn't connected yet")

    monkeypatch.setattr("shortlist.server.services.connection_choices.read_libraries", not_connected)

    with pytest.raises(ValueError, match="Connect Plex in the owner browser first"):
        asyncio.run(permitted_libraries(client.app.state, _principal()))
