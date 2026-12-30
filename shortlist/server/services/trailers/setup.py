"""Turning Row in Plex on and off: the folder and libraries it uses, the settings it needs and the row itself."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_clips import folder_below
from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.clients.seerr import SeerrClient
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType
from shortlist.server.catalogs.templates import get_template_definition
from shortlist.server.db.models import TRAILER_ON_DISK, Collection, TrailerFile
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.convergence import schedule_rebuild_step
from shortlist.server.services.requests.watchlists import MODE_KEY
from shortlist.server.services.rows.models import CollectionIn
from shortlist.server.services.rows.mutations import create_row_in_session, save_row_edit
from shortlist.server.services.settings.mutations import save_settings_in_session
from shortlist.server.services.trailers import files
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.folder import NAME, SharedFolder, find, places, prove
from shortlist.server.settings_store import SettingsStore

SAFE_MODE = "Safe mode is on, so nothing can change in Plex. Remove SHORTLIST_DRY_RUN and restart Shortlist."
_KEEPS_TRASH = (
    "Plex keeps deleted titles in your libraries. In Plex, open Settings, Library, and switch on Empty trash "
    "automatically after every scan."
)


class NotReady(RuntimeError):
    """The row can't be turned on or off now. The message is for the owner."""


@dataclass
class Look:
    """What Shortlist found, before anything is written."""

    #: Each kind's libraries as ``(key, title)``.
    libraries: dict[MediaType, list[tuple[str, str]]]
    chosen: dict[MediaType, str]
    #: The folders both can open, best first.
    shared: list[SharedFolder]
    #: A folder of the owner's, as Plex sees it, to add to Shortlist when there is no shared one.
    to_share: str
    #: What stands in the way, in the owner's words.
    needs: list[str] = field(default_factory=list)


def look(state: State, ctx: EngineContext, *, chosen: Mapping[MediaType, str] | None = None, given: str = "") -> Look:
    """Find the libraries and a folder for the clips. Writes nothing.

    Args:
        state: The app state.
        ctx: The connected server.
        chosen: The libraries the owner chose; None for the ones in use, or else the largest of each kind.
        given: The folder as Shortlist sees it, when the owner typed one.
    """
    sections = ctx.plex.sections()
    libraries = {media: [(str(s.key), s.title) for s in sections if section_kind(s) is media] for media in MediaType}
    with state.sessions() as session:
        setup = trailer_state.setup_of(session)
    if chosen is None:
        chosen = setup.libraries if setup.on else _largest(sections)
    chosen = {media: key for media, key in chosen.items() if key in {found for found, _ in libraries[media]}}
    if setup.on:  # the clips are there already
        shared = [SharedFolder(str(Path(setup.local).parent), setup.plex.removesuffix(NAME).rstrip("/\\"))]
        candidates = []
    else:
        # An earlier install may have left its clips folder in a library.
        own = {str(s.key): [path for path in s.locations if NAME not in path] for s in sections}
        candidates = places(
            [path for found in own.values() for path in found], [path for key in chosen.values() for path in own[key]]
        )
        shared = find(ctx.plex, candidates, given=given.strip())
    needs = [SAFE_MODE] if ctx.config.dry_run else []
    if not ctx.plex.empties_trash():
        needs.append(_KEEPS_TRASH)
    if problem := _seerr_problem(state, chosen, libraries):
        needs.append(problem)
    return Look(libraries, dict(chosen), shared, next(iter(candidates), ""), needs)


def _largest(sections: list) -> dict[MediaType, str]:
    by_size = sorted(sections, key=lambda s: (-int(s.totalSize or 0), int(s.key)))
    return {section_kind(s): str(s.key) for s in reversed(by_size)}


def _seerr_problem(
    state: State, chosen: Mapping[MediaType, str], libraries: dict[MediaType, list[tuple[str, str]]]
) -> str:
    """Seerr takes a film's clip for the film, so a request for it would never be sent."""
    key = chosen.get(MediaType.MOVIE)
    sources = state.run_service.build_request_sources_only()[0]
    if key is None or not (sources and sources.overseerr):
        return ""
    try:
        listed = SeerrClient(sources.overseerr).scanned_libraries()
    except Exception as e:
        logger.warning("trailers: Overseerr's libraries could not be read ({})", describe_error(e))
        return "Overseerr didn't answer, so Shortlist can't tell which libraries it scans. Check its connection."
    if not any(str(found.get("id")) == key and found.get("enabled") for found in listed):
        return ""
    title = dict(libraries[MediaType.MOVIE])[key]
    return f"Overseerr scans {title}, so it would take every clip for a film you have. Use a library it doesn't scan."


