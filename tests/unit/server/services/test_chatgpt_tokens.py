"""Refreshing: one request for a rotating token, and what a failure keeps."""

from __future__ import annotations

import json
import threading
import time
from urllib.parse import parse_qs

import httpx
import pytest
import respx
from sqlalchemy.exc import OperationalError

from shortlist.engine.curator.base import PlanError
from shortlist.engine.curator.chatgpt import SIGN_IN_AGAIN
from shortlist.server.services.chatgpt import oauth, tokens
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services import chatgpt_support as support

FRESH = {"access_token": "access-two", "refresh_token": "refresh-two", "expires_in": 3600}


@pytest.fixture
def state(threaded_sessions, tmp_path):
    return support.app_state(threaded_sessions, tmp_path)


def _saved(state) -> dict:
    return json.loads(support.get(state, tokens.CONNECTION_KEY))


@respx.mock
def test_two_threads_make_one_refresh(state):
    support.connect(state, expires_in=30)

    def slow(_request):
        time.sleep(0.05)
        return httpx.Response(200, json=FRESH)

    refresh = respx.post(oauth.TOKEN_URL).mock(side_effect=slow)
    got: list[str] = []
    threads = [threading.Thread(target=lambda: got.append(tokens.access_token(state))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert refresh.call_count == 1
    assert got == ["access-two", "access-two"]
    assert _saved(state)["refresh_token"] == "refresh-two"
    assert _saved(state)["id_token"] == "id-secret-one"


@pytest.mark.parametrize(
    "body",
    [{"error": "invalid_grant"}, {"error": {"code": "refresh_token_reused"}}],
)
@respx.mock
def test_an_ended_sign_in_drops_the_tokens_and_keeps_the_id_token(state, body):
    support.connect(state, expires_in=30)
    respx.post(oauth.TOKEN_URL).respond(400, json=body)

    with pytest.raises(PlanError):
        tokens.access_token(state)

    assert _saved(state) == {"id_token": "id-secret-one"}
    with state.sessions() as session:
        assert tokens.connection_status(SettingsStore(session, state.secrets)) == tokens.NEEDS_SIGN_IN


@respx.mock
def test_a_503_keeps_everything(state):
    support.connect(state, expires_in=-1)
    respx.post(oauth.TOKEN_URL).respond(503, json={"error": "invalid_grant"})

    with pytest.raises(PlanError):
        tokens.access_token(state)

    assert _saved(state)["refresh_token"] == support.REFRESH


@respx.mock
def test_a_token_with_time_left_is_not_refreshed(state):
    support.connect(state)

    assert tokens.access_token(state) == support.ACCESS
    assert not respx.calls


@pytest.mark.parametrize(("background", "age_days", "calls"), [(True, 8, 1), (True, 1, 0), (False, 8, 0)])
@respx.mock
def test_keep_signed_in_refreshes_a_week_old_sign_in_scheduled_rows_rely_on(state, background, age_days, calls):
    support.connect(state, background=background, saved_at=time.time() - age_days * 86400)
    refresh = respx.post(oauth.TOKEN_URL).respond(200, json=FRESH)

    tokens.keep_signed_in(state)

    assert refresh.call_count == calls


@respx.mock
def test_a_refresh_the_locked_database_cannot_save_is_kept_and_saved_later(state, monkeypatch):
    """ChatGPT takes each refresh token once, so a lost answer would sign the owner out."""
    support.connect(state, expires_in=30)
    refresh = respx.post(oauth.TOKEN_URL).respond(200, json=FRESH)
    save = SettingsStore.set

    def locked(*_args):
        raise OperationalError("UPDATE settings", {}, Exception("database is locked"))

    monkeypatch.setattr(SettingsStore, "set", locked)
    assert tokens.access_token(state) == "access-two"
    monkeypatch.setattr(SettingsStore, "set", save)
    assert _saved(state)["refresh_token"] == support.REFRESH

    assert tokens.access_token(state) == "access-two"

    assert _saved(state)["refresh_token"] == "refresh-two"
    assert refresh.call_count == 1


@pytest.mark.parametrize("revoked", [200, 500, httpx.ConnectError("down")])
@respx.mock
def test_a_refresh_without_the_plan_revokes_the_new_tokens(state, revoked):
    support.connect(state, expires_in=30)
    respx.post(oauth.TOKEN_URL).respond(200, json={**FRESH, "scope": "openid"})
    revoke = respx.post(oauth.REVOKE_URL)
    if isinstance(revoked, int):
        revoke.respond(revoked)
    else:
        revoke.mock(side_effect=revoked)

    with pytest.raises(PlanError) as refused:
        tokens.access_token(state)

    assert str(refused.value) == SIGN_IN_AGAIN
    assert parse_qs(revoke.calls.last.request.content.decode())["token"] == ["refresh-two"]
    assert _saved(state) == {"id_token": "id-secret-one"}
