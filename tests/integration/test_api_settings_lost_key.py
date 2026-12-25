"""API contract tests: recovering after `secret.key` is replaced, so every stored credential is unreadable."""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from shortlist.server.services.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore

pytestmark = pytest.mark.integration


def _lose_the_key(client: TestClient, tmp_path: Path, **stored: str) -> None:
    """Store secrets, then swap the running app onto a different key."""
    state = client.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        for key, value in stored.items():
            store.set(key.replace("__", "."), value)
        session.commit()
    other = tmp_path / "other-key"
    other.mkdir()
    (other / "secret.key").write_bytes(Fernet.generate_key())
    state.secrets = SecretBox(other)


def test_a_credential_can_be_entered_again(client: TestClient, tmp_path: Path):
    _lose_the_key(client, tmp_path, tmdb__apikey="old-key")

    r = client.put("/api/settings", json={"values": {"tmdb.apikey": "new-key"}})

    assert r.status_code == 200, r.text
    with client.app.state.sessions() as session:
        assert SettingsStore(session, client.app.state.secrets).get("tmdb.apikey") == "new-key"


def test_an_ai_key_that_cannot_be_read_is_still_cleared_when_the_provider_moves(client: TestClient, tmp_path: Path):
    client.put("/api/settings", json={"values": {"curator.provider": "anthropic"}})
    _lose_the_key(client, tmp_path, curator__api_key="old-key")

    r = client.put("/api/settings", json={"values": {"curator.provider": "openai"}})

    assert r.status_code == 200, r.text
    assert r.json()["curator.api_key"] == ""


def test_the_plex_address_can_be_changed(client: TestClient, tmp_path: Path):
    _lose_the_key(client, tmp_path, plex__token="old-token")

    r = client.put("/api/settings", json={"values": {"plex.url": "http://192.168.1.20:32400"}})

    assert r.status_code == 200, r.text


def test_the_api_token_card_and_diagnostics_still_answer(client: TestClient, tmp_path: Path):
    _lose_the_key(client, tmp_path, api__token="shl_old", tmdb__apikey="old-key")

    token = client.get("/api/system/api-token")
    diagnostics = client.get("/api/system/debug")

    assert token.status_code == 200, token.text
    assert token.json()["enabled"] is False and token.json()["token"] is None
    assert diagnostics.status_code == 200, diagnostics.text
    assert "tmdb=True" in diagnostics.text
