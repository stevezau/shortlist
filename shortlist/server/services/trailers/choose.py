"""Which titles each person's trailer row shows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType, UserType, is_blocked
from shortlist.server.db.models import (
    TRAILER_ON_DISK,
    Collection,
    CollectionUserOverride,
    PickOffer,
    RequestCandidate,
    TrailerFile,
    TrailerPick,
    User,
    WatchlistTitle,
)
from shortlist.server.prefs import blocked_keys
from shortlist.server.services.people.person_row_overrides import usable_override_values
from shortlist.server.services.people.user_profiles import user_profile
from shortlist.server.services.plans.conversation import LOCKED_WAIT_S
from shortlist.server.services.requests.offering import offers_for
from shortlist.server.services.requests.title_state import handled_titles
from shortlist.server.services.requests.watchlists import effective_mode
from shortlist.server.services.runs.context_builder import saved_curator
from shortlist.server.services.themes.theme_rotation import rotating_users
from shortlist.server.services.trailers.check import Result
from shortlist.server.services.trailers.ledger import CHANNEL
from shortlist.server.services.trailers.removal import KEEP_FOR
from shortlist.server.services.trailers.state import Key, Outcome
from shortlist.server.settings_store import SettingsStore

#: How long a title whose clip could not be used is offered to nobody, by the state it was left in.
_RETRY_AFTER = {"failed": timedelta(days=14), "later": timedelta(days=1)}
#: The AI is asked about one person after another for this long, then the rest are chosen in score order: this runs
#: under the Plex writer lock.
_ASK_AI_FOR_S = 300.0


def _accessible(ctx: EngineContext, user: User, trailer_keys: dict[MediaType, str]) -> set[MediaType] | None:
    """Which trailer libraries this person can open, or None when Plex could not say."""
    if user.user_type == UserType.OWNER.value:
        return set(trailer_keys)
    try:
        token = ctx.history_source.server_token_for(user_profile(user))
        if token is None:
            return None
        reader = ctx.plex.as_account(token)
        try:
            listed = {str(section.key) for section in reader.sections()}
        finally:
            reader.close()
    except Exception as e:
        logger.warning("trailers: person {}'s libraries could not be read ({})", user.id, describe_error(e))
        return None
    return {media for media, key in trailer_keys.items() if key in listed}


def choose(
    state: State, ctx: EngineContext, results: dict[MediaType, Result], owned: set[Key], outcome: Outcome
) -> dict[Key, tuple[str, int | None]]:
    """Bring each person's chosen titles up to date. Returns every title somebody holds, with its name and year."""
    now = datetime.now(UTC)
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        mode = effective_mode(store.get)
        ceiling = int(store.get("trailers.max_titles"))
        rows = session.query(Collection).filter(Collection.enabled, Collection.trailer_row).all()
        if mode == "off":
            outcome.problems.append(
                "Find missing titles or Watchlist requests are off, so the Titles to ask for row is emptied"
            )
            rows = []
        # Per row, who it builds for. Someone paused keeps nothing, and a restriction profile is offered nothing.
        people = {row.id: [u for u in rotating_users(session, row) if not u.restriction_profile] for row in rows}
        by_id = {row.id: row for row in rows}
        sizes = {
            (o.collection_id, o.user_id): usable_override_values(o, by_id[o.collection_id])["row_size"]
            for o in session.query(CollectionUserOverride).filter(CollectionUserOverride.collection_id.in_(by_id))
        }
        stocked = {
            (f.media, f.tmdb_id) for f in session.query(TrailerFile).filter(TrailerFile.state.in_(TRAILER_ON_DISK))
        }
        failed = {
            (f.media, f.tmdb_id)
            for f in session.query(TrailerFile).filter(TrailerFile.state.in_(_RETRY_AFTER))
            if now - f.last_used_at < _RETRY_AFTER[f.state]
        }
        turned_down = {
            (m, t)
            for m, t in session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id).filter(
                RequestCandidate.excluded
            )
        }
        leaving = owned | turned_down | failed | handled_titles(session)
    trailer_keys = {media: result.section_key for media, result in results.items() if result.ok}
    ready = set(trailer_keys)
    held: dict[Key, tuple[str, int | None]] = {}
    seen: set[tuple[int, int]] = set()

    requests_cfg, tmdb = state.run_service.build_requests_context()
    # The clock starts below, once the AI is about to be asked.
    curator, dry_run, ask_until = None, outcome.dry_run, float("inf")
    if rows and ready and not dry_run:
        with state.sessions() as session:
            try:
                curator = saved_curator(
                    state,
                    get=SettingsStore(session, state.secrets).get,
                    agent=True,
                    cancelled=lambda: ctx.clock() >= ask_until,
                    wait_s=LOCKED_WAIT_S,
                )
            except Exception as e:
                logger.warning("trailers: the AI provider could not be set up ({})", type(e).__name__)

    everyone = {u.id: u for users in people.values() for u in users} if ready else {}
    access = {user_id: _accessible(ctx, user, trailer_keys) for user_id, user in everyone.items()}
    outcome.no_access = sum(1 for found in access.values() if found is not None and not found)

    ask_until = ctx.clock() + _ASK_AI_FOR_S
    for row in rows:
        for user in people[row.id]:
            seen.add((row.id, user.id))
            size = sizes.get((row.id, user.id)) or row.size
            with state.sessions() as session:
                kept = _kept_picks(session, row.id, user, leaving, dry_run)
                held.update(kept)
                allowed = access.get(user.id)
                if not allowed or len(kept) >= size:
                    continue
                usable = {m.value for m in allowed}
                offers = offers_for(
                    session,
                    session.get(User, user.id),
                    size * 2,
                    owned=owned,
                    mode=mode,
                    cfg=requests_cfg,
                    tmdb=tmdb,
                    curator=curator if ctx.clock() < ask_until else None,
                )
                count = len(kept)
                for offer in offers:
                    title = offer.title
                    key = (title.media_type.value, title.tmdb_id)
                    if count >= size:
                        break
                    if key in kept or key in failed or key[0] not in usable:
                        continue
                    if key not in stocked and not _room(session, stocked, held, ceiling, dry_run):
                        continue
                    stocked.add(key)
                    held[key] = (title.title, title.year)
                    count += 1
                    if not dry_run:
                        session.add(
                            TrailerPick(
                                collection_id=row.id,
                                user_id=user.id,
                                tmdb_id=title.tmdb_id,
                                media=key[0],
                                title=title.title[:512],
                                year=title.year,
                                reason=offer.reason[:255],
                            )
                        )
                session.commit()

    if not dry_run:
        with state.sessions() as session:
            for pick in session.query(TrailerPick):
                if (pick.collection_id, pick.user_id) not in seen:
                    session.delete(pick)
            session.commit()
    return held


