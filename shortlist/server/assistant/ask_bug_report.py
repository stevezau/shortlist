"""The bug report Ask Shortlist writes for the owner to read, edit and send to GitHub themselves.

It will be public, so names, addresses and keys come out here, whatever the model was told. Nothing is sent from here.
"""

from __future__ import annotations

import json
import re
import string
from collections.abc import Iterable
from dataclasses import asdict, dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.clients.http_retry import redact
from shortlist.server.db.models import User
from shortlist.server.services.redaction import hide_address_domains, known_identifiers, redact_all
from shortlist.server.settings_store import SECRET_KEYS, SettingsStore

TITLE_MAX = 120
TEXT_MAX = 1200
ERROR_MAX = 800
_PERSON = "(person)"
#: A number long enough to be a plex.tv account id.
_ACCOUNT_ID = re.compile(r"(?<!\d)\d{6,}(?!\d)")
#: GitHub hides `<host>` as if it were HTML.
_PLACEHOLDER = re.compile(r"<([a-z][a-z-]*)>")
#: A long word with a letter and a number in it, as a Plex token pasted on its own is.
_KEY = re.compile(r"(?<![\w-])(?=[\w-]*[0-9])(?=[\w-]*[A-Za-z])[\w-]{20,}(?![\w-])")
#: A shorter saved password could be an ordinary word.
_SECRET_MIN = 6
#: What an address or a key is made of.
_WORD = string.ascii_letters + string.digits + "@._%+-"
_NAME_PART_MIN = 3
_NOT_NAMES = frozenset({"the", "and", "for"})


@dataclass(frozen=True)
class BugReport:
    title: str
    what_happened: str
    expected: str
    error: str

    def view(self) -> dict[str, str]:
        return asdict(self)


def _names(session: Session) -> re.Pattern[str] | None:
    """Everyone who was ever on this server by any of their names, and by each part of one."""
    whole: set[str] = set()
    for person in session.scalars(select(User)):
        for name in (person.nickname, person.friendly_name, person.username, person.slug):
            if name and name.strip():
                whole |= {name.strip(), hide_address_domains(name.strip()), name.strip().split("@")[0]}
    # Only with their capital, or "Rose" would take the word out of "the count rose".
    parts = {part for name in whole for part in name.split() if part[0].isupper() and len(part) >= _NAME_PART_MIN}
    parts = {part for part in parts if part.casefold() not in _NOT_NAMES}
    if not whole:
        return None

    def either(names: Iterable[str]) -> str:
        return "|".join(re.escape(name) for name in sorted(filter(None, names), key=len, reverse=True))

    named = rf"(?i:{either(whole)})" + (f"|{either(parts)}|(?i:{either(parts)})(?=['\u2019]s)" if parts else "")
    # An underscore ends a name too: a row's label is `shortlist_<slug>`.
    return re.compile(rf"(?<![^\W_])(?:{named})(?![^\W_])")


def _secrets(session: Session, secrets) -> list[str]:
    """Every password and key saved in Settings, longest first."""
    store = SettingsStore(session, secrets)
    values = {str(store.readable_secret(key) or "") for key in SECRET_KEYS}
    for value in list(values):
        if value.startswith("{"):  # A sign-in is kept as JSON, with its tokens inside.
            try:
                values |= {part for part in json.loads(value).values() if isinstance(part, str)}
            except ValueError:
                continue
    return sorted((value for value in values if len(value) >= _SECRET_MIN), key=len, reverse=True)


def write(session: Session, secrets, *, title: str, what_happened: str, expected: str, error: str) -> BugReport:
    """The report with everything that says whose server it came from taken out, and each part cut to its length."""
    known, names, saved = known_identifiers(session, secrets), _names(session), _secrets(session, secrets)

    def shown(text: str, limit: int) -> str:
        # Cut first: the masking reads every character. Cut again, because a placeholder can be longer.
        text = text.strip()
        if len(text) > limit * 2:
            # Without its last word, which could be half an address or key that nothing recognises.
            text = text[: limit * 2]
            text = text.rstrip(_WORD) or text
        for value in saved:
            text = text.replace(value, "(key)")
        safe = redact(text)
        # Addresses before names: a server can be called after someone, and the rest of its address would stay.
        safe = _KEY.sub("(key)", redact_all(safe, known))
        safe = safe if names is None else names.sub(_PERSON, safe)
        safe = _PLACEHOLDER.sub(r"(\1)", _ACCOUNT_ID.sub("(account)", safe))
        # GitHub tells the person behind every @name that they were mentioned.
        return safe.replace("@", "")[:limit].strip()

    return BugReport(
        title=" ".join(shown(title, TITLE_MAX).split()),
        what_happened=shown(what_happened, TEXT_MAX),
        expected=shown(expected, TEXT_MAX),
        error=shown(error, ERROR_MAX),
    )
