"""The ``trailers.choose`` job: ask the AI which titles suit each person's trailer row, then queue the clips.

A list takes the AI about 20 seconds, so it is asked here, outside the Plex writer lock, and `choose` fills the rows
from the answers under it. Writes only Shortlist's own database.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime

from loguru import logger
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.breaker import Breaker
from shortlist.engine.context import EngineContext
from shortlist.engine.curator.base import Curator
from shortlist.engine.models import MediaType, RowLimits
from shortlist.engine.requests.offers import MAX_LOOKED_THROUGH
from shortlist.server.db.models import Collection, Job, TrailerChoice, User
from shortlist.server.services import jobs
from shortlist.server.services.requests.offering import can_offer, offers_for
from shortlist.server.services.runs.catch_up import plex_answers
from shortlist.server.services.runs.context_builder import saved_curator
from shortlist.server.services.themes.theme_rotation import rotating_users
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.choose import (
    Standing,
    access_of,
    app_check,
    limits_of,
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
    limits: RowLimits
    #: What the owner asks the AI to pick, in their own words.
    look_for: str


def run_choose(state: State, *, scheduled: bool = False) -> dict:
    """One pass of the job. Returns its result; ``quiet`` is True when nobody needed new titles.

    Raises:
        JobPostponed: Plex is not answering, or the app is closing. The job goes on with whoever is left afterwards.
    """
    if reason := idle_reason(state):
        return {"detail": reason, "quiet": True}
    if not plex_answers(state):
        raise jobs.JobPostponed("Plex is not answering")
    with state.sessions() as session:
        setup = trailer_state.setup_of(session)
    try:
        asked, detail = (0, "Row in Plex is off, so nobody needed titles") if not setup.on else _choose(state, setup)
    except jobs.JobPostponed:
        raise
    except Exception:
        _queue_clips(state, scheduled=scheduled)  # the rows are filled with best matches, whatever stopped the AI
        raise
    _queue_clips(state, scheduled=scheduled)
    return {"detail": detail, "quiet": not asked}


def _queue_clips(state: State, *, scheduled: bool) -> None:
    with state.sessions() as session:
        # One that is still finishing the last clips puts nobody's new titles in place, so it needs another behind it.
        finishing = 1 if trailer_state.read(session).get("waiting") else 0
        if session.query(Job.id).filter_by(kind="trailers.prepare", status="queued").count() <= finishing:
            jobs.enqueue_in_session(session, "trailers.prepare", {"scheduled": True} if scheduled else {})
            session.commit()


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
    chosen_for, left = _ask(state, ctx, curator, dict(setup.libraries))
    said = []
    if chosen_for:
        said.append(f"The AI chose titles for {count_of(chosen_for, 'person', 'people')}")
    if left:
        said.append(f"Best matches for {count_of(left, 'person', 'people')} the AI didn't get to")
    return chosen_for + left, ". ".join(said) or "Nobody needed new titles"


def _ask(state: State, ctx: EngineContext, curator: Curator, libraries: dict[MediaType, str]) -> tuple[int, int]:
    """Have the AI pick for everyone who needs it. Returns how many people it did that for in every row of theirs, and
    how many it did not."""
    owned = titles_owned(state, ctx, libraries)
    now = standing(state, owned)
    needs = _needs(state, ctx, now, owned, libraries)
    if not needs:
        return 0, 0
    allow, breaker, until = app_check(state), Breaker(), ctx.clock() + _ASK_FOR_S
    left, helped = Counter(need.user_id for need in needs), set()
    for need in needs:
        if getattr(state, "shutting_down", False):
            raise jobs.JobPostponed("Shortlist is closing")
        if breaker.open or ctx.clock() >= until or not _still_on(state):
            break
        with state.sessions() as session:
            if not _still_theirs(session, need):
                left[need.user_id] -= 1
                continue
            offers = offers_for(
                session,
                session.get(User, need.user_id),
                MAX_LOOKED_THROUGH,  # all it was shown, so none of its picks is cut off behind the waiting titles
                owned=owned | now.failed | need.skip,
                allow=allow,
                curator=curator,
                media=need.media,
                ask_for=need.size * 2,
                recency=need.lean,
                held=need.held,
                limits=need.limits,
                look_for=need.look_for,
            )
            if not offers:
                left[need.user_id] -= 1  # the download apps have the rest, so the AI was not asked
                continue
            picks = [[o.title.media_type.value, o.title.tmdb_id, o.reason] for o in offers if o.by_ai]
            if not picks:
                breaker.failed()
                continue
            breaker.succeeded()
            left[need.user_id] -= 1
            if not _still_theirs(session, need):
                continue
            helped.add(need.user_id)
            mine = {"collection_id": need.row_id, "user_id": need.user_id}
            choice = session.query(TrailerChoice).filter_by(**mine).one_or_none()
            if choice is None:
                choice = TrailerChoice(**mine)
                session.add(choice)
            choice.recency, choice.titles, choice.whole_row = need.lean, picks, need.whole_row
            choice.chosen_at = datetime.now(UTC)
            session.commit()
    missed = {user_id for user_id, rows in left.items() if rows}
    return len(helped - missed), len(missed)


def _still_on(state: State) -> bool:
    """Asking everyone takes a while, and the owner may turn the row off or pause Shortlist meanwhile."""
    with state.sessions() as session:
        paused = SettingsStore(session, state.secrets).get("paused_all")
        return trailer_state.setup_of(session).on and not paused


def _still_theirs(session: Session, need: _Need) -> bool:
    """Whether the row is still there and on, still asks for the same and still builds for this person."""
    row = session.query(Collection).filter_by(id=need.row_id, enabled=True, trailer_row=True).one_or_none()
    if row is None or row.agent_prompt.strip() != need.look_for:
        return False
    return any(user.id == need.user_id and not user.restriction_profile for user in rotating_users(session, row))


def _needs(
    state: State, ctx: EngineContext, now: Standing, owned: set[Key], libraries: dict[MediaType, str]
) -> list[_Need]:
    """Who has more places to fill than the AI's last picks can, and whose row was filled without it. Whoever has waited
    longest comes first."""
    access = access_of(ctx, now, libraries)
    needs = []
    for row in now.rows:
        for user in now.people[row.id]:
            if not (usable := access.get(user.id)):
                continue
            size, lean, media, limits = now.size(row, user), now.leans[row.id], only_kind(usable), limits_of(row)
            with state.sessions() as session:
                place = now.place(session, row, user, usable=usable, libraries=libraries.keys(), dry_run=True)
                # Filled by score: the AI never picked for them, or not since what the row asks for changed.
                without_ai = place.choice is None or place.choice.recency != lean
                whole_row = place.again or (place.in_reach and without_ai)
                places = size if whole_row else place.free(size)
                if places <= 0:
                    continue
                kept, last = frozenset(place.kept), place.choice.chosen_at if place.choice else _NEVER
                skip, held = (frozenset(), kept) if whole_row else (kept, frozenset())
                person, out = session.get(User, user.id), owned | now.failed | skip
                possible = can_offer(session, person, owned=out, media=media, held=held, limits=limits)
                still_good = possible & picked_by_ai(place.choice, lean).keys()
                if len(still_good) < places and possible - still_good:
                    look_for = row.agent_prompt.strip()
                    needs.append(
                        _Need(last, row.id, user.id, size, lean, media, skip, held, whole_row, limits, look_for)
                    )
    return sorted(needs, key=lambda need: need.last_asked)
