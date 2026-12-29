"""OpenRouter's sign-in: the address to open, the code the owner pastes back, and the key it is traded for.

https://openrouter.ai/docs/use-cases/oauth-pkce

With no ``callback_url`` OpenRouter shows the code on screen, so this works on a server it cannot redirect to.
The key, code and verifier are never logged, returned or put in an error.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx
from loguru import logger

from shortlist.engine.curator.openai_compatible import is_openrouter
from shortlist.server.services.local_effects import apply_local_steps
from shortlist.server.services.settings.mutations import save_settings_in_session
from shortlist.server.services.settings.validation import check_settings_change
from shortlist.server.settings_store import SettingsStore

AUTHORIZE_URL = "https://openrouter.ai/auth"
KEYS_URL = "https://openrouter.ai/api/v1/auth/keys"
API_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "~openai/gpt-luna-latest"
PENDING_S = 600

TIMED_OUT = "The sign-in timed out. Click Start again."
WRONG_CODE = "OpenRouter didn't accept that code. Copy it again, or click Start again."
NO_ANSWER = "OpenRouter didn't answer. Try again in a minute."
NOT_SAVED = "OpenRouter signed you in, but Shortlist couldn't save the key. Click Start again."

_lock = threading.Lock()


class SignInError(Exception):
    """The sign-in did not happen; ``str(error)`` is plain English for the owner."""


@dataclass(frozen=True)
class Pending:
    """One sign-in that has been started. Held in memory only, and used once."""

    verifier: str = field(repr=False)
    expires_at: float


def http_client() -> httpx.Client:
    return httpx.Client(timeout=30, follow_redirects=False)


def start_sign_in(state) -> str:
    """The address the owner opens. It replaces any sign-in already waiting."""
    pending = Pending(verifier=secrets.token_urlsafe(64), expires_at=time.monotonic() + PENDING_S)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(pending.verifier.encode()).digest()).decode().rstrip("=")
    with _lock:
        state.openrouter_pending = pending
    params = {"code_challenge": challenge, "code_challenge_method": "S256", "key_label": "Shortlist"}
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def finish_sign_in(state, code: str, actor: dict) -> None:
    """Trade the pasted code for a key and save OpenRouter as the AI provider.

    A refused code and an unanswered call keep the waiting sign-in, so the owner can paste again.

    Args:
        state: The app state.
        code: What OpenRouter showed the owner.
        actor: Who is signing in, for the audit entry.

    Raises:
        SignInError: with the reason.
    """
    # Taken out while it is used, so a second finish can't use it too.
    with _lock:
        pending = getattr(state, "openrouter_pending", None)
        state.openrouter_pending = None
    if pending is None or time.monotonic() > pending.expires_at:
        raise SignInError(TIMED_OUT)
    try:
        key = _exchange(code, pending.verifier)
    except SignInError:
        with _lock:
            if state.openrouter_pending is None:  # unless Start was clicked meanwhile
                state.openrouter_pending = pending
        raise
    try:
        _save(state, key, actor)
    except Exception as e:
        # Class name only: a database error can quote the values being written.
        logger.warning("openrouter sign-in: the key could not be saved ({})", type(e).__name__)
        raise SignInError(NOT_SAVED) from None
    logger.info("openrouter: signed in")


def _exchange(code: str, verifier: str) -> str:
    try:
        with http_client() as http:
            response = http.post(
                KEYS_URL, json={"code": code, "code_verifier": verifier, "code_challenge_method": "S256"}
            )
        if 400 <= response.status_code < 500 and response.status_code != 429:
            logger.warning("openrouter sign-in: the code was refused ({})", response.status_code)
            raise SignInError(WRONG_CODE)
        if response.status_code != 200:
            logger.warning("openrouter sign-in: no key came back ({})", response.status_code)
            raise SignInError(NO_ANSWER)
        key = response.json().get("key")
    except SignInError:
        raise
    except Exception as e:
        # Class name only: these errors can quote what was sent or answered.
        logger.warning("openrouter sign-in: no usable answer ({})", type(e).__name__)
        raise SignInError(NO_ANSWER) from None
    if not isinstance(key, str) or not key:
        logger.warning("openrouter sign-in: the answer held no key")
        raise SignInError(NO_ANSWER)
    return key


def _save(state, key: str, actor: dict) -> None:
    """Save the provider the way the settings page does."""
    with state.sessions() as session:
        # The change is worked out from what is saved now, so another save must not land in between.
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        store = SettingsStore(session, state.secrets)
        values = {
            "curator.provider": "openai_compatible",
            "curator.openai_base_url": API_BASE_URL,
            "curator.api_key": key,
            "curator.model": DEFAULT_MODEL,
            "curator.agent_model": "",
        }
        # Signing in again keeps the models the owner chose; from any other provider they would not exist here.
        on_openrouter = store.get("curator.provider") == "openai_compatible" and is_openrouter(
            str(store.get("curator.openai_base_url") or "")
        )
        if on_openrouter and store.get("curator.model"):
            del values["curator.model"], values["curator.agent_model"]
        mutation, _ = save_settings_in_session(
            session, state.secrets, check_settings_change(store, values), actor=actor
        )
        session.commit()
    apply_local_steps(state, mutation.steps)
