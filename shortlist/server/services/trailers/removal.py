"""Taking stand-in clips away: the ones nobody needs, the ones whose real title arrived, and all of them."""

from __future__ import annotations

import contextlib
import functools
import threading
from collections.abc import Callable, Mapping
from collections.abc import Collection as Keys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from loguru import logger
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_clips import ClipItem, LibraryFoldersError
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType
from shortlist.server.db.models import TRAILER_ON_DISK, Collection, TrailerFile, TrailerPick
from shortlist.server.services.audit import add_audit
from shortlist.server.services.trailers import files
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.state import Key, Outcome, Setup

#: How long a clip nobody holds is kept, and a title stays in a row after it was first offered.
KEEP_FOR = timedelta(days=14)
#: How long to wait for Plex to drop clips that were just deleted. It took 0.3 seconds in every round measured.
_NOTICE_WAIT_S = 60.0
_NOTICE_POLL_S = 1.0
#: The same with Plex's own emptying of its trash off, when it drops none until the owner empties it.
_KEPT_WAIT_S = 5.0
KEEPS_TRASH = (
    "Plex keeps deleted titles in your libraries. In Plex, open Settings, Library, and switch on Empty trash "
    "automatically after every scan."
)
#: Plex skips a folder whose changed time, in whole seconds, is the one it saw last.
NEXT_SECOND_S = 1.1


def on_record(state: State, scope: str, write: Callable[[], object], **details) -> None:
    """Make one Plex write and audit it, also when it fails: Plex may have made the change and its answer been lost.
    A ``write`` that returns False had nothing to change."""
    try:
        changed = write() is not False
    except Exception as e:
        if getattr(e, "sent", True):
            _audit(state, scope, level="warning", **details, verified=False, dry_run=False)
        raise
    if changed:
        _audit(state, scope, **details, dry_run=False)


def in_place(record: TrailerFile, setup: Setup) -> bool:
    """Whether a clip is in the folder and the library it belongs in now."""
    media = MediaType(record.media)
    return (record.root, record.plex_root, record.section_key) == (
        setup.root(media),
        setup.plex_root(media),
        setup.libraries.get(media),
    )


def on_disk(state: State) -> list[TrailerFile]:
    with state.sessions() as session:
        return session.query(TrailerFile).filter(TrailerFile.state.in_(TRAILER_ON_DISK)).all()


def leave_old_places(state: State, ctx: EngineContext, setup: Setup, outcome: Outcome) -> None:
    """Take away the clips in a folder or a library no longer used. Each is made again where it belongs; with no
    library left for its kind, its titles leave the rows."""
    if not outcome.dry_run:
        with state.sessions() as session:
            kinds = [media.value for media in setup.libraries]
            session.query(TrailerPick).filter(TrailerPick.media.not_in(kinds)).delete()
            session.commit()
    for record in on_disk(state):
        if not in_place(record, setup):
            take_away(state, ctx, record, outcome)
    settle(state, ctx, outcome)


def remove_idle(
    state: State,
    ctx: EngineContext,
    wanted: dict[Key, tuple[str, int | None]],
    owned: set[Key],
    outcome: Outcome,
) -> None:
    """Delete clips nobody holds after 14 days, and at once when the real title is in a library or the clip was never
    finished: until it is, it stands in the library like any other title.

    With no trailer row switched on there is nobody to keep a clip for, so every one goes now.
    """
    with state.sessions() as session:
        row_on = session.query(Collection.id).filter(Collection.enabled, Collection.trailer_row).first() is not None
    now = datetime.now(UTC)
    for record in on_disk(state):
        key = (record.media, record.tmdb_id)
        unwanted = not row_on or record.state == "new" or now - record.last_used_at >= KEEP_FOR
        idle = key not in wanted and unwanted
        if idle or key in owned:
            take_away(state, ctx, record, outcome)


