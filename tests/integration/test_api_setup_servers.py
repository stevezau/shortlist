"""The wizard's server picker and server link: plex.tv failures, address tests and what a failed link leaves."""

from __future__ import annotations

import asyncio

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import event

from shortlist.server.api.setup import LinkRequest
from shortlist.server.db.models import Server
from shortlist.server.services.server_link import save_link
from shortlist.server.settings_store import SettingsStore
from tests.integration.conftest import OWNER_ID

SERVERS = "/api/setup/servers"
RESOURCES = "https://plex.tv/api/v2/resources"


@pytest.fixture(autouse=True)
def _stored_token(client: TestClient) -> None:
    with client.app.state.sessions() as session:
        SettingsStore(session, client.app.state.secrets).set("plex.token", "owner-token")


def _server(name: str, *uris: str) -> dict:
    return {
        "name": name,
        "clientIdentifier": name,
        "provides": "server",
        "connections": [{"uri": uri, "local": True, "relay": False} for uri in uris],
    }


class TestPlexTvFailures:
    @pytest.mark.parametrize(
        ("answer", "says"),
        [
            ({"side_effect": httpx.ConnectTimeout("slow")}, "Couldn't reach plex.tv"),
            ({"return_value": httpx.Response(200, text="<html>portal</html>")}, "unreadable server list"),
            ({"return_value": httpx.Response(200, json={"error": "nope"})}, "unreadable server list"),
            ({"return_value": httpx.Response(200, json=["nope"])}, "unreadable server list"),
            ({"return_value": httpx.Response(503)}, "HTTP 503"),
        ],
    )
    def test_an_unusable_answer_is_a_502_that_says_why(self, client: TestClient, answer: dict, says: str):
        with respx.mock:
            respx.get(RESOURCES).mock(**answer)

            response = client.get(SERVERS)

        assert response.status_code == 502
        assert says in response.json()["detail"]

    def test_an_entry_that_is_not_an_object_is_skipped(self, client: TestClient):
        with respx.mock:
            respx.get(RESOURCES).mock(return_value=httpx.Response(200, json=["junk", _server("home")]))

            body = client.get(SERVERS).json()

        assert [server["name"] for server in body] == ["home"]


class TestAddressTests:
    def test_addresses_on_different_servers_are_tested_at_the_same_time(self, client: TestClient):
        started: list[str] = []

        async def answers_once_both_are_in_flight(request: httpx.Request) -> httpx.Response:
            started.append(request.url.host)
            async with asyncio.timeout(2):
                while len(started) < 2:
                    await asyncio.sleep(0.01)
            return httpx.Response(200)

        resources = [_server("one", "http://10.0.0.5:32400"), _server("two", "http://10.0.0.6:32400")]
        with respx.mock:
            respx.get(RESOURCES).mock(return_value=httpx.Response(200, json=resources))
            respx.get(url__regex=r".*/identity").mock(side_effect=answers_once_both_are_in_flight)

            body = client.get(SERVERS).json()

        assert [server["connections"][0]["ok"] for server in body] == [True, True]

    def test_a_cloud_metadata_address_is_never_requested(self, client: TestClient):
        resources = [_server("shared", "http://169.254.169.254")]
        with respx.mock(assert_all_called=False) as mock:
            mock.get(RESOURCES).mock(return_value=httpx.Response(200, json=resources))
            identity = mock.get("http://169.254.169.254/identity").mock(return_value=httpx.Response(200))

            body = client.get(SERVERS).json()

        assert not identity.called
        assert body[0]["connections"][0]["ok"] is False


class TestLinkIsOneCommit:
    def test_a_failed_server_row_leaves_no_url_or_token_behind(self, client: TestClient):
        with client.app.state.sessions() as session:
            session.query(Server).delete()
            session.commit()

        def refuse(*_args) -> None:
            raise RuntimeError("database is locked")

        def read(key: str) -> str:
            with client.app.state.sessions() as session:
                return SettingsStore(session, client.app.state.secrets).get(key)

        body = LinkRequest(plex_url="http://10.0.0.9:32400", machine_id="m9", owner_account_id=1)
        event.listen(Server, "before_insert", refuse)
        try:
            with client.app.state.sessions() as session, pytest.raises(RuntimeError):
                save_link(session, client.app.state.secrets, body, "new-token")
        finally:
            event.remove(Server, "before_insert", refuse)

        assert read("plex.url") != "http://10.0.0.9:32400"
        assert read("plex.token") == "owner-token"

    def test_the_address_being_linked_is_not_allowed_to_redirect(self, client: TestClient, answering_pms):
        """The address is only the caller's word, so a 302 from it must not lead the server onto a blocked one."""
        with client.app.state.sessions() as session:
            machine_id = session.query(Server).one().machine_id
        asked = answering_pms(machine_id)
        owned = [{**_server(machine_id), "owned": True}]
        with respx.mock:
            respx.get(RESOURCES).mock(return_value=httpx.Response(200, json=owned))

            response = client.post(
                "/api/setup/link",
                json={"plex_url": "http://10.0.0.9:32400", "machine_id": machine_id, "owner_account_id": OWNER_ID},
            )

        assert response.status_code == 200, response.text
        assert asked == [("http://10.0.0.9:32400", "owner-token", False)]
