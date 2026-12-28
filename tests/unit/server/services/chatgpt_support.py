"""A ChatGPT sign-in for tests: made-up tokens, and OpenAI's signing key held here."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from joserfc import jwt
from joserfc.jwk import RSAKey

from shortlist.server.services.chatgpt import oauth, tokens
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore

CLIENT_ID = "oaiapp_test"
SUBJECT = "subject-one"
KEY = RSAKey.generate_key(2048, parameters={"kid": "test-key"}, private=True)
JWKS = {"keys": [KEY.as_dict(private=False)]}
ACCESS = "access-secret-one"
REFRESH = "refresh-secret-one"


def app_state(sessions, tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(sessions=sessions, secrets=SecretBox(tmp_path), chatgpt_pending=None)


def put(state, key: str, value) -> None:
    with state.sessions() as session:
        SettingsStore(session, state.secrets).set(key, value)


def get(state, key: str):
    with state.sessions() as session:
        return SettingsStore(session, state.secrets).get(key)


def connect(state, *, expires_in: float = 3600, background: bool = False, saved_at: float | None = None) -> None:
    now = time.time()
    token_set = {
        "access_token": ACCESS,
        "refresh_token": REFRESH,
        "id_token": "id-secret-one",
        "expires_at": now + expires_in,
        "earliest_refresh_at": 0,
        "saved_at": now if saved_at is None else saved_at,
    }
    put(state, tokens.CONNECTION_KEY, json.dumps(token_set))
    put(state, tokens.CLIENT_KEY, {"client_id": CLIENT_ID, "subject": SUBJECT, "email": "o@example.com", "used": True})
    put(state, tokens.CONSENT_KEY, {"background": background})


def id_token(nonce: str, **claims) -> str:
    body = {
        "iss": oauth.ISSUER,
        "aud": CLIENT_ID,
        "sub": SUBJECT,
        "exp": int(time.time()) + 600,
        "nonce": nonce,
        "email": "o@example.com",
    } | claims
    return jwt.encode({"alg": "RS256", "kid": "test-key"}, body, KEY)


def token_response(nonce: str, *, scope: str = oauth.SCOPES, **claims) -> dict:
    return {
        "access_token": ACCESS,
        "refresh_token": REFRESH,
        "id_token": id_token(nonce, **claims),
        "token_type": "Bearer",
        "expires_in": 3600,
        "scope": scope,
    }
