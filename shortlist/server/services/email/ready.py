"""Titles a person can watch now, from their own rows, for the "Ready to watch" part of the email.

Only the private rows Shortlist last delivered to that one person are read, never anybody else's or a shared row.
"""

from __future__ import annotations

from collections.abc import Container, Mapping
from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType, is_blocked
from shortlist.engine.requests.offers import may_link
from shortlist.server.db.models import Collection, PickRow, User, WatchedTitle
from shortlist.server.prefs import blocked_keys
from shortlist.server.services.email import mix
from shortlist.server.services.requests.offering import OFFER_AGAIN_AFTER
from shortlist.server.services.rows.delivery_snapshots import current_pick_ids

#: In place of a reason with something like a web address in it.
_STANDARD_REASON = "Picked for you."


@dataclass(frozen=True)
class ReadyTitle:
    title: TitleRow
    reason: str

    @property
    def key(self) -> str:
        """What the record of sent titles calls it."""
        return f"{self.title.media.value}:{self.title.tmdb_id}"


def ready_for(
    session: Session,
    table: LibraryTable,
    user: User,
    count: int,
    *,
    sent: Container[str] = (),
    media: MediaType | None = None,
    mixed: bool = False,
) -> list[ReadyTitle]:
    """Up to ``count`` unwatched titles from the top of ``user``'s own rows. Writes nothing.

    The first title of every row comes before the second of any, in the order the rows are listed. Left out: what
    they watched or started, what they blocked, what ``sent`` holds (`ReadyTitle.key`), what the libraries no longer
    hold, and rows of titles they asked for themselves.

    Args:
        session: An open session.
        table: The copy of the libraries.
        user: The person.
        count: The most titles to return.
        sent: Titles an earlier email held.
        media: Only films, or only shows.
        mixed: One film and one show when they have both (`mix.top`).
    """
    if count <= 0 or user.restriction_profile:
        return []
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

    ranked: dict[str, ReadyTitle] = {}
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
            ranked.setdefault(ready.key, ready)
    return mix.top(
        list(ranked.values()), count, kind=lambda ready: ready.title.media, usable=lambda ready: ready, mix=mixed
    )


def still_recent(sent: Mapping[str, str] | None, today: date) -> dict[str, str]:
    """``{ReadyTitle.key: day it was sent}``, without the days old enough for the title to be sent again."""
    return {key: day for key, day in (sent or {}).items() if today - date.fromisoformat(day) < OFFER_AGAIN_AFTER}
