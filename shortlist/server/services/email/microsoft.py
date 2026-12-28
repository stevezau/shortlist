"""Outlook's Microsoft sign-in: a code the owner types at Microsoft, and the tokens that sign in to its mail server.

Mail goes over SMTP. Graph's `sendMail` accepts mail from a personal account and then bounces it as spam
(550 5.7.501). No token is ever logged or put in an exception, and Microsoft's own words are never passed on.
"""

from __future__ import annotations

import base64
import json
import threading
from dataclasses import dataclass, field
from time import monotonic

import httpx
from loguru import logger
from sqlalchemy import text
from starlette.datastructures import State

from shortlist.server.services.email import account, providers, transport
from shortlist.server.settings_store import SettingsStore

#: The app registration's public id, not a secret: the code sign-in has no client secret. Outlook is not offered
#: while this is empty.
CLIENT_ID = ""
AUTHORITY = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
PERMISSIONS = "offline_access openid email https://outlook.office.com/SMTP.Send"
TIMEOUT_S = 30.0

SIGNED_OUT = "Microsoft signed Shortlist out. Connect Outlook again in Settings, Requests from people."
_UNREACHABLE = "Couldn't reach Microsoft to sign in."
_REFUSED = "Outlook's mail server refused the sign-in. Start the Microsoft sign-in again."
_NO_ADDRESS = "Microsoft didn't say which address this is. Try again."
_POLL_FAILURES = {
    "expired_token": "The code expired. Start the Microsoft sign-in again.",
    "authorization_declined": "The sign-in was declined.",
    "bad_verification_code": "Microsoft didn't recognise the code. Start the sign-in again.",
}
_START_AGAIN = "Start the Microsoft sign-in again."

_check_lock = threading.Lock()


class SignInError(RuntimeError):
    """A plain sentence about why the sign-in could not start."""


@dataclass
class _Pending:
    """One sign-in waiting for the owner to type the code. Held in memory only."""

    device_code: str = field(repr=False)
    expires_at: float
    interval: float
    next_poll: float


def _post(url: str, **kwargs) -> httpx.Response:
    return httpx.post(url, timeout=TIMEOUT_S, follow_redirects=False, **kwargs)


def _body(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def start(state: State) -> dict:
    """Ask Microsoft for a code. Replaces any sign-in already waiting.

    Returns:
        ``{user_code, verification_uri, expires_in}``. The device code stays here.

    Raises:
        SignInError: Microsoft could not be asked.
    """
    try:
        response = _post(f"{AUTHORITY}/devicecode", data={"client_id": CLIENT_ID, "scope": PERMISSIONS})
        body = _body(response)
        if response.status_code != 200:
            raise ValueError(response.status_code)
        answer = {
            "user_code": str(body["user_code"]),
            "verification_uri": str(body["verification_uri"]),
            "expires_in": int(body["expires_in"]),
        }
        device_code, interval = str(body["device_code"]), float(body.get("interval") or 5)
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
        logger.warning("email: the Microsoft sign-in could not start ({})", type(e).__name__)
        raise SignInError("Couldn't start the Microsoft sign-in. Try again shortly.") from None
    now = monotonic()
    state.microsoft_code = _Pending(device_code, now + answer["expires_in"], interval, now + interval)
    return answer


def check(state: State) -> tuple[str, str]:
    """Whether the owner has finished signing in.

    Returns:
        ``waiting``, ``connected`` or ``failed``, and a sentence.
    """
    with _check_lock:
        pending: _Pending | None = getattr(state, "microsoft_code", None)
        if pending is None:
            return "failed", _START_AGAIN
        now = monotonic()
        if now >= pending.expires_at:
            state.microsoft_code = None
            return "failed", _POLL_FAILURES["expired_token"]
        if now < pending.next_poll:
            return "waiting", "Waiting for you to sign in."
        status, message = _poll(state, pending)
        if status == "waiting":
            pending.next_poll = monotonic() + pending.interval
        elif state.microsoft_code is pending:
            state.microsoft_code = None
        return status, message


def _poll(state: State, pending: _Pending) -> tuple[str, str]:
    waiting = "waiting", "Waiting for you to sign in."
    try:
        response = _post(
            f"{AUTHORITY}/token",
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": CLIENT_ID,
                "device_code": pending.device_code,
            },
        )
    except httpx.HTTPError as e:
        logger.warning("email: Microsoft could not be asked about the sign-in ({})", type(e).__name__)
        return waiting
    if response.status_code >= 500 or response.status_code == 429:
        return waiting
    body = _body(response)
    if response.status_code != 200:
        error = str(body.get("error") or "")
        if error == "slow_down":
            pending.interval += 5
            return waiting
        if error == "authorization_pending":
            return waiting
        logger.warning("email: the Microsoft sign-in failed ({})", response.status_code)
        return "failed", _POLL_FAILURES.get(error, "Microsoft refused the sign-in. Start it again.")
    access, refresh = body.get("access_token"), body.get("refresh_token")
    if not access or not refresh:
        logger.warning("email: the Microsoft sign-in came back without its tokens")
        return "failed", "Microsoft refused the sign-in. Start it again."
    address = _address(str(body.get("id_token") or ""))
    if not address:
        return "failed", _NO_ADDRESS
    try:
        _sign_in(address, str(access), refused=_REFUSED).close()
    except transport.MailError as e:
        return "failed", str(e)
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        if state.microsoft_code is not pending:  # disconnected or restarted while Microsoft was answering
            return "failed", _START_AGAIN
        account.save_microsoft_in_session(session, state.secrets, address=address, refresh_token=str(refresh))
        session.commit()
    return "connected", "Connected."


