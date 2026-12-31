"""Run the shared chooser (`engine/requests/offers.py`) for one person against what Shortlist has on file."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from shortlist.engine.curator.base import Curator
from shortlist.engine.models import MediaType, MissingTitle, PoolTitle, RequestConfig
from shortlist.engine.requests.holds import hold_reason
from shortlist.engine.requests.missing import drop_what_apps_have
from shortlist.engine.requests.offers import MIN_VOTES, Offer, choose, offerable
from shortlist.server.db.models import PickOffer, RequestCandidate, User, WatchedTitle, WatchlistTitle
from shortlist.server.prefs import blocked_keys
from shortlist.server.services.requests.pool import pool_of
from shortlist.server.services.requests.title_state import Key, handled_titles, once_held, waiting_titles
from shortlist.server.settings_store import SettingsStore, row_recency

#: A title is not offered to the same person again inside this.
OFFER_AGAIN_AFTER = timedelta(days=60)
_WATCHED_FOR_THE_AI = 20
_SENDING = ("send_suggested", "send_all")


def _recently_watched(session: Session, user_id: int) -> list[str]:
    rows = (
        session.query(WatchedTitle.title)
        .filter(WatchedTitle.user_id == user_id, WatchedTitle.title != "")
        .order_by(WatchedTitle.viewed_at.desc())
        .limit(_WATCHED_FOR_THE_AI * 5)
    )
    return list(dict.fromkeys(title for (title,) in rows))[:_WATCHED_FOR_THE_AI]


def _not_to_offer(session: Session, user_id: int, pool: list[PoolTitle], held: AbstractSet[Key]) -> set[Key]:
    """Titles already dealt with for this person. One in ``held`` may be offered again however lately it was."""
    keys = [(t.media_type.value, t.tmdb_id) for t in pool]
    out = handled_titles(session) | once_held(session, keys)
    out |= {
        (m, t)
        for m, t in session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id).filter(
            RequestCandidate.excluded
        )
    }
    listed = session.query(WatchlistTitle.media, WatchlistTitle.tmdb_id).filter(
        WatchlistTitle.user_id == user_id, WatchlistTitle.gone_at.is_(None)
    )
    offered = session.query(PickOffer.media, PickOffer.tmdb_id).filter(
        PickOffer.user_id == user_id, PickOffer.offered_at > datetime.now(UTC) - OFFER_AGAIN_AFTER
    )
    return out | {(m, t) for m, t in listed} | ({(m, t) for m, t in offered} - held)


def _limits(
    session: Session, user: User, pool: list[PoolTitle], owned: AbstractSet[Key], held: AbstractSet[Key] = frozenset()
) -> dict:
    """What keeps a title of ``pool`` from ``user``, as `choose` and `offerable` take it."""
    prefs = dict(user.prefs or {})
    skip = _not_to_offer(session, user.id, pool, held) | owned
    return {
        "skip": {(tmdb_id, MediaType(kind)) for kind, tmdb_id in skip},
        "blocked": blocked_keys(prefs),
        "excluded_genres": set(prefs.get("excluded_genres") or []),
    }


def waiting_for(session: Session, user: User, *, owned: set[Key], media: MediaType | None = None) -> set[Key]:
    """The titles waiting on the Requests page that `offers_for` would offer this person, as far as the database can
    tell: a download app is not asked."""
    return can_offer(session, user, owned=owned, media=media, only=waiting_titles(session))


def can_offer(
    session: Session,
    user: User,
    *,
    owned: AbstractSet[Key],
    media: MediaType | None = None,
    held: AbstractSet[Key] = frozenset(),
    only: AbstractSet[Key] | None = None,
) -> set[Key]:
    """The titles, of ``only`` when given, that `offers_for` would offer this person, as far as the database can
    tell. Arguments as there."""
    pool = [t for t in pool_of(session, user.id) if only is None or (t.media_type.value, t.tmdb_id) in only]
    if not pool:
        return set()
    limits = _limits(session, user, pool, owned, held)
    return {(t.media_type.value, t.tmdb_id) for t in offerable(pool, **limits, media=media)}


def pools_together(session: Session, user_ids: Iterable[int]) -> list[PoolTitle]:
    """Every title in the pools of these people with votes enough to be offered, once each."""
    titles = {(t.tmdb_id, t.media_type): t for user_id in user_ids for t in pool_of(session, user_id)}
    return [t for t in titles.values() if t.votes >= MIN_VOTES]


class AppCheck:
    """Leaves out what the download apps already have or exclude and, when adding would send it, what is held.

    One check for a whole pass: an app answers with its full library each time, which takes seconds, so every title is
    asked about once.

    Args:
        cfg: The request settings.
        tmdb: The TMDB client.
        mode: ``requests.watchlist_mode``.
        others: Titles that may come up later, asked about along with the first ones that do.
    """

    def __init__(self, cfg: RequestConfig, tmdb, mode: str, others: Iterable[PoolTitle] = ()) -> None:
        self._cfg, self._tmdb, self._sends = cfg, tmdb, mode in _SENDING
        self._others = list(others)
        self._asked: set[tuple[int, MediaType]] = set()
        self._free: dict[tuple[int, MediaType], MissingTitle] = {}
        self._held: dict[tuple[int, MediaType], bool] = {}

    def __call__(self, titles: list[PoolTitle]) -> list[PoolTitle]:
        if any((t.tmdb_id, t.media_type) not in self._asked for t in titles):
            self._ask([*titles, *self._others])
            self._others = []
        return [t for t in titles if (key := (t.tmdb_id, t.media_type)) in self._free and not self._is_held(key)]

    def _ask(self, titles: list[PoolTitle]) -> None:
        new = {key: t for t in titles if (key := (t.tmdb_id, t.media_type)) not in self._asked}
        wanted = [
            MissingTitle(
                tmdb_id=t.tmdb_id,
                title=t.title,
                media_type=t.media_type,
                year=t.year,
                rating=t.rating,
                vote_count=t.votes,
            )
            for t in new.values()
        ]
        self._asked |= new.keys()
        found = drop_what_apps_have(self._cfg, self._tmdb, wanted)
        self._free |= {(m.tmdb_id, m.media_type): m for m in found if not m.excluded}

    def _is_held(self, key: tuple[int, MediaType]) -> bool:
        holds = self._cfg.holds_for(key[1])
        if not (self._sends and holds.picked):
            return False
        if key not in self._held:
            self._held[key] = bool(hold_reason(self._tmdb, self._free[key], holds))
        return self._held[key]


def offers_for(
    session: Session,
    user: User,
    count: int,
    *,
    owned: set[tuple[str, int]],
    allow: Callable[[list[PoolTitle]], list[PoolTitle]] | None = None,
    curator: Curator | None = None,
    media: MediaType | None = None,
    ask_for: int | None = None,
    recency: float | None = None,
    held: AbstractSet[Key] = frozenset(),
    chosen: Mapping[Key, str] | None = None,
) -> list[Offer]:
    """Up to ``count`` titles to put in front of ``user``. Writes nothing.

    One of theirs that waits on the Requests page comes first, so the owner hears who asks for it. Only their own pool
    is read, so a title only somebody else wants can't turn up.

    Reads everything it needs, then ends ``session``'s transaction before the AI or an app is asked.

    Args:
        session: An open session with nothing staged on it.
        user: The person.
        count: The most titles to return.
        owned: ``(media, tmdb id)`` of the pool titles a library holds now.
        allow: An `AppCheck`, or None to ask no download app.
        curator: The AI, or None for score order.
        media: Only films, or only shows.
        ask_for: How many the AI is asked to pick and word, when that is fewer than ``count``.
        recency: How much release date counts, -1.0 (older) to 1.0 (newer); None is the server's setting.
        held: Titles in front of them now, which may be chosen again.
        chosen: What the AI picked for them earlier, best first, each with its reason.
    """
    pool = pool_of(session, user.id)
    if not pool:
        return []
    limits = _limits(session, user, pool, owned, held)
    first = {(tmdb_id, MediaType(kind)) for kind, tmdb_id in waiting_titles(session)}
    lean = row_recency(SettingsStore(session), recency)
    watched = _recently_watched(session, user.id)
    session.commit()

    return choose(
        pool,
        count,
        **limits,
        restricted=bool(user.restriction_profile),
        watched=watched,
        curator=curator,
        allow=allow,
        media=media,
        ask_for=ask_for,
        first=first,
        chosen={(tmdb_id, MediaType(kind)): reason for (kind, tmdb_id), reason in (chosen or {}).items()},
        recency=lean,
        year_now=datetime.now(UTC).year,
    )