def confirm_owned(state: State, ctx: EngineContext, owned: Keys[Key]) -> set[Key]:
    """``owned`` without the titles whose only copy is our clip: the copy of a library Shortlist keeps can hold a clip
    it read before the clip had its label."""
    records = {(r.media, r.tmdb_id): r for r in on_disk(state) if (r.media, r.tmdb_id) in owned}
    items = ctx.plex.clip_items([record.rating_key for record in records.values() if record.rating_key])
    apart = set()
    for media in MediaType:
        ids = [tmdb_id for kind, tmdb_id in records if kind == media.value]
        for row in ctx.library_table.by_tmdb(media, ids) if ids and ctx.library_table else []:
            if row.rating_key != records[media.value, row.tmdb_id].rating_key:
                apart.add((media.value, row.tmdb_id))
    only_clips = set()
    for key, record in records.items():
        item = items.get(record.rating_key)
        # A clip Plex has not matched yet has no key here, so nothing can be told apart from it.
        arrived = record.rating_key and (key in apart or (item is not None and ctx.plex.holds_real_title(item)))
        if not arrived:
            only_clips.add(key)
    return set(owned) - only_clips


def remove_titles(state: State, ctx: EngineContext, titles: Keys[Key]) -> Outcome:
    """Delete the clips of these titles now, such as the ones that just arrived."""
    outcome = Outcome(dry_run=ctx.config.dry_run)
    for record in on_disk(state):
        if (record.media, record.tmdb_id) in titles:
            take_away(state, ctx, record, outcome)
    settle(state, ctx, outcome)
    return outcome


def remove_all(
    state: State, ctx: EngineContext, outcome: Outcome | None = None, stop: threading.Event | None = None
) -> Outcome:
    """Delete every clip Shortlist wrote and take its folder out of the libraries, for an uninstall or once the row is
    turned off.

    Args:
        state: The app state.
        ctx: The connected server.
        outcome: Filled in as it goes, for a caller that may stop waiting.
        stop: No clip is started once this is set.
    """
    outcome = outcome or Outcome(dry_run=ctx.config.dry_run)
    with state.sessions() as session:
        setup = trailer_state.setup_of(session)
    out_of_reach = bool(setup.local) and any(files.folder_problem(setup.root(media)) for media in MediaType)
    for record in on_disk(state):
        if stop is not None and stop.is_set():
            return outcome
        take_away(state, ctx, record, outcome, close_anyway=out_of_reach)
    if out_of_reach:  # the files are still there for Plex, so its libraries have to let go of the folder first
        outcome.problems.append(f"Shortlist can't open {setup.local}. If it still exists, you can delete it yourself")
        leave_libraries(state, ctx, setup, outcome, keep={}, rescan=True)
    settle(state, ctx, outcome)
    if stop is not None and stop.is_set():
        return outcome
    with state.sessions() as session:
        listed = session.query(TrailerFile.id).filter(TrailerFile.state.in_((*TRAILER_ON_DISK, "leaving"))).first()
    # A clip Plex still lists goes on the next scan of its folder, so the folder stays until it has.
    if setup.local and listed is None and not outcome.dry_run:
        _take_folder_away(state, ctx, setup, outcome)
    return outcome


def _take_folder_away(state: State, ctx: EngineContext, setup: Setup, outcome: Outcome) -> None:
    if not leave_libraries(state, ctx, setup, outcome, keep={}):
        return
    with trailer_state.FOLDER_LOCK:
        with state.sessions() as session:
            if trailer_state.setup_of(session) != setup:
                return  # turned on again meanwhile, and the folder is in use
        try:
            gone = [files.take_down(setup.root(media)) for media in MediaType]
            with contextlib.suppress(FileNotFoundError):
                Path(setup.local).rmdir()
        except OSError:
            gone = [False]
        if not all(gone) or Path(setup.local).exists():
            outcome.problems.append(f"The clips folder {setup.local} could not be deleted. You can delete it yourself")
        with state.sessions() as session:
            trailer_state.update_in_transaction(session, folder=None, libraries={}, names={})
            session.commit()


