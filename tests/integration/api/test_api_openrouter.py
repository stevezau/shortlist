"""Signing in with OpenRouter: the owner's browser only, saved as the settings page saves, and no secret in an
answer or a log."""

from __future__ import annotations

import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from shortlist.server.db.models import Event
from shortlist.server.services import openrouter
from shortlist.server.settings_store import SettingsStore
from tests.log_support import captured_messages

CODE = "code-secret-one"
KEY = "sk-or-v1-0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def probed(monkeypatch) -> list[str]:
    """The services the AI test ran for, without calling a provider."""
    asked: list[str] = []

    def probe(service, store) -> str:
        asked.append(service)
        return "The AI is connected."

    monkeypatch.setattr("shortlist.server.api.openrouter.probe_connection", probe)
    return asked


def _start(client) -> dict[str, str]:
    url = client.post("/api/openrouter/sign-in").json()["url"]
    assert url.startswith(f"{openrouter.AUTHORIZE_URL}?")
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def _finish(client, code: str = CODE):
    return client.post("/api/openrouter/sign-in/finish", json={"code": code})


def _saved(client, key: str):
    with client.app.state.sessions() as session:
        return SettingsStore(session, client.app.state.secrets).get(key)


def _put(client, values: dict) -> None:
    assert client.put("/api/settings", json={"values": values}).status_code == 200


@pytest.mark.parametrize("path", ["/api/openrouter/sign-in", "/api/openrouter/sign-in/finish"])
def test_an_api_token_is_refused(client, path: str):
    response = client.post(path, json={"code": CODE}, headers={"Authorization": "Bearer shl_anything"})

    assert response.status_code == 403


@respx.mock
def test_the_pasted_code_is_traded_for_a_key_that_is_saved_and_tested(client, probed):
    exchange = respx.post(openrouter.KEYS_URL).respond(200, json={"key": KEY})
    query = _start(client)

    with captured_messages("DEBUG") as logged:
        response = _finish(client, f"  {CODE}  ")

    assert response.json() == {"ok": True, "message": "The AI is connected."}
    assert probed == ["llm"]
    assert set(query) == {"code_challenge", "code_challenge_method", "key_label"}
    assert query["code_challenge_method"] == "S256" and query["key_label"] == "Shortlist"
    sent = json.loads(exchange.calls.last.request.content)
    assert set(sent) == {"code", "code_verifier", "code_challenge_method"}
    assert sent["code"] == CODE and sent["code_challenge_method"] == "S256"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(sent["code_verifier"].encode()).digest()).decode()
    assert challenge.rstrip("=") == query["code_challenge"]
    assert _saved(client, "curator.provider") == "openai_compatible"
    assert _saved(client, "curator.openai_base_url") == "https://openrouter.ai/api/v1"
    assert _saved(client, "curator.api_key") == KEY
    assert _saved(client, "curator.model") == "~openai/gpt-luna-latest"
    assert _saved(client, "curator.agent_model") == ""
    with client.app.state.sessions() as session:
        audited = [event.message for event in session.query(Event).filter_by(scope="settings.change")]
        assert audited
    secrets = (KEY, CODE, sent["code_verifier"])
    assert not any(secret in line for secret in secrets for line in logged)
    assert not any(secret in response.text for secret in secrets)
    assert KEY not in client.get("/api/settings").text
    assert KEY not in client.get("/api/events/log").text


@respx.mock
def test_a_key_openrouter_refuses_is_said_to_be_openrouters(client, monkeypatch):
    from shortlist.server.services.settings.connection_checks import probe_connection

    monkeypatch.setattr("shortlist.server.api.openrouter.probe_connection", probe_connection)
    respx.post(openrouter.KEYS_URL).respond(200, json={"key": KEY})
    respx.get(f"{openrouter.API_BASE_URL}/key").respond(401, json={"error": {"message": "User not found."}})
    _start(client)

    answer = _finish(client).json()

    assert answer == {"ok": False, "message": "OpenRouter refused the key. Check it, then test it again."}


@respx.mock
def test_signing_in_again_keeps_the_models_the_owner_chose(client):
    _put(
        client,
        {
            "curator.provider": "openai_compatible",
            "curator.openai_base_url": openrouter.API_BASE_URL,
            "curator.api_key": "old-key",
            "curator.model": "vendor/chosen",
            "curator.agent_model": "vendor/for-ai-rows",
        },
    )
    respx.post(openrouter.KEYS_URL).respond(200, json={"key": KEY})
    _start(client)

    assert _finish(client).status_code == 200
    assert _saved(client, "curator.api_key") == KEY
    assert _saved(client, "curator.model") == "vendor/chosen"
    assert _saved(client, "curator.agent_model") == "vendor/for-ai-rows"


