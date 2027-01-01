"""The ``trailers.prepare`` job: fill each person's trailer row, make the clips and take old ones away.

`trailers.choose` (``ask_ai``) queues it once the AI has picked. It runs under the Plex writer lock (`job_catalog`,
``writes_plex``), so never beside a run. The Plex writes are the clips folder added to a library, a scan of that folder,
and the fields of items that hold only one of our clips. Safe mode writes nothing, here or on disk, and says what it
would do.

A clip is recorded in ``trailer_files`` before it is written, so a crash leaves a record to finish or remove.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_clips import LibraryFile, LibraryFoldersError
from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.context import EngineContext
from shortlist.engine.library.reader import title_rows
from shortlist.engine.models import MediaType
from shortlist.server.db.models import TRAILER_ON_DISK, Collection, TrailerFile, TrailerPick, User, iso_utc
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit, write_audit
from shortlist.server.services.requests import suggestions
from shortlist.server.services.requests.pool import pool_of
from shortlist.server.services.requests.title_state import handled_titles, owned_titles
from shortlist.server.services.runs.catch_up import plex_answers
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.trailers import card, files, played
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.choose import choose, chosen, let_go
from shortlist.server.services.trailers.records import in_place, on_disk, on_record
from shortlist.server.services.trailers.removal import (
    NEXT_SECOND_S,
    confirm_owned,
    leave_libraries,
    leave_old_places,
    remove_all,
    remove_idle,
    remove_titles,
    settle,
    take_away,
)
from shortlist.server.services.trailers.state import Key, Outcome, Setup
from shortlist.server.settings_store import SettingsStore
from shortlist.server.text import count_of

#: Plex listed 50 clips within 8 seconds in a library of 15,000. This long without one more is the end of it, unless
#: Plex is still busy with a scan of the whole library.
_MATCH_WAIT_S = 60.0
_MATCH_POLL_S = 2.0
#: Plex ignores a scan of one folder while the library is empty, so this long with nothing listed asks for a full one.
_FULL_SCAN_AFTER_S = 15.0
#: The job gives the writer lock back after this long, and the next pass goes on.
_COLLECT_FOR_S = 300.0
#: How long a clip waits for a busy Plex before it is given up.
_WAIT_FOR_PLEX = timedelta(hours=6)
#: This many clips in a row that could not be written, or that Plex refused, end that library's turn.
_GIVE_UP_AFTER = 3


def idle_reason(state: State) -> str:
    """Why there is nothing to do for the row now, or ""."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        setup = trailer_state.setup_of(session)
        held = session.query(TrailerFile).filter(TrailerFile.state.in_((*TRAILER_ON_DISK, "leaving"))).count()
        if not (setup.on or setup.local or held):
            return "Row in Plex is off, so there was nothing to do"
        if not store.get("plex.token"):
            return "Skipped. Plex is not connected yet"
        return "Skipped. Shortlist is paused" if store.get("paused_all") else ""


def run_prepare(state: State) -> dict:
    """One pass of the job. Returns its result; ``quiet`` is True when there is nothing to do.

    Raises:
        JobPostponed: Plex is not answering, or has not listed clips that were written, so another pass finishes.
    """
    if reason := idle_reason(state):
        return {"detail": reason, "quiet": True}
    if not plex_answers(state):
        raise jobs.JobPostponed("Plex is not answering")
    with state.sessions() as session:
        setup = trailer_state.setup_of(session)
        saved = trailer_state.read(session)
        resuming = bool(saved.get("waiting"))

    ctx = state.run_service.build_context(dry_run=False, plex_only=True)
    outcome = Outcome(dry_run=ctx.config.dry_run)
    if setup.on and resuming:
        _go_on(state, ctx, setup, outcome)
    elif setup.on:
        _pass(state, ctx, setup, outcome)
    else:
        played.sweep(state, ctx, _owned(state, ctx))
        remove_all(state, ctx, outcome)
    _record(state, outcome, resumed=resuming)
    logger.info("trailers: {}", outcome.detail())
    if outcome.waiting:
        raise jobs.JobPostponed(f"Plex has not listed {count_of(outcome.waiting, 'clip')} yet")
    if not outcome.dry_run:
        try:
            suggestions.sync(state)
        except Exception as e:  # the clips are done, and the next run or pass brings the list up to date
            log_failure("trailers: could not update the suggestions on the Requests page", e, "WARNING")
    result = {"detail": outcome.detail(), "quiet": not outcome.changed}
    if setup.on and not outcome.dry_run and saved.get("first") and (rows := _first_rows(state)):
        result["start_rows"] = rows
    return result


