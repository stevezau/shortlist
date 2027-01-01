"""Titles a person can watch now, from their own rows, for the "Ready to watch" part of the email.

Only the private rows Shortlist last delivered to that one person are read, never anybody else's or a shared row.
"""

from __future__ import annotations

from collections import Counter, deque
from collections.abc import Container, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import NamedTuple

from loguru import logger
from sqlalchemy import func
from sqlalchemy.orm import Session

from shortlist.engine.context import EngineContext
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType, is_blocked
from shortlist.engine.requests.offers import may_link
from shortlist.server.db.models import Collection, PickRow, User, WatchedTitle
from shortlist.server.prefs import blocked_keys
from shortlist.server.services.email import mix
from shortlist.server.services.people.library_access import library_keys, never_readable, visible_items
from shortlist.server.services.requests.offering import OFFER_AGAIN_AFTER
from shortlist.server.services.rows.delivery_snapshots import current_pick_ids

#: In place of a reason with something like a web address in it.
_STANDARD_REASON = "Picked for you."
#: How many of a person's last watched titles decide which libraries get the places.
_WATCHED_FOR_THE_EMAIL = 20
#: With fewer watched than this there is too little to go on, so the rows are read in their usual order.
_WATCHED_BEFORE_IT_COUNTS = 5


@dataclass(frozen=True)
class ReadyTitle:
    title: TitleRow
    reason: str

    @property
    def key(self) -> str:
        """What the record of sent titles calls it."""
        return f"{self.title.media.value}:{self.title.tmdb_id}"


class Found(NamedTuple):
    """What `ready_for` found for one person."""

    titles: list[ReadyTitle]
    #: Plex was asked about this person and answered. False when it was asked nothing, or can never be read as them.
    answered: bool = False


def ready_for(
    session: Session,
    table: LibraryTable,
    user: User,
    count: int,
    *,
    ctx: EngineContext | None,
    sent: Container[str] = (),
    media: MediaType | None = None,
    mixed: bool = False,
) -> Found | None:
    """Up to ``count`` unwatched titles from the top of ``user``'s own rows. Writes nothing; with ``ctx`` it ends the
    session's transaction before it asks Plex.

    Places are shared between libraries by the person's last 20 watched titles. Within a library the first title of
    every row comes before the second of any, in the order the rows are listed. With fewer than 5 watched titles, or
    none in a library that has a title, that second rule alone decides. Left out: what they watched or started, what
    they blocked, what ``sent`` holds (`ReadyTitle.key`), what the libraries no longer hold, and rows of titles they
    asked for themselves. With ``ctx``, also every copy in a library they cannot open or that Plex hides from them; a
    title goes while any copy of it is left.

    Args:
        session: An open session.
        table: The copy of the libraries.
        user: The person.
        count: The most titles to return.
        ctx: What Plex is asked through. Asked only when there is a title that could go, after the session's
            transaction is ended, so the caller must have nothing staged on it. None asks Plex nothing and leaves
            nothing out for it.
        sent: Titles an earlier email held.
        media: Only films, or only shows.
        mixed: One film and one show when they have both (`mix.top`).

    Returns:
        The titles and whether Plex answered about this person, or None when it could not say for them right now.
    """
    if count <= 0 or user.restriction_profile:
        return Found([])
    rows = session.query(Collection.slug).filter(
        Collection.requests_row.is_(False), Collection.watchlist_row.is_(False), Collection.trailer_row.is_(False)
    )
    place = {slug: at for at, (slug,) in enumerate(rows.order_by(Collection.sort_order, Collection.id))}
    ids = current_pick_ids(session, user_id=user.id).get(user.id, set())
    picks = [
        pick
        for pick in session.query(PickRow).filter(PickRow.id.in_(ids), PickRow.rating_key > 0)
        if pick.collection_slug in place
    ]
    picks.sort(key=lambda pick: (pick.rank, place[pick.collection_slug], pick.section_key, pick.id))
    seen = session.query(WatchedTitle.media_type, WatchedTitle.tmdb_id).filter(WatchedTitle.user_id == user.id)
    watched = {(media, tmdb_id) for media, tmdb_id in seen}
    blocked = blocked_keys(dict(user.prefs or {}))
    held = {row.rating_key: row for row in table.get([pick.rating_key for pick in picks])}

    copies: list[tuple[str, ReadyTitle]] = []
    for pick in picks:
        title = held.get(pick.rating_key)
        # A Plex key can be given to another title once its own is deleted.
        if title is None or (title.media.value, title.tmdb_id) != (pick.media_type, pick.tmdb_id):
            continue
        if media not in (None, title.media):
            continue
        if pick.watched_at is not None or (pick.media_type, pick.tmdb_id) in watched:
            continue
        if is_blocked(blocked, pick.tmdb_id, MediaType(pick.media_type)):
            continue
        ready = ReadyTitle(title, _STANDARD_REASON if may_link(pick.reason) else pick.reason)
        if ready.key not in sent:
            copies.append((pick.section_key, ready))
    answered = False
    if ctx is not None and copies:
        session.commit()  # no database connection is held while Plex is waited for
        openable = _openable(ctx, user, copies)
        if openable is None:
            return None
        copies, answered = openable
    ranked: dict[str, tuple[str, ReadyTitle]] = {}
    for library, ready in copies:
        ranked.setdefault(ready.key, (library, ready))
    shared = _by_library(list(ranked.values()), _recently_watched(session, user.id))
    titles = mix.top(shared, count, kind=lambda ready: ready.title.media, usable=lambda ready: ready, mix=mixed)
    return Found(titles, answered)


