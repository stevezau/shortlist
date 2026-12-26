"""The ``trailers.prepare`` job: choose each person's trailer titles, make their clips and take old ones away.

It runs under the Plex writer lock (`job_catalog`, ``writes_plex``), so never beside a run. The only Plex writes are
a library scan, and the added date and label of items whose file is one of ours (`files.is_ours`). Safe mode writes
nothing, here or on disk, and says what it would do.

A clip is recorded in ``trailer_files`` before it is written, so a crash leaves a record to finish or remove.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from loguru import logger
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_pms import PLACEHOLDER_LABEL, LibraryFile
from shortlist.engine.clients.seerr import SeerrClient
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType, UserType, is_blocked
from shortlist.server.db.models import (
    Collection,
    CollectionAudience,
    CollectionUserOverride,
    PickOffer,
    RequestCandidate,
    TrailerFile,
    TrailerPick,
    User,
    WatchlistTitle,
    iso_utc,
)
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.prefs import blocked_keys
from shortlist.server.services.audit import add_audit
from shortlist.server.services.people.user_profiles import user_profile
from shortlist.server.services.requests.offering import offers_for
from shortlist.server.services.requests.pool import pool_of
from shortlist.server.services.requests.title_state import handled_titles, owned_titles
from shortlist.server.services.requests.watchlists import effective_mode
from shortlist.server.services.runs.context_builder import saved_curator
from shortlist.server.services.trailers import files
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.check import Folders, Result, check_media
from shortlist.server.services.trailers.ledger import CHANNEL
from shortlist.server.settings_store import SettingsStore

#: The added date every stand-in gets (1 January 2000), so none shows as new.
ADDED_AT = 946684800
#: How long a title stays in a row after it was first offered, and a clip nobody holds is kept.
KEEP_FOR = timedelta(days=14)
_MATCH_WAIT_S = 60.0
_MATCH_POLL_S = 2.0
#: This many clips in a row that Plex never listed end the pass: each one waits `_MATCH_WAIT_S` under the writer lock.
_GIVE_UP_AFTER = 3
#: An item Plex could not match is not tried again inside this.
_RETRY_FAILED_AFTER = timedelta(days=14)

Key = tuple[str, int]  # (media, tmdb id)


@dataclass
class Outcome:
    dry_run: bool
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    no_access: int = 0

    def detail(self) -> str:
        would = "Would add" if self.dry_run else "Added"
        parts = [f"{would} {len(self.added)} trailer(s), removed {len(self.removed)}"]
        if self.dry_run:
            parts = [f"Would add {len(self.added)} trailer(s) and remove {len(self.removed)}"]
            parts += [f"Add: {', '.join(self.added)}"] if self.added else []
            parts += [f"Remove: {', '.join(self.removed)}"] if self.removed else []
        return ". ".join([*parts, *self.problems])


def folders_of(store: SettingsStore) -> dict[MediaType, Folders]:
    return {
        media: Folders(
            str(store.get(f"trailers.{kind}_path") or "").strip(),
            str(store.get(f"trailers.{kind}_plex_path") or "").strip(),
        )
        for media, kind in ((MediaType.MOVIE, "movie"), (MediaType.SHOW, "show"))
    }


def seerr_client(state: State) -> SeerrClient | None:
    sources = state.run_service.build_request_sources_only()[0]
    return SeerrClient(sources.overseerr) if sources and sources.overseerr else None


def check(state: State, ctx: EngineContext, *, by_owner: bool) -> dict[MediaType, Result]:
    """Check every configured folder and library, and remember the libraries that passed.

    Only the owner's Check (``by_owner``) sets up an empty folder. Safe mode writes neither.
    """
    with state.sessions() as session:
        folders = folders_of(SettingsStore(session, state.secrets))
        recorded = {
            (media, root)
            for media, root in session.query(TrailerFile.media, TrailerFile.root).filter(
                TrailerFile.state.in_(("new", "ready"))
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
            trailer_state.update_in_transaction(session, libraries={**saved, **accepted})
            session.commit()
    with state.sessions() as session:
        keys = trailer_state.library_keys(session) | frozenset(accepted.values())
    ctx.plex.trailer_library_keys = keys
    if not dry and ctx.library_table is not None:
        # A library indexed before it became a trailer library still holds its stand-ins there.
        ctx.library_table.drop_sections(ctx.library_table.section_keys() - keys)
    return results


def run_prepare(state: State) -> dict:
    """One pass of the job. Returns its result; ``quiet`` is True when there is nothing to do."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        rows = session.query(Collection).filter(Collection.enabled, Collection.trailer_row).count()
        held = session.query(TrailerFile).filter(TrailerFile.state.in_(("new", "ready"))).count()
        chosen = session.query(TrailerPick).count()
        connected = bool(store.get("plex.token"))
        paused = bool(store.get("paused_all"))
    if not (rows or held or chosen):
        return {"detail": "No trailer row, so nothing was prepared", "quiet": True}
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
            outcome.problems.append(f"{'Films' if media is MediaType.MOVIE else 'TV shows'}: {result.problem}")
    if not results:
        outcome.problems.append("Set the trailer folders under Settings, Requests")

    with state.sessions() as session:
        keys = _keys_to_look_up(session)
    owned = owned_titles(state, keys) if keys else set()
    if owned is None:
        raise RuntimeError("The libraries could not be read, so no trailer was added or removed.")

    _leave_old_folders(state, ctx, outcome)
    wanted = _choose(state, ctx, results, owned, outcome)
    if ready:
        _make(state, ctx, results, wanted, outcome)
    _remove(state, ctx, wanted, owned, outcome)

    if outcome.dry_run:
        with state.sessions() as session:
            for scope, titles in (("trailers.add", outcome.added), ("trailers.remove", outcome.removed)):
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
    return {"detail": outcome.detail(), "quiet": not (outcome.added or outcome.removed or outcome.problems)}