def _first_rows(state: State) -> list[int]:
    """The rows to build straight after the first clips are made, so nobody waits a night for them. [] with no clip."""
    with state.sessions() as session:
        if session.query(TrailerFile.id).filter_by(state="ready").first() is None:
            return []
        trailer_state.update_in_transaction(session, first=False)
        rows = [row_id for (row_id,) in session.query(Collection.id).filter(Collection.enabled, Collection.trailer_row)]
        session.commit()
        return rows


def queue_first(state: State) -> None:
    """After a run: make the first clips, if the row was turned on before any missing title was known."""
    with state.sessions() as session:
        if trailer_state.setup_of(session).on and trailer_state.read(session).get("first"):
            jobs.enqueue_in_session(session, "trailers.choose")
            session.commit()


def _go_on(state: State, ctx: EngineContext, setup: Setup, outcome: Outcome) -> None:
    """Finish the clips the last pass wrote and Plex had not listed. Nobody's titles are chosen again: that can ask an
    AI, and this runs every minute until Plex is done."""
    with state.sessions() as session:
        unfinished = {(f.media, f.tmdb_id) for f in session.query(TrailerFile).filter_by(state="new")}
        wanted = {key: found for key, found in chosen(session).items() if key in unfinished}
    if ready := _ready_libraries(state, ctx, setup, outcome):
        _make(state, ctx, setup, ready, wanted, outcome)
    let_go(state, dry_run=outcome.dry_run)
    settle(state, ctx, outcome)


def _owned(state: State, ctx: EngineContext) -> set[Key]:
    """Which of the titles a pass may touch the libraries hold.

    Raises:
        RuntimeError: They could not be read, so nothing is added or removed on a guess.
    """
    with state.sessions() as session:
        keys = _keys_to_look_up(session)
    owned = owned_titles(state, keys) if keys else set()
    if owned is None:
        raise RuntimeError("The libraries could not be read, so no clip was added or removed.")
    return confirm_owned(state, ctx, owned)


def titles_owned(state: State, ctx: EngineContext, libraries: dict[MediaType, str]) -> set[Key]:
    """Which of the titles a pass may touch these libraries hold, as themselves or as another tool's trailer.

    Raises:
        RuntimeError: They could not be read.
    """
    return _owned(state, ctx) | _others_trailers(ctx, libraries)


def _pass(state: State, ctx: EngineContext, setup: Setup, outcome: Outcome) -> None:
    owned = _owned(state, ctx)
    # Before anything is removed: a clip that goes can no longer be reset, and its play stays on the title.
    played.sweep(state, ctx, owned)
    with state.sessions() as session:
        first = trailer_state.read(session).get("first")
    for section in ctx.plex.sections() if first else ():
        # Plex may still list the clips of an install whose settings are lost, and one Shortlist doesn't know looks like
        # another tool's.
        if (folder := setup.plex_root(section_kind(section))) in section.locations:
            outcome.unscanned.add((str(section.key), folder))
    # Before a new library gets the folder: the clips still in it would become titles there that nobody has on record.
    leave_old_places(state, ctx, setup, outcome)
    leave_libraries(state, ctx, setup, outcome, keep=dict(setup.libraries))
    _lose_track(state, ctx)
    ready = _ready_libraries(state, ctx, setup, outcome)
    wanted = choose(state, ctx, ready, owned | _others_trailers(ctx, ready), outcome)
    made = _make(state, ctx, setup, ready, wanted, outcome) if ready else None
    let_go(state, dry_run=outcome.dry_run)
    remove_idle(state, ctx, wanted, owned, outcome)
    if made:  # after the removals, so a clip on its way out is not written first
        _reword(state, setup, made, outcome)
    settle(state, ctx, outcome)


