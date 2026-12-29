"""The one ChatGPT sign-in this server holds: saving it, refreshing it and ending it.

The token set is stored encrypted under ``chatgpt.connection``. A refresh token works once, so everything that
writes the set holds one lock and reads it again inside.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime

import httpx
from loguru import logger
from sqlalchemy.exc import OperationalError

from shortlist.engine.curator.base import PlanError
from shortlist.engine.curator.chatgpt import NO_ANSWER, SIGN_IN_AGAIN
from shortlist.server.services.chatgpt import oauth
from shortlist.server.settings_store import SettingsStore, UnreadableSecret

CONNECTION_KEY = "chatgpt.connection"
CLIENT_KEY = "chatgpt.client"
HOST_KEY = "chatgpt.host_id"
CONSENT_KEY = "chatgpt.consent"
MODEL_KEY = "chatgpt.model"

SIGNED_OUT = "signed_out"
CONNECTED = "connected"
NEEDS_SIGN_IN = "sign_in_again"

_EARLY_S = 300
_KEEP_ALIVE_S = 7 * 24 * 3600
_ENDED = frozenset(
    {
        "invalid_grant",
        "invalid_refresh_token",
        "token_expired",
        "refresh_token_expired",
        "refresh_token_invalidated",
        "refresh_token_reused",
    }
)

_lock = threading.Lock()


def _load(store: SettingsStore) -> dict | None:
    """The saved token set, or None when there is none.

    Raises:
        UnreadableSecret: it was saved with another ``secret.key``.
    """
    raw = store.get(CONNECTION_KEY)
    return json.loads(raw) if raw else None


def connection_status(store: SettingsStore) -> str:
    try:
        saved = _load(store)
    except UnreadableSecret:
        return NEEDS_SIGN_IN
    if saved is None:
        return SIGNED_OUT
    return CONNECTED if saved.get("refresh_token") else NEEDS_SIGN_IN


def _read(state) -> tuple[dict | None, dict]:
    """(token set, client) as they stand, counting a refreshed set that could not be saved yet."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        try:
            saved = _load(store)
        except UnreadableSecret:
            saved = None
        return getattr(state, "chatgpt_unsaved", None) or saved, store.get(CLIENT_KEY) or {}


def _write(state, saved: dict) -> None:
    """Save the token set. While the database is locked it is kept in memory and saved by the next call: the
    refresh token it replaces is already used up, so losing this one would sign the owner out."""
    state.chatgpt_unsaved = saved
    try:
        with state.sessions() as session:
            SettingsStore(session, state.secrets).set(CONNECTION_KEY, json.dumps(saved))
    except OperationalError as e:
        logger.warning("chatgpt: could not save the refreshed sign-in yet ({})", type(e).__name__)
        return
    state.chatgpt_unsaved = None


def _token_set(response: dict, previous: dict) -> dict:
    now = time.time()
    return {
        "access_token": response["access_token"],
        "refresh_token": response["refresh_token"],
        "id_token": response.get("id_token") or previous.get("id_token", ""),
        "expires_at": now + float(response.get("expires_in") or 3600),
        "earliest_refresh_at": _timestamp(response.get("earliest_refresh_at")),
        "saved_at": now,
    }


def _timestamp(value: object) -> float:
    """Unix seconds from a number or an ISO time; 0 when there is none."""
    if isinstance(value, int | float):
        return float(value)
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except ValueError:
        return 0.0


def host_id(state) -> str:
    """This server's id to OpenAI, made once and kept."""
    with _lock, state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        if not (current := store.get(HOST_KEY)):
            current = f"urn:uuid:{uuid.uuid4()}"
            store.set(HOST_KEY, current)
        return current


def start_sign_in(state) -> str:
    """The address the owner opens. It replaces any sign-in already waiting."""
    host = host_id(state)
    saved, client = _read(state)
    with _lock:  # For one try only: if that fails too, the next one registers again.
        issued, state.chatgpt_issued = getattr(state, "chatgpt_issued", ""), ""
    url, pending = oauth.start(
        host_id=host,
        client_id=client.get("client_id", "") or issued,
        id_token=(saved or {}).get("id_token", ""),
        email=client.get("email", ""),
    )
    with _lock:
        state.chatgpt_pending = pending
    return url


def cancel_sign_in(state) -> None:
    """Stop waiting for the address."""
    state.chatgpt_pending = None