def _keys_to_look_up(session: Session) -> set[Key]:
    keys = {(f.media, f.tmdb_id) for f in session.query(TrailerFile)}
    keys |= {(p.media, p.tmdb_id) for p in session.query(TrailerPick)}
    for user in session.query(User).filter(*BUILT_FOR):
        keys |= {(t.media_type.value, t.tmdb_id) for t in pool_of(session, user.id)}
    return keys


def _accessible(ctx: EngineContext, user: User, trailer_keys: dict[MediaType, str]) -> set[MediaType] | None:
    """Which trailer libraries this person can open, or None when Plex could not say."""
    if user.user_type == UserType.OWNER.value:
        return set(trailer_keys)
    try:
        token = ctx.history_source.server_token_for(user_profile(user))
        if token is None:
            return None
        reader = ctx.plex.as_account(token)
        try:
            listed = {str(section.key) for section in reader.sections()}
        finally:
            reader.close()
    except Exception as e:
        logger.warning("trailers: person {}'s libraries could not be read ({})", user.id, describe_error(e))
        return None
    return {media for media, key in trailer_keys.items() if key in listed}


def _choose(
    state: State, ctx: EngineContext, results: dict[MediaType, Result], owned: set[Key], outcome: Outcome
) -> dict[Key, tuple[str, int | None]]:
    """Bring each person's chosen titles up to date. Returns every title somebody holds, with its name and year."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        mode = effective_mode(store.get)
        ceiling = int(store.get("trailers.max_titles"))
        rows = session.query(Collection).filter(Collection.enabled, Collection.trailer_row).all()
        if mode == "off":
            outcome.problems.append("Send Watchlist titles is off, so the trailer row is emptied")
            rows = []
        live = {row.id for row in rows}
        audiences: dict[int, set[int] | None] = {row.id: None for row in rows}
        for row in rows:
            if row.audience == "subset":
                listed = session.query(CollectionAudience.user_id).filter_by(collection_id=row.id)
                audiences[row.id] = {user_id for (user_id,) in listed}
        muted = {
            (o.collection_id, o.user_id)
            for o in session.query(CollectionUserOverride).filter(CollectionUserOverride.muted.is_(True))
        }
        sizes = {
            (o.collection_id, o.user_id): o.size for o in session.query(CollectionUserOverride) if o.size is not None
        }
        people = [
            u
            for u in session.query(User).filter(*BUILT_FOR)
            if not (u.prefs or {}).get("paused") and not u.restriction_profile
        ]
        stocked = {
            (f.media, f.tmdb_id) for f in session.query(TrailerFile).filter(TrailerFile.state.in_(("new", "ready")))
        }
        failed = {
            (f.media, f.tmdb_id)
            for f in session.query(TrailerFile).filter(
                TrailerFile.state == "failed", TrailerFile.last_used_at > datetime.now(UTC) - _RETRY_FAILED_AFTER
            )
        }
        turned_down = {
            (m, t)
            for m, t in session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id).filter(
                RequestCandidate.excluded
            )
        }
        leaving = owned | turned_down | failed | handled_titles(session)
    trailer_keys = {media: result.section_key for media, result in results.items() if result.ok}
    ready = set(trailer_keys)
    held: dict[Key, tuple[str, int | None]] = {}
    seen: set[tuple[int, int]] = set()

    requests_cfg, tmdb = state.run_service.build_requests_context()
    curator, dry_run = None, outcome.dry_run
    if rows and ready and not dry_run:
        with state.sessions() as session:
            try:
                curator = saved_curator(SettingsStore(session, state.secrets).get, agent=True)
            except Exception as e:
                logger.warning("trailers: the AI provider could not be set up ({})", type(e).__name__)

    access: dict[int, set[MediaType] | None] = {u.id: _accessible(ctx, u, trailer_keys) for u in people} if rows else {}
    outcome.no_access = sum(1 for found in access.values() if found is not None and not found)

    for row in rows:
        for user in people:
            if (audiences[row.id] is not None and user.id not in audiences[row.id]) or (row.id, user.id) in muted:
                continue
            seen.add((row.id, user.id))
            size = sizes.get((row.id, user.id)) or row.size
            with state.sessions() as session:
                kept = _kept_picks(session, row.id, user, leaving, dry_run)
                held.update(kept)
                allowed = access[user.id]
                if not ready or allowed is None or len(kept) >= size:
                    continue
                usable = {m.value for m in ready & allowed}
                offers = offers_for(
                    session,
                    session.get(User, user.id),
                    size * 2,
                    owned=owned,
                    mode=mode,
                    cfg=requests_cfg,
                    tmdb=tmdb,
                    curator=curator,
                )
                count = len(kept)
                for offer in offers:
                    title = offer.title
                    key = (title.media_type.value, title.tmdb_id)
                    if count >= size:
                        break
                    if key in kept or key in failed or key[0] not in usable:
                        continue
                    if key not in stocked and len(stocked) >= ceiling and not _room(session, stocked, held, dry_run):
                        continue
                    stocked.add(key)
                    held[key] = (title.title, title.year)
                    count += 1
                    if not dry_run:
                        session.add(
                            TrailerPick(
                                collection_id=row.id,
                                user_id=user.id,
                                tmdb_id=title.tmdb_id,
                                media=key[0],
                                title=title.title[:512],
                                year=title.year,
                                reason=offer.reason[:255],
                            )
                        )
                session.commit()

    if not dry_run:
        with state.sessions() as session:
            for pick in session.query(TrailerPick):
                gone = pick.collection_id not in live or (pick.collection_id, pick.user_id) not in seen
                if gone:
                    session.delete(pick)
            session.commit()
    return held


def _room(session: Session, stocked: set[Key], held: dict, dry_run: bool) -> bool:
    """Make room under the clip ceiling by giving up one clip nobody holds, oldest first."""
    chosen = {(p.media, p.tmdb_id) for p in session.query(TrailerPick)}
    for record in session.query(TrailerFile).filter(TrailerFile.state == "ready").order_by(TrailerFile.last_used_at):
        key = (record.media, record.tmdb_id)
        if key in stocked and key not in held and key not in chosen:
            stocked.discard(key)
            if not dry_run:
                record.last_used_at = datetime.min.replace(tzinfo=UTC)  # old enough to go in this pass
            return True
    return False


def _kept_picks(
    session: Session, row_id: int, user: User, leaving: set[Key], dry_run: bool
) -> dict[Key, tuple[str, int | None]]:
    """The titles this person keeps. One leaves once it is in ``leaving``, on their Watchlist or blocked, or 14 days
    after it was first offered to them."""
    listed = session.query(WatchlistTitle.media, WatchlistTitle.tmdb_id).filter(
        WatchlistTitle.user_id == user.id, WatchlistTitle.gone_at.is_(None)
    )
    leaving = leaving | {(media, tmdb_id) for media, tmdb_id in listed}
    blocked = blocked_keys(dict(user.prefs or {}))
    expired_before = datetime.now(UTC) - KEEP_FOR
    offered = {
        (o.media, o.tmdb_id): o.offered_at
        for o in session.query(PickOffer)
        .filter(PickOffer.user_id == user.id, PickOffer.channel == CHANNEL)
        .order_by(PickOffer.offered_at)
    }
    kept: dict[Key, tuple[str, int | None]] = {}
    for pick in session.query(TrailerPick).filter_by(collection_id=row_id, user_id=user.id):
        key = (pick.media, pick.tmdb_id)
        expired = key in offered and offered[key] < expired_before
        if key in leaving or is_blocked(blocked, pick.tmdb_id, MediaType(pick.media)) or expired:
            if not dry_run:
                session.delete(pick)
            continue
        kept[key] = (pick.title, pick.year)
    session.commit()
    return kept


def _make(
    state: State,
    ctx: EngineContext,
    results: dict[MediaType, Result],
    wanted: dict[Key, tuple[str, int | None]],
    outcome: Outcome,
) -> None:
    """Write and finish every wanted clip that is not ready, one folder at a time."""
    with state.sessions() as session:
        folders = folders_of(SettingsStore(session, state.secrets))
    now = datetime.now(UTC)
    unlisted = 0
    for media, result in results.items():
        if not result.ok:
            continue
        listed = ctx.plex.library_files(result.section_key, media)
        by_file = {item.file: item for item in listed}
        for key, (title, year) in sorted(wanted.items()):
            if key[0] != media.value:
                continue
            if unlisted >= _GIVE_UP_AFTER:
                outcome.problems.append("Plex isn't listing new files, so the rest wait until the next preparation")
                return
            with state.sessions() as session:
                record = session.query(TrailerFile).filter_by(media=key[0], tmdb_id=key[1]).first()
                if record and record.state in ("new", "ready") and not _made_in(record, folders[media]):
                    continue  # its old folder can't be reached; `_leave_old_folders` said so
                folder = (
                    record.folder
                    if record and record.state in ("new", "ready")
                    else files.folder_name(media, title, year, key[1])
                )
                plex_file = f"{folders[media].plex.rstrip('/').replace(chr(92), '/')}/{files.file_in(media, folder)}"
                found = by_file.get(plex_file)
                if record and record.state == "ready" and record.section_key == result.section_key and found:
                    record.last_used_at, record.rating_key = now, found.rating_key
                    session.commit()
                    continue
                if outcome.dry_run:
                    outcome.added.append(title)
                    continue
                if record is None:
                    record = TrailerFile(tmdb_id=key[1], media=key[0])
                    session.add(record)
                record.title, record.year, record.folder = title[:512], year, folder
                record.root, record.plex_root = folders[media].local, folders[media].plex
                record.section_key, record.state, record.last_used_at = result.section_key, "new", now
                session.commit()
                record_id = record.id
            in_plex = _finish_one(
                state, ctx, folders[media], media, result.section_key, record_id, folder, plex_file, outcome
            )
            unlisted = 0 if in_plex else unlisted + 1


def _finish_one(
    state: State,
    ctx: EngineContext,
    folders: Folders,
    media: MediaType,
    section_key: str,
    record_id: int,
    folder: str,
    plex_file: str,
    outcome: Outcome,
) -> bool:
    """Write one clip, have Plex scan the library, and date and label it once Plex matched it to the right title.

    Returns:
        False when Plex never listed the file.
    """
    with state.sessions() as session:
        record = session.get(TrailerFile, record_id)
        title, tmdb_id = record.title, record.tmdb_id
    try:
        files.write(folders.local, media, folder)
    except (files.TrailerFileError, OSError) as e:
        outcome.problems.append(f"{title}: {e}")
        _mark(state, record_id, "failed")
        return True
    item = _wait_for(ctx, section_key, media, plex_file)
    if item is None or item.tmdb_id != tmdb_id:
        why = "Plex matched it to a different title"
        if item is None:
            why = "Plex did not list it in time"
        elif item.tmdb_id is None:
            why = "Plex could not match it"
        outcome.problems.append(f"{title}: {why}, so its clip was removed")
        try:
            files.delete(folders.local, media, folder)
            ctx.plex.scan_library(section_key)
        except (files.TrailerFileError, OSError) as e:
            outcome.problems.append(f"{title}: {e}")
            return item is not None  # the record stays "new", so the file is still one we may delete
        _mark(state, record_id, "failed")
        return item is not None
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


def _made_in(record: TrailerFile, folders: Folders) -> bool:
    return (record.root, record.plex_root) == (folders.local, folders.plex)


def _on_file(state: State) -> tuple[dict[MediaType, Folders], list[TrailerFile]]:
    """The folder settings, and every clip recorded as being on disk."""
    with state.sessions() as session:
        folders = folders_of(SettingsStore(session, state.secrets))
        return folders, session.query(TrailerFile).filter(TrailerFile.state.in_(("new", "ready"))).all()


def _leave_old_folders(state: State, ctx: EngineContext, outcome: Outcome) -> None:
    """Take away the clips made in a folder the settings no longer name. Each is made again where it belongs."""
    folders, records = _on_file(state)
    for record in records:
        media = MediaType(record.media)
        named = folders[media]
        if _made_in(record, named):
            continue
        if record.plex_root == named.plex and files.holds_clip(named.local, media, record.folder):
            # The same folder, mounted into Shortlist at another path.
            if not outcome.dry_run:
                with state.sessions() as session:
                    session.get(TrailerFile, record.id).root = named.local
                    session.commit()
            continue
        _take_away(state, ctx, record, outcome)


def _remove(
    state: State,
    ctx: EngineContext,
    wanted: dict[Key, tuple[str, int | None]],
    owned: set[Key],
    outcome: Outcome,
) -> None:
    """Delete clips nobody holds: after 14 days, or the next day once the real title is in a library.

    A title leaves a person's row first (`_kept_picks`); the file goes on a later pass, after a build.
    """
    folders, records = _on_file(state)
    now = datetime.now(UTC)
    for record in records:
        key = (record.media, record.tmdb_id)
        due = now - record.last_used_at >= (timedelta(hours=20) if key in owned else KEEP_FOR)
        if due and key not in wanted and _made_in(record, folders[MediaType(record.media)]):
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
