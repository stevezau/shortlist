"""Connecting a replacement Plex server, for when a reinstalled Plex has a new machine id.

The same Plex account must own both. Settings, people, rows and history stay; what named the old server's items and
libraries is retired (`old_server_records`). Nothing here writes to Plex or plex.tv: the next run builds the rows on
the new server, in the usual leak-safe order.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal
from xml.etree import ElementTree

import httpx
from loguru import logger
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.plextv import PlexTvClient
from shortlist.server.db.models import (
    TRAILER_ON_DISK,
    Collection,
    Job,
    PickRow,
    RunSharedRow,
    SeasonDef,
    Server,
    Theme,
    TrailerFile,
    User,
    WatchedTitle,
)
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.backup import take_backup
from shortlist.server.services.library import live as library_live
from shortlist.server.services.report_cache import invalidate_report_cache
from shortlist.server.services.settings.connection_choices import invalidate_plex_reads
from shortlist.server.services.setup.linked_server import ask_identity, linked_server, machine_id_of
from shortlist.server.services.setup.old_server_records import (
    configured_library_keys,
    retire_old_server,
    rows_switched_off,
)
from shortlist.server.services.setup.server_link import ServerChoice, confirm_choice, write_link
from shortlist.server.services.themes import library_index
from shortlist.server.services.trailers import check as trailer_check
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.watching.cache import PREVIOUS_SECTION
from shortlist.server.settings_store import SettingsStore

ReplaceRefusal = Literal[
    "not_linked",
    "same_server",
    "not_owned",
    "still_has_rows",
    "plextv_unreachable",
    "server_unreachable",
    "busy",
    "backup_failed",
    "changed",
]

#: How many shared rows' run records are searched for a library's name.
_RUNS_READ = 500
UNKNOWN_LIBRARY = "A library Shortlist no longer knows the name of"
_STILL_HAS_ROWS = (
    "Your current Plex server still answers and may still have Shortlist's rows. Uninstall first, so they come off "
    "it, then try again."
)
_BUSY = "Shortlist is busy. Wait for the run or job in progress to finish, then try again."
_TRAILER_LIBRARY = {"movie": "Trailer library for films", "show": "Trailer library for shows"}


class ReplaceRefused(Exception):
    """Nothing was changed; the message says why and is safe to show."""

    def __init__(self, reason: ReplaceRefusal, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass
class ReplacePlan:
    """What the replacement costs, shown before it is done."""

    libraries_missing: list[str] = field(default_factory=list)
    rows_switched_off: list[str] = field(default_factory=list)
    rows_off: int = 0
    people_without_access: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Linked:
    machine_id: str
    owner_account_id: int | None
    url: str
    token: str


@dataclass(frozen=True)
class _Planned:
    plan: ReplacePlan
    #: Old section key -> new section key.
    libraries: dict[str, str]
    #: ``movie``/``show`` -> the new server's trailer library.
    trailer_libraries: dict[str, str]


async def replace_server(
    state: State,
    choice: ServerChoice,
    *,
    token: str,
    dry_run: bool,
    actor: dict,
    rebuild_schedule: Callable[[], None],
) -> ReplacePlan:
    """Point this install at ``choice``, a server the linked server's owner also owns.

    The caller has checked that the address is allowed.

    Args:
        state: The app state.
        choice: The new server.
        token: The owner's Plex token.
        dry_run: Report what would happen and change nothing.
        actor: Who asked, for the audit row.
        rebuild_schedule: Re-derives the scheduled jobs from the database.

    Returns:
        What is (or would be) lost.

    Raises:
        ReplaceRefused: This cannot be done now; nothing was changed.
        LinkRefused: The account doesn't own that server, or it couldn't be confirmed.
    """
    old = await asyncio.to_thread(_linked, state)
    if old is None:
        raise ReplaceRefused("not_linked", "Shortlist is not linked to a Plex server yet. Finish setup first.")
    if choice.machine_id == old.machine_id:
        raise ReplaceRefused(
            "same_server",
            "That is the server Shortlist already uses. If its address changed, edit it under Settings → Connections.",
        )
    if choice.owner_account_id != old.owner_account_id:
        raise ReplaceRefused("not_owned", "The new server must belong to the Plex account that owns Shortlist.")
    await confirm_choice(state, choice, token=token)
    await asyncio.to_thread(_refuse_a_server_still_holding_rows, old)
    planned = await asyncio.to_thread(_plan, state, choice, token)
    if dry_run:
        return planned.plan

    # Asked before waiting for the lock too: a run holds it for hours, and a request must not.
    await asyncio.to_thread(_refuse_if_busy_now, state)
    async with jobs.plex_writer_lock():
        await asyncio.to_thread(_refuse_if_busy_now, state)
        if await asyncio.to_thread(take_backup, state.config_dir, label="pre-replace") is None:
            raise ReplaceRefused(
                "backup_failed",
                "Couldn't save a backup, so nothing was changed. Check that /config has free space.",
            )
        # Dropped before the commit and again after it. A play takes a minute to be stored, so nothing tracked
        # before can write an old item key over the retired ones, and the second drop reads the new settings.
        await _reconnect_watch_stream(state)
        await asyncio.to_thread(_commit, state, old, choice, token, planned, actor)
        library_index.forget()
    state.pending_plex_tokens.clear()
    await _catch_up(state, rebuild_schedule)
    logger.info("setup: connected a replacement Plex server")
    return planned.plan


def _linked(state: State) -> _Linked | None:
    with state.sessions() as session:
        server = linked_server(session)
        if server is None:
            return None
        store = SettingsStore(session, state.secrets)
        url, token = str(store.get("plex.url") or ""), str(store.get("plex.token") or "")
        return _Linked(server.machine_id, server.owner_account_id, url, token)


def _refuse_a_server_still_holding_rows(old: _Linked) -> None:
    """Rows left on a server Shortlist forgets would have no one to remove them, or keep them hidden.

    Unreachable, or answering as another machine, is the usual case here: there is nothing to ask.
    """
    try:
        answering = machine_id_of(_old_identity(old.url))
    except (httpx.HTTPError, httpx.InvalidURL, ElementTree.ParseError) as e:
        logger.info("replace server: the current server does not answer ({})", type(e).__name__)
        return
    if answering != old.machine_id:
        return
    try:
        rows = PlexClient(old.url, old.token, follow_redirects=False).owned_row_surfaces(flags=False)
    except Exception as e:
        logger.warning("replace server: the current server's rows could not be read ({})", type(e).__name__)
        raise ReplaceRefused("still_has_rows", _STILL_HAS_ROWS) from e
    if rows:
        raise ReplaceRefused("still_has_rows", _STILL_HAS_ROWS)


def _old_identity(url: str) -> httpx.Response:
    """`/identity` of the server being replaced, asked twice when a slow or erroring one may be alive.

    A proxy in front of a dead Plex answers 502 or 503 for ever, so neither refuses.
    """
    try:
        answer = ask_identity(url)
        if answer.status_code < 500:
            return answer
    except httpx.ReadTimeout:
        pass
    time.sleep(2)
    return ask_identity(url)


def _plan(state: State, choice: ServerChoice, token: str) -> _Planned:
    sections, trailer_libraries, missing_trailers = _read_new_server(state, choice, token)
    people = _people_without_access(state, choice, token)
    with state.sessions() as session:
        configured = configured_library_keys(session)
        old = {key: _old_library(session, key) for key in configured | _watched_library_keys(session)}
        libraries = _match(old, sections)
        missing = {(old[key] or (UNKNOWN_LIBRARY, None))[0] for key in configured if key not in libraries}
        plan = ReplacePlan(
            libraries_missing=[*sorted(missing), *missing_trailers],
            rows_switched_off=rows_switched_off(session, libraries),
            rows_off=session.query(Collection).filter(Collection.enabled.is_(False)).count(),
            people_without_access=people,
        )
    return _Planned(plan, libraries, trailer_libraries)


def _read_new_server(state: State, choice: ServerChoice, token: str) -> tuple[list[tuple], dict[str, str], list[str]]:
    """The new server's libraries as ``(key, name, type)``, the trailer libraries that pass their check, and the
    names to report for kinds that have clips on disk but no such library.
    """
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        on_disk = set(
            session.scalars(select(TrailerFile.media).where(TrailerFile.state.in_(TRAILER_ON_DISK)).distinct())
        )
        uses_trailers = bool(on_disk or trailer_state.read(session).get("libraries"))
        folders = trailer_check.folders_of(store) if uses_trailers else {}
    try:
        plex = PlexClient(choice.plex_url, token, follow_redirects=False)
        sections = [(str(s.key), s.title, s.type) for s in plex.sections()]
    except Exception as e:
        logger.warning("replace server: the new server's libraries could not be read ({})", type(e).__name__)
        raise ReplaceRefused("server_unreachable", "Couldn't read the new server's libraries. Try again.") from e
    accepted = {}
    for media, folder in folders.items():
        if not folder.set:
            continue
        result = trailer_check.check_media(plex, media, folder, seerr=None, set_up=False)
        if result.ok:
            accepted[media.value] = result.section_key
    return sections, accepted, [name for kind, name in _TRAILER_LIBRARY.items() if kind in on_disk - set(accepted)]


def _people_without_access(state: State, choice: ServerChoice, token: str) -> list[str]:
    """Shared people who are on, and whom the new server is not shared with."""
    try:
        shared = PlexTvClient(token, choice.machine_id).shared_server_tokens()
    except (httpx.HTTPError, ElementTree.ParseError) as e:
        logger.warning("replace server: plex.tv's shares could not be read ({})", type(e).__name__)
        raise ReplaceRefused(
            "plextv_unreachable", "Couldn't ask plex.tv who the new server is shared with. Try again."
        ) from e
    with state.sessions() as session:
        people = session.query(User).filter(
            User.enabled, User.removed_at.is_(None), User.departed_at.is_(None), User.user_type == "shared"
        )
        return sorted(user.display_name for user in people if user.plex_account_id not in shared)


def _watched_library_keys(session: Session) -> set[str]:
    """Every library with watch history, whether or not a row is limited to it."""
    kept_aside = WatchedTitle.section_key.startswith(PREVIOUS_SECTION)
    return set(session.scalars(select(WatchedTitle.section_key).where(~kept_aside).distinct()))


def _old_library(session: Session, key: str) -> tuple[str, str | None] | None:
    """The name, and where known the type, of the old server's library ``key``."""
    # Only picks of the current server: an earlier replacement retired older ones to keys below zero, and their
    # section keys named the server before.
    pick = (
        session.query(PickRow.library, PickRow.media_type)
        .filter(PickRow.section_key == key, PickRow.library != "", PickRow.rating_key > 0)
        .order_by(PickRow.id.desc())
        .first()
    )
    if pick:
        return pick.library, pick.media_type
    watched = (
        session.query(WatchedTitle.library, WatchedTitle.media_type)
        .filter(WatchedTitle.section_key == key, WatchedTitle.library != "")
        .order_by(WatchedTitle.viewed_at.desc())
        .first()
    )
    if watched:
        return watched.library, watched.media_type
    # A shared row's picks are kept only with its run, so a library nobody has watched is named there.
    for (breakdown,) in session.query(RunSharedRow.breakdown).order_by(RunSharedRow.run_id.desc()).limit(_RUNS_READ):
        for entry in breakdown or []:
            named = entry.get("library_title") if str(entry.get("library_key")) == key else None
            if named and (entry.get("rating_key") or 0) > 0:
                return named, None
    for model in (SeasonDef, Theme):
        for record in session.query(model):
            for entry in record.collections or []:
                if str(entry.get("section_key")) == key and entry.get("section_title"):
                    return entry["section_title"], None
    return None


