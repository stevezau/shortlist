"""Linking a second Plex server is refused: the install's records belong to the one it is linked to."""

from __future__ import annotations

import httpx
import respx
from fastapi.testclient import TestClient

from shortlist.server.db.models import Server
from shortlist.server.settings_store import SettingsStore
from tests.integration.conftest import OWNER_ID


def _link(client: TestClient, machine_id: str, url: str) -> httpx.Response:
    owned = [{"clientIdentifier": m, "provides": "server", "owned": True} for m in ("m1", "m2")]
    with respx.mock:
        respx.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=owned))
        return client.post(
            "/api/setup/link", json={"plex_url": url, "machine_id": machine_id, "owner_account_id": OWNER_ID}
        )


def _stored(client: TestClient) -> tuple[str, str, list[tuple[str, str]]]:
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        servers = [(s.machine_id, s.url) for s in session.query(Server).order_by(Server.id)]
        return str(store.get("plex.url")), str(store.get("plex.token")), servers


def _remember_token(client: TestClient) -> None:
    with client.app.state.sessions() as session:
        SettingsStore(session, client.app.state.secrets).set("plex.token", "owner-token")
        session.commit()


class TestLinkingASecondServer:
    def test_another_machine_is_refused_and_nothing_is_stored(self, client: TestClient, answering_pms):
        _remember_token(client)
        answering_pms("m2")
        before = _stored(client)

        r = _link(client, "m2", "http://other:32400")

        assert r.status_code == 409
        assert "already linked to another Plex server" in r.json()["detail"]
        assert "empty config folder" in r.json()["detail"]
        assert _stored(client) == before

    def test_the_linked_machine_can_be_linked_again_at_a_new_address(self, client: TestClient, answering_pms):
        _remember_token(client)
        answering_pms("m1")

        r = _link(client, "m1", "http://moved:32400")

        assert r.status_code == 200
        assert _stored(client)[2] == [("m1", "http://moved:32400")]
