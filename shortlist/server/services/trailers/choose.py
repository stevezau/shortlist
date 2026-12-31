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
from shortlist.server.services.requests.offering import offers_for
from shortlist.server.services.requests.title_state import handled_titles
from shortlist.server.services.requests.watchlists import effective_mode
from shortlist.server.services.runs.context_builder import saved_curator
from shortlist.server.services.themes.theme_rotation import rotating_users
from shortlist.server.services.trailers.ledger import CHANNEL
from shortlist.server.services.trailers.removal import KEEP_FOR
from shortlist.server.services.trailers.state import Key, Outcome
from shortlist.server.settings_store import SettingsStore

#: How long a title whose clip could not be used is offered to nobody, by the state it was left in.
_RETRY_AFTER = {"failed": timedelta(days=14), "later": timedelta(days=1)}
#: The AI is asked about one person after another for this long, then the rest are chosen in score order: this runs
#: under the Plex writer lock.
_ASK_AI_FOR_S = 300.0


def _accessible(ctx: EngineContext, user: User, libraries: dict[MediaType, str]) -> set[MediaType] | None:
    """Which of the libraries that hold clips this person can open, or None when Plex could not say."""
    if user.user_type == UserType.OWNER.value:
        return set(libraries)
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
    return {media for media, key in libraries.items() if key in listed}


def choose(
    state: State, ctx: EngineContext, libraries: dict[MediaType, str], owned: set[Key], outcome: Outcome
) -> dict[Key, tuple[str, int | None]]:
    """Bring each person's chosen titles up to date. Returns every title somebody holds, with its name and year.

    Args:
        state: The app state.
        ctx: The pass's engine context.
        libraries: The library clips of each kind can go into now.
        owned: Which titles the libraries hold, as themselves or as another tool's trailer.
        outcome: The pass's outcome.
    """
    now = datetime.now(UTC)
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        mode = effective_mode(store.get)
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
    held: dict[Key, tuple[str, int | None]] = {}
    seen: set[tuple[int, int]] = set()

    requests_cfg, tmdb = state.run_service.build_requests_context()
    curator, dry_run = None, outcome.dry_run
    if rows and libraries and not dry_run:
        with state.sessions() as session:
            try:
                curator = saved_curator(
                    state,
                    get=SettingsStore(session, state.secrets).get,
                    agent=True,
                    within_s=_ASK_AI_FOR_S,
                )
            except Exception as e:
                logger.warning("trailers: the AI provider could not be set up ({})", type(e).__name__)

    everyone = {u.id: u for users in people.values() for u in users} if libraries else {}
    access = {user_id: _accessible(ctx, user, libraries) for user_id, user in everyone.items()}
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


def chosen(session: Session) -> dict[Key, tuple[str, int | None]]:
    """Every title somebody holds now, with its name and year."""
    return {(pick.media, pick.tmdb_id): (pick.title, pick.year) for pick in session.query(TrailerPick)}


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
