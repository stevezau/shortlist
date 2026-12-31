"""Between the stored picks and a run: what each person's trailer row holds, and the record that it was offered."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from shortlist.engine.models import TRAILER_SOURCE, MediaType, Pick
from shortlist.engine.rows.trailers import TrailerTitle
from shortlist.server.db.models import Collection, PickOffer, TrailerFile, TrailerPick, User
from shortlist.server.services.trailers import state as trailer_state

CHANNEL = "trailer"
#: A clip a row can hold: finished, and listed by Plex.
IN_PLEX = (TrailerFile.state == "ready", TrailerFile.rating_key.is_not(None))
#: One offer is recorded per title in this time: when the person was first shown it.
_ONCE_IN = timedelta(days=60)


def load(session: Session) -> dict[int, list[TrailerTitle]] | None:
    """Plex account id -> their stand-ins that are ready, or None when the row is off."""
    if session.query(Collection.id).filter(Collection.trailer_row, Collection.enabled).first() is None:
        return None
    if not trailer_state.setup_of(session).on:
        return None
    rows = (
        session.query(User.plex_account_id, Collection.slug, TrailerPick, TrailerFile)
        .join(TrailerPick, TrailerPick.user_id == User.id)
        .join(Collection, Collection.id == TrailerPick.collection_id)
        .join(TrailerFile, (TrailerFile.tmdb_id == TrailerPick.tmdb_id) & (TrailerFile.media == TrailerPick.media))
        .filter(*IN_PLEX)
        .order_by(TrailerPick.chosen_at, TrailerPick.id)
    )
    ledger: dict[int, list[TrailerTitle]] = {}
    for account_id, slug, pick, record in rows:
        ledger.setdefault(account_id, []).append(
            TrailerTitle(
                row=slug,
                tmdb_id=pick.tmdb_id,
                media_type=MediaType(pick.media),
                title=record.title,
                section_key=record.section_key,
                rating_key=record.rating_key,
                reason=pick.reason,
            )
        )
    return ledger


def record_offers(session: Session, user_id: int, picks: Sequence[Pick]) -> None:
    """Record the trailer picks a run put in front of this person. The caller owns the transaction.

    What lets a Watchlist addition count as an answer to Shortlist's suggestion (`requests.watchlist_mode`).
    """
    delivered = {(p.media_type.value, p.tmdb_id): p for p in picks if p.sources == [TRAILER_SOURCE]}
    if not delivered:
        return
    now = datetime.now(UTC)
    held = {
        (media, tmdb_id)
        for media, tmdb_id in session.query(PickOffer.media, PickOffer.tmdb_id).filter(
            PickOffer.user_id == user_id, PickOffer.channel == CHANNEL, PickOffer.offered_at > now - _ONCE_IN
        )
    }
    for key, pick in delivered.items():
        if key not in held:
            session.add(
                PickOffer(
                    user_id=user_id,
                    tmdb_id=pick.tmdb_id,
                    media=key[0],
                    title=pick.title[:512],
                    year=pick.year,
                    channel=CHANNEL,
                    reason=pick.reason[:512],
                    offered_at=now,
                )
            )