def turn_on(
    state: State, ctx: EngineContext, *, libraries: Mapping[MediaType, str], given: str, actor: dict
) -> list[dict]:
    """Make the clips folder, switch on what the row needs, and queue the first clips. Also changes the libraries of
    a row that is on.

    Returns:
        The local steps the caller applies once this is saved.

    Raises:
        NotReady: Something has to be sorted out first. Nothing changed.
    """
    with state.sessions() as session:
        before = trailer_state.setup_of(session)
    found = look(state, ctx, chosen=libraries, given=given)
    if not found.chosen:
        raise NotReady("Choose a library for films or for TV.")
    if found.needs:
        raise NotReady(found.needs[0])
    shared, problem = None, "Shortlist and Plex have no folder they can both open."
    # The folder of last time first: its clips and its place in the libraries may not be gone yet.
    for candidate in sorted(found.shared, key=lambda shared: str(Path(shared.local) / NAME) != before.local):
        if not (problem := prove(ctx.plex, candidate)):
            shared = candidate
            break
    if shared is None:
        raise NotReady(problem)
    setup = trailer_state.Setup(
        on=True, local=str(Path(shared.local) / NAME), plex=folder_below(shared.plex, NAME), libraries=found.chosen
    )
    if before.local and before.local != setup.local:
        raise NotReady("The clips from last time are still being removed. Try again in a minute.")
    names = {media.value: dict(found.libraries[media])[key] for media, key in found.chosen.items()}
    with trailer_state.FOLDER_LOCK, state.sessions() as session:
        _set_up_folders(state, setup)
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        store = SettingsStore(session, state.secrets)
        needed = {} if store.get("requests.enabled") else {"requests.enabled": True}
        if store.get(MODE_KEY) == "off":
            needed[MODE_KEY] = "wait"
        steps = [schedule_rebuild_step()]
        if needed:
            steps += save_settings_in_session(session, state.secrets, needed, actor=actor)[0].steps
        # Once on, the row is the owner's to switch off or delete.
        needs_row = not before.on and not _rows(session, enabled=True)
        off = _rows(session, enabled=False) if needs_row else []
        if needs_row and not off:
            template = get_template_definition("trailers", str(store.get("row.language")))
            create_row_in_session(session, state.secrets, CollectionIn(**template.values))
        trailer_state.update_in_transaction(
            session,
            on=True,
            folder={"local": setup.local, "plex": setup.plex},
            libraries={media.value: key for media, key in setup.libraries.items()},
            names=names,
            first=not before.on or bool(trailer_state.read(session).get("first")),
            waiting=0,
        )
        add_audit(session, "trailers.turn_on", "info", folder=setup.plex, libraries=names, actor=actor)
        jobs.enqueue_in_session(session, "trailers.prepare")
        session.commit()
    if not before.local:
        # Plex may still list the clips of an install whose settings are lost, and one Shortlist doesn't know looks like
        # another tool's.
        for section in ctx.plex.sections():
            folder = setup.plex_root(section_kind(section))
            if folder in section.locations:
                with contextlib.suppress(Exception):  # the library's next scan does it too
                    ctx.plex.scan_folder(section.key, folder)
    return steps + _switch_rows(state, off[:1], actor, enabled=True)


def turn_off(state: State, *, actor: dict) -> list[dict]:
    """Switch the row off and queue the removal of every clip and of the clips folder.

    Returns:
        The local steps the caller applies once this is saved.
    """
    with state.sessions() as session:
        rows = _rows(session, enabled=True)
    steps = _switch_rows(state, rows, actor, enabled=False)
    with state.sessions() as session:
        trailer_state.update_in_transaction(session, on=False, first=False, waiting=0)
        add_audit(session, "trailers.turn_off", "info", actor=actor)
        jobs.enqueue_in_session(session, "trailers.prepare")
        session.commit()
    return steps


def _rows(session, *, enabled: bool) -> list[int]:
    found = session.query(Collection.id).filter(Collection.trailer_row, Collection.enabled.is_(enabled))
    return [row_id for (row_id,) in found.order_by(Collection.id)]


def _switch_rows(state: State, rows: list[int], actor: dict, *, enabled: bool) -> list[dict]:
    steps: list[dict] = []
    for row_id in rows:
        with state.sessions() as session:
            steps += save_row_edit(session, state.secrets, row_id, {"enabled": enabled}, actor=actor)[1]
            session.commit()
    return steps


def _set_up_folders(state: State, setup: trailer_state.Setup) -> None:
    """Make the folder of each kind, without the clips an earlier install left there: nothing would ever remove them."""
    with state.sessions() as session:
        recorded = session.query(TrailerFile.root, TrailerFile.folder).filter(TrailerFile.state.in_(TRAILER_ON_DISK))
        known = {(root, folder) for root, folder in recorded}
    for media in MediaType:
        root = setup.root(media)
        files.set_up(root)
        for folder in files.leftover_clips(root, media):
            if (root, folder) not in known:
                files.delete(root, media, folder)
