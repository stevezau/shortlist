"""The ``trailers.choose`` job: ask the AI which titles suit each person's trailer row, then queue the clips.

A list takes the AI about 20 seconds, so it is asked here, outside the Plex writer lock, and `choose` fills the rows
from the answers under it. Writes only Shortlist's own database.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from loguru import logger
from starlette.datastructures import State

from shortlist.engine.breaker import Breaker
from shortlist.engine.context import EngineContext
from shortlist.engine.curator.base import Curator
from shortlist.engine.models import MediaType
from shortlist.engine.requests.offers import MAX_CONSIDERED
from shortlist.server.db.models import Job, TrailerChoice, User
from shortlist.server.services import jobs
from shortlist.server.services.requests.offering import can_offer, offers_for
from shortlist.server.services.runs.context_builder import saved_curator
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.choose import (
    Standing,
    accessible,
    app_check,
    only_kind,
    picked_by_ai,
    standing,
)
from shortlist.server.services.trailers.prepare import idle_reason, titles_owned
from shortlist.server.services.trailers.state import Key, Setup
from shortlist.server.settings_store import SettingsStore
from shortlist.server.text import count_of

#: The clips wait for the AI this long. Whoever is left gets titles in score order.
_ASK_FOR_S = 45 * 60.0
_NEVER = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True)
class _Need:
    """One person the AI has to pick titles for, in one row."""

    last_asked: datetime
    row_id: int
    user_id: int
    size: int
    lean: float
    media: MediaType | None
    #: Titles not to pick, on top of those nobody may be offered: what they hold and keep.
    skip: frozenset[Key]
    #: Titles they hold that may be picked again, because their whole row is chosen again.
    held: frozenset[Key]
    whole_row: bool


def run_choose(state: State, *, scheduled: bool = False) -> dict:
    """One pass of the job. Returns its result; ``quiet`` is True when nobody needed new titles."""
    if reason := idle_reason(state):
        return {"detail": reason, "quiet": True}
    with state.sessions() as session:
        setup = trailer_state.setup_of(session)
    asked, detail = (0, "Row in Plex is off, so nobody needed titles") if not setup.on else _choose(state, setup)
    with state.sessions() as session:
        if session.query(Job.id).filter_by(kind="trailers.prepare", status="queued").first() is None:
            jobs.enqueue_in_session(session, "trailers.prepare", {"scheduled": True} if scheduled else {})
            session.commit()
    return {"detail": detail, "quiet": not asked}


def _choose(state: State, setup: Setup) -> tuple[int, str]:
    """How many people needed titles, and what the job says it did."""
    ctx = state.run_service.build_context(dry_run=False, plex_only=True)
    if ctx.config.dry_run:
        return 0, "Safe mode is on, so the AI was not asked"
    try:
        with state.sessions() as session:
            get = SettingsStore(session, state.secrets).get
            curator = saved_curator(state, get=get, agent=True, within_s=_ASK_FOR_S)
    except Exception as e:
        logger.warning("trailers: the AI provider could not be set up ({})", type(e).__name__)
        return 0, "The AI could not be used, so everyone gets their best matches"
    if curator is None or not curator.can_complete:
        return 0, "No AI is connected, so everyone gets their best matches"
    picked, left = _ask(state, ctx, curator, dict(setup.libraries))
    if not (picked or left):
        return 0, "Nobody needed new titles"
    done = f"The AI chose titles for {count_of(picked, 'person', 'people')}"
    return picked + left, f"{done} and didn't get to {left}, who get their best matches" if left else done


def _ask(state: State, ctx: EngineContext, curator: Curator, libraries: dict[MediaType, str]) -> tuple[int, int]:
    """Have the AI pick for everyone who needs it. Returns how many it picked for, and how many it did not."""
    owned = titles_owned(state, ctx, libraries)
    now = standing(state, owned)
    needs = _needs(state, ctx, now, owned, libraries)
    if not needs:
        return 0, 0
    allow, breaker, until = app_check(state, now), Breaker(), ctx.clock() + _ASK_FOR_S
    picked = nothing_left = 0
    for need in needs:
        if breaker.open or ctx.clock() >= until or not _still_on(state):
            break
        with state.sessions() as session:
            offers = offers_for(
                session,
                session.get(User, need.user_id),
                MAX_CONSIDERED,
                owned=owned | now.failed | need.skip,
                allow=allow,
                curator=curator,
                media=need.media,
                ask_for=need.size * 2,
                recency=need.lean,
                held=need.held,
            )
            if not offers:
                nothing_left += 1  # the download apps have the rest, so the AI was not asked
                continue
            picks = [[o.title.media_type.value, o.title.tmdb_id, o.reason] for o in offers if o.by_ai]
            if not picks:
                breaker.failed()
                continue
            breaker.succeeded()
            picked += 1
            mine = {"collection_id": need.row_id, "user_id": need.user_id}
            choice = session.query(TrailerChoice).filter_by(**mine).one_or_none()
            if choice is None:
                choice = TrailerChoice(**mine)
                session.add(choice)
            choice.recency, choice.titles, choice.whole_row = need.lean, picks, need.whole_row
            choice.chosen_at = datetime.now(UTC)
            session.commit()
    return picked, len(needs) - picked - nothing_left


def _still_on(state: State) -> bool:
    """Asking everyone takes a while, and the owner may turn the row off or pause Shortlist meanwhile."""
    with state.sessions() as session:
        paused = SettingsStore(session, state.secrets).get("paused_all")
        return trailer_state.setup_of(session).on and not paused


def _needs(
    state: State, ctx: EngineContext, now: Standing, owned: set[Key], libraries: dict[MediaType, str]
) -> list[_Need]:
    """Who has more places to fill than the AI's last picks can, and whose row was filled without it. Whoever has waited
    longest comes first."""
    everyone = {user.id: user for users in now.people.values() for user in users}
    access = {user_id: accessible(ctx, user, libraries) or set() for user_id, user in everyone.items()}
    needs = []
    for row in now.rows:
        for user in now.people[row.id]:
            if not (usable := access[user.id]):
                continue
            size, lean, media = now.size(row, user), now.leans[row.id], only_kind(usable)
            with state.sessions() as session:
                place = now.place(session, row, user, usable=usable, libraries=libraries.keys(), dry_run=True)
                whole_row = place.again or (place.choice is None and place.in_reach)
                places = size if whole_row else size - len(place.stays)
                if places <= 0:
                    continue
                kept, last = frozenset(place.kept), place.choice.chosen_at if place.choice else _NEVER
                skip, held = (frozenset(), kept) if whole_row else (kept, frozenset())
                person = session.get(User, user.id)
                possible = can_offer(session, person, owned=owned | now.failed | skip, media=media, held=held)
                still_good = possible & picked_by_ai(place.choice, lean).keys()
                if len(still_good) < places and possible - still_good:
                    needs.append(_Need(last, row.id, user.id, size, lean, media, skip, held, whole_row))
    return sorted(needs, key=lambda need: need.last_asked)