@respx.mock
def test_coming_from_another_server_replaces_its_models(client):
    _put(
        client,
        {
            "curator.provider": "openai_compatible",
            "curator.openai_base_url": "http://ollama.test:11434/v1",
            "curator.model": "llama",
            "curator.agent_model": "llama-big",
        },
    )
    respx.post(openrouter.KEYS_URL).respond(200, json={"key": KEY})
    _start(client)

    assert _finish(client).status_code == 200
    assert _saved(client, "curator.model") == openrouter.DEFAULT_MODEL
    assert _saved(client, "curator.agent_model") == ""


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({"return_value": httpx.Response(403, json={"error": CODE})}, openrouter.WRONG_CODE),
        ({"return_value": httpx.Response(500)}, openrouter.NO_ANSWER),
        ({"return_value": httpx.Response(200, json={})}, openrouter.NO_ANSWER),
        ({"return_value": httpx.Response(302, headers={"Location": "http://elsewhere.test"})}, openrouter.NO_ANSWER),
        ({"side_effect": httpx.ConnectError("no route")}, openrouter.NO_ANSWER),
    ],
    ids=["wrong code", "server error", "no key", "redirect", "unreachable"],
)
@respx.mock
def test_a_failure_saves_nothing_and_the_same_sign_in_can_be_finished(client, answer, reason):
    route = respx.post(openrouter.KEYS_URL).mock(**answer)
    _start(client)

    with captured_messages("DEBUG") as logged:
        response = _finish(client)

    assert (response.status_code, response.json()) == (422, {"detail": reason})
    assert not any(CODE in line for line in logged)
    assert not _saved(client, "curator.api_key")
    route.mock(side_effect=None, return_value=httpx.Response(200, json={"key": KEY}))
    assert _finish(client).status_code == 200


@respx.mock
def test_an_expired_sign_in_is_dropped_and_its_code_never_sent(client, monkeypatch):
    exchange = respx.post(openrouter.KEYS_URL).respond(200, json={"key": KEY})
    monkeypatch.setattr(openrouter, "PENDING_S", -1)
    _start(client)

    assert _finish(client).json() == {"detail": openrouter.TIMED_OUT}
    assert client.app.state.openrouter_pending is None
    assert not exchange.called


@respx.mock
def test_a_sign_in_is_used_once(client):
    respx.post(openrouter.KEYS_URL).respond(200, json={"key": KEY})
    _start(client)
    assert _finish(client).status_code == 200

    assert _finish(client).json() == {"detail": openrouter.TIMED_OUT}


@pytest.mark.parametrize(
    "body", [{"cod": CODE}, {"code": CODE * 100}, {"code": "   "}], ids=["misnamed", "too long", "blank"]
)
def test_a_badly_formed_paste_is_not_repeated(client, body: dict):
    response = client.post("/api/openrouter/sign-in/finish", json=body)

    assert response.status_code == 422
    assert response.json() == {"detail": "Paste the code OpenRouter shows you."}


@respx.mock
def test_a_second_finish_during_the_exchange_cannot_use_the_same_sign_in(client):
    second: list[str] = []

    def exchange(request) -> httpx.Response:
        with pytest.raises(openrouter.SignInError) as refused:
            openrouter.finish_sign_in(client.app.state, CODE, {})
        second.append(str(refused.value))
        return httpx.Response(200, json={"key": KEY})

    route = respx.post(openrouter.KEYS_URL).mock(side_effect=exchange)
    _start(client)

    assert _finish(client).status_code == 200
    assert second == [openrouter.TIMED_OUT]
    assert route.call_count == 1


@respx.mock
def test_a_key_that_cannot_be_saved_says_to_start_again(client, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError(f"cannot write {KEY}")

    respx.post(openrouter.KEYS_URL).respond(200, json={"key": KEY})
    monkeypatch.setattr(openrouter, "save_settings_in_session", broken)
    _start(client)

    with captured_messages("DEBUG") as logged:
        response = _finish(client)

    assert (response.status_code, response.json()) == (422, {"detail": openrouter.NOT_SAVED})
    assert client.app.state.openrouter_pending is None
    assert not _saved(client, "curator.api_key")
    assert not any(KEY in line for line in logged)