def _room(session: Session, stocked: set[Key], held: dict, ceiling: int, dry_run: bool) -> bool:
    """Whether one more clip fits under the ceiling, giving up clips nobody holds, oldest first, until it does.

    A folder over the ceiling, because the owner lowered it, loses every clip nobody holds even when that is not
    enough to fit a new one.
    """
    if len(stocked) < ceiling:
        return True
    chosen = {(p.media, p.tmdb_id) for p in session.query(TrailerPick)}
    for record in session.query(TrailerFile).filter(TrailerFile.state == "ready").order_by(TrailerFile.last_used_at):
        key = (record.media, record.tmdb_id)
        if key in stocked and key not in held and key not in chosen:
            stocked.discard(key)
            if not dry_run:
                record.last_used_at = datetime.min.replace(tzinfo=UTC)  # old enough to go in this pass
            if len(stocked) < ceiling:
                return True
    return False


def _kept_picks(
    session: Session, row_id: int, user: User, leaving: set[Key], dry_run: bool
) -> dict[Key, tuple[str, int | None]]:
    """The titles this person keeps. One leaves once it is in ``leaving``, on their Watchlist or blocked, or 14 days
    after it was first offered to them."""
    listed = session.query(WatchlistTitle.media, WatchlistTitle.tmdb_id).filter(
        WatchlistTitle.user_id == user.id, WatchlistTitle.gone_at.is_(None)
    )
    leaving = leaving | {(media, tmdb_id) for media, tmdb_id in listed}
    blocked = blocked_keys(dict(user.prefs or {}))
    expired_before = datetime.now(UTC) - KEEP_FOR
    offered = {
        (o.media, o.tmdb_id): o.offered_at
        for o in session.query(PickOffer)
        .filter(PickOffer.user_id == user.id, PickOffer.channel == CHANNEL)
        .order_by(PickOffer.offered_at)
    }
    kept: dict[Key, tuple[str, int | None]] = {}
    for pick in session.query(TrailerPick).filter_by(collection_id=row_id, user_id=user.id):
        key = (pick.media, pick.tmdb_id)
        expired = key in offered and offered[key] < expired_before
        if key in leaving or is_blocked(blocked, pick.tmdb_id, MediaType(pick.media)) or expired:
            if not dry_run:
                session.delete(pick)
            continue
        kept[key] = (pick.title, pick.year)
    session.commit()
    return kept
