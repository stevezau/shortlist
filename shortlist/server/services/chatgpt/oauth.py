"""OpenAI's sign-in for self-hosted apps: the address to open, the pasted callback, and the token endpoints.

https://developers.openai.com/siwc/token-sharing-open-source/sign-in

The redirect goes to ``127.0.0.1``, which is the owner's own computer and not this server, so nothing listens
and the owner pastes the address back. No address, code or token is ever logged or put in an error.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from joserfc import jwt
from joserfc.jwk import KeySet
from loguru import logger

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
REVOKE_URL = f"{ISSUER}/api/accounts/oauth/revoke"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
REDIRECT_URI = "http://127.0.0.1:47899/auth/callback"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
NEW_CLIENT_ID = "dynamic_agent_client"
PENDING_S = 600

WRONG_ADDRESS = "That isn't the address ChatGPT sent you to. Copy the whole address from your browser."
TIMED_OUT = "The sign-in timed out. Click Start again."
SPENT = "That address can't be used any more. Click Start again."
OTHER_ATTEMPT = "That address is from an earlier sign-in. Click Start again."
DENIED = "You didn't allow Shortlist to sign in, so nothing changed."
FAILED = "ChatGPT didn't complete the sign-in. Click Start again."
OTHER_ACCOUNT = "That is a different ChatGPT account. Sign out of the first one, then try again."
NOT_ALLOWED = "ChatGPT didn't allow Shortlist to use your plan. Allow plan use when you sign in."


class SignInError(Exception):
    """The sign-in did not happen; ``str(error)`` is plain English for the owner."""


class CodeRefusedError(SignInError):
    """ChatGPT did not accept the code. It wants the next try to use the client id it issued in this one."""


@dataclass(frozen=True)
class Pending:
    """One sign-in that has been started. Held in memory only, and used once."""

    state: str
    nonce: str
    verifier: str
    client_id: str
    """The client id ChatGPT issued before, or "" for a first sign-in."""
    expires_at: float


def http_client() -> httpx.Client:
    return httpx.Client(timeout=30, follow_redirects=False)


def start(*, host_id: str, client_id: str, id_token: str, email: str) -> tuple[str, Pending]:
    """The address to open and what to remember about it.

    The address can carry the last ID token, so it must never be logged.
    """
    pending = Pending(
        state=secrets.token_urlsafe(32),
        nonce=secrets.token_urlsafe(32),
        verifier=secrets.token_urlsafe(64),
        client_id=client_id,
        expires_at=time.monotonic() + PENDING_S,
    )
    challenge = base64.urlsafe_b64encode(hashlib.sha256(pending.verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "response_type": "code",
        "client_id": client_id or NEW_CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "resource": RESOURCE,
        "scope": SCOPES,
        "state": pending.state,
        "nonce": pending.nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "ext_agent_host_id": host_id,
    }
    if not client_id:
        params["agent_name_hint"] = "Shortlist"
    else:
        if id_token:
            params["id_token_hint"] = id_token
        if email:
            params["login_hint"] = email
    return f"{AUTHORIZE_URL}?{urlencode(params)}", pending


def read_callback(address: str) -> dict[str, str]:
    """The query of a pasted callback address.

    Raises:
        SignInError: it is not the callback address.
    """
    try:
        parts = urlsplit(address.strip())
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}
    except ValueError:
        raise SignInError(WRONG_ADDRESS) from None
    expected = urlsplit(REDIRECT_URI)
    if (parts.scheme, parts.netloc, parts.path) != (expected.scheme, expected.netloc, expected.path):
        raise SignInError(WRONG_ADDRESS)
    if not query.get("state"):
        raise SignInError(WRONG_ADDRESS)
    return query


def same_state(query: dict[str, str], pending: Pending) -> bool:
    return hmac.compare_digest(query["state"].encode(), pending.state.encode())


def issued_client_id(query: dict[str, str], pending: Pending) -> tuple[str, str]:
    """(client id, code) from a callback whose state matched.

    Raises:
        SignInError: refused, or not a complete answer to this sign-in.
    """
    if "iss" in query and query["iss"] != ISSUER:
        raise SignInError(FAILED)
    if error := query.get("error"):
        raise SignInError(DENIED if error == "access_denied" else FAILED)
    given = query.get("client_id", "")
    if pending.client_id:
        if given and given != pending.client_id:
            raise SignInError(FAILED)
        client_id = pending.client_id
    else:
        if not given or given == NEW_CLIENT_ID:
            raise SignInError(FAILED)
        client_id = given
    if not (code := query.get("code", "")):
        raise SignInError(FAILED)
    return client_id, code


def exchange(client_id: str, code: str, verifier: str, nonce: str) -> tuple[dict, dict]:
    """(token response, verified ID token claims) for a code.

    Raises:
        CodeRefusedError: ChatGPT refused the code.
        SignInError: its answer could not be read, or its ID token does not check out.
    """
    try:
        with http_client() as http:
            response = http.post(
                TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": code,
                    "code_verifier": verifier,
                    "redirect_uri": REDIRECT_URI,
                    "resource": RESOURCE,
                },
            )
            if response.status_code != 200:
                logger.warning("chatgpt sign-in: the code was refused ({} {})", response.status_code, _reason(response))
                raise CodeRefusedError(FAILED)
            tokens = response.json()
            keys = http.get(JWKS_URL)
            keys.raise_for_status()
        return tokens, verify_id_token(tokens["id_token"], keys.json(), client_id=client_id, nonce=nonce)
    except SignInError:
        raise
    except Exception as e:
        # Class name only: these errors can quote the token.
        logger.warning("chatgpt sign-in: the answer could not be checked ({})", type(e).__name__)
        raise SignInError(FAILED) from None


def _reason(response: httpx.Response) -> str:
    """The error code in a refusal, and nothing else from it: the rest is free text."""
    try:
        reason = response.json().get("error")
    except (ValueError, AttributeError):
        return ""
    return reason if isinstance(reason, str) and re.fullmatch(r"[a-z_]{1,60}", reason) else ""


def verify_id_token(id_token: str, jwks: dict, *, client_id: str, nonce: str) -> dict:
    """The claims of an ID token signed by OpenAI for this client and this attempt.

    Raises:
        Exception: the signature, issuer, audience, expiry or nonce is wrong.
    """
    claims = jwt.decode(id_token, KeySet.import_key_set(jwks), algorithms=["RS256"]).claims
    jwt.JWTClaimsRegistry(
        iss={"essential": True, "value": ISSUER},
        aud={"essential": True, "value": client_id},
        exp={"essential": True},
        sub={"essential": True},
        nonce={"essential": True, "value": nonce},
    ).validate(claims)
    return claims


def revoke(client_id: str, refresh_token: str) -> bool:
    """Whether ChatGPT confirmed the sign-in ended."""
    try:
        with http_client() as http:
            response = http.post(
                REVOKE_URL,
                data={"token": refresh_token, "token_type_hint": "refresh_token", "client_id": client_id},
            )
    except httpx.HTTPError as e:
        logger.warning("chatgpt sign-out: not confirmed ({})", type(e).__name__)
        return False
    if response.status_code != 200:
        logger.warning("chatgpt sign-out: not confirmed ({})", response.status_code)
    return response.status_code == 200
