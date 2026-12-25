"""POST /api/ai/web-prompt-preview: the exact system prompt AI web search would send (#138)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.server.auth import SESSION_COOKIE
from shortlist.server.settings_store import SettingsStore

pytestmark = pytest.mark.integration

URL = "/api/ai/web-prompt-preview"


def test_preview_shows_the_builtin_prompt_when_nothing_is_set(client: TestClient):
    body = client.post(URL, json={}).json()
    assert body["backend"] == "native"
    assert "Strongly prefer titles released in" in body["system"]
    assert body["builtin_guidance"].startswith("Based on what this person recently watched")
    assert body["inert"] is True  # a fresh install has no AI provider, so instructions do nothing yet


def test_preview_carries_the_builtin_guidance_as_a_template_for_write_your_own(client: TestClient):
    body = client.post(URL, json={}).json()
    assert body["builtin_template"].startswith("Based on what this person recently watched, give {count} titles")
    assert "released in {last_year} or {year};" in body["builtin_template"]


def test_preview_applies_a_rows_instructions_over_the_saved_default(client: TestClient):
    values = {"llm_web.instructions": "Favour classics.", "llm_web.search_provider": "exa"}
    assert client.put("/api/settings", json={"values": values}).status_code == 200
    body = client.post(URL, json={"ai_instructions": {"mode": "add", "text": "No kids films."}}).json()
    assert body["backend"] == "exa"
    assert "Favour classics. Pick up to" in body["system"]
    assert "The server owner adds, for this row: No kids films." in body["system"]


def test_preview_can_try_unsaved_server_text(client: TestClient):
    body = client.post(URL, json={"server_text": "Any decade."}).json()
    assert "Any decade. Give up to" in body["system"]


@pytest.mark.parametrize(
    ("backend", "provider", "inert"),
    [
        ("native", "none", True),
        ("native", "", True),
        ("native", "anthropic", False),
        ("native", "openai", False),
        ("native", "google", False),
        # A provider with no search tool of its own: native AI web search never runs (`_web_search_capable`).
        ("native", "openai_compatible", True),
        ("native", "ollama", True),
        ("exa", "none", True),
        ("exa", "anthropic", False),
        ("exa", "openai_compatible", False),
        ("searxng", "ollama", False),
        ("searxng", "none", True),
    ],
)
def test_inert_follows_the_ai_provider_for_every_backend(client: TestClient, backend: str, provider: str, inert: bool):
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("llm_web.search_provider", backend)
        store.set("curator.provider", provider)
    assert client.post(URL, json={}).json()["inert"] is inert


def test_preview_writes_nothing(client: TestClient):
    from shortlist.server.db.models import Event

    with client.app.state.sessions() as session:
        events_before = session.query(Event).count()
    client.post(URL, json={"server_text": "Any decade."})
    with client.app.state.sessions() as session:
        assert SettingsStore(session, client.app.state.secrets).get("llm_web.instructions") == ""
        assert session.query(Event).count() == events_before


def test_preview_needs_the_owner(client: TestClient):
    client.cookies.delete(SESSION_COOKIE)
    assert client.post(URL, json={}).status_code == 401


@pytest.mark.parametrize(
    ("body", "saved", "says"),
    [
        ({}, -0.5, "released before"),
        ({"recency": 0.0}, -0.5, "whatever year it was released"),
        ({}, 0.5, "Strongly prefer titles released in"),
    ],
)
def test_preview_asks_for_the_release_years_the_rows_setting_leans_to(client: TestClient, body, saved, says):
    assert client.put("/api/settings", json={"values": {"recommendations.recency": saved}}).status_code == 200

    preview = client.post(URL, json=body).json()

    assert says in preview["system"]
    assert says in preview["builtin_guidance"]


@pytest.mark.parametrize(
    ("saved_favourites", "body", "wide"),
    [
        (0, {}, False),
        (3, {}, True),
        (0, {"favourite_count": 2}, True),
        (0, {"older_count": 1}, True),
        (3, {"favourite_count": 0, "older_count": 0}, False),
        # A row about one watched title is never sent the whole history (`wide_taste_applies`).
        (3, {"max_seeds": 1}, False),
    ],
)
def test_preview_speaks_of_the_viewing_history_exactly_when_a_run_would_send_it(
    client: TestClient, saved_favourites: int, body: dict, wide: bool
):
    with client.app.state.sessions() as session:
        SettingsStore(session, client.app.state.secrets).set("recommendations.favourite_count", saved_favourites)

    preview = client.post(URL, json=body).json()

    assert preview["wide"] is wide
    for text in (preview["system"], preview["builtin_guidance"]):
        assert ("this person's viewing history" in text) is wide
