"""Taking stand-in clips away: the ones nobody needs, the ones in a folder no longer used, and all of them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from loguru import logger
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType
from shortlist.server.db.models import TRAILER_ON_DISK, TrailerFile
from shortlist.server.services.audit import add_audit
from shortlist.server.services.trailers import files
from shortlist.server.services.trailers.check import Folders, folders_of
from shortlist.server.services.trailers.state import Key, Outcome
from shortlist.server.settings_store import SettingsStore

#: How long a clip nobody holds is kept, and a title stays in a row after it was first offered.
KEEP_FOR = timedelta(days=14)


def made_in(record: TrailerFile, folders: Folders) -> bool:
    return (record.root, record.plex_root) == (folders.local, folders.plex)


def _on_file(state: State) -> tuple[dict[MediaType, Folders], list[TrailerFile]]:
    """The folder settings, and every clip recorded as being on disk."""
    with state.sessions() as session:
        folders = folders_of(SettingsStore(session, state.secrets))
        return folders, session.query(TrailerFile).filter(TrailerFile.state.in_(TRAILER_ON_DISK)).all()


def leave_old_folders(state: State, ctx: EngineContext, outcome: Outcome) -> None:
    """Take away the clips made in a folder the settings no longer name. Each is made again where it belongs."""
    folders, records = _on_file(state)
    for record in records:
        media = MediaType(record.media)
        named = folders[media]
        if made_in(record, named):
            continue
        if record.plex_root == named.plex and files.holds_clip(named.local, media, record.folder):
            # The same folder, mounted into Shortlist at another path.
            if not outcome.dry_run:
                with state.sessions() as session:
                    session.get(TrailerFile, record.id).root = named.local
                    session.commit()
            continue
        _take_away(state, ctx, record, outcome)


def remove_idle(
    state: State,
    ctx: EngineContext,
    wanted: dict[Key, tuple[str, int | None]],
    owned: set[Key],
    outcome: Outcome,
) -> None:
    """Delete clips nobody holds: after 14 days, or the next day once the real title is in a library.

    A title leaves a person's row first (`choose`); the file goes on a later pass, after a build.
    """
    folders, records = _on_file(state)
    now = datetime.now(UTC)
    for record in records:
        key = (record.media, record.tmdb_id)
        due = now - record.last_used_at >= (timedelta(hours=20) if key in owned else KEEP_FOR)
        if due and key not in wanted and made_in(record, folders[MediaType(record.media)]):
            _take_away(state, ctx, record, outcome)


def remove_all(state: State, ctx: EngineContext) -> Outcome:
    """Delete every clip Shortlist wrote, for an uninstall. The trailer libraries themselves stay."""
    outcome = Outcome(dry_run=ctx.config.dry_run)
    for record in _on_file(state)[1]:
        _take_away(state, ctx, record, outcome)
    return outcome


def _take_away(state: State, ctx: EngineContext, record: TrailerFile, outcome: Outcome) -> None:
    """Delete one recorded clip from the folder it was made in, and have Plex notice."""
    if outcome.dry_run:
        outcome.removed.append(record.title)
        return
    try:
        files.delete(record.root, MediaType(record.media), record.folder)
    except (files.TrailerFileError, OSError) as e:
        if record.section_key in {str(section.key) for section in ctx.plex.sections()}:
            outcome.problems.append(f"{record.title}: {e}")
            return
        logger.info("trailers: '{}' is in a library Plex no longer has, so its record is closed", record.title)
    else:
        try:
            ctx.plex.scan_library(record.section_key)
        except Exception as e:
            logger.warning("trailers: Plex was not asked to rescan after a removal ({})", describe_error(e))
    with state.sessions() as session:
        row = session.get(TrailerFile, record.id)
        row.state, row.rating_key = "gone", None
        add_audit(
            session,
            "trailers.remove",
            "info",
            title=record.title,
            tmdb_id=record.tmdb_id,
            section=record.section_key,
            dry_run=False,
        )
        session.commit()
    outcome.removed.append(record.title)
