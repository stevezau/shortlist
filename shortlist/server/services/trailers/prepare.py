"""The ``trailers.prepare`` job: choose each person's trailer titles, make their clips and take old ones away.

It runs under the Plex writer lock (`job_catalog`, ``writes_plex``), so never beside a run. The only Plex writes are
a library scan, and the added date and label of items whose file is one of ours (`files.is_ours`). Safe mode writes
nothing, here or on disk, and says what it would do.

A clip is recorded in ``trailer_files`` before it is written, so a crash leaves a record to finish or remove.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from loguru import logger
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_pms import PLACEHOLDER_LABEL, LibraryFile
from shortlist.engine.clients.seerr import SeerrClient
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType
from shortlist.server.db.models import (
    TRAILER_ON_DISK,
    Collection,
    Delivery,
    TrailerFile,
    TrailerPick,
    User,
    iso_utc,
)
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.requests.pool import pool_of
from shortlist.server.services.requests.title_state import owned_titles
from shortlist.server.services.trailers import card, files, played
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.check import Folders, Result, check_media, folders_of
from shortlist.server.services.trailers.choose import choose
from shortlist.server.services.trailers.removal import leave_old_places, let_go, made_in, remove_idle, rescan
from shortlist.server.services.trailers.state import Key, Outcome
from shortlist.server.settings_store import SettingsStore

#: The added date every stand-in gets (1 January 2000), so none shows as new.
ADDED_AT = 946684800
_MATCH_WAIT_S = 60.0
_MATCH_POLL_S = 2.0
#: This many clips in a row that could not be written, or that Plex never listed or matched, end that library's
#: turn: the fault is the library's, and each one waits `_MATCH_WAIT_S` under the writer lock.
_GIVE_UP_AFTER = 3
#: No clip is started after this long, for the same reason. About 150 take this long on a quick server.
_MAKE_FOR_S = 600.0


def seerr_client(state: State) -> SeerrClient | None:
    sources = state.run_service.build_request_sources_only()[0]
    return SeerrClient(sources.overseerr) if sources and sources.overseerr else None


def check(state: State, ctx: EngineContext, *, by_owner: bool) -> dict[MediaType, Result]:
    """Check every configured folder and library, and remember the libraries that passed.

    One that turns out to hold other files, or that the settings no longer name, is marked as leaving:
    `run_prepare` empties it and makes it an ordinary library again. Only the owner's Check (``by_owner``) sets
    up an empty folder. Safe mode writes neither.
    """
    with state.sessions() as session:
        folders = folders_of(SettingsStore(session, state.secrets))
        recorded = {
            (media, root)
            for media, root in session.query(TrailerFile.media, TrailerFile.root).filter(
                TrailerFile.state.in_(TRAILER_ON_DISK)
            )
        }
    seerr = seerr_client(state)
    dry = ctx.config.dry_run
    results = {
        media: check_media(
            ctx.plex,
            media,
            wanted,
            seerr=seerr,
            set_up=by_owner and not dry and (media.value, wanted.local) not in recorded,
        )
        for media, wanted in folders.items()
        if wanted.set
    }
    a, b = folders[MediaType.MOVIE].local, folders[MediaType.SHOW].local
    if a and b and (Path(a) == Path(b) or Path(a).is_relative_to(b) or Path(b).is_relative_to(a)):
        for result in results.values():
            result.ok = False
            result.step("Two folders", "Films and TV shows each need a folder of their own.")
    accepted = {media.value: result.section_key for media, result in results.items() if result.ok}
    if not dry:
        with state.sessions() as session:
            saved = trailer_state.read(session).get("libraries") or {}
            named = {media.value for media, wanted in folders.items() if wanted.set}
            refused = {media.value for media, result in results.items() if result.holds_others}
            kept = {media: key for media, key in saved.items() if media in named - refused}
            libraries = {**kept, **accepted}
            passed = {result.section_key: folders[media].plex for media, result in results.items() if result.ok}
            clip_folders = trailer_state.clip_folders(session, passed)
            leaving = sorted(set(clip_folders) - set(libraries.values()))
            trailer_state.update_in_transaction(session, libraries=libraries, leaving=leaving, folders=clip_folders)
            _clear_other_rows(session, set(libraries.values()) - set(saved.values()))
            session.commit()
    with state.sessions() as session:
        keys = trailer_state.library_keys(session) | frozenset(accepted.values())
    ctx.plex.trailer_library_keys = keys
    if not dry and ctx.library_table is not None:
        # A library indexed before it became a trailer library still holds its stand-ins there.
        ctx.library_table.drop_sections(ctx.library_table.section_keys() - keys)
    return results


def _clear_other_rows(session: Session, new: set[str]) -> None:
    """Queue the removal of what other rows have in a library that just became a trailer library: no run looks
    there for them again."""
    for library in sorted(new):
        built = session.query(Delivery.collection_slug).filter(Delivery.library_key == library)
        for row in session.query(Collection).filter(~Collection.trailer_row, Collection.slug.in_(built)):
            payload = {"slug": row.slug, "build": row.build, "scope": "collection.libraries", "in_sections": [library]}
            jobs.enqueue_in_session(session, "row.reconcile", payload)


def run_prepare(state: State) -> dict:
    """One pass of the job. Returns its result; ``quiet`` is True when there is nothing to do."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        rows = session.query(Collection).filter(Collection.enabled, Collection.trailer_row).count()
        held = session.query(TrailerFile).filter(TrailerFile.state.in_(TRAILER_ON_DISK)).count()
        chosen = session.query(TrailerPick).count()
        connected = bool(store.get("plex.token"))
        paused = bool(store.get("paused_all"))
        known = trailer_state.clip_folders(session)
    if not (rows or held or chosen):
        problems = _let_every_library_go(state, known) if known and connected and not paused else []
        detail = ". ".join(["No Titles to ask for row, so nothing was prepared", *problems])
        return {"detail": detail, "quiet": not problems}
    if not connected:
        return {"detail": "Skipped. Plex is not connected yet", "quiet": True}
    if paused:
        return {"detail": "Shortlist is paused, so nothing was prepared", "quiet": True}

    ctx = state.run_service.build_context(dry_run=False, plex_only=True)
    outcome = Outcome(dry_run=ctx.config.dry_run)
    results = check(state, ctx, by_owner=False)
    ready = {media for media, result in results.items() if result.ok}
    for media, result in results.items():
        if not result.ok:
            outcome.problems.append(f"{_plural(media)}: {result.problem}")
    if not results:
        outcome.problems.append("Set the clip folders under Settings, Requests, Row in Plex")

    with state.sessions() as session:
        keys = _keys_to_look_up(session)
    owned = owned_titles(state, keys) if keys else set()
    if owned is None:
        raise RuntimeError("The libraries could not be read, so no clip was added or removed.")

    # Before anything is removed: a clip that goes can no longer be reset, and its play stays on the title.
    played.sweep(state, ctx, owned)
    try:
        leave_old_places(state, ctx, outcome)
        wanted = choose(state, ctx, results, owned, outcome)
        made = _make(state, ctx, results, wanted, outcome) if ready else None
        remove_idle(state, ctx, wanted, owned, outcome)
        if made:  # after the removals, so a clip on its way out is not written first
            _reword(state, results, made, outcome)
    finally:
        rescan(ctx, outcome)
    let_go(state, ctx, outcome)

    if outcome.dry_run:
        with state.sessions() as session:
            for scope, titles in (
                ("trailers.add", outcome.added),
                ("trailers.remove", outcome.removed),
                ("trailers.reword", outcome.reworded),
            ):
                for title in titles:
                    add_audit(session, scope, "info", title=title, dry_run=True)
            session.commit()
    else:
        with state.sessions() as session:
            trailer_state.update_in_transaction(
                session,
                last={
                    "at": iso_utc(datetime.now(UTC)),
                    "added": len(outcome.added),
                    "removed": len(outcome.removed),
                    "problems": outcome.problems,
                },
                no_access=outcome.no_access,
            )
            session.commit()
    logger.info("trailers: {}", outcome.detail())
    return {"detail": outcome.detail(), "quiet": not outcome.changed}


