"""A database whose credentials another `secret.key` encrypted: every screen answers, and nothing acts on a
credential it cannot read."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import User
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SECRET_KEYS, SettingsStore, UnreadableSecret


def _store_under_a_lost_key(client: TestClient, tmp_path: Path, values: dict[str, str]) -> None:
    lost = tmp_path / "lost-key"
    lost.mkdir()
    with client.app.state.sessions() as session:
        store = SettingsStore(session, SecretBox(lost))
        for key, value in values.items():
            store.set(key, value)


def test_the_token_card_says_the_saved_token_cannot_be_read(client: TestClient, tmp_path: Path):
    _store_under_a_lost_key(client, tmp_path, {"api.token": "old-token"})

    response = client.get("/api/system/api-token")

    assert response.status_code == 200, response.text
    assert (response.json()["unreadable"], response.json()["enabled"], response.json()["token"]) == (True, False, None)


def test_the_plex_address_can_still_be_changed(client: TestClient, tmp_path: Path):
    _store_under_a_lost_key(client, tmp_path, {"plex.token": "old-token"})

    response = client.put("/api/settings", json={"values": {"plex.url": "http://pms-moved:32400"}})

    assert response.status_code == 200, response.text


def test_a_screen_that_needs_the_credential_names_it(client: TestClient, tmp_path: Path):
    _store_under_a_lost_key(client, tmp_path, {"plex.url": "http://pms:32400", "plex.token": "old-token"})

    response = client.get("/api/system/owned-collections")

    assert response.status_code == 409, response.text
    assert "plex.token" in response.json()["detail"]


@pytest.mark.parametrize("path", ["/api/users/{sarah}/history", "/api/watching-account/candidates"])
def test_a_screen_that_reads_plex_off_the_request_thread_names_it_too(client: TestClient, tmp_path: Path, path: str):
    _store_under_a_lost_key(client, tmp_path, {"plex.url": "http://pms:32400", "plex.token": "old-token"})
    with client.app.state.sessions() as session:
        sarah = session.query(User).filter(User.slug == "sarah").one().id

    response = client.get(path.format(sarah=sarah))

    assert response.status_code == 409, response.text
    assert "plex.token" in response.json()["detail"]


def test_one_unreadable_request_app_stops_the_whole_read(client: TestClient, tmp_path: Path):
    """Read as "not connected", it would leave a complete-looking read without its requests, and the rows built
    from them would be removed from Plex."""
    assert "requests.overseerr.apikey" in SECRET_KEYS
    _store_under_a_lost_key(client, tmp_path, {"requests.overseerr.apikey": "old-key"})
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("requests.overseerr.url", "http://seerr:5055")
        store.set("requests.radarr.url", "http://radarr:7878")
        store.set("requests.radarr.apikey", "radarr-key")

        with pytest.raises(UnreadableSecret):
            ContextBuilder.build_request_sources(store)