def _match(old: Mapping[str, tuple[str, str | None] | None], sections: list[tuple]) -> dict[str, str]:
    """Old key -> new key, only where exactly one new library has that name and type."""
    matched = {}
    for key, known in old.items():
        if known is None:
            continue
        name, media = known
        found = [
            new_key
            for new_key, title, kind in sections
            if title.strip().casefold() == name.strip().casefold() and media in (None, kind)
        ]
        if len(found) == 1:
            matched[key] = found[0]
    return matched


def _refuse_if_busy(state: State, session: Session) -> None:
    if state.run_service.is_running() or session.query(Job.id).filter(Job.status == "running").first():
        raise ReplaceRefused("busy", _BUSY)


def _refuse_if_busy_now(state: State) -> None:
    with state.sessions() as session:
        _refuse_if_busy(state, session)


def _commit(state: State, old: _Linked, choice: ServerChoice, token: str, planned: _Planned, actor: dict) -> None:
    """Retire the old server and link the new one, all or nothing."""
    with state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # nothing may start between these checks and the writes
        server = linked_server(session)
        if server is None or server.machine_id != old.machine_id:
            raise ReplaceRefused("changed", "The linked server changed while this was being checked. Try again.")
        _refuse_if_busy(state, session)
        retire_old_server(session, old.machine_id, planned.libraries, trailer_libraries=planned.trailer_libraries)
        # An older version's setup could link a second server, and it may be this one: `machine_id` is unique.
        session.execute(delete(Server).where(Server.id != server.id))
        write_link(session, state.secrets, server, choice, token)
        add_audit(
            session,
            "system.server_replaced",
            "info",
            rows_switched_off=planned.plan.rows_switched_off,
            libraries_missing=planned.plan.libraries_missing,
            actor=actor,
        )
        # Last, so a refusal above leaves the copy in place. Before the commit, so a crash just after it can't leave
        # the old server's titles in the table.
        _drop_library_table(state)
        session.commit()


