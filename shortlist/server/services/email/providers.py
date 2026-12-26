"""The email providers the owner can pick, and what each one needs."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from types import MappingProxyType

OUTLOOK = "outlook"
OTHER = "other"


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    how: str  # app_password | sign_in | manual
    host: str = ""
    port: int = 0
    security: str = ""
    password_url: str | None = None
    #: The domains whose addresses belong to it, as one regular expression.
    domains: str = ""

    @property
    def refused(self) -> str:
        """What to say when the mail server refuses the sign-in."""
        if self.how == "app_password":
            return f"{self.name} refused the app password. Make a new one and paste it again."
        return "The mail server refused the user name or password."


PROVIDERS = MappingProxyType(
    {
        p.id: p
        for p in (
            Provider(
                "gmail",
                "Gmail",
                "app_password",
                "smtp.gmail.com",
                465,
                "tls",
                "https://myaccount.google.com/apppasswords",
                r"gmail\.com|googlemail\.com",
            ),
            Provider(
                OUTLOOK,
                "Outlook or Hotmail",
                "sign_in",
                "smtp-mail.outlook.com",
                587,
                "starttls",
                domains=r"(outlook|hotmail|live|msn)\.(com|co\.[a-z]{2}|com\.[a-z]{2}|[a-z]{2})",
            ),
            Provider(
                "yahoo",
                "Yahoo",
                "app_password",
                "smtp.mail.yahoo.com",
                465,
                "tls",
                "https://login.yahoo.com/account/security",
                r"yahoo\.(com|co\.[a-z]{2}|com\.[a-z]{2}|[a-z]{2})|ymail\.com|rocketmail\.com",
            ),
            Provider(
                "icloud",
                "iCloud",
                "app_password",
                "smtp.mail.me.com",
                587,
                "starttls",
                "https://account.apple.com",
                r"icloud\.com|me\.com|mac\.com",
            ),
            Provider(
                "aol",
                "AOL",
                "app_password",
                "smtp.aol.com",
                465,
                "tls",
                "https://login.aol.com/account/security",
                r"aol\.(com|co\.uk|[a-z]{2})|aim\.com",
            ),
            Provider(OTHER, "Other", "manual"),
        )
    }
)

#: Providers connected with an app password: their server comes from this table, whatever server is saved.
PRESETS = frozenset(p.id for p in PROVIDERS.values() if p.how == "app_password")

_GMAIL_APP_PASSWORD = re.compile(r"[A-Za-z]{16}")
GMAIL_PASSWORD_HINT = (
    "That looks like your normal password. Gmail needs an app password: 16 letters, made on its App passwords page."
)


def read_provider(get: Callable[[str], object]) -> str:
    """The provider in use. A server typed before providers existed reads as "other"; "" is nothing set up."""
    saved = str(get("email.provider") or "")
    if saved:
        return saved
    return OTHER if str(get("email.server") or "").strip() else ""


def by_domain(domain: str) -> Provider | None:
    """The provider an address at ``domain`` belongs to."""
    return next((p for p in PROVIDERS.values() if p.domains and re.fullmatch(p.domains, domain)), None)


def clean_app_password(provider: str, password: str) -> str:
    """An app password without the gaps a copy brings: Gmail shows it as ``abcd efgh ijkl mnop``.

    Apple's hyphens are part of its password, so iCloud keeps them.
    """
    gaps = r"[\s\u200b\ufeff]" if provider == "icloud" else r"[\s\u200b\ufeff\u00ad\u2010-\u2015\u2212-]"
    return re.sub(gaps, "", password)


def password_problem(provider: str, password: str) -> str | None:
    """Why this cleaned password cannot be an app password, before anything is connected to."""
    if provider == "gmail" and not _GMAIL_APP_PASSWORD.fullmatch(password):
        return GMAIL_PASSWORD_HINT
    return None