def finish_sign_in(state, address: str, *, undecided: bool = False) -> None:
    """Save the sign-in the pasted address completes. ``undecided`` makes scheduled rows wait for the owner's answer.

    Raises:
        oauth.SignInError: with the reason.
    """
    query = oauth.read_callback(address)
    with _lock:
        pending = getattr(state, "chatgpt_pending", None)
        if pending is None:
            raise oauth.SignInError(oauth.SPENT)
        if time.monotonic() > pending.expires_at:
            state.chatgpt_pending = None
            raise oauth.SignInError(oauth.TIMED_OUT)
        if not oauth.same_state(query, pending):
            raise oauth.SignInError(oauth.OTHER_ATTEMPT)
        state.chatgpt_pending = None

        client_id, code = oauth.issued_client_id(query, pending)
        try:
            response, claims = oauth.exchange(client_id, code, pending.verifier, pending.nonce)
        except oauth.CodeRefusedError:
            if not pending.client_id:
                state.chatgpt_issued = client_id
            raise
        saved, previous = _read(state)
        if saved and previous and (previous.get("client_id"), previous.get("subject")) != (client_id, claims["sub"]):
            _drop(client_id, response)
            raise oauth.SignInError(oauth.OTHER_ACCOUNT)
        client = {
            "client_id": client_id,
            "subject": claims["sub"],
            "email": str(claims.get("email") or ""),
        }
        allowed = oauth.PLAN_SCOPE in str(response.get("scope") or "").split()
        complete = bool(response.get("access_token") and response.get("refresh_token"))
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            # The client is kept either way, so the next try signs in to it and registers no second one.
            store.set_in_transaction(CLIENT_KEY, client)
            if previous.get("subject") != claims["sub"]:  # What one account's owner allowed.
                consent = store.get(CONSENT_KEY) or {}
                store.unset_in_transaction(CONSENT_KEY)
                if consent.get("background") or consent.get("undecided"):  # Not a paid API key, without asking.
                    store.set_in_transaction(CONSENT_KEY, {"background": False, "undecided": True})
            if allowed and complete:
                if undecided:
                    store.set_in_transaction(CONSENT_KEY, {"background": False, "undecided": True})
                store.set_in_transaction(CONNECTION_KEY, json.dumps(_token_set(response, {})))
            session.commit()
        state.chatgpt_unsaved, state.chatgpt_issued = None, ""
    if not (allowed and complete):
        _drop(client_id, response)
    if not allowed:
        raise oauth.SignInError(oauth.NOT_ALLOWED)
    if not complete:
        raise oauth.SignInError(oauth.FAILED)
    logger.info("chatgpt: signed in")


def _drop(client_id: str, response: dict) -> None:
    """End a sign-in ChatGPT completed and Shortlist is not keeping, or that account would stay connected."""
    if refresh_token := response.get("refresh_token"):
        oauth.revoke(client_id, refresh_token)


def access_token(state, force: bool = False) -> str:
    """A token to call ChatGPT with, refreshed first when it is close to expiry or ``force``.

    Raises:
        PlanError: nobody is signed in, or a needed refresh failed.
    """
    with _lock:
        saved, client = _read(state)
        if not saved or not saved.get("refresh_token"):
            raise PlanError(SIGN_IN_AGAIN)
        if getattr(state, "chatgpt_unsaved", None):
            _write(state, saved)
        now = time.time()
        expired = now >= saved["expires_at"]
        due = now >= saved["expires_at"] - _EARLY_S and now >= saved.get("earliest_refresh_at", 0)
        if not (force or expired or due):
            return saved["access_token"]
        try:
            return _refresh(state, saved, client)
        except PlanError as error:
            # The token in hand still works, so an early refresh that failed for now does not stop the call.
            if force or expired or str(error) != NO_ANSWER:
                raise
            return saved["access_token"]


def _refresh(state, saved: dict, client: dict) -> str:
    """One refresh, saved before it is returned. The caller holds the lock."""
    try:
        with oauth.http_client() as http:
            response = http.post(
                oauth.TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "client_id": client.get("client_id", ""),
                    "refresh_token": saved["refresh_token"],
                    "resource": oauth.RESOURCE,
                },
            )
        body = response.json()
        if response.status_code == 200:
            granted = body.get("scope")
            if granted is None or oauth.PLAN_SCOPE in str(granted).split():
                fresh = _token_set(body, saved)
                _write(state, fresh)
                return fresh["access_token"]
            _drop(client.get("client_id", ""), body)
            code = "invalid_grant"
        else:
            code = _error_code(body) if response.status_code < 500 else ""
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
        logger.warning("chatgpt: could not refresh the sign-in ({})", type(e).__name__)
        raise PlanError(NO_ANSWER) from None
    if code in _ENDED:
        logger.warning("chatgpt: the sign-in has ended ({})", code)
        _write(state, {"id_token": saved.get("id_token", "")})
        raise PlanError(SIGN_IN_AGAIN)
    logger.warning("chatgpt: could not refresh the sign-in ({})", response.status_code)
    raise PlanError(NO_ANSWER)


def _error_code(body: dict) -> str:
    error = body.get("error", body)
    code = error.get("code") if isinstance(error, dict) else error
    return code if isinstance(code, str) else ""


def keep_signed_in(state) -> None:
    """Refresh a week-old sign-in that scheduled rows rely on, before it lapses at 30 days. Never raises."""
    try:
        saved, _ = _read(state)
        with state.sessions() as session:
            consent = SettingsStore(session, state.secrets).get(CONSENT_KEY) or {}
        relied_on = consent.get("background") and saved and saved.get("refresh_token")
        if relied_on and time.time() - saved.get("saved_at", 0) > _KEEP_ALIVE_S:
            access_token(state, force=True)
    except Exception as e:
        logger.warning("chatgpt: could not keep the sign-in fresh ({})", type(e).__name__)


def sign_out(state) -> bool:
    """End the sign-in here and at ChatGPT; False when ChatGPT did not confirm it.

    The registration goes too, so the next sign-in starts afresh with any account.
    """
    with _lock:
        saved, client = _read(state)
        state.chatgpt_pending, state.chatgpt_issued = None, ""
        with state.sessions() as session:
            # A saved sign-in this secret.key can't read is cleared below but can't be revoked.
            revoked = saved is not None or not SettingsStore(session).has_secret(CONNECTION_KEY)
        if saved and saved.get("refresh_token"):
            revoked = oauth.revoke(client.get("client_id", ""), saved["refresh_token"])
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            for key in (CONNECTION_KEY, CONSENT_KEY, CLIENT_KEY, MODEL_KEY):
                store.unset_in_transaction(key)
            session.commit()
        state.chatgpt_unsaved = None
    return revoked