def _plural(media: MediaType) -> str:
    return "Films" if media is MediaType.MOVIE else "TV shows"


def _let_every_library_go(state: State, known: dict[str, list[str]]) -> list[str]:
    """Without a row, clip or chosen title no pass checks the libraries, so films added to one must count as held.

    Returns what the owner should know."""
    ctx = state.run_service.build_context(dry_run=False, plex_only=True)
    outcome = Outcome(dry_run=ctx.config.dry_run)
    if not outcome.dry_run:
        with state.sessions() as session:
            trailer_state.update_in_transaction(session, libraries={}, leaving=sorted(known), folders=known)
            session.commit()
        let_go(state, ctx, outcome)
    return outcome.problems


def _keys_to_look_up(session: Session) -> set[Key]:
    keys = {(f.media, f.tmdb_id) for f in session.query(TrailerFile)}
    keys |= {(p.media, p.tmdb_id) for p in session.query(TrailerPick)}
    for user in session.query(User).filter(*BUILT_FOR):
        keys |= {(t.media_type.value, t.tmdb_id) for t in pool_of(session, user.id)}
    return keys


def _make(
    state: State,
    ctx: EngineContext,
    results: dict[MediaType, Result],
    wanted: dict[Key, tuple[str, int | None]],
    outcome: Outcome,
) -> bytes | None:
    """Write and finish every wanted clip that is not ready, one folder at a time.

    Returns:
        The clip in the owner's words, or None when it can't be made.
    """
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        folders = folders_of(store)
        wording = card.card_from(str(store.get("trailers.clip_heading")), str(store.get("trailers.clip_line")))
    made = _video(wording, outcome)
    video = made or card.clip(card.Card())
    now = datetime.now(UTC)
    stop_at = ctx.clock() + _MAKE_FOR_S
    for media, result in results.items():
        if not result.ok:
            continue
        listed = ctx.plex.library_files(result.section_key, media)
        by_file = {item.file: item for item in listed}
        in_a_row = 0
        for key, (title, year) in sorted(wanted.items()):
            if key[0] != media.value:
                continue
            with state.sessions() as session:
                record = session.query(TrailerFile).filter_by(media=key[0], tmdb_id=key[1]).first()
                had_clip = bool(record and record.state in TRAILER_ON_DISK)
                if record and had_clip and not made_in(record, folders[media]):
                    continue  # its old folder can't be reached; `leave_old_places` said so
                folder = record.folder if record and had_clip else files.folder_name(media, title, year, key[1])
                plex_file = f"{files.plex_dir(folders[media].plex)}/{files.file_in(media, folder)}"
                found = by_file.get(plex_file)
                if record and record.state == "ready" and record.section_key == result.section_key and found:
                    record.last_used_at, record.rating_key = now, found.rating_key
                    session.commit()
                    continue
                if outcome.dry_run:
                    outcome.added.append(title)
                    continue
                waiting = ""
                if in_a_row >= _GIVE_UP_AFTER:
                    waiting = f"{in_a_row} in a row failed"
                elif ctx.clock() >= stop_at:
                    waiting = f"the {_MAKE_FOR_S / 60:.0f} minute limit was reached"
                if waiting:
                    outcome.problems.append(f"{_plural(media)}: {waiting}, so the rest wait until the next preparation")
                    break
                if record is None:
                    record = TrailerFile(tmdb_id=key[1], media=key[0])
                    session.add(record)
                record.title, record.year, record.folder = title[:512], year, folder
                record.root, record.plex_root = folders[media].local, folders[media].plex
                record.section_key, record.state, record.last_used_at = result.section_key, "new", now
                if not had_clip:
                    record.made_at = now
                session.commit()
                record_id = record.id
            settled = _finish_one(
                state,
                ctx,
                folders[media],
                media,
                result.section_key,
                record_id,
                folder,
                plex_file,
                had_clip,
                video,
                outcome,
            )
            in_a_row = 0 if settled else in_a_row + 1
    return made


