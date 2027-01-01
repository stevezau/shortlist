"""Run the shared chooser (`engine/requests/offers.py`) for one person against what Shortlist has on file."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from shortlist.engine.breaker import Breaker
from shortlist.engine.curator.base import Curator
from shortlist.engine.models import MediaType, MissingTitle, PoolTitle, RequestConfig, RowLimits
from shortlist.engine.picking.limits import LookupGuard
from shortlist.engine.requests.holds import UNREADABLE, hold_reason
from shortlist.engine.requests.missing import DownloadApps, drop_what_apps_have
from shortlist.engine.requests.offers import Offer, choose, offerable
from shortlist.server.db.models import Collection, PickOffer, RequestCandidate, User, WatchedTitle, WatchlistTitle
from shortlist.server.prefs import blocked_keys
from shortlist.server.services.requests.pool import pool_of
from shortlist.server.services.requests.title_state import Key, handled_titles, once_held, waiting_titles
from shortlist.server.settings_store import SettingsStore, row_recency

#: A title is not offered to the same person again inside this.
OFFER_AGAIN_AFTER = timedelta(days=60)
_WATCHED_FOR_THE_AI = 20


def limits_of(row: Collection | None) -> RowLimits:
    """The years and the lowest rating a row's titles keep to."""
    return RowLimits(min_year=row.min_year, max_year=row.max_year, min_rating=row.min_rating) if row else RowLimits()


def _recently_watched(session: Session, user_id: int) -> list[str]:
    rows = (
        session.query(WatchedTitle.title)
        .filter(WatchedTitle.user_id == user_id, WatchedTitle.title != "")
        .order_by(WatchedTitle.true_viewed_at.desc())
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


def _barred(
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


def waiting_for(
    session: Session,
    user: User,
    *,
    owned: set[Key],
    media: MediaType | None = None,
    row: Collection | None = None,
) -> set[Key]:
    """The titles waiting on the Requests page that `offers_for` would offer this person, as far as the database can
    tell: a download app is not asked."""
    return can_offer(session, user, owned=owned, media=media, only=waiting_titles(session), row=row)


def can_offer(
    session: Session,
    user: User,
    *,
    owned: AbstractSet[Key],
    media: MediaType | None = None,
    held: AbstractSet[Key] = frozenset(),
    only: AbstractSet[Key] | None = None,
    row: Collection | None = None,
) -> set[Key]:
    """The titles, of ``only`` when given, that `offers_for` would offer this person, as far as the database can
    tell. Arguments as there."""
    titles = left_to_offer(session, user, owned=owned, media=media, held=held, only=only, row=row)
    return {(t.media_type.value, t.tmdb_id) for t in titles}


def left_to_offer(
    session: Session,
    user: User,
    *,
    owned: AbstractSet[Key],
    media: MediaType | None = None,
    held: AbstractSet[Key] = frozenset(),
    only: AbstractSet[Key] | None = None,
    row: Collection | None = None,
) -> list[PoolTitle]:
    """`can_offer`, with the titles themselves."""
    pool = [t for t in pool_of(session, user.id, row) if only is None or (t.media_type.value, t.tmdb_id) in only]
    if not pool:
        return []
    barred = _barred(session, user, pool, owned, held)
    return offerable(pool, **barred, media=media, limits=limits_of(row))


def may_be_offered(session: Session, user: User, titles: list[PoolTitle], *, row: Collection) -> list[PoolTitle]:
    """The ones of ``titles``, from outside their pool, that this person may be offered in ``row`` as far as the
    database can tell."""
    return offerable(titles, **_barred(session, user, titles, frozenset()), limits=limits_of(row))


class AppCheck:
    """Leaves out what the download apps already have or exclude, and what the owner always wants to be asked about.

    One check for a whole pass: an app answers with its full library each time, which takes seconds, so it is read
    once. A read that failed is tried again for the next person, up to five times in a row.

    Args:
        cfg: The request settings.
        tmdb: The TMDB client.
    """

    def __init__(self, cfg: RequestConfig, tmdb) -> None:
        self._cfg, self._tmdb = cfg, tmdb
        self._lookups = LookupGuard()
        self._apps = DownloadApps(cfg, lookups=self._lookups)
        self._overseerr_reads = Breaker()
        self._held: dict[tuple[int, MediaType], bool] = {}

    def __call__(self, titles: list[PoolTitle]) -> list[PoolTitle]:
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
        found = drop_what_apps_have(self._cfg, self._tmdb, wanted, self._apps)
        if self._apps.seerr and self._apps.seerr.read_failed and not self._overseerr_reads.open:
            self._overseerr_reads.failed()
            self._apps = DownloadApps(self._cfg, lookups=self._lookups)  # its client keeps a failed read
        free = {(m.tmdb_id, m.media_type) for m in found if not m.excluded and not self._is_held(m)}
        return [t for t in titles if (t.tmdb_id, t.media_type) in free]

    def _is_held(self, title: MissingTitle) -> bool:
        holds, key = self._cfg.holds_for(title.media_type), (title.tmdb_id, title.media_type)
        if not holds.picked:
            return False
        if key not in self._held:
            # One TMDB couldn't answer for is offered: whoever asks for it, it is checked again before it is sent.
            self._held[key] = hold_reason(self._tmdb, title, holds, self._lookups) not in ("", UNREADABLE)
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
    row: Collection | None = None,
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
        row: The Titles to ask for row the titles are for, which sets where they come from, its limits and what the AI
            looks for. None is any title of theirs.
    """
    pool = pool_of(session, user.id, row)
    if not pool:
        return []
    barred = _barred(session, user, pool, owned, held)
    first = {(tmdb_id, MediaType(kind)) for kind, tmdb_id in waiting_titles(session)}
    lean = row_recency(SettingsStore(session), recency)
    watched = _recently_watched(session, user.id)
    session.commit()

    return choose(
        pool,
        count,
        **barred,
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
        limits=limits_of(row),
        look_for=row.agent_prompt.strip() if row else "",
    )