def leave_libraries(
    state: State,
    ctx: EngineContext,
    setup: Setup,
    outcome: Outcome,
    *,
    keep: Mapping[MediaType, str],
    rescan: bool = False,
) -> bool:
    """Take the clips folders out of every library but the ones in ``keep``. Returns whether every library let go."""
    all_out = True
    for section in ctx.plex.sections():
        for media in MediaType:
            folder = setup.plex_root(media)
            if folder not in section.locations or keep.get(media) == str(section.key):
                continue
            details = {"removed": folder, "section": str(section.key), "library": section.title}
            if outcome.dry_run:
                _audit(state, "trailers.folder", **details, dry_run=True)
                continue
            try:
                take_out = functools.partial(ctx.plex.remove_library_folder, section.key, folder)
                on_record(state, "trailers.folder", take_out, **details)
                if rescan:
                    ctx.plex.scan_library(section.key)
            except LibraryFoldersError as e:
                all_out = False
                outcome.problems.append(f"{section.title}: {str(e).rstrip('.')}")
    return all_out


def take_away(
    state: State, ctx: EngineContext, record: TrailerFile, outcome: Outcome, *, close_anyway: bool = False
) -> None:
    """Delete one recorded clip from the folder it was made in. `settle` has Plex notice.

    ``close_anyway`` is for a folder on its way out that Shortlist can no longer open: its clip is done with too.
    """
    if outcome.dry_run:
        outcome.removed.append(record.title)
        outcome.removing.add(record.id)
        return
    try:
        files.delete(record.root, MediaType(record.media), record.folder)
    except (files.TrailerFileError, OSError) as e:
        if not close_anyway and record.section_key in {str(section.key) for section in ctx.plex.sections()}:
            outcome.could_not(record.title, e, clip=record.id)
            return
        logger.info("trailers: the clip of '{}' is out of reach, so only its record is closed", record.title)
    with state.sessions() as session:
        session.get(TrailerFile, record.id).state = "leaving"
        session.commit()
    _audit(
        state, "trailers.remove", title=record.title, tmdb_id=record.tmdb_id, section=record.section_key, dry_run=False
    )
    outcome.removed.append(record.title)


