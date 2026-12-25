"""Single sign-on: who the audit log says acted, and that the answer carrying a flow cookie is not stored."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.integration.conftest import OWNER_ID
from tests.integration.test_api_sso import (
    CONNECT,
    LOGIN,
    _connected,
    _events,
    _fresh_rate_limits,  # noqa: F401
    provider,  # noqa: F401
)

pytestmark = pytest.mark.integration

ACTOR = {"via": "browser", "account_id": OWNER_ID, "client": "testclient"}


class TestAuditRows:
    def test_connecting_and_disconnecting_record_who_did_it(self, client: TestClient, provider):  # noqa: F811
        _connected(client, provider)
        client.delete(CONNECT)

        assert _events(client, "sso.connect") == [{"actor": ACTOR}]
        assert _events(client, "sso.disconnect") == [{"actor": ACTOR}]


class TestFlowCookie:
    def test_the_answers_that_set_it_are_not_stored(self, client: TestClient, provider):  # noqa: F811
        _connected(client, provider)

        start = client.post(CONNECT)
        login = client.post(LOGIN)

        assert start.headers["cache-control"] == "no-store"
        assert login.headers["cache-control"] == "no-store"
