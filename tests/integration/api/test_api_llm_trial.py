"""Testing AI settings before they are saved."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.server.services.runs import context_builder
from shortlist.server.settings_store import REDACTED_PLACEHOLDER

SAVED_KEY = "sk-ant-saved-made-up"
TYPED_KEY = "sk-typed-made-up"


@pytest.fixture
def built(monkeypatch) -> list[tuple[str, dict]]:
    """Every provider client made, with what it was given."""
    made: list[tuple[str, dict]] = []

    class Curator:
        name = "fake"
        can_complete = True
        ping_is_status = False

        def ping(self) -> None:
            pass

    def make(provider, **kwargs):
        made.append((provider, kwargs))
        return Curator()

    monkeypatch.setattr(context_builder, "make_curator", make)
    return made


@pytest.fixture
def saved(client: TestClient) -> dict:
    values = {"curator.provider": "anthropic", "curator.api_key": SAVED_KEY, "curator.model": "made-up-saved"}
    assert client.put("/api/settings", json={"values": values}).status_code == 200
    return client.get("/api/settings").json()


def _try(client: TestClient, **values):
    return client.post("/api/settings/test/llm", json={"values": {f"curator.{k}": v for k, v in values.items()}})


def test_typed_values_are_tried_and_nothing_is_saved(client, saved, built):
    answer = _try(client, provider="openai", api_key=TYPED_KEY)

    assert answer.json()["ok"] is True, answer.text
    assert [(provider, kwargs["api_key"]) for provider, kwargs in built] == [("openai", TYPED_KEY)]
    assert TYPED_KEY not in answer.text
    assert client.get("/api/settings").json() == saved


def test_your_own_server_is_tried_without_the_saved_key(client, saved, built):
    answer = _try(client, provider="openai_compatible", openai_base_url="http://models.example.test/v1")

    assert answer.status_code == 200, answer.text
    assert SAVED_KEY not in str(built)


@pytest.mark.parametrize(
    "values",
    [
        {"provider": "openai"},
        {"provider": "openai", "api_key": REDACTED_PLACEHOLDER},
        {"provider": "anthropic", "api_key": ""},
        {"provider": "openai_compatible"},
        {"provider": "plan"},
    ],
)
def test_a_missing_or_redacted_key_is_refused_and_no_client_is_made(client, saved, built, values):
    answer = _try(client, **values)

    assert answer.status_code == 422, answer.text
    assert built == []


def test_another_setting_cannot_be_sent(client, saved, built):
    answer = client.post("/api/settings/test/llm", json={"values": {"plex.url": "http://elsewhere.test"}})

    assert answer.status_code == 422
    assert built == []


def test_only_the_ai_can_be_tested_unsaved(client, built):
    answer = client.post("/api/settings/test/tmdb", json={"values": {"curator.provider": "openai"}})

    assert answer.status_code == 422
