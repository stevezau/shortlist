"""Taking stand-in clips away: the ones nobody needs, the ones in a folder no longer used, and all of them."""

from __future__ import annotations

import threading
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
    return record.root == folders.local and _same_plex_folder(record, folders)


def _same_plex_folder(record: TrailerFile, folders: Folders) -> bool:
    return files.plex_dir(record.plex_root) == files.plex_dir(folders.plex)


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
        if staying and _same_plex_folder(record, named) and files.holds_clip(named.local, media, record.folder):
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
        saved = trailer_state.read(session)
        leaving, clip_folders = set(saved.get("leaving") or []), saved.get("folders") or {}
        recorded = {folder for (folder,) in session.query(TrailerFile.folder)}
    leaving -= {record.section_key for record in _on_file(state)[1]}
    if not leaving:
        return
    sections = {str(section.key): section for section in ctx.plex.sections()}
    for key in sorted(leaving):
        section = sections.get(key)
        if section is not None:  # the scan after the last delete can be lost to a restart or a failed call
            rescan(ctx, Outcome(dry_run=False, unscanned={key}))
        try:
            problem = _clips_left(ctx, section, clip_folders.get(key, []), recorded) if section is not None else ""
        except Exception as e:
            logger.warning("trailers: library {} could not be read, so it is kept back ({})", key, describe_error(e))
            problem = f"'{section.title}' could not be read, so it still counts as a clip library"
        if problem:
            outcome.problems.append(problem)
            continue
        with state.sessions() as session:
            saved = trailer_state.read(session)
            trailer_state.update_in_transaction(
                session,
                leaving=[other for other in saved.get("leaving") or [] if other != key],
                folders={other: paths for other, paths in (saved.get("folders") or {}).items() if other != key},
            )
            rows = session.query(Collection).filter(Collection.enabled, Collection.trailer_row).all()
            for row in rows if section is not None else []:
                payload = {"slug": row.slug, "build": row.build, "scope": "collection.libraries", "in_sections": [key]}
                jobs.enqueue_in_session(session, "row.reconcile", payload)
            session.commit()
        logger.info("trailers: library {} is an ordinary library again", key)


def _clips_left(ctx: EngineContext, section, clip_folders: list[str], recorded: set[str]) -> str:
    """What the owner should do about clips Plex still lists in a library, or "" when there are none.

    Plex gets a moment to notice the clips just deleted. One without a record, from a restored backup for example,
    is never deleted by Shortlist, so it is not waited for.
    """
    media = section_kind(section)
    deadline = ctx.clock() + _NOTICE_WAIT_S
    while True:
        ours = [
            files.folder_of(media, item.file)
            for item in ctx.plex.library_files(section.key, media)
            if files.is_ours(media, item.file) and any(files.is_below(item.file, folder) for folder in clip_folders)
        ]
        if not recorded.intersection(ours) or ctx.clock() >= deadline:
            break
        ctx.sleep(2.0)
    if not ours:
        return ""
    return (
        f"'{section.title}' still lists clips such as '{ours[0]}'. Delete that folder if it is still there, or "
        "empty the library's trash in Plex"
    )


def remove_idle(
    state: State,
    ctx: EngineContext,
    wanted: dict[Key, tuple[str, int | None]],
    owned: set[Key],
    outcome: Outcome,
) -> None:
    """Delete clips nobody holds: after 14 days, or the next day once the real title is in a library.

    A title leaves a person's row first (`choose`); the file goes on a later pass, after a build. With no trailer
    row switched on there is nobody to keep a clip for, so every recorded clip goes now.
    """
    with state.sessions() as session:
        row_on = session.query(Collection.id).filter(Collection.enabled, Collection.trailer_row).first()
    if row_on is None:
        remove_all(state, ctx, outcome)
        return
    folders, records = _on_file(state)
    now = datetime.now(UTC)
    for record in records:
        key = (record.media, record.tmdb_id)
        due = now - record.last_used_at >= (timedelta(hours=20) if key in owned else KEEP_FOR)
        if due and key not in wanted and made_in(record, folders[MediaType(record.media)]):
            _take_away(state, ctx, record, outcome)


def remove_all(
    state: State, ctx: EngineContext, outcome: Outcome | None = None, stop: threading.Event | None = None
) -> Outcome:
    """Delete every clip Shortlist wrote, for an uninstall or once no trailer row is on. The libraries stay.

    Args:
        state: The app state.
        ctx: The connected server.
        outcome: Filled in as it goes, for a caller that may stop waiting.
        stop: No clip is started once this is set.
    """
    outcome = outcome or Outcome(dry_run=ctx.config.dry_run)
    try:
        for record in sorted(_on_file(state)[1], key=lambda r: r.section_key):
            if stop is not None and stop.is_set():
                break
            # A library that is done is scanned now: a mount that hangs on the next must not lose it.
            rescan(ctx, outcome, but=record.section_key)
            _take_away(state, ctx, record, outcome)
    finally:
        rescan(ctx, outcome)
    return outcome


def rescan(ctx: EngineContext, outcome: Outcome, but: str = "") -> None:
    """Have Plex notice every clip deleted so far, with one scan a library after the last of them.

    ``but`` is a library that is still losing clips, left for a later call.

    A scan after each delete leaves clips listed for good: Plex skips a folder whose changed time, in whole seconds,
    is the one it saw last (PMS 1.43.6, 2 of 3 rounds of three deletes; none with one scan at the end).
    """
    for section_key in sorted(outcome.unscanned - {but}):
        try:
            ctx.plex.scan_library(section_key)
        except Exception as e:
            logger.warning("trailers: Plex was not asked to rescan after a removal ({})", describe_error(e))
    outcome.unscanned &= {but}


def _take_away(state: State, ctx: EngineContext, record: TrailerFile, outcome: Outcome) -> None:
    """Delete one recorded clip from the folder it was made in. Plex notices on the next `rescan`."""
    if outcome.dry_run:
        outcome.removed.append(record.title)
        outcome.removing.add(record.id)
        return
    try:
        files.delete(record.root, MediaType(record.media), record.folder)
    except (files.TrailerFileError, OSError) as e:
        if record.section_key in {str(section.key) for section in ctx.plex.sections()}:
            outcome.could_not(record.title, e, clip=record.id)
            return
        logger.info("trailers: '{}' is in a library Plex no longer has, so its record is closed", record.title)
    else:
        outcome.unscanned.add(record.section_key)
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