def _address(id_token: str) -> str:
    """The address an id_token names, or "". No signature check: it came straight from Microsoft over TLS."""
    try:
        payload = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        values = (claims.get("email"), claims.get("preferred_username"))
    except (IndexError, ValueError, AttributeError):
        return ""
    return next((v for v in values if isinstance(v, str) and transport.is_mail_address(v)), "")


def _sign_in(address: str, access_token: str, *, refused: str) -> transport.Connection:
    outlook = providers.PROVIDERS[providers.OUTLOOK]
    server = transport.MailServer(
        outlook.host, outlook.port, outlook.security, address, refused=refused, access_token=access_token
    )
    return transport.connect(server)


def connect(state: State) -> transport.Connection:
    """Sign in to Outlook's mail server with a fresh access token from the saved sign-in.

    Microsoft may answer with a new refresh token, which is saved before anything is sent.

    Raises:
        ServerUnreachable: with a sentence the owner can act on.
    """
    with state.sessions() as session:
        signin = _signin(SettingsStore(session, state.secrets))
    if signin is None:
        raise transport.ServerUnreachable(SIGNED_OUT)
    try:
        response = _post(
            f"{AUTHORITY}/token",
            data={
                "grant_type": "refresh_token",
                "client_id": CLIENT_ID,
                "refresh_token": signin["refresh_token"],
                "scope": PERMISSIONS,
            },
        )
    except httpx.HTTPError as e:
        logger.warning("email: Microsoft could not be reached ({})", type(e).__name__)
        raise transport.ServerUnreachable(_UNREACHABLE) from None
    body = _body(response)
    status = response.status_code
    access = body.get("access_token")
    if status != 200 or not access:
        logger.warning("email: Microsoft gave no access token ({})", status)
        if status == 401 or body.get("error") == "invalid_grant":
            raise transport.ServerUnreachable(SIGNED_OUT)
        if status == 429 or status >= 500:
            raise transport.ServerUnreachable(_UNREACHABLE)
        raise transport.ServerUnreachable(
            "Microsoft refused the sign-in. Connect Outlook again in Settings, Requests from people."
        )
    if body.get("refresh_token"):
        _save_refresh_token(state, signin, str(body["refresh_token"]))
    return _sign_in(signin["address"], str(access), refused=SIGNED_OUT)


def _signin(store: SettingsStore) -> dict | None:
    saved = store.readable_secret(account.MICROSOFT_KEY)
    return json.loads(saved) if saved else None


def _save_refresh_token(state: State, used: dict, refresh_token: str) -> None:
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        store = SettingsStore(session, state.secrets)
        current = _signin(store)
        # Never bring back a sign-in disconnected or replaced while Microsoft was answering.
        if current is None or current["saved_at"] != used["saved_at"]:
            return
        store.set_in_transaction(account.MICROSOFT_KEY, json.dumps({**current, "refresh_token": refresh_token}))
        session.commit()
