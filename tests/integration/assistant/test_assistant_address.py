"""Turning assistant access on, moving it and turning it off from the app, with no restart in between."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import anyio
import pytest
from fastapi.testclient import TestClient

from shortlist.server.assistant import runtime
from shortlist.server.assistant.runtime import AssistantAccess
from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer
from shortlist.server.db.models import Event, Server
from shortlist.server.main import create_app

HOME = "http://192.168.1.20:5959"
WEB = "https://films.example.com"
SIGN_IN_METADATA = "/.well-known/oauth-protected-resource/mcp"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("SHORTLIST_MCP_URL", raising=False)
    monkeypatch.delenv("APP_BASE_PATH", raising=False)
    return create_app(config_dir=tmp_path)


def _sign_in(client: TestClient, app) -> None:
    with app.state.sessions() as session:
        if session.query(Server).count() == 0:
            session.add(Server(machine_id="address-test", url="http://unreachable.invalid", owner_account_id=42))
            session.commit()
    client.headers[CSRF_HEADER] = "1"
    client.cookies.set(
        SESSION_COOKIE, session_serializer(app.state.session_secret).dumps({"account_id": 42, "username": "owner"})
    )


@pytest.fixture
def client(app):
    with TestClient(app, base_url=HOME) as client:
        _sign_in(client, app)
        yield client


def _save(client: TestClient, address: str):
    return client.put("/api/assistant/address", json={"address": address})


def _key(client: TestClient) -> str:
    grant = client.post("/assistant/grants", json={"client_id": "local-1", "name": "Codex", "access_role": "view"})
    assert grant.status_code == 201, grant.text
    created = client.post(f"/assistant/grants/{grant.json()['id']}/credentials", json={"expires_in_days": 90})
    assert created.status_code == 201, created.text
    return created.json()["credential"]


def _mcp(client: TestClient, key: str, *, host: str):
    """`tools/list` as an app sends it: its key, and no cookie."""
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
            "Host": host,
        },
    )


def test_it_is_off_until_an_address_is_saved(client):
    status = client.get("/api/assistant/status").json()
    assert status["enabled"] is False
    assert status["address"] is None
    assert status["set_by_container"] is False
    assert client.post("/mcp").status_code == 503


def test_a_home_network_address_takes_a_key_and_offers_no_sign_in(client):
    saved = _save(client, f"{HOME}/")
    assert saved.status_code == 200, saved.text
    assert saved.json() == {
        "enabled": True,
        "address": HOME,
        "resource": f"{HOME}/mcp",
        "sign_in": False,
        "set_by_container": False,
        "configuration_error": None,
    }
    listed = _mcp(client, _key(client), host="192.168.1.20:5959")
    assert listed.status_code == 200, listed.text
    assert listed.json()["result"]["tools"]

    assert client.get(SIGN_IN_METADATA).status_code == 404
    assert client.get("/.well-known/oauth-authorization-server").status_code == 404
    registration = {"client_name": "Codex", "redirect_uris": ["http://127.0.0.1:1/callback"]}
    assert client.post("/assistant/oauth/register", json=registration).status_code == 404
    assert client.post("/assistant/oauth/token", data={"grant_type": "refresh_token"}).status_code == 404


def test_apps_on_this_machine_may_sign_in_without_https(client):
    assert _save(client, "http://localhost:5959").json()["sign_in"] is True
    assert client.get(SIGN_IN_METADATA).json()["resource"] == "http://localhost:5959/mcp"


def test_moving_the_address_keeps_keys_and_stops_answering_at_the_old_one(client):
    _save(client, HOME)
    key = _key(client)
    moved = _save(client, WEB).json()
    assert (moved["address"], moved["sign_in"]) == (WEB, True)
    assert client.get(SIGN_IN_METADATA).json()["resource"] == f"{WEB}/mcp"
    assert _mcp(client, key, host="films.example.com").status_code == 200
    assert _mcp(client, key, host="192.168.1.20:5959").status_code == 421


def test_moving_never_looks_like_turning_it_off(client, monkeypatch):
    """Queued requests that read "off", even for a moment, are refused for good."""
    _save(client, HOME)
    opened = []
    real = AssistantAccess._open
    monkeypatch.setattr(
        AssistantAccess, "_open", lambda self, auth, transport: (opened.append(auth), real(self, auth, transport))
    )
    _save(client, WEB)
    assert [auth.oauth.address for auth in opened] == [WEB]


def test_saving_the_same_address_again_leaves_it_running(client, app):
    _save(client, HOME)
    transport = app.state.assistant_transport
    assert _save(client, HOME).json()["enabled"] is True
    assert app.state.assistant_transport is transport


def test_a_crash_says_so_and_can_be_turned_on_again(client, app, monkeypatch):
    class Crashing:
        @asynccontextmanager
        async def run(self):
            async with anyio.create_task_group() as group:
                yield
                group.start_soon(anyio.sleep, 0)
                raise RuntimeError("the session manager broke")

    real = runtime.build_mcp_server
    monkeypatch.setattr(
        runtime, "build_mcp_server", lambda *args: (SimpleNamespace(session_manager=Crashing()), real(*args)[1])
    )
    _save(client, HOME)
    access = app.state.assistant_access
    client.portal.call(access._stop.set)
    client.portal.call(asyncio.wait, [access._serving])
    status = client.get("/api/assistant/status").json()
    assert status["enabled"] is False
    assert "stopped because of an error" in status["configuration_error"]

    monkeypatch.setattr(runtime, "build_mcp_server", real)
    again = _save(client, HOME).json()
    assert (again["enabled"], again["configuration_error"]) == (True, None)


def test_turning_it_off_stops_every_app_at_once(client):
    _save(client, HOME)
    key = _key(client)
    off = _save(client, "").json()
    assert (off["enabled"], off["address"]) == (False, None)
    assert _mcp(client, key, host="192.168.1.20:5959").status_code == 503
    assert client.get("/assistant/grants").status_code == 404


def test_the_saved_address_is_served_after_a_restart(app):
    with TestClient(app, base_url=HOME) as client:
        _sign_in(client, app)
        _save(client, HOME)
        key = _key(client)
    assert app.state.assistant_transport is None
    with TestClient(app, base_url=HOME) as client:
        assert _mcp(client, key, host="192.168.1.20:5959").status_code == 200


def test_shortlist_starts_without_assistants_when_they_cannot(app, monkeypatch):
    with TestClient(app, base_url=HOME) as client:
        _sign_in(client, app)
        _save(client, HOME)

    def broken(*args):
        raise ValueError("the SDK refused the address")

    with monkeypatch.context() as patch:
        patch.setattr(runtime, "build_mcp_server", broken)
        with TestClient(app, base_url=HOME) as client:
            _sign_in(client, app)
            status = client.get("/api/assistant/status").json()
            assert status["enabled"] is False
            assert "could not start" in status["configuration_error"]
    with TestClient(app, base_url=HOME) as client:
        _sign_in(client, app)
        assert client.get("/api/assistant/status").json()["enabled"] is True


def test_a_refused_address_changes_nothing(client):
    _save(client, HOME)
    refused = _save(client, "http://films.example.com")
    assert refused.status_code == 422
    assert "https://" in refused.json()["detail"]
    assert client.get("/api/assistant/status").json()["address"] == HOME


def test_the_container_setting_wins_and_cannot_be_changed_here(app, monkeypatch):
    with TestClient(app, base_url=HOME) as client:
        _sign_in(client, app)
        _save(client, HOME)
    monkeypatch.setenv("SHORTLIST_MCP_URL", f"{WEB}/mcp")
    with TestClient(app, base_url=HOME) as client:
        _sign_in(client, app)
        status = client.get("/api/assistant/status").json()
        assert (status["address"], status["set_by_container"]) == (WEB, True)
        refused = _save(client, "")
        assert refused.status_code == 409
        assert "SHORTLIST_MCP_URL" in refused.json()["detail"]
        assert client.get("/api/assistant/status").json()["address"] == WEB


def test_only_the_owners_browser_may_change_it(client, app):
    assert client.put("/api/settings", json={"assistant.address": WEB}).status_code == 422
    client.cookies.clear()
    assert _save(client, HOME).status_code == 401
    assert client.get("/api/assistant/status", headers={"Authorization": "Bearer shl_x"}).status_code == 403
    assert app.state.assistant_auth is None


def test_each_change_is_in_the_activity_log_once(client, app):
    _save(client, HOME)
    _save(client, HOME)
    _save(client, "")
    with app.state.sessions() as session:
        events = session.query(Event).filter(Event.scope == "assistant.address").order_by(Event.id).all()
        assert [(event.message["before"], event.message["after"]) for event in events] == [("", HOME), (HOME, "")]
        assert events[0].message["actor"]["via"] == "browser"
