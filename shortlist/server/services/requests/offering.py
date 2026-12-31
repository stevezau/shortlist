"""Run the shared chooser (`engine/requests/offers.py`) for one person against what Shortlist has on file."""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from shortlist.engine.curator.base import Curator
from shortlist.engine.models import MediaType, MissingTitle, PoolTitle, RequestConfig
from shortlist.engine.requests.holds import hold_reason
from shortlist.engine.requests.missing import drop_what_apps_have
from shortlist.engine.requests.offers import Offer, choose, offerable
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
    waiting = waiting_titles(session)
    pool = [t for t in pool_of(session, user.id) if (t.media_type.value, t.tmdb_id) in waiting]
    if not pool:
        return set()
    return {
        (t.media_type.value, t.tmdb_id) for t in offerable(pool, **_limits(session, user, pool, owned), media=media)
    }


def _app_check(cfg: RequestConfig, tmdb, mode: str) -> Callable[[list[PoolTitle]], list[PoolTitle]]:
    """Leave out what the download apps already have, exclude or, when adding would send it, would hold."""

    def allow(titles: list[PoolTitle]) -> list[PoolTitle]:
        wanted = [
            MissingTitle(
                tmdb_id=t.tmdb_id,
                title=t.title,
                media_type=t.media_type,
                year=t.year,
                rating=t.rating,
                vote_count=t.votes,
            )
            for t in titles
        ]
        kept = {(m.tmdb_id, m.media_type): m for m in drop_what_apps_have(cfg, tmdb, wanted) if not m.excluded}
        if mode in _SENDING:
            kept = {
                key: m
                for key, m in kept.items()
                if not (holds := cfg.holds_for(m.media_type)).picked or not hold_reason(tmdb, m, holds)
            }
        return [t for t in titles if (t.tmdb_id, t.media_type) in kept]

    return allow


def offers_for(
    session: Session,
    user: User,
    count: int,
    *,
    owned: set[tuple[str, int]],
    mode: str = "",
    cfg: RequestConfig | None = None,
    tmdb=None,
    curator: Curator | None = None,
    media: MediaType | None = None,
    ask_for: int | None = None,
    recency: float | None = None,
    held: AbstractSet[Key] = frozenset(),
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
        mode: ``requests.watchlist_mode``.
        cfg: The request settings, to ask the download apps; None skips that check.
        tmdb: The TMDB client, needed with ``cfg``.
        curator: The AI, or None for score order.
        media: Only films, or only shows.
        ask_for: How many the AI is asked to pick and word, when that is fewer than ``count``.
        recency: How much release date counts, -1.0 (older) to 1.0 (newer); None is the server's setting.
        held: Titles in front of them now, which may be chosen again.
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
        allow=_app_check(cfg, tmdb, mode) if cfg is not None else None,
        media=media,
        ask_for=ask_for,
        first=first,
        recency=lean,
        year_now=datetime.now(UTC).year,
    )
