"""Connecting and disconnecting the account the email is sent from.

Nothing is saved until the account has signed in, and no message here holds an address or a password.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.server.services.audit import add_audit
from shortlist.server.services.email import providers, transport
from shortlist.server.settings_store import SettingsStore

#: The Microsoft sign-in: refresh token, address and when it was saved, as JSON. A secret and private.
MICROSOFT_KEY = "email.microsoft"


def connect(
    state: State,
    *,
    provider: str,
    address: str,
    password: str = "",
    server: str = "",
    port: int = 587,
    security: str = "starttls",
    username: str = "",
) -> tuple[bool, str]:
    """Sign in to the mail server, sending nothing, and save the account only if that works.

    Returns:
        Whether it connected, and a plain sentence either way.
    """
    chosen = providers.PROVIDERS.get(provider)
    if chosen is None or chosen.how == "sign_in":
        return False, "Pick your email provider."
    address, server, username = address.strip(), server.strip(), username.strip()
    if not transport.is_mail_address(address):
        return False, "Enter one email address, such as movies@example.com."
    preset = chosen.how == "app_password"
    if preset:
        server, port, security, username = chosen.host, chosen.port, chosen.security, address
        password = providers.clean_app_password(provider, password)
    else:
        if not server or not transport.is_mail_host(server):
            return False, "Enter the mail server's name, without http:// or a port."
        if not 1 <= port <= 65535 or security not in transport.MAIL_SECURITY:
            return False, "Check the port and the encryption."
        if len(username) > 120 or not username.isprintable():
            return False, "The user name must be one line of at most 120 characters."

    # Neither was typed, so a password saved earlier is a guess about a server that may not want one.
    guessed = not password and not username
    if not password:
        password = _kept_password(state, provider, address, (server, port, security))
    if password and not username:
        username = address
    if preset:
        if not password:
            return False, "Paste the app password."
        if problem := providers.password_problem(provider, password):
            return False, problem

    mail_server = transport.MailServer(server, port, security, username, password, refused=chosen.refused)
    try:
        try:
            transport.connect(mail_server).close()
        except transport.NoSignIn:
            if preset or not guessed:
                raise
            username = password = ""
            transport.connect(replace(mail_server, username="", password="")).close()
    except transport.MailError as e:
        return False, str(e)

    values: dict[str, object] = {
        "email.provider": provider,
        "email.from_address": address,
        "email.password": password,
    }
    if preset:
        # No other mail server is left beside this password.
        values |= {"email.server": "", "email.username": ""}
    else:
        values |= {
            "email.server": server,
            "email.port": port,
            "email.security": security,
            "email.username": username,
        }
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        store = SettingsStore(session, state.secrets)
        for key, value in values.items():
            store.set_in_transaction(key, value)
        store.unset_in_transaction(MICROSOFT_KEY)
        add_audit(session, "email.connect", "info", provider=provider)
        session.commit()
    return True, "Connected."


def _kept_password(state: State, provider: str, address: str, destination: tuple[str, int, str]) -> str:
    """The saved password, when a blank field means "as before".

    Only for the same account on the same server: anywhere else must never be sent it.
    """
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        if providers.read_provider(store.get) != provider:
            return ""
        if str(store.get("email.from_address") or "").strip().lower() != address.lower():
            return ""
        if provider == providers.OTHER:
            saved = (
                str(store.get("email.server") or "").strip().lower(),
                int(store.get("email.port")),
                str(store.get("email.security")),
            )
            if saved != (destination[0].lower(), destination[1], destination[2]):
                return ""
        return store.readable_secret("email.password") or ""


def save_microsoft_in_session(session: Session, secrets, *, address: str, refresh_token: str) -> None:
    """Save a finished Microsoft sign-in as the account in use. The caller commits."""
    store = SettingsStore(session, secrets)
    signin = {"refresh_token": refresh_token, "address": address, "saved_at": datetime.now(UTC).isoformat()}
    store.set_in_transaction(MICROSOFT_KEY, json.dumps(signin))
    store.set_in_transaction("email.provider", providers.OUTLOOK)
    store.set_in_transaction("email.from_address", address)
    for key in ("email.password", "email.server", "email.username"):
        store.set_in_transaction(key, "")
    add_audit(session, "email.connect", "info", provider=providers.OUTLOOK)


def disconnect(state: State) -> None:
    """Forget the account and switch every email off."""
    state.microsoft_code = None  # a sign-in still waiting must not connect it again
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        store = SettingsStore(session, state.secrets)
        for key in ("email.enabled", "email.on_request", "email.on_ready"):
            store.set_in_transaction(key, False)
        store.set_in_transaction("email.provider", "")
        store.set_in_transaction("email.password", "")
        # A server left behind would read as a connected "other" account.
        store.set_in_transaction("email.server", "")
        store.unset_in_transaction(MICROSOFT_KEY)
        add_audit(session, "email.disconnect", "info")
        session.commit()
