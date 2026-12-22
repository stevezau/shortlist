"""The saved single sign-on provider and the one account connected to it."""

from __future__ import annotations

import secrets
from dataclasses import asdict, dataclass

from cryptography.fernet import InvalidToken

from shortlist.server.settings_store import SettingsStore


@dataclass(frozen=True)
class SsoConfig:
    issuer: str
    client_id: str
    client_secret: str


@dataclass(frozen=True)
class SsoConnection:
    """The provider account that may sign in, and the Plex owner who connected it.

    `id` is new for every connect. Sessions carry it, so one that Disconnect ended stays ended when the same account
    is connected again.
    """

    id: str
    owner: int
    issuer: str
    subject: str
    name: str


def read_config(store: SettingsStore) -> SsoConfig | None:
    """The provider, or None until its address, client ID and secret are all saved and readable."""
    config = SsoConfig(store.get("sso.issuer", ""), store.get("sso.client_id", ""), _client_secret(store))
    return config if config.issuer and config.client_id and config.client_secret else None


def has_secret_for(store: SettingsStore, issuer: str) -> bool:
    """Whether the stored secret belongs to this address. A new address must never be sent the old provider's."""
    return store.get("sso.issuer", "") == issuer and bool(_client_secret(store))


def _client_secret(store: SettingsStore) -> str:
    try:
        return store.get("sso.client_secret", "")
    except InvalidToken:  # /config/secret.key was replaced, so the owner has to enter it again
        return ""


def button_name(store: SettingsStore) -> str:
    return store.get("sso.name") or "SSO"


def read_connection(store: SettingsStore, owner: int | None) -> SsoConnection | None:
    """The account `owner` connected. A connection another owner made does not count."""
    saved = store.get("sso.connection")
    return SsoConnection(**saved) if saved and saved["owner"] == owner else None


def connect(store: SettingsStore, *, owner: int, issuer: str, subject: str, name: str) -> None:
    connection = SsoConnection(secrets.token_urlsafe(16), owner, issuer, subject, name)
    store.set_in_transaction("sso.connection", asdict(connection))


def disconnect(store: SettingsStore) -> None:
    store.unset_in_transaction("sso.connection")