def _lose_track(state: State, ctx: EngineContext) -> None:
    """Have each finished clip Plex no longer lists start again. Its folder may be put back next, and Plex then lists
    the clip as a new title: one still wanted is held back again, and the others go."""
    if ctx.config.dry_run:
        return
    with state.sessions() as session:
        clips = session.query(TrailerFile).filter_by(state="ready").all()
        listed = ctx.plex.clip_items([clip.rating_key for clip in clips if clip.rating_key])
        for clip in clips:
            if clip.rating_key not in listed:
                clip.state, clip.rating_key = "new", None
        session.commit()


def _others_trailers(ctx: EngineContext, ready: dict[MediaType, str]) -> set[Key]:
    """The titles another tool has put a trailer of in these libraries. A clip of ours would join its item."""
    titles: set[Key] = set()
    for section in ctx.plex.sections():
        media, key = section_kind(section), str(section.key)
        others = ctx.plex.stand_in_keys(key, media) - ctx.plex.clips() if ready.get(media) == key else frozenset()
        if others:
            rows = title_rows(ctx.plex.library_items(section, sorted(others)), key, media)
            titles |= {(media.value, row.tmdb_id) for row in rows if row.tmdb_id}
    return titles


def _ready_libraries(state: State, ctx: EngineContext, setup: Setup, outcome: Outcome) -> dict[MediaType, str]:
    """The libraries clips can go into now, each with the clips folder added to it if it was not there."""
    ready = {}
    libraries = {str(section.key): section for section in ctx.plex.sections()}
    clips = on_disk(state)
    stuck = set() if outcome.dry_run else {record.media for record in clips if not in_place(record, setup)}
    for media, key in setup.libraries.items():
        section, folder = libraries.get(key), setup.plex_root(media)
        if media.value in stuck:
            continue  # an old clip could not be deleted, and the pass has said so
        if section is None:
            outcome.problems.append(f"{_plural(media)}: Plex no longer has the library. Choose another one")
            continue
        if problem := files.folder_problem(setup.root(media)):
            outcome.problems.append(f"{_plural(media)}: {problem.rstrip('.')}")
            continue
        details = {"added": folder, "section": key, "library": section.title}
        try:
            if folder in section.locations:
                pass
            elif outcome.dry_run:
                write_audit(state, "trailers.folder", "info", **details, dry_run=True)
            else:
                add = functools.partial(ctx.plex.add_library_folder, key, folder)
                on_record(state, "trailers.folder", add, **details)
                if any(record.media == media.value for record in clips):  # taken out by hand: a scan brings them back
                    outcome.unscanned.add((key, folder))
        except LibraryFoldersError as e:
            outcome.problems.append(f"{section.title}: {str(e).rstrip('.')}")
            continue
        ready[media] = key
    return ready


def _record(state: State, outcome: Outcome, *, resumed: bool) -> None:
    if outcome.dry_run:
        _record_dry_run(state, outcome)
        return
    with state.sessions() as session:
        before = (trailer_state.read(session).get("last") or {}).get("added", 0) if resumed else 0
        last = {
            "at": iso_utc(datetime.now(UTC)),
            "added": before + len(outcome.added),
            "removed": len(outcome.removed),
            "problems": outcome.problems,
        }
        known = {} if resumed else {"no_access": outcome.no_access}
        trailer_state.update_in_transaction(session, last=last, waiting=outcome.waiting, **known)
        session.commit()


def _record_dry_run(state: State, outcome: Outcome) -> None:
    with state.sessions() as session:
        for scope, titles in (
            ("trailers.add", outcome.added),
            ("trailers.remove", outcome.removed),
            ("trailers.reword", outcome.reworded),
        ):
            for title in titles:
                add_audit(session, scope, "info", title=title, dry_run=True)
        session.commit()