def settle(state: State, ctx: EngineContext, outcome: Outcome) -> None:
    """Have Plex look at the clips folders again, then close the record of each deleted clip Plex has dropped.

    Plex puts a real title into its clip's own item, and Agregarr's trailer of the title too. That item stays, so it
    gets its dates, ratings and place in the alphabet back. A clip Plex still lists stays "leaving", and the next pass
    asks again.
    """
    if outcome.dry_run:
        return
    with state.sessions() as session:
        leaving = session.query(TrailerFile).filter(TrailerFile.state == "leaving").all()
    for record in leaving:
        # The disk was away when this record was closed (`take_away`), and is back.
        if files.holds_clip(record.root, MediaType(record.media), record.folder):
            with contextlib.suppress(files.TrailerFileError, OSError):  # Plex still lists it, which is told below
                files.delete(record.root, MediaType(record.media), record.folder)
    libraries = {str(section.key) for section in ctx.plex.sections()}
    scans = outcome.unscanned | {(record.section_key, record.plex_root) for record in leaving}
    if scans:
        ctx.sleep(NEXT_SECOND_S)
    for section_key, folder in sorted(scans):
        if section_key not in libraries:
            continue
        try:
            library = ctx.plex.library_folders(section_key)
            if library and folder not in library.folders:
                # Taken out by hand, which leaves its clips in Plex's trash until it looks at the whole library.
                ctx.plex.scan_library(section_key)
            else:
                ctx.plex.scan_folder(section_key, folder)
        except Exception as e:
            logger.warning("trailers: Plex was not asked to look at the clips folder ({})", describe_error(e))
    outcome.unscanned.clear()
    folders = {record.rating_key: files.plex_dir(record.plex_root) for record in leaving if record.rating_key}
    unnoted: dict[tuple[str, MediaType], list[TrailerFile]] = {}
    for record in leaving:
        if not record.rating_key and record.section_key in libraries:
            unnoted.setdefault((record.section_key, MediaType(record.media)), []).append(record)

    def holds_our_clip(item: ClipItem) -> bool:
        folder = folders[item.rating_key]
        return any(file.startswith(f"{folder}/") for file in ctx.plex.clip_files(item))

    def listed_by_file() -> set[int]:
        """Of the clips that went before Shortlist stored which item each was, those Plex still lists. The clips of a
        library Plex can't list count too, so they hold up nobody else's."""
        still = set()
        for (section_key, media), records in unnoted.items():
            since = min(record.made_at for record in records) - trailer_state.CLOCKS_APART
            try:
                listed = {found.file for found in ctx.plex.files_added_since(section_key, media, since)}
            except Exception as e:
                logger.warning("trailers: library {} could not be listed ({})", section_key, describe_error(e))
                still |= {record.id for record in records}
                continue
            still |= {
                record.id
                for record in records
                if f"{files.plex_dir(record.plex_root)}/{files.file_in(media, record.folder)}" in listed
            }
        return still

    def look() -> tuple[dict[int, dict[str, bool]], set[int]]:
        """How to release each held-back item Plex still lists, and which clips it still lists."""
        items = ctx.plex.clip_items(list(folders))
        real = {key: ctx.plex.holds_real_title(item) for key, item in items.items()}
        clips = {key for key, item in items.items() if not real[key] and holds_our_clip(item)}
        still = {record.id for record in leaving if record.rating_key in clips and record.section_key in libraries}
        held_back = {
            key: {"still_a_trailer": not real[key], "own_sort_title": not item.sorted_last}
            for key, item in items.items()
            if item.held_back
        }
        return held_back, still | listed_by_file()

    def look_until_dropped(seconds: float) -> tuple[dict[int, dict[str, bool]], set[int]]:
        deadline = ctx.clock() + seconds
        while True:
            last = ctx.clock() >= deadline
            try:
                listed, still = look()
                if last or not still:
                    return listed, still
            except httpx.HTTPError:  # a 404 when Plex drops a show between two of these reads
                if last:
                    raise
            ctx.sleep(_NOTICE_POLL_S)

    try:
        dropped_by_itself = not leaving or ctx.plex.empties_trash()
        held_back, still = look_until_dropped(_NOTICE_WAIT_S if dropped_by_itself else _KEPT_WAIT_S)
    except Exception as e:  # the records stay "leaving", so the next pass finishes them
        logger.warning("trailers: Plex could not say which clips it dropped ({})", describe_error(e))
        return
    for record in leaving:
        if record.id in still:
            why = "Plex still lists its clip, so the next run checks again" if dropped_by_itself else KEEPS_TRASH
            outcome.could_not(record.title, why, clip=record.id)
            continue
        if record.rating_key in held_back:
            details = {"title": record.title, "tmdb_id": record.tmdb_id, "section": record.section_key}
            release = functools.partial(
                ctx.plex.release_item,
                record.section_key,
                MediaType(record.media),
                record.rating_key,
                **held_back[record.rating_key],
            )
            try:
                on_record(state, "trailers.release", release, **details)
            except Exception as e:  # it stays "leaving", so the next pass asks again
                outcome.could_not(
                    record.title,
                    f"Plex didn't give its own dates back, so the next run tries again ({describe_error(e)})",
                    clip=record.id,
                )
                continue
        with state.sessions() as session:
            row = session.get(TrailerFile, record.id)
            row.state, row.rating_key, row.last_used_at = "gone", None, datetime.now(UTC)
            session.commit()


def _audit(state: State, scope: str, *, level: str = "info", **details) -> None:
    with state.sessions() as session:
        add_audit(session, scope, level, **details)
        session.commit()
