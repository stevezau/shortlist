"""What `POST /setup/link` checks against the server itself, and what it forgets once it has linked."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from shortlist.server.db.models import Server
from shortlist.server.settings_store import SettingsStore
from tests.integration.conftest import OWNER_ID, store_plex_token

RESOURCES = "https://plex.tv/api/v2/resources"
OWNED = [{"clientIdentifier": "m1", "provides": "server", "owned": True, "connections": []}]


def _link(client: TestClient, url: str = "http://typed:32400") -> httpx.Response:
    with respx.mock:
        respx.get(RESOURCES).mock(return_value=httpx.Response(200, json=OWNED))
        return client.post("/api/setup/link", json={"plex_url": url, "machine_id": "m1", "owner_account_id": OWNER_ID})


def _stored(client: TestClient) -> tuple[str, str]:
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        return str(store.get("plex.url")), str(store.get("plex.token"))


class TestTheAddressIsReadBeforeItIsLinked:
    def test_the_address_is_read_with_redirects_off_and_the_callers_token(self, client, answering_pms: Callable):
        store_plex_token(client)
        asked = answering_pms("m1")

        assert _link(client).status_code == 200
        assert asked == [("http://typed:32400", "owner-token", False)]

    def test_an_address_that_is_another_server_is_refused_and_nothing_is_stored(self, client, answering_pms: Callable):
        store_plex_token(client)
        before = _stored(client)
        answering_pms("some-other-machine")

        r = _link(client)

        assert r.status_code == 409
        assert "different Plex server" in r.json()["detail"]
        assert _stored(client) == before

    @pytest.mark.parametrize("page", ['<MediaContainer machineIdentifier="m9"/>', "<html><p>Router login</html>"])
    def test_the_token_is_never_sent_to_an_address_that_is_not_the_chosen_server(self, client, monkeypatch, page):
        class NoClient:
            def __init__(self, *args, **kwargs):
                raise AssertionError("the token was sent")

        monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient", NoClient)
        client.app.state.pending_plex_tokens[OWNER_ID] = "owner-token"
        owned = [{"clientIdentifier": "m1", "provides": "server", "owned": True}]
        with respx.mock:
            respx.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=owned))
            identity = respx.get("http://pms:32400/identity").mock(return_value=httpx.Response(200, text=page))

            answer = client.post(
                "/api/setup/link",
                json={"plex_url": "http://pms:32400", "machine_id": "m1", "owner_account_id": OWNER_ID},
            )

        assert answer.status_code == 409, answer.text
        assert "x-plex-token" not in identity.calls.last.request.headers

    def test_an_address_that_does_not_answer_is_refused_and_nothing_is_stored(self, client, answering_pms: Callable):
        store_plex_token(client)
        before = _stored(client)
        answering_pms(None)

        r = _link(client)

        assert r.status_code == 502
        assert "could not reach that server" in r.json()["detail"]
        assert _stored(client) == before


class TestSignInTokensAreForgottenOnceLinked:
    def test_every_pending_token_is_dropped_and_the_stored_one_is_used(self, client, answering_pms: Callable):
        with client.app.state.sessions() as session:
            session.query(Server).delete()
            session.commit()
        pending = client.app.state.pending_plex_tokens
        pending[OWNER_ID] = "token-from-sign-in"
        pending[999] = "another-accounts-token"
        asked = answering_pms("m1")

        assert _link(client).status_code == 200

        assert pending == {}
        store_plex_token(client, "token-saved-in-settings")
        with respx.mock:
            servers = respx.get(RESOURCES).mock(return_value=httpx.Response(200, json=OWNED))
            assert client.get("/api/setup/servers").status_code == 200
        assert servers.calls.last.request.headers["X-Plex-Token"] == "token-saved-in-settings"
        assert _link(client).status_code == 200
        assert [token for _, token, _ in asked] == ["token-from-sign-in", "token-saved-in-settings"]

    def test_a_link_that_fails_keeps_the_tokens(self, client, answering_pms: Callable):
        with client.app.state.sessions() as session:
            session.query(Server).delete()
            session.commit()
        pending = client.app.state.pending_plex_tokens
        pending[OWNER_ID] = "token-from-sign-in"
        answering_pms(None)

        assert _link(client).status_code == 502
        assert pending == {OWNER_ID: "token-from-sign-in"}