def run_remove(state: State, payload: dict) -> dict:
    """The ``trailers.remove`` job: take away the clips of titles ``asked`` for, of those ``rejected`` unless they were
    allowed again since, and of those that ``arrived`` once Plex confirms it has them."""
    arrived, asked, rejected = (
        {(str(media), int(tmdb_id)) for media, tmdb_id in payload.get(name) or ()}
        for name in ("arrived", "asked", "rejected")
    )
    with state.sessions() as session:
        asked |= rejected & handled_titles(session)
        for pick in session.query(TrailerPick):  # or the next preparation would make the clip again
            if (pick.media, pick.tmdb_id) in asked:
                session.delete(pick)
        session.commit()
        if SettingsStore(session, state.secrets).get("paused_all"):
            return {"detail": "Shortlist is paused, so no clip was removed", "quiet": True}
    ctx = state.run_service.build_context(dry_run=False, plex_only=True)
    outcome = remove_titles(state, ctx, asked | confirm_owned(state, ctx, arrived))
    if outcome.dry_run:
        _record_dry_run(state, outcome)
    return {"detail": outcome.detail(), "quiet": not outcome.changed}


def queue_arrivals(state: State) -> None:
    """Queue the removal of each clip whose real title is in a library now."""
    with state.sessions() as session:
        listed = session.query(TrailerFile.media, TrailerFile.tmdb_id).filter(TrailerFile.state.in_(TRAILER_ON_DISK))
        keys = {(media, tmdb_id) for media, tmdb_id in listed}
        if not keys or SettingsStore(session, state.secrets).get("paused_all"):
            return
    if arrived := owned_titles(state, keys, refresh=False):
        jobs.enqueue(state.sessions, "trailers.remove", {"arrived": sorted(map(list, arrived))})


def _plural(media: MediaType) -> str:
    return "Films" if media is MediaType.MOVIE else "TV shows"


def _keys_to_look_up(session: Session) -> set[Key]:
    keys = {(f.media, f.tmdb_id) for f in session.query(TrailerFile)}
    keys |= {(p.media, p.tmdb_id) for p in session.query(TrailerPick)}
    for user in session.query(User).filter(*BUILT_FOR):
        keys |= {(t.media_type.value, t.tmdb_id) for t in pool_of(session, user.id)}
    return keys


@dataclass(frozen=True)
class _Written:
    """A clip on disk that is not held back yet."""

    record_id: int
    title: str
    year: int | None
    tmdb_id: int
    folder: str
    made_at: datetime
    rating_key: int | None  # its item, when an earlier pass stopped after finding it


def _make(
    state: State,
    ctx: EngineContext,
    setup: Setup,
    ready: dict[MediaType, str],
    wanted: dict[Key, tuple[str, int | None]],
    outcome: Outcome,
) -> bytes | None:
    """Write every wanted clip that is not there, then finish each once Plex has matched it.

    Returns:
        The clip in the owner's words, or None when it can't be made.
    """
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        wording = card.card_from(str(store.get("trailers.clip_heading")), str(store.get("trailers.clip_line")))
    made = _video(wording, outcome)
    video = made or card.clip(card.Card())
    for media in ready:
        titles = {key[1]: found for key, found in sorted(wanted.items()) if key[0] == media.value}
        written = _write(state, ctx, setup, media, titles, video, outcome)
        if written:
            _collect(state, ctx, setup, media, written, outcome)
    return made


