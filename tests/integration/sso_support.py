"""A fake sign-in provider and the steps that connect the app to it, for the single sign-on tests."""

from __future__ import annotations

from collections.abc import Iterator
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import Event
from tests.fakes.fake_oidc import CLIENT_ID, CLIENT_SECRET, FakeOidc

SETTINGS = "/api/auth/sso/settings"


CONNECT = "/api/auth/sso/connect"


LOGIN = "/api/auth/sso/login"


CONNECTED = "/settings/system?sso=connected#single-sign-on"


@pytest.fixture
def provider() -> Iterator[FakeOidc]:
    with FakeOidc() as running:
        yield running


def _details(provider: FakeOidc, **changes) -> dict:
    return {
        "name": "Authentik",
        "issuer": provider.issuer,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        **changes,
    }


def _configure(client: TestClient, provider: FakeOidc, **changes) -> dict:
    response = client.put(SETTINGS, json=_details(provider, **changes))
    assert response.status_code == 200, response.text
    return response.json()


def _visit_provider(start) -> str:
    """Follow the URL a flow started with, as the browser would, and return the path the provider sends it back to."""
    assert start.status_code == 200, start.text
    there = httpx.get(start.json()["url"], follow_redirects=False)
    assert there.status_code == 302, there.text
    back = urlsplit(there.headers["location"])
    return f"{back.path}?{back.query}"


def _follow(client: TestClient, callback: str):
    response = client.get(callback, follow_redirects=False)
    assert response.status_code == 303, response.text
    return response


def _connect(client: TestClient, provider: FakeOidc):
    return _follow(client, _visit_provider(client.post(CONNECT)))


def _connected(client: TestClient, provider: FakeOidc) -> None:
    _configure(client, provider)
    assert _connect(client, provider).headers["location"] == CONNECTED


def _events(client: TestClient, scope: str) -> list[dict]:
    with client.app.state.sessions() as session:
        return [event.message for event in session.query(Event).filter_by(scope=scope)]
