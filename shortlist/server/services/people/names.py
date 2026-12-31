"""Which name a person goes by: on the owner's screens, on their rows and in their emails.

The orders are written here and nowhere else. ``username`` and ``shortlist`` are what `row.user_name` and
`email.user_name` can say; a name typed in "Name they see" comes before either.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from shortlist.server.db.models import User
from shortlist.server.settings_store import SettingsStore

SHOWN_NAME, NICKNAME, TAUTULLI, USERNAME = "shown_name", "nickname", "tautulli", "username"
#: The column of `User` each source is read from.
_COLUMNS = {SHOWN_NAME: "shown_name", NICKNAME: "nickname", TAUTULLI: "friendly_name", USERNAME: "username"}
#: What the owner's screens call a person (`User.display_name`).
OWNER_ORDER = (NICKNAME, TAUTULLI, USERNAME)
CHOICES = ("username", "shortlist")
ROWS_KEY, EMAILS_KEY = "row.user_name", "email.user_name"


def order_for(choice: str) -> tuple[str, ...]:
    """The order for a place the person can see, under the owner's choice for it."""
    return (SHOWN_NAME, *OWNER_ORDER) if choice == "shortlist" else (SHOWN_NAME, USERNAME)


def first_name(user: User, order: tuple[str, ...]) -> tuple[str, str]:
    """The first filled name in ``order`` and its source. ``user`` is anything with `User`'s name columns."""
    for source in order:
        if name := getattr(user, _COLUMNS[source]):
            return name, source
    return "", USERNAME


def name_for(user: User, choice: str) -> str:
    """What this person is called in a place they can see."""
    return first_name(user, order_for(choice))[0]


def row_choice(session: Session) -> str:
    """The saved ``row.user_name``."""
    return str(SettingsStore(session).get(ROWS_KEY))


def called(user: User, rows: str, emails: str) -> dict[str, dict]:
    """What they are called in each place, under the two saved choices: ``{name, source, order}`` for each."""
    orders = {"screens": OWNER_ORDER, "rows": order_for(rows), "emails": order_for(emails)}
    found = {}
    for place, order in orders.items():
        name, source = first_name(user, order)
        found[place] = {"name": name, "source": source, "order": list(order)}
    return found