def _write(
    state: State,
    ctx: EngineContext,
    setup: Setup,
    media: MediaType,
    titles: dict[int, tuple[str, int | None]],
    video: bytes,
    outcome: Outcome,
) -> dict[str, _Written]:
    """Write one library's clips. Returns those Plex has yet to match, by their file as Plex sees it."""
    now, root = datetime.now(UTC), setup.root(media)
    with state.sessions() as session:
        records = {r.tmdb_id: r for r in session.query(TrailerFile).filter_by(media=media.value)}
        listed = ctx.plex.clip_items(
            [r.rating_key for r in records.values() if r.state in TRAILER_ON_DISK and r.rating_key]
        )
        written: dict[str, _Written] = {}
        failed = 0
        for tmdb_id, (title, year) in titles.items():
            record = records.get(tmdb_id)
            had_clip = bool(record and record.state in TRAILER_ON_DISK)
            if record and (record.state == "leaving" or (had_clip and not in_place(record, setup))):
                continue  # its old place could not be cleared, and the pass has said so
            item = listed.get(record.rating_key) if record and had_clip else None
            if record and item and (record.state == "ready" or item.held_back):  # or stopped right after the edit
                record.state, record.last_used_at = "ready", now
                session.commit()
                continue
            if not had_clip and (media.value, tmdb_id) in handled_titles(session):
                continue  # rejected or sent since this pass chose it
            if outcome.dry_run:
                outcome.added.append(title)
                continue
            if failed >= _GIVE_UP_AFTER:
                outcome.problems.append(f"{_plural(media)}: {failed} in a row failed, so the rest wait until next time")
                break
            if record is None:
                record = TrailerFile(tmdb_id=tmdb_id, media=media.value)
                session.add(record)
            if not had_clip:
                record.folder, record.made_at = files.folder_name(media, title, year, tmdb_id), now
            record.title, record.year = title[:512], year
            record.root, record.plex_root = root, setup.plex_root(media)
            record.section_key, record.state, record.last_used_at = setup.libraries[media], "new", now
            record.rating_key = item.rating_key if item else None
            session.commit()  # before the file, so a crash leaves a record to finish or remove
            try:
                files.write(root, media, record.folder, video)
            except (files.TrailerFileError, OSError) as e:
                failed += 1
                outcome.could_not(title, e, clip=record.id)
                # The record stays while a file of ours may: the clip that was there, or half of this one.
                if not had_clip and (isinstance(e, files.TrailerFileError) or _cleared(root, media, record.folder)):
                    record.state = "later"
                    session.commit()
                continue
            failed = 0
            plex_file = f"{files.plex_dir(record.plex_root)}/{files.file_in(media, record.folder)}"
            written[plex_file] = _Written(
                record.id, title, year, tmdb_id, record.folder, record.made_at, record.rating_key
            )
    return written


def _collect(
    state: State,
    ctx: EngineContext,
    setup: Setup,
    media: MediaType,
    written: dict[str, _Written],
    outcome: Outcome,
) -> None:
    """Have Plex look at the clips folder, and finish each clip as soon as Plex has matched it."""
    section_key, waiting = setup.libraries[media], dict(written)
    since = min(clip.made_at for clip in waiting.values()) - trailer_state.CLOCKS_APART
    ctx.sleep(NEXT_SECOND_S)
    ctx.plex.scan_folder(section_key, setup.plex_root(media))
    refused, started = 0, ctx.clock()
    heard = started
    listed: dict[str, LibraryFile] = {}
    # A pass that stopped part way through an edit leaves an old date, which `files_added_since` never looks back to.
    found_before = ctx.plex.files_of(media, [clip.rating_key for clip in waiting.values() if clip.rating_key])
    empty = any(str(section.key) == section_key and not section.totalSize for section in ctx.plex.sections())
    while waiting:
        added = ctx.plex.files_added_since(section_key, media, since)
        listed = {found.file: found for found in (*found_before, *added)}
        # Plex lists a file a moment before it matches it.
        matched = [file for file in waiting if file in listed and listed[file].tmdb_id is not None]
        items = ctx.plex.clip_items([listed[file].rating_key for file in matched])
        for file in matched:
            clip, found = waiting.pop(file), listed[file]
            item, why = items.get(found.rating_key), ""
            if item is None or ctx.plex.holds_real_title(item):
                why = "Plex already has the title"
            elif any(other != file for other in ctx.plex.clip_files(item)):
                why = "Plex already has a trailer in its place"
            _note_item(state, clip, None if why else found.rating_key)
            if found.tmdb_id != clip.tmdb_id:
                why = "Plex matched it to a different title"
            if why:
                _give_up(state, setup, media, clip, why, "failed", outcome)
            elif refused < _GIVE_UP_AFTER and _finish(state, ctx, section_key, found, clip, outcome):
                refused = 0
            else:
                refused += 1
                with state.sessions() as session:
                    record = session.get(TrailerFile, clip.record_id)
                take_away(state, ctx, record, outcome)
        now = ctx.clock()
        heard = now if matched else heard
        if not waiting or now - started >= _COLLECT_FOR_S or now - heard >= _MATCH_WAIT_S:
            break
        if empty and not listed and now - started >= _FULL_SCAN_AFTER_S:
            ctx.plex.scan_library(section_key)
            empty = False
        ctx.sleep(_MATCH_POLL_S)
    if not waiting:
        return
    library = ctx.plex.library_folders(section_key)
    slow = ctx.clock() - started >= _COLLECT_FOR_S or (library is not None and library.scanning)
    for file, clip in waiting.items():
        if slow and datetime.now(UTC) - clip.made_at < _WAIT_FOR_PLEX:
            outcome.waiting += 1
            continue
        why = "Plex could not match the title" if file in listed else "Plex did not list the title in time"
        _give_up(state, setup, media, clip, why, "later", outcome)


