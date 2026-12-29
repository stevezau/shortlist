"""Signing in: what is refused, and that no token or pasted address reaches a log or an error."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import respx

from shortlist.server.db.models import Setting
from shortlist.server.services.chatgpt import oauth, tokens
from tests.log_support import captured_messages
from tests.unit.server.services import chatgpt_support as support

CODE = "code-secret-one"


@pytest.fixture
def state(sessions, tmp_path):
    return support.app_state(sessions, tmp_path)


def _start(state) -> dict[str, str]:
    url = tokens.start_sign_in(state)
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


def _address(query: dict[str, str], **changes) -> str:
    fields = {"code": CODE, "state": query["state"], "client_id": support.CLIENT_ID} | changes
    return f"{oauth.REDIRECT_URI}?{httpx.QueryParams(fields)}"


def _openai(response: dict) -> None:
    respx.post(oauth.TOKEN_URL).respond(200, json=response)
    respx.get(oauth.JWKS_URL).respond(200, json=support.JWKS)


def test_first_sign_in_registers_and_a_later_one_reuses_the_client(state):
    first = _start(state)

    assert first["client_id"] == "dynamic_agent_client"
    assert first["agent_name_hint"] == "Shortlist"
    assert first["ext_agent_host_id"].startswith("urn:uuid:")
    assert first["code_challenge_method"] == "S256"

    with respx.mock:
        _openai(support.token_response(first["nonce"]))
        tokens.finish_sign_in(state, _address(first))
    second = _start(state)

    assert second["client_id"] == support.CLIENT_ID
    assert "agent_name_hint" not in second
    assert second["login_hint"] == "o@example.com"
    assert second["ext_agent_host_id"] == first["ext_agent_host_id"]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"state": "another"}, oauth.OTHER_ATTEMPT),
        ({"client_id": "dynamic_agent_client"}, oauth.FAILED),
        ({"iss": "https://example.com"}, oauth.FAILED),
    ],
)
def test_a_callback_that_is_not_ours_is_refused(state, changes, reason):
    query = _start(state)

    with pytest.raises(oauth.SignInError) as refused:
        tokens.finish_sign_in(state, _address(query, **changes))

    assert str(refused.value) == reason


@pytest.mark.parametrize(
    "address",
    [
        "https://127.0.0.1:47899/auth/callback?state=s",
        "http://localhost:47899/auth/callback?state=s",
        "http://127.0.0.1:47899/callback?state=s",
        "not an address",
    ],
)
def test_only_the_callback_address_is_read(address):
    with pytest.raises(oauth.SignInError, match="isn't the address"):
        oauth.read_callback(address)


@pytest.mark.parametrize(
    "claims",
    [{"nonce": "another"}, {"aud": "oaiapp_other"}, {"iss": "https://example.com"}, {"exp": 1}],
)
@respx.mock
def test_an_id_token_that_does_not_check_out_saves_nothing(state, claims):
    query = _start(state)
    nonce = claims.pop("nonce", query["nonce"])
    _openai(support.token_response(nonce, **claims))

    with pytest.raises(oauth.SignInError):
        tokens.finish_sign_in(state, _address(query))

    assert not support.get(state, tokens.CONNECTION_KEY)


@respx.mock
def test_without_the_plan_scope_no_tokens_are_kept(state):
    query = _start(state)
    _openai(support.token_response(query["nonce"], scope="openid profile email"))
    revoke = respx.post(oauth.REVOKE_URL).respond(200)

    with pytest.raises(oauth.SignInError) as refused:
        tokens.finish_sign_in(state, _address(query))

    assert str(refused.value) == oauth.NOT_ALLOWED
    assert not support.get(state, tokens.CONNECTION_KEY)
    assert revoke.call_count == 1


@respx.mock
def test_another_account_is_refused_until_this_one_is_forgotten(state):
    support.connect(state)
    query = _start(state)
    _openai(support.token_response(query["nonce"], sub="subject-two") | {"refresh_token": "refresh-other"})
    revoke = respx.post(oauth.REVOKE_URL).respond(200)

    with pytest.raises(oauth.SignInError) as refused:
        tokens.finish_sign_in(state, _address(query))

    assert str(refused.value) == oauth.OTHER_ACCOUNT
    # Only the account Shortlist is not keeping is disconnected.
    assert [parse_qs(call.request.content.decode())["token"] for call in revoke.calls] == [["refresh-other"]]


@respx.mock
def test_an_address_works_once(state):
    query = _start(state)
    _openai(support.token_response(query["nonce"]))
    tokens.finish_sign_in(state, _address(query))

    with pytest.raises(oauth.SignInError) as refused:
        tokens.finish_sign_in(state, _address(query))

    assert str(refused.value) == oauth.SPENT


@respx.mock
def test_after_a_refused_code_one_try_uses_the_client_id_just_issued(state):
    respx.post(oauth.TOKEN_URL).respond(400, json={"error": "invalid_grant", "error_description": "secret detail"})
    first = _start(state)
    with captured_messages("WARNING") as messages, pytest.raises(oauth.SignInError) as refused:
        tokens.finish_sign_in(state, _address(first))
    assert str(refused.value) == oauth.FAILED
    assert "400 invalid_grant" in " ".join(messages)
    assert "secret detail" not in " ".join(messages)

    # Pressing the button again says what to do, not that ten minutes went by.
    with pytest.raises(oauth.SignInError, match="can't be used any more"):
        tokens.finish_sign_in(state, _address(first))

    second = _start(state)
    assert second["client_id"] == support.CLIENT_ID
    with pytest.raises(oauth.SignInError):
        tokens.finish_sign_in(state, _address(second))

    assert _start(state)["client_id"] == "dynamic_agent_client"


@respx.mock
def test_signing_out_forgets_the_client_id_a_refused_code_issued(state):
    respx.post(oauth.TOKEN_URL).respond(400, json={"error": "invalid_grant"})
    with pytest.raises(oauth.SignInError):
        tokens.finish_sign_in(state, _address(_start(state)))

    tokens.sign_out(state)

    assert _start(state)["client_id"] == "dynamic_agent_client"


@respx.mock
def test_a_sign_in_with_the_client_id_just_issued_is_saved(state):
    respx.post(oauth.TOKEN_URL).respond(400, json={"error": "invalid_grant"})
    with pytest.raises(oauth.SignInError):
        tokens.finish_sign_in(state, _address(_start(state)))
    query = _start(state)
    _openai(support.token_response(query["nonce"]))

    tokens.finish_sign_in(state, f"{oauth.REDIRECT_URI}?{httpx.QueryParams({'code': CODE, 'state': query['state']})}")

    assert support.get(state, tokens.CLIENT_KEY)["client_id"] == support.CLIENT_ID
    assert support.get(state, tokens.CONNECTION_KEY)


@respx.mock
def test_nothing_secret_is_logged_or_stored_in_the_clear(state):
    with captured_messages("DEBUG") as messages:
        query = _start(state)
        response = support.token_response(query["nonce"])
        _openai(response)
        tokens.finish_sign_in(state, _address(query))
        respx.post(oauth.REVOKE_URL).respond(500)
        assert tokens.sign_out(state) is False

    logged = " ".join(messages)
    for secret in (CODE, support.ACCESS, support.REFRESH, response["id_token"], query["state"]):
        assert secret not in logged


def test_the_token_set_is_encrypted_at_rest(state):
    support.connect(state)

    with state.sessions() as session:
        stored = session.get(Setting, tokens.CONNECTION_KEY).value

    assert support.ACCESS not in str(stored)
    assert support.REFRESH not in str(stored)
    saved = json.loads(state.secrets.decrypt(stored["v"]))
    assert (saved["access_token"], saved["refresh_token"]) == (support.ACCESS, support.REFRESH)


@respx.mock
def test_sign_out_revokes_and_forgets_the_registration(state):
    support.connect(state, background=True)
    support.put(state, tokens.MODEL_KEY, "gpt-made-up")
    revoke = respx.post(oauth.REVOKE_URL).respond(200)

    assert tokens.sign_out(state) is True

    assert parse_qs(revoke.calls[0].request.content.decode())["token"] == [support.REFRESH]
    for key in (tokens.CONNECTION_KEY, tokens.CONSENT_KEY, tokens.CLIENT_KEY, tokens.MODEL_KEY):
        assert not support.get(state, key)
    assert _start(state)["client_id"] == "dynamic_agent_client"


@respx.mock
def test_any_account_may_sign_in_once_the_first_is_signed_out(state):
    support.connect(state)
    respx.post(oauth.REVOKE_URL).respond(200)
    tokens.sign_out(state)
    query = _start(state)
    _openai(support.token_response(query["nonce"], sub="subject-two"))

    tokens.finish_sign_in(state, _address(query))

    assert support.get(state, tokens.CLIENT_KEY)["subject"] == "subject-two"


@pytest.mark.parametrize(("subject", "kept"), [(support.SUBJECT, True), ("subject-two", False)])
@respx.mock
def test_the_consent_is_kept_only_for_the_account_that_gave_it(state, subject, kept):
    support.connect(state, background=True)
    support.put(state, tokens.CONNECTION_KEY, "")  # No sign-in saved, so another account may sign in.
    query = _start(state)
    _openai(support.token_response(query["nonce"], sub=subject))

    tokens.finish_sign_in(state, _address(query))

    consent = support.get(state, tokens.CONSENT_KEY)
    # Another account's owner is asked, and until they answer no API key is used in its place.
    assert (consent["background"], consent.get("undecided", False)) == ((True, False) if kept else (False, True))
