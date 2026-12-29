"""The bug report Ask Shortlist writes for the owner to read, edit and send to GitHub themselves.

It will be public, so names, addresses and keys come out here, whatever the model was told. Nothing is sent from here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.clients.http_retry import redact
from shortlist.server.db.models import User
from shortlist.server.services.redaction import hide_address_domains, known_identifiers, redact_all

TITLE_MAX = 120
TEXT_MAX = 1200
ERROR_MAX = 800
_PERSON = "(person)"
#: A number long enough to be a plex.tv account id.
_ACCOUNT_ID = re.compile(r"(?<!\d)\d{6,}(?!\d)")
#: GitHub hides `<host>` as if it were HTML.
_PLACEHOLDER = re.compile(r"<([a-z][a-z-]*)>")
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
        for name in (person.nickname, person.friendly_name, person.username):
            if name and name.strip():
                whole |= {name.strip(), hide_address_domains(name.strip()), name.strip().split("@")[0]}
    # Only with their capital, or "Rose" would take the word out of "the count rose".
    parts = {part for name in whole for part in name.split() if part[0].isupper() and len(part) >= _NAME_PART_MIN}
    parts = {part for part in parts if part.casefold() not in _NOT_NAMES}
    if not whole:
        return None

    def either(names: Iterable[str]) -> str:
        return "|".join(re.escape(name) for name in sorted(filter(None, names), key=len, reverse=True))

    named = rf"(?i:{either(whole)})" + (f"|{either(parts)}" if parts else "")
    return re.compile(rf"(?<!\w)(?:{named})(?!\w)")


def write(session: Session, secrets, *, title: str, what_happened: str, expected: str, error: str) -> BugReport:
    """The report with everything that says whose server it came from taken out, and each part cut to its length."""
    known, names = known_identifiers(session, secrets), _names(session)

    def shown(text: str, limit: int) -> str:
        # Cut first: the masking reads every character. Cut again, because a placeholder can be longer.
        safe = redact(text.strip()[: limit * 2])
        # Addresses before names: a server can be called after someone, and the rest of its address would stay.
        safe = redact_all(safe, known)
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
