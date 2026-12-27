"""Who asked: the titles people added to their Plex Watchlist, and what Shortlist had shown them first."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, text
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.server.db.models import PickOffer, RequestCandidate, User, WatchedTitle, WatchlistTitle, iso_utc
from shortlist.server.services.requests.title_state import Key, owned_titles
from shortlist.server.services.requests.watchlists import titles_apps_have

#: How many of the newest adds are listed.
LATEST = 50

#: Which request status an add is listed under, when no library holds the title.
_STATE_OF_STATUS = {"sent": "sent", "rejected": "rejected", "pending": "waiting"}


def who_asked(state: State, days: int | None) -> dict:
    """Count what people were shown and what they added, over the last ``days`` days or all time.

    Titles that were on a Watchlist the first time it was read (``already_listed``) are left out: when they were
    added is not known.

    Args:
        state: The app state.
        days: How far back to count, or None for all time.

    Returns:
        ``totals``, ``people`` and ``latest``. Every ``in_library`` is None when the libraries can't be read.
    """
    since = None if days is None else datetime.now(UTC) - timedelta(days=days)
    added = [WatchlistTitle.already_listed.is_(False)]
    if since is not None:
        added.append(WatchlistTitle.first_seen_at >= since)

    with state.sessions() as session:
        session.execute(text("BEGIN"))  # one snapshot for every read below
        adds = (
            session.query(WatchlistTitle)
            .filter(*added)
            .order_by(WatchlistTitle.first_seen_at.desc(), WatchlistTitle.id.desc())
            .all()
        )
        offers = (
            session.query(
                PickOffer.user_id, PickOffer.media, PickOffer.tmdb_id, PickOffer.channel, PickOffer.offered_at
            )
            .order_by(PickOffer.offered_at, PickOffer.id)
            .all()
        )
        watched = _watched_after_adding(session, added)
        statuses = _request_statuses(session, added)
        in_apps = titles_apps_have(session)
        names = {u.id: u.display_name or u.username for u in session.query(User)}

    # Outside the session: reading the libraries talks to Plex and opens sessions of its own.
    keys = {(a.media, a.tmdb_id) for a in adds}
    owned = owned_titles(state, keys, refresh=False) if keys else set()

    shown = {(o.user_id, o.media, o.tmdb_id) for o in offers if since is None or o.offered_at >= since}
    offers_of: dict[tuple[int, str, int], list] = {}
    for offer in offers:
        offers_of.setdefault((offer.user_id, offer.media, offer.tmdb_id), []).append(offer)
    # Oldest first above, so the last one kept is the latest offer before the add.
    after: dict[int, str] = {}
    for add in adds:
        for offer in offers_of.get((add.user_id, add.media, add.tmdb_id), []):
            if offer.offered_at < add.first_seen_at:
                after[add.id] = offer.channel

    return {
        "totals": {
            "shown": len(shown),
            "added": len(adds),
            "added_after_shown": len(after),
            "in_library": _count_held(((a.media, a.tmdb_id) for a in adds), owned),
            "watched": sum((a.user_id, a.media, a.tmdb_id) in watched for a in adds),
        },
        "people": _people(names, shown, adds, owned, watched),
        "latest": [
            {
                "user_id": a.user_id,
                "name": names[a.user_id],
                "media": a.media,
                "tmdb_id": a.tmdb_id,
                "title": a.title,
                "year": a.year,
                "added_at": iso_utc(a.first_seen_at),
                "after": after.get(a.id),
                "state": _state_of(a, owned, statuses, in_apps),
                "watched": (a.user_id, a.media, a.tmdb_id) in watched,
            }
            for a in adds[:LATEST]
        ],
    }


def _count_held(keys: Iterable[Key], owned: set[Key] | None) -> int | None:
    return None if owned is None else sum(key in owned for key in keys)


def _same_title(model: type[WatchedTitle] | type[RequestCandidate]) -> tuple:
    """The join of ``model``'s title to the Watchlist entry's."""
    return model.tmdb_id == WatchlistTitle.tmdb_id, model.media_type == WatchlistTitle.media


def _watched_after_adding(session: Session, added: list) -> set[tuple[int, str, int]]:
    """``(person, media, tmdb id)`` of each add that person has watched since."""
    when = func.coalesce(WatchedTitle.source_viewed_at, WatchedTitle.viewed_at)
    rows = (
        session.query(WatchlistTitle.user_id, WatchlistTitle.media, WatchlistTitle.tmdb_id)
        .join(
            WatchedTitle,
            and_(
                WatchedTitle.user_id == WatchlistTitle.user_id,
                *_same_title(WatchedTitle),
                when >= WatchlistTitle.first_seen_at,
                # A show with no episodes left keeps Plex's old date: not a watch.
                or_(WatchedTitle.media_type != "show", func.coalesce(WatchedTitle.viewed_leaf_count, 1) != 0),
            ),
        )
        .filter(*added)
        .distinct()
    )
    return {tuple(row) for row in rows}


def _request_statuses(session: Session, added: list) -> dict[Key, str]:
    rows = (
        session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id, RequestCandidate.status)
        .join(WatchlistTitle, and_(*_same_title(RequestCandidate)))
        .filter(*added)
        .distinct()
    )
    return {(media, tmdb_id): status for media, tmdb_id, status in rows}


def _state_of(add: WatchlistTitle, owned: set[Key] | None, statuses: dict[Key, str], in_apps: set[Key]) -> str:
    key = (add.media, add.tmdb_id)
    if owned is not None and key in owned:
        return "in_library"
    if state := _STATE_OF_STATUS.get(statuses.get(key, "")):
        return state
    if add.gone_at is not None:
        return "removed"
    return "in_app" if key in in_apps else ""


def _people(
    names: dict[int, str],
    shown: set[tuple[int, str, int]],
    adds: list[WatchlistTitle],
    owned: set[Key] | None,
    watched: set[tuple[int, str, int]],
) -> list[dict]:
    """One entry per person shown or adding anything, most added first, then name."""
    shown_to = Counter(user_id for user_id, _, _ in shown)
    added_by: dict[int, list[Key]] = {}
    for add in adds:
        added_by.setdefault(add.user_id, []).append((add.media, add.tmdb_id))
    out = []
    for user_id in shown_to.keys() | added_by.keys():
        keys = added_by.get(user_id, [])
        out.append(
            {
                "user_id": user_id,
                "name": names[user_id],
                "shown": shown_to[user_id],
                "added": len(keys),
                "in_library": _count_held(keys, owned),
                "watched": sum((user_id, media, tmdb_id) in watched for media, tmdb_id in keys),
            }
        )
    return sorted(out, key=lambda p: (-p["added"], p["name"].lower(), p["user_id"]))
