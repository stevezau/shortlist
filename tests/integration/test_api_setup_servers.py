"""The wizard's server link: what a failed link leaves behind."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from shortlist.server.api.setup import LinkRequest, _save_link
from shortlist.server.db.models import Server
from shortlist.server.settings_store import SettingsStore

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _stored_token(client: TestClient) -> None:
    with client.app.state.sessions() as session:
        SettingsStore(session, client.app.state.secrets).set("plex.token", "owner-token")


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
                _save_link(session, client.app.state.secrets, body, "new-token")
        finally:
            event.remove(Server, "before_insert", refuse)

        assert read("plex.url") != "http://10.0.0.9:32400"
        assert read("plex.token") == "owner-token"
