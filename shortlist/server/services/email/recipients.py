"""Who an email can go to: the people, each one's switch and address. Nothing here writes to Plex or plex.tv.

An address is read from plex.tv when a message is about to go and is never stored, logged, audited or
returned in full.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from loguru import logger
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.plextv import MailContact, PlexTvClient
from shortlist.engine.models import UserType
from shortlist.server.db.models import User
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.services.email import transport
from shortlist.server.services.people import names
from shortlist.server.services.setup.probe import plextv_account

#: How long a page waits for plex.tv, with one try.
_PAGE_TIMEOUT_S = 8.0


@dataclass(frozen=True)
class Person:
    id: int
    account_id: int
    #: What the owner calls them, for the owner's eyes only: it can hold a private note, like "Quinn (Otto's mate)".
    name: str
    #: Their Plex username.
    username: str
    owner: bool
    chosen: bool | None  # None follows `email.audience`, False is never
    restricted: bool
    #: The address the owner typed for them, "" for none. Kept out of `repr`, so it reaches no log.
    typed_address: str = field(default="", repr=False)
    stopped: bool = False  # off because they pressed the link in an email
    #: What an email calls them, under each choice of ``email.user_name``.
    emailed_as: Mapping[str, str] = field(default_factory=dict, repr=False)

    def called(self, choice: str) -> str:
        """What an email calls them, ``choice`` being ``email.user_name``."""
        return self.emailed_as[choice]


def person_of(user: User) -> Person:
    return Person(
        user.id,
        user.plex_account_id,
        user.display_name,
        user.username,
        user.user_type == UserType.OWNER.value,
        user.email_picks,
        bool(user.restriction_profile),
        user.email_address or "",
        user.email_picks is False and user.email_stopped_at is not None,
        {choice: names.name_for(user, choice) for choice in names.CHOICES},
    )


def people(session: Session) -> list[Person]:
    """Everyone enabled, on the server and not paused, whatever their email switch says."""
    users = session.query(User).filter(*BUILT_FOR)
    return [person_of(u) for u in users.order_by(User.id) if not (u.prefs or {}).get("paused")]


def wants_email(audience: str, picks: bool | None) -> bool:
    """Whether "Who gets it" and the person's own switch add up to an email."""
    if picks is False or audience == "nobody":
        return False
    return audience == "everyone" or picks is True


def addresses(state: State, token: str, wanted: list[Person], *, for_page: bool = False) -> dict[int, MailContact]:
    """Each account's address by account id, from plex.tv now, "" where there is none. The owner's comes from their
    own account.

    A typed address replaces the Plex one only for an account plex.tv lists (or the owner): anyone else's age
    limit cannot be read, so they get nothing. A page asks once and gives up in seconds; a send rides out a blip.

    Raises:
        RuntimeError: plex.tv could not be read. The message holds nothing it said.
    """
    try:
        if for_page:
            found = PlexTvClient(token, "", timeout=_PAGE_TIMEOUT_S).mail_contacts(attempts=1)
        else:
            found = PlexTvClient(token, "").mail_contacts()
        for person in wanted:
            if person.owner:
                address = person.typed_address
                if not address:
                    account = plextv_account(token, state.client_id, timeout=_PAGE_TIMEOUT_S if for_page else 15)
                    address = str(account.get("email") or "").strip()
                found[person.account_id] = MailContact(address)
            elif person.typed_address and person.account_id in found:
                found[person.account_id] = replace(found[person.account_id], address=person.typed_address)
    except Exception as e:
        logger.warning("email: plex.tv could not be read for addresses ({})", type(e).__name__)
        raise RuntimeError("Couldn't read email addresses from plex.tv, so nothing was sent.") from None
    # Only an address the owner typed may be several. One from Plex is one address or it is not used.
    typed = {person.account_id for person in wanted if person.typed_address}

    def usable(account: int, address: str) -> bool:
        if account in typed:
            return transport.joined_addresses(address) is not None
        return transport.is_mail_address(address)

    return {
        account: contact if usable(account, contact.address) else replace(contact, address="")
        for account, contact in found.items()
    }


def mask(address: str) -> str:
    """``a***@example.com``: enough to recognise, never the address. Each of several is masked."""
    parts = (part.partition("@") for part in transport.split_addresses(address))
    return ", ".join(f"{local[:1]}***@{domain}" for local, _, domain in parts)