def _note_item(state: State, clip: _Written, rating_key: int | None) -> None:
    """Store which item a clip is, before it is edited or its file goes: one nobody has on record reads as a title the
    server holds. None for an item that holds something else too, which would then read as a clip."""
    with state.sessions() as session:
        session.get(TrailerFile, clip.record_id).rating_key = rating_key
        session.commit()


def _finish(
    state: State, ctx: EngineContext, section_key: str, found: LibraryFile, clip: _Written, outcome: Outcome
) -> bool:
    """Keep a matched clip off the shelves. Returns whether Plex took it."""
    details = {"title": clip.title, "tmdb_id": clip.tmdb_id, "section": section_key}
    try:
        hold_back = functools.partial(ctx.plex.hold_back, section_key, found, clip.title, clip.year)
        on_record(state, "trailers.add", hold_back, **details)
    except Exception as e:
        outcome.could_not(clip.title, describe_error(e), clip=clip.record_id)
        return False
    with state.sessions() as session:
        session.get(TrailerFile, clip.record_id).state = "ready"
        session.commit()
    outcome.added.append(clip.title)
    return True


def _give_up(
    state: State, setup: Setup, media: MediaType, clip: _Written, why: str, left_as: str, outcome: Outcome
) -> None:
    """Remove a clip Plex can't use. "failed" is the title's fault and "later" is not, so it is tried again sooner."""
    outcome.could_not(clip.title, f"{why}, so the clip was removed", clip=clip.record_id)
    try:
        files.delete(setup.root(media), media, clip.folder)
    except (files.TrailerFileError, OSError) as e:
        outcome.could_not(clip.title, e, clip=clip.record_id)
        return  # the record stays "new", so the file is still one we may delete
    outcome.unscanned.add((setup.libraries[media], setup.plex_root(media)))
    with state.sessions() as session:
        record = session.get(TrailerFile, clip.record_id)
        # Its item stays on record until Plex has dropped it, so it is never taken for a title.
        record.state, record.last_used_at = left_as, datetime.now(UTC)
        details = {"title": clip.title, "tmdb_id": clip.tmdb_id, "section": setup.libraries[media]}
        add_audit(session, "trailers.remove", "info", **details, dry_run=False)
        session.commit()


def _video(wording: card.Card, outcome: Outcome) -> bytes | None:
    """The clip in the owner's words, or None when it can't be made."""
    try:
        return card.clip(wording)
    except Exception as e:  # PyAV and Pillow each raise their own kinds
        logger.warning("trailers: the clip could not be made ({})", describe_error(e))
        outcome.problems.append("The clip in your own words could not be made, so new clips get the standard one")
        return None


def _reword(state: State, setup: Setup, video: bytes, outcome: Outcome) -> None:
    """Bring every clip up to the wording in use. Plex notices when the pass settles."""
    with state.sessions() as session:
        for record in session.query(TrailerFile).filter_by(state="ready").all():
            if not in_place(record, setup) or record.id in outcome.removing:
                continue
            media = MediaType(record.media)
            try:
                if outcome.dry_run:
                    if files.differs(record.root, media, record.folder, video):
                        outcome.reworded.append(record.title)
                    continue
                if not files.renew(record.root, media, record.folder, video):
                    continue
            except (files.TrailerFileError, OSError) as e:
                outcome.could_not(record.title, e, clip=record.id)
                continue
            outcome.reworded.append(record.title)
            outcome.unscanned.add((record.section_key, record.plex_root))
            details = {"title": record.title, "tmdb_id": record.tmdb_id, "section": record.section_key}
            add_audit(session, "trailers.reword", "info", **details, dry_run=False)
            session.commit()  # one at a time: a clip already changed is not looked at again


def _cleared(root: str, media: MediaType, folder: str) -> bool:
    """Whether nothing of ours is left after a write the disk refused."""
    try:
        files.delete(root, media, folder)
    except (files.TrailerFileError, OSError):
        return False
    return True
