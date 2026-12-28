"""Validated setup completion shared by the owner wizard and assistant plans.

The setup flag gates the owner SPA, so it is never a stand-in for the facts
that make Shortlist usable.  This module keeps those facts in one bounded,
credential-safe projection.  Callers receive booleans and safe guidance only.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.server.catalogs.templates import ROW_INPUT_DEFAULTS
from shortlist.server.db.models import Collection, Setting, User
from shortlist.server.services.setup.linked_server import linked_server
from shortlist.server.settings_store import SettingsStore

#: What to say when the libraries could not be read at all, which is not the same as there being none.
PLEX_READ_FAILED = "Shortlist could not read your Plex libraries. Check that Plex is running, then try again."


class SetupNotReady(ValueError):
    """Setup cannot complete yet; the message says what is missing and is safe to show."""


@dataclass(frozen=True)
class SetupReadiness:
    """Non-secret setup facts required before the wizard can complete."""

    plex_ownership: bool
    metadata: bool
    libraries: bool
    people: bool
    wizard_completion: bool
    #: Plex was asked for its libraries and the read failed, so `libraries` is unknown rather than none.
    plex_read_failed: bool = False

    @property
    def credentials_ready(self) -> bool:
        return self.plex_ownership and self.metadata

    @property
    def discovery_ready(self) -> bool:
        return self.libraries and self.people

    @property
    def ready(self) -> bool:
        return self.credentials_ready and self.discovery_ready and self.wizard_completion

    def fingerprint_data(self) -> dict[str, bool]:
        """Return exactly the durable and bounded readiness projection."""
        return {
            "plex_ownership": self.plex_ownership,
            "metadata": self.metadata,
            "libraries": self.libraries,
            "people": self.people,
            "wizard_completion": self.wizard_completion,
        }


@dataclass(frozen=True)
class LibraryRead:
    """What Plex answered about its libraries, and the saved connection it was asked through."""

    #: The stored `plex.url` and `plex.token`, so a later transaction can tell the server was not changed in between.
    connection: tuple[str, str] = field(repr=False)
    found: bool = False
    failed: bool = False


def _connection(session: Session) -> tuple[str, str]:
    """The Plex address and token as stored (the token still encrypted)."""
    rows = (session.get(Setting, key) for key in ("plex.url", "plex.token"))
    url, token = (str(row.value.get("v") or "") if row else "" for row in rows)
    return url, token


def _linked(session: Session) -> bool:
    server = linked_server(session)
    return bool(server and server.owner_account_id) and SettingsStore(session).has_secret("plex.token")


def read_setup_libraries(session: Session, secrets) -> LibraryRead:
    """Ask Plex whether it has a movie or show library. A network call: never make it under the write lock.

    Its titles, keys and failure details stay inside this service. Ends ``session``'s transaction before calling
    Plex, so its connection is not held for the read: the caller must have nothing staged on it.
    """
    connection = _connection(session)
    if not _linked(session):
        return LibraryRead(connection)
    store = SettingsStore(session, secrets)
    try:
        url, token = str(store.get("plex.url") or ""), str(store.get("plex.token") or "")
        session.commit()
        plex = PlexClient(url, token)
        return LibraryRead(connection, found=bool(plex.sections()))  # movie and show libraries only
    except Exception as e:
        # The class name only: a transport failure's text can contain a tokened URL.
        logger.warning("setup: could not read the Plex libraries ({})", type(e).__name__)
        return LibraryRead(connection, failed=True)


def setup_readiness_in_session(session: Session, secrets, libraries: LibraryRead | None) -> SetupReadiness:
    """Read bounded setup readiness without returning a connection address or secret.

    ``libraries`` is `read_setup_libraries`' answer. A successful read proves the saved server credential still
    reaches at least one movie or show library. One that is missing, or was made through a connection since
    replaced, proves nothing and counts as a failed read.
    """
    server = linked_server(session)
    plex_ownership = bool(server and server.owner_account_id)
    linked = _linked(session)
    current = libraries is not None and libraries.connection == _connection(session)
    saved = SettingsStore(session)
    metadata = saved.has_secret("tmdb.apikey")
    people = session.scalar(select(User.id).where(User.removed_at.is_(None)).limit(1)) is not None
    store = SettingsStore(session, secrets)
    return SetupReadiness(
        plex_ownership=plex_ownership,
        metadata=metadata,
        libraries=linked and current and libraries.found,
        people=people,
        wizard_completion=bool(store.get("setup.completed")),
        plex_read_failed=linked and (not current or libraries.failed),
    )


def require_completion_ready_in_session(session: Session, secrets, libraries: LibraryRead | None) -> SetupReadiness:
    """Return readiness or reject completion without exposing a failed remote detail."""
    readiness = setup_readiness_in_session(session, secrets, libraries)
    if not readiness.plex_ownership:
        raise SetupNotReady("Link an owned Plex server in the setup browser first.")
    if not readiness.metadata:
        raise SetupNotReady("Enter and test the TMDB key in the setup browser first.")
    if readiness.plex_read_failed:
        raise SetupNotReady(PLEX_READ_FAILED)
    if not readiness.libraries:
        raise SetupNotReady("Make at least one movie or show library available to Shortlist first.")
    if not readiness.people:
        raise SetupNotReady("Sync people from Plex before completing setup.")
    return readiness


def rows_without_a_schedule(session: Session) -> list[Collection]:
    """Every row of a new install, while no row has a schedule yet; none once one has."""
    if session.scalar(select(Collection.id).where(Collection.schedule != "").limit(1)) is not None:
        return []
    return list(session.scalars(select(Collection).order_by(Collection.id)))


def complete_setup_in_session(session: Session, secrets, libraries: LibraryRead | None) -> SetupReadiness:
    """Validate the prerequisites, then persist the completion flag and the rows' schedule.

    Setup's rows are created with no schedule, so nothing runs before it is finished, and without one they would
    be built once and never again. The first time setup finishes they all get the schedule every other new row
    starts with. The caller commits, then rebuilds the live schedule.
    """
    readiness = require_completion_ready_in_session(session, secrets, libraries)
    SettingsStore(session, secrets).set_in_transaction("setup.completed", True)
    if not readiness.wizard_completion:
        for row in rows_without_a_schedule(session):
            row.schedule = str(ROW_INPUT_DEFAULTS["schedule"])
            logger.info("setup finished: the row {} now updates on the schedule {}", row.slug, row.schedule)
    return readiness
