"""What is on record about the clips, and putting a Plex write on record."""

from __future__ import annotations

from collections.abc import Callable

from starlette.datastructures import State

from shortlist.engine.models import MediaType
from shortlist.server.db.models import TRAILER_ON_DISK, TrailerFile
from shortlist.server.services.audit import Level, add_audit
from shortlist.server.services.trailers.state import Setup


def on_record(state: State, scope: str, write: Callable[[], object], **details) -> None:
    """Make one Plex write and audit it, also when it fails: Plex may have made the change and its answer been lost.
    A ``write`` that returns False had nothing to change."""
    try:
        changed = write() is not False
    except Exception as e:
        if getattr(e, "sent", True):
            audit(state, scope, level="warning", **details, verified=False, dry_run=False)
        raise
    if changed:
        audit(state, scope, **details, dry_run=False)


def audit(state: State, scope: str, *, level: Level = "info", **details) -> None:
    """Write one audit event in its own transaction."""
    with state.sessions() as session:
        add_audit(session, scope, level, **details)
        session.commit()


def in_place(record: TrailerFile, setup: Setup) -> bool:
    """Whether a clip is in the folder and the library it belongs in now."""
    media = MediaType(record.media)
    return (record.root, record.plex_root, record.section_key) == (
        setup.root(media),
        setup.plex_root(media),
        setup.libraries.get(media),
    )


def on_disk(state: State) -> list[TrailerFile]:
    """The record of every clip that has a file."""
    with state.sessions() as session:
        return session.query(TrailerFile).filter(TrailerFile.state.in_(TRAILER_ON_DISK)).all()
