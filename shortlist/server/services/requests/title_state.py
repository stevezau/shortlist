"""What is already known about a missing title, for every channel that offers or asks for one."""

from __future__ import annotations

from collections.abc import Iterable

from loguru import logger
from sqlalchemy import ColumnElement, Select, select, true
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.library.reader import refresh_library
from shortlist.engine.models import TRAILER_SOURCE, MediaType
from shortlist.server.db.models import PickRow, RequestCandidate, User, WatchedTitle, WatchlistTitle
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.services.requests.actions import durable_handled_requests

#: ``(media, tmdb id)``, the pair a title is stored under.
Key = tuple[str, int]


def owned_titles(state: State, keys: Iterable[Key], *, refresh: bool = True, followed: bool = False) -> set[Key] | None:
    """Which of these titles a library holds, or None when the libraries could not all be read.

    ``refresh=False`` is for a page: it answers from the copy the library job keeps. Listing a big library again
    takes most of a minute, so only something about to act on the answer waits for it. ``followed`` (see
    `library.index.is_followed`) spares it that wait while the copy already has every change Plex reported.
    """
    try:
        ctx = state.run_service.build_context(dry_run=False, plex_only=True)
        table = ctx.library_table
        sections = ctx.plex.sections()
        if refresh and refresh_library(table, ctx.plex, sections, followed=followed).failed:
            return None
        libraries = {str(s.key) for s in sections}
        if not libraries or not libraries <= table.section_keys():
            return None
        keys = list(keys)
        return {
            (media.value, row.tmdb_id)
            for media in MediaType
            for row in table.by_tmdb(media, [tmdb_id for kind, tmdb_id in keys if kind == media.value], libraries)
        }
    except Exception as e:
        logger.warning("requests: the libraries could not be read ({})", describe_error(e))
        return None


def handled_titles(session: Session) -> set[Key]:
    """Titles already sent, declined or claimed by a send."""
    decided = session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id).filter(
        RequestCandidate.status.in_(("sent", "rejected"))
    )
    handled = {(media, tmdb_id) for media, tmdb_id in decided}
    return handled | {(key.media_type.value, key.tmdb_id) for key in durable_handled_requests(session)}


def waiting_titles(session: Session) -> set[Key]:
    """Titles on the Requests page the owner has not decided on."""
    waiting = session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id).filter_by(status="pending")
    return {(media, tmdb_id) for media, tmdb_id in waiting}


def past_suggesting(session: Session) -> set[Key]:
    """The titles on file that are more than a suggestion: waiting, sent or rejected."""
    known = session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id).filter(
        RequestCandidate.status != "suggested"
    )
    return {(media, tmdb_id) for media, tmdb_id in known}


def watchlisted() -> Select:
    """Watchlist entries that count: still listed, by someone switched on and on the server."""
    return (
        select(WatchlistTitle)
        .join(User, User.id == WatchlistTitle.user_id)
        .where(WatchlistTitle.gone_at.is_(None), *BUILT_FOR)
    )


def asked_for() -> ColumnElement[bool]:
    """True for a request that waits and is on somebody's Watchlist now."""
    listed = watchlisted().where(
        WatchlistTitle.tmdb_id == RequestCandidate.tmdb_id, WatchlistTitle.media == RequestCandidate.media_type
    )
    return (RequestCandidate.status == "pending") & listed.correlate(RequestCandidate).exists()


def once_held(session: Session, keys: Iterable[Key]) -> set[Key]:
    """Titles Shortlist has seen in a library before: one that is missing now was deleted."""
    ids = [tmdb_id for _, tmdb_id in keys]
    seen: set[Key] = set()
    # A trailer row's picks are titles the server never held.
    for model, held in ((PickRow, PickRow.sources != TRAILER_SOURCE), (WatchedTitle, true())):
        rows = session.query(model.media_type, model.tmdb_id).filter(model.tmdb_id.in_(ids), held).distinct()
        seen |= {(media, tmdb_id) for media, tmdb_id in rows}
    return seen
