"""Taking stand-in clips away: the ones nobody needs, the ones in a folder no longer used, and all of them."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from loguru import logger
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType
from shortlist.server.db.models import TRAILER_ON_DISK, Collection, TrailerFile, TrailerPick
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.trailers import files
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.check import Folders, folders_of
from shortlist.server.services.trailers.state import Key, Outcome
from shortlist.server.settings_store import SettingsStore

#: How long a clip nobody holds is kept, and a title stays in a row after it was first offered.
KEEP_FOR = timedelta(days=14)
#: How long to wait for Plex to drop clips that were just deleted.
_NOTICE_WAIT_S = 60.0


def made_in(record: TrailerFile, folders: Folders) -> bool:
    return (record.root, record.plex_root) == (folders.local, folders.plex)


def _on_file(state: State) -> tuple[dict[MediaType, Folders], list[TrailerFile]]:
    """The folder settings, and every clip recorded as being on disk."""
    with state.sessions() as session:
        folders = folders_of(SettingsStore(session, state.secrets))
        return folders, session.query(TrailerFile).filter(TrailerFile.state.in_(TRAILER_ON_DISK)).all()


def leave_old_places(state: State, ctx: EngineContext, outcome: Outcome) -> None:
    """Take away the clips in a folder the settings no longer name, or in a library that stopped being a trailer
    library. Each is made again where it belongs; with no library left for its kind, its titles leave the rows."""
    folders, records = _on_file(state)
    with state.sessions() as session:
        saved = trailer_state.read(session)
        leaving = set(saved.get("leaving") or [])
        if not outcome.dry_run:
            session.query(TrailerPick).filter(TrailerPick.media.not_in(saved.get("libraries") or {})).delete()
            session.commit()
    for record in records:
        media = MediaType(record.media)
        named = folders[media]
        staying = record.section_key not in leaving
        if staying and made_in(record, named):
            continue
        if staying and record.plex_root == named.plex and files.holds_clip(named.local, media, record.folder):
            # The same folder, mounted into Shortlist at another path.
            if not outcome.dry_run:
                with state.sessions() as session:
                    session.get(TrailerFile, record.id).root = named.local
                    session.commit()
            continue
        _take_away(state, ctx, record, outcome)


def let_go(state: State, ctx: EngineContext, outcome: Outcome) -> None:
    """Make each leaving library an ordinary one again, once none of our clips is recorded or listed in it.

    Any sooner, and other rows could show a stand-in Plex still lists. No run looks there for a trailer row again,
    so what the rows have left in it is queued for removal.
    """
    if outcome.dry_run:
        return
    with state.sessions() as session:
        leaving = set(trailer_state.read(session).get("leaving") or [])
    leaving -= {record.section_key for record in _on_file(state)[1]}
    if not leaving:
        return
    sections = {str(section.key): section for section in ctx.plex.sections()}
    for key in sorted(leaving):
        section = sections.get(key)
        try:
            if section is not None and not _emptied(ctx, section):
                outcome.problems.append(
                    f"'{section.title}' still lists deleted trailers. If this stays, empty its trash in Plex"
                )
                continue
        except Exception as e:
            logger.warning("trailers: library {} could not be read, so it is kept back ({})", key, describe_error(e))
            continue
        with state.sessions() as session:
            still = [other for other in trailer_state.read(session).get("leaving") or [] if other != key]
            trailer_state.update_in_transaction(session, leaving=still)
            rows = session.query(Collection).filter(Collection.enabled, Collection.trailer_row).all()
            for row in rows if section is not None else []:
                payload = {"slug": row.slug, "build": row.build, "scope": "collection.libraries", "in_sections": [key]}
                jobs.enqueue_in_session(session, "row.reconcile", payload)
            session.commit()
        logger.info("trailers: library {} is an ordinary library again", key)


def _emptied(ctx: EngineContext, section) -> bool:
    """Whether Plex lists none of our clips in a library, given a moment to notice the ones just deleted."""
    media = section_kind(section)
    deadline = ctx.clock() + _NOTICE_WAIT_S
    while any(files.is_ours(media, item.file) for item in ctx.plex.library_files(section.key, media)):
        if ctx.clock() >= deadline:
            return False
        ctx.sleep(2.0)
    return True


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