async def _reconnect_watch_stream(state: State) -> None:
    stream = getattr(state, "watch_stream", None)
    if stream is not None:
        await stream.reconnect()


def _drop_library_table(state: State) -> None:
    if (table := state.run_service.library_table) is not None:
        table.drop_sections(keep=())


def _queue_trailers(state: State) -> None:
    with state.sessions() as session:
        row_on = session.query(Collection.id).filter(Collection.enabled, Collection.trailer_row).first()
        clips = session.query(TrailerFile.id).filter(TrailerFile.state.in_(TRAILER_ON_DISK)).first()
        if row_on is None and clips is None:
            return
    jobs.enqueue(state.sessions, "trailers.prepare")


async def _catch_up(state: State, rebuild_schedule: Callable[[], None]) -> None:
    """Forget what this process still holds about the old server. The replacement is done, so nothing here raises."""

    def attempt(what: str, step: Callable[[], object]) -> None:
        try:
            step()
        except Exception as e:
            logger.warning("replace server: could not refresh the {} ({})", what, type(e).__name__)

    # The copy of the libraries was dropped, and nothing can be searched or compared until it is read again.
    await asyncio.to_thread(attempt, "library read", lambda: library_live.queue_index(state.sessions))
    await asyncio.to_thread(attempt, "trailer job", lambda: _queue_trailers(state))
    attempt("Plex reads", lambda: invalidate_plex_reads(state))
    attempt("report cache", invalidate_report_cache)
    attempt("schedule", rebuild_schedule)
    await _reconnect_watch_stream(state)
    if (new_accounts := getattr(state, "new_accounts", None)) is not None:
        await new_accounts.reconnect()