def _openable(
    ctx: EngineContext, user: User, copies: list[tuple[str, ReadyTitle]]
) -> tuple[list[tuple[str, ReadyTitle]], bool] | None:
    """Those of ``copies`` this person can open on Plex and whether it answered about them (`Found.answered`), or None
    when it could not say."""
    libraries = library_keys(ctx, user)
    if libraries is None:
        if not never_readable(ctx, user):
            return None
        logger.info("person {} gets no titles ready to watch, as Plex can never be read as them", user.id)
        return [], False
    # The title's own library: a pick can be on record with none.
    kept = [(library, ready) for library, ready in copies if ready.title.section_key in libraries]
    if closed := len(copies) - len(kept):
        logger.info("person {}'s email leaves out {} titles in libraries they cannot open", user.id, closed)
    if not kept:
        return [], True
    shown = visible_items(ctx, user, list(dict.fromkeys(ready.title.rating_key for _, ready in kept)))
    if shown is None:
        return None
    seen = [(library, ready) for library, ready in kept if ready.title.rating_key in shown]
    if hidden := len(kept) - len(seen):
        logger.info("person {}'s email leaves out {} titles Plex hides from them", user.id, hidden)
    return seen, True


def _recently_watched(session: Session, user_id: int) -> Counter[str]:
    """How many of this person's last watched titles each library holds."""
    # History copied onto a watching account keeps its real date in `source_viewed_at` (see that column).
    newest = func.coalesce(WatchedTitle.source_viewed_at, WatchedTitle.viewed_at)
    rows = (
        session.query(WatchedTitle.section_key)
        .filter(WatchedTitle.user_id == user_id)
        # The id keeps the preview and the send the same when two dates are equal.
        .order_by(newest.desc(), WatchedTitle.id.desc())
        .limit(_WATCHED_FOR_THE_EMAIL)
    )
    return Counter(section_key for (section_key,) in rows)


def _by_library(ranked: Sequence[tuple[str, ReadyTitle]], watched: Counter[str]) -> list[ReadyTitle]:
    """The titles with places shared between libraries by what was watched lately."""
    if watched.total() < _WATCHED_BEFORE_IT_COUNTS:
        return [ready for _, ready in ranked]
    queues: dict[str, deque[ReadyTitle]] = {}
    rest: list[ReadyTitle] = []
    for library, ready in ranked:
        if watched[library] > 0:
            queues.setdefault(library, deque()).append(ready)
        else:
            rest.append(ready)
    shared: list[ReadyTitle] = []
    taken: Counter[str] = Counter()
    while queues:
        # `max` returns the first of equals, so a tie goes to the library that comes first in the usual order.
        library = max(queues, key=lambda key: watched[key] / (2 * taken[key] + 1))
        shared.append(queues[library].popleft())
        taken[library] += 1
        if not queues[library]:
            del queues[library]
    return shared + rest


def still_recent(sent: Mapping[str, str] | None, today: date) -> dict[str, str]:
    """``{ReadyTitle.key: day it was sent}``, without the days old enough for the title to be sent again."""
    return {key: day for key, day in (sent or {}).items() if today - date.fromisoformat(day) < OFFER_AGAIN_AFTER}
