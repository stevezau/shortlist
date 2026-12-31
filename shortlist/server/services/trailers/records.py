"""What is on record about the clips, and putting a Plex write on record."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Literal

from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.models import MediaType
from shortlist.server.db.models import TRAILER_ON_DISK, TrailerFile
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services import jobs
from shortlist.server.services.audit import write_audit
from shortlist.server.services.trailers.state import Key, Setup


def on_record(state: State, scope: str, write: Callable[[], object], **details) -> None:
    """Make one Plex write and audit it, also when it fails: Plex may have made the change and its answer been lost.
    A ``write`` that returns False had nothing to change."""
    try:
        changed = write() is not False
    except Exception as e:
        if getattr(e, "sent", True):
            write_audit(state, scope, "warning", **details, verified=False, dry_run=False)
        raise
    if changed:
        write_audit(state, scope, "info", **details, dry_run=False)


def in_place(record: TrailerFile, setup: Setup) -> bool:
    """Whether a clip is in the folder and the library it belongs in now."""
    media = MediaType(record.media)
    return (record.root, record.plex_root, record.section_key) == (
        setup.root(media),
        setup.plex_root(media),
        setup.libraries.get(media),
    )


def queue_removal(session: Session, titles: Iterable[Key], *, because: Literal["asked", "rejected"]) -> None:
    """Queue taking these titles out of every row, clip and all. The caller commits."""
    listed = session.query(TrailerFile.media, TrailerFile.tmdb_id).filter(TrailerFile.state.in_(TRAILER_ON_DISK))
    with_clip = set(titles) & {(media, tmdb_id) for media, tmdb_id in listed}
    if with_clip and not force_dry_run():
        jobs.enqueue_in_session(session, "trailers.remove", {because: sorted(map(list, with_clip))})


def on_disk(state: State) -> list[TrailerFile]:
    """The record of every clip that has a file."""
    with state.sessions() as session:
        return session.query(TrailerFile).filter(TrailerFile.state.in_(TRAILER_ON_DISK)).all()