def _video(wording: card.Card, outcome: Outcome) -> bytes | None:
    """The clip in the owner's words, or None when it can't be made."""
    try:
        return card.clip(wording)
    except Exception as e:  # PyAV and Pillow each raise their own kinds
        logger.warning("trailers: the clip could not be made ({})", describe_error(e))
        outcome.problems.append("The clip in your own words could not be made, so new clips get the standard one")
        return None


def _reword(
    state: State,
    results: dict[MediaType, Result],
    video: bytes,
    outcome: Outcome,
) -> None:
    """Bring every clip in a checked folder up to the wording in use. Plex notices on the next `rescan`."""
    with state.sessions() as session:
        folders = folders_of(SettingsStore(session, state.secrets))
        ready = session.query(TrailerFile).filter_by(state="ready").all()
        for record in ready:
            media = MediaType(record.media)
            checked = media in results and results[media].ok and made_in(record, folders[media])
            if not checked or record.id in outcome.removing:
                continue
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
            outcome.unscanned.add(record.section_key)
            add_audit(
                session,
                "trailers.reword",
                "info",
                title=record.title,
                tmdb_id=record.tmdb_id,
                section=record.section_key,
                dry_run=False,
            )
            session.commit()  # one at a time: a clip already changed is not looked at again


def _finish_one(
    state: State,
    ctx: EngineContext,
    folders: Folders,
    media: MediaType,
    section_key: str,
    record_id: int,
    folder: str,
    plex_file: str,
    had_clip: bool,
    video: bytes,
    outcome: Outcome,
) -> bool:
    """Write one clip, have Plex scan the library, and date and label it once Plex matched it to the right title.

    Returns:
        False when the clip could not be written, or Plex never listed or matched it: none of that is the title's
        fault, so it is tried again in a day or two.
    """
    with state.sessions() as session:
        record = session.get(TrailerFile, record_id)
        title, tmdb_id = record.title, record.tmdb_id
    try:
        files.write(folders.local, media, folder, video)
    except (files.TrailerFileError, OSError) as e:
        outcome.could_not(title, e, clip=record_id)
        # The record stays while a file of ours may: the clip that was there, or half of this one.
        if not had_clip and (isinstance(e, files.TrailerFileError) or _cleared(folders.local, media, folder)):
            _mark(state, record_id, "later")
        return False
    item = _wait_for(ctx, section_key, media, plex_file)
    matched = item is not None and item.tmdb_id is not None
    if item is None or item.tmdb_id != tmdb_id:
        why = "Plex matched it to a different title"
        if item is None:
            why = "Plex did not list the title in time"
        elif item.tmdb_id is None:
            why = "Plex could not match the title"
        outcome.could_not(title, f"{why}, so the clip was removed", clip=record_id)
        try:
            files.delete(folders.local, media, folder)
            outcome.unscanned.add(section_key)
        except (files.TrailerFileError, OSError) as e:
            outcome.could_not(title, e, clip=record_id)
            return matched  # the record stays "new", so the file is still one we may delete
        _mark(state, record_id, "failed" if matched else "later")
        return matched
    # Only reached with `item.file` equal to the file this pass wrote, which is what makes the item ours to edit.
    for plex_type, rating_key in item.items:
        ctx.plex.set_added_at(section_key, plex_type, rating_key, ADDED_AT)
    ctx.plex.add_item_label(section_key, item.items[0][0], item.rating_key, PLACEHOLDER_LABEL)
    with state.sessions() as session:
        record = session.get(TrailerFile, record_id)
        record.state, record.rating_key = "ready", item.rating_key
        add_audit(session, "trailers.add", "info", title=title, tmdb_id=tmdb_id, section=section_key, dry_run=False)
        session.commit()
    outcome.added.append(title)
    return True


def _cleared(root: str, media: MediaType, folder: str) -> bool:
    """Whether nothing of ours is left after a write the disk refused."""
    try:
        files.delete(root, media, folder)
    except (files.TrailerFileError, OSError):
        return False
    return True


def _wait_for(ctx: EngineContext, section_key: str, media: MediaType, plex_file: str) -> LibraryFile | None:
    ctx.plex.scan_library(section_key)
    deadline = ctx.clock() + _MATCH_WAIT_S
    while True:
        found = next((f for f in ctx.plex.library_files(section_key, media) if f.file == plex_file), None)
        # Plex lists a file a moment before it matches it.
        if (found and found.tmdb_id is not None) or ctx.clock() >= deadline:
            return found
        ctx.sleep(_MATCH_POLL_S)


def _mark(state: State, record_id: int, value: str) -> None:
    with state.sessions() as session:
        record = session.get(TrailerFile, record_id)
        record.state, record.rating_key, record.last_used_at = value, None, datetime.now(UTC)
        session.commit()
