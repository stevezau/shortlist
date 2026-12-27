"""API contract tests: what PUT /api/settings and its sibling routes do with an address before using it."""

from __future__ import annotations

import asyncio
import socket

import pytest
from fastapi.testclient import TestClient

from shortlist.server.settings_store import SettingsStore
from tests.integration.api.api_plex_support import stand_in_plex_client


@pytest.fixture
def lookups_on_the_loop(monkeypatch) -> list[bool]:
    """One entry per DNS lookup of a `.test` host: True when it ran on the event loop."""
    seen: list[bool] = []
    real = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        if not str(host).endswith(".test"):
            return real(host, *args, **kwargs)
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        raise OSError("unresolvable")

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return seen


class TestSavingAPlexAddress:
    def test_a_trailing_space_does_not_skip_the_different_server_check(self, client: TestClient, monkeypatch):
        built = stand_in_plex_client(monkeypatch, machine_id="some-other-server")

        r = client.put("/api/settings", json={"values": {"plex.url": "http://elsewhere:32400 ", "plex.token": "t"}})

        assert [c["url"] for c in built] == ["http://elsewhere:32400"]
        assert r.status_code == 409, r.text


class TestTheAddressProbe:
    def test_it_refuses_redirects(self, client: TestClient, monkeypatch):
        """The address check is worthless if the permitted host may answer 302 to one it refuses."""
        built = stand_in_plex_client(monkeypatch, machine_id="some-other-server")

        client.put("/api/settings", json={"values": {"plex.url": "http://elsewhere:32400", "plex.token": "t"}})

        assert [c["follow_redirects"] for c in built] == [False]
        assert all(set(c) == {"url", "token", "follow_redirects"} for c in built)


class TestAddressChecksRunOffTheEventLoop:
    def test_saving_an_address(self, client: TestClient, lookups_on_the_loop: list[bool]):
        r = client.put("/api/settings", json={"values": {"requests.radarr.url": "http://radarr.test:7878"}})

        assert r.status_code == 200, r.text
        assert lookups_on_the_loop and not any(lookups_on_the_loop)

    def test_listing_models_for_an_unsaved_server(self, client: TestClient, lookups_on_the_loop: list[bool]):
        r = client.post("/api/settings/curator/models", json={"ollama_url": "http://ollama.test:11434"})

        assert r.status_code == 200, r.text
        assert lookups_on_the_loop == [False]


class TestAStoredAddressWithABadPort:
    @pytest.mark.parametrize("url", ["http://radarr.test:99999", "http://radarr.test:78x8"])
    def test_the_options_route_still_answers_plainly(self, client: TestClient, url: str):
        # Written straight to the store: the save route refuses this address, but one saved before it did
        # is still in the database.
        state = client.app.state
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            store.set("requests.radarr.url", url)
            store.set("requests.radarr.apikey", "k")
            session.commit()

        r = client.get("/api/settings/arr/radarr/options")

        assert r.status_code == 502, r.text
        assert "the address you entered" in r.json()["detail"]


def test_a_save_that_fails_part_way_stores_none_of_the_form(client: TestClient, monkeypatch):
    before = client.get("/api/settings").json()

    def refuse(*_args, **_kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr("shortlist.server.services.convergence.queue_convergence_in_session", refuse)

    with pytest.raises(RuntimeError):
        client.put("/api/settings", json={"values": {"row.size": 21, "privacy.group_labels": "off"}})

    assert client.get("/api/settings").json() == before


class TestASavedPlexAddress:
    def test_it_cannot_be_blanked(self, client: TestClient):
        with client.app.state.sessions() as session:
            SettingsStore(session, client.app.state.secrets).set("plex.url", "http://pms:32400")

        r = client.put("/api/settings", json={"values": {"plex.url": " "}})

        assert r.status_code == 422, r.text
        assert r.json()["detail"] == "Enter your Plex server's address."
        assert client.get("/api/settings").json()["plex.url"] == "http://pms:32400"
