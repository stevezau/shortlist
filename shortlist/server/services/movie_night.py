"""Movie night (#291): preview one, make its row, and remove the row when it is over.

The row is an ordinary shared row for a chosen audience, so delivery, share filters and promotion are the
normal ones. What is on it comes from `engine.rows.movie_night`, the same call a preview makes, and removing it is
the same delete the Rows page uses. Nothing here writes to Plex.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic

from fastapi import HTTPException
from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.agent.loop import MIN_PICKS, run_agent
from shortlist.engine.agent.prompt import first_message, run_facts, system_prompt
from shortlist.engine.agent.tools import Toolbox
from shortlist.engine.models import MediaType, RowSpec, RunReport, UserProfile
from shortlist.engine.rows import movie_night
from shortlist.engine.server_reads import read_films
from shortlist.server.catalogs.row_names import MOVIE_NIGHT, row_name
from shortlist.server.db.models import Collection, User, iso_utc
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services.agents import lists, records
from shortlist.server.services.audit import add_audit
from shortlist.server.services.local_effects import apply_local_steps
from shortlist.server.services.rows import title_clashes
from shortlist.server.services.rows.models import CollectionIn
from shortlist.server.services.rows.mutations import create_row_in_session, delete_row_and_queue
from shortlist.server.services.runs.context_builder import local_now
from shortlist.server.services.themes.season_catalogue import row_language
from shortlist.server.services.themes.theme_rotation import audience_users
from shortlist.server.services.themes.theme_store import add_row_tokens

NAME = "Movie night"
SIZE = 12
#: A film list asked of the AI: one short request, not a row that researches the web.
_AI_STEPS = 8
#: How long "Find others" and making the row can use the films a preview found. The run checks each one again.
_KEEP_NIGHT_S = 600.0
_AI_TOKENS = 100_000
#: The row ends at this hour of the morning after its last evening.
_ENDS_HOUR = 6
MOST_DAYS_AHEAD = 30
#: Removing the collection is retried this often before it is left to the Jobs page: about a day and a half.
REMOVE_ATTEMPTS = 150
_SUNDAY = 6


@dataclass(frozen=True)
class Preview:
    """``titles`` are best first; ``message`` says why there are none, or None."""

    titles: list[dict] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)
    message: str | None = None
    tokens: int = 0


def ends_at_for(ends: str, day: date | None, now: datetime | None = None) -> datetime:
    """When a movie night is over, in UTC: 06:00 server time after its last evening.

    Args:
        ends: "tonight", "sunday", "next_sunday" or "date".
        day: The last evening, when ``ends`` is "date".
        now: The server's local time; read here when omitted.

    Raises:
        HTTPException: 422 for a date that is missing, past or more than 30 days ahead.
    """
    now = now or local_now()
    today = now.date()
    if ends == "tonight":
        last = today
    elif ends in ("sunday", "next_sunday"):
        last = today + timedelta(days=(_SUNDAY - today.weekday()) % 7 + (7 if ends == "next_sunday" else 0))
    else:
        if day is None or not today <= day <= today + timedelta(days=MOST_DAYS_AHEAD):
            raise HTTPException(status_code=422, detail=f"Pick a date in the next {MOST_DAYS_AHEAD} days.")
        last = day
    return datetime.combine(last + timedelta(days=1), time(_ENDS_HOUR)).astimezone().astimezone(UTC)


def people_for(state, session: Session, user_ids: list[int]) -> list[UserProfile]:
    """The chosen people's profiles.

    Raises:
        HTTPException: 422 for fewer than two, or anyone Shortlist does not build rows for.
    """
    wanted = list(dict.fromkeys(user_ids))
    if len(wanted) < 2:
        raise HTTPException(status_code=422, detail="Choose two or more people.")
    profiles = state.run_service.enabled_profiles(session, wanted)
    if len(profiles) != len(wanted):
        raise HTTPException(
            status_code=422,
            detail="Everyone chosen must be switched on and not paused, with rows not paused for the server.",
        )
    return profiles


def ai_ready(state) -> bool:
    return not lists.agent_tools(state).unavailable


def preview(state, user_ids: list[int], mood: str, skip: list[int] | None = None) -> Preview:
    """What a movie night for these people would hold. Writes nothing to Plex and saves nothing.

    ``skip`` is the titles already shown, so "Find others" gives different ones.
    """
    with state.sessions() as session:
        profiles = people_for(state, session, user_ids)
    if mood and not ai_ready(state):
        raise HTTPException(status_code=422, detail="A mood needs an AI provider. Add one in Settings.")
    night = _night(state, profiles, mood)
    if night.unreadable:
        return Preview(
            unreadable=night.unreadable,
            message=f"Could not read what {', '.join(night.unreadable)} has watched or can see. "
            "Try again, or choose other people.",
        )
    titles = [t for t in night.titles if t.tmdb_id not in set(skip or ())]
    if not titles:
        nothing = "No other films qualify." if skip else "No film here is one everyone can watch and none has seen."
        return Preview(message=nothing)
    if not mood:
        return Preview(titles=[_shown(t) for t in titles[:SIZE]])
    return _by_mood(state, mood, titles)


def _night(state, profiles: list[UserProfile], mood: str) -> movie_night.Night:
    """The films these people can choose from, kept for a while so "Find others" does not read it all again."""
    key = (frozenset(p.plex_account_id for p in profiles), mood)
    kept: tuple[tuple, float, movie_night.Night] | None = state.last_movie_night
    if kept is not None and kept[0] == key and monotonic() - kept[1] < _KEEP_NIGHT_S:
        return kept[2]
    ctx = state.run_service.build_context(dry_run=True)
    spec = RowSpec(
        slug="movie_night_preview",
        name_template=NAME,
        size=SIZE,
        media="movie",
        shared=True,
        audience={p.plex_account_id for p in profiles},
        movie_night=True,
        mood=mood,
    )
    ctx.config = replace(ctx.config, rows=[*ctx.config.rows, spec])
    ctx.run_at = datetime.now(UTC)
    ctx.run_day = ctx.run_at.toordinal()
    seed_index, library_index = read_films(ctx, profiles, RunReport(started_at=ctx.run_at))
    night = movie_night.eligible(
        ctx, spec, profiles, seed_index=seed_index, library_index=library_index, films_only=True
    )
    if not night.unreadable:
        state.last_movie_night = (key, monotonic(), night)
    return night


def _by_mood(state, mood: str, titles: list[movie_night.NightTitle]) -> Preview:
    """The AI's pick for ``mood`` among ``titles``. It is told the mood and nothing about who is watching."""
    if len(titles) < MIN_PICKS:
        return Preview(
            message=f"Only {len(titles)} films qualify, too few to choose from by mood. Clear the mood to see them."
        )
    table = state.run_service.library_table
    if table is None or not table.section_keys():
        return Preview(message=lists.NOT_INDEXED)
    by_id = {t.tmdb_id: t for t in titles}
    toolbox = Toolbox(table, media=(MediaType.MOVIE,), only={(MediaType.MOVIE, key) for key in by_id})
    result = run_agent(
        lists.agent_tools(state, owner=True).curator,
        toolbox,
        system=system_prompt(today=local_now().date(), size=SIZE, person=False),
        message=first_message(
            mood, facts=run_facts([s.name for s in toolbox.specs()], max_steps=_AI_STEPS, max_searches=0, size=SIZE)
        ),
        max_steps=_AI_STEPS,
        max_tokens=_AI_TOKENS,
    )
    if result.status != "ok":
        # A row's own error names a setting a movie night has not got.
        message = "The AI didn't finish a list. Try again." if result.status == "capped" else result.error
        return Preview(message=message, tokens=result.tokens)
    chosen = [_shown(by_id[p.key.tmdb_id], p.reason) for p in result.picks if p.key.tmdb_id in by_id]
    return Preview(titles=chosen[:SIZE], tokens=result.tokens)


def _shown(title: movie_night.NightTitle, reason: str = "") -> dict:
    """One title as the page shows it. ``reason`` is the AI's; without one the page's heading says enough."""
    return {
        "tmdb_id": title.tmdb_id,
        "title": title.title,
        "year": title.year,
        "minutes": title.minutes,
        "rating_key": next(iter(title.copies.values()), None),
        "reason": reason,
    }


def create(state, *, user_ids: list[int], mood: str, ends_at: datetime, picks: list[dict], actor: dict) -> int:
    """Save the movie night's row and its list, and return the row's id. The caller starts its run.

    Without ``picks`` the list is previewed here, so the row never starts empty and its films are fixed.

    Raises:
        HTTPException: 422 for people it cannot be made for, or when no film qualifies.
    """
    with state.sessions() as session:
        chosen_people = people_for(state, session, user_ids)
    tokens = 0
    if not picks:
        made = preview(state, user_ids, mood)
        tokens = made.tokens
        if not made.titles:
            change = "Choose other people."
            if made.unreadable:
                change = "Try again, or choose other people."
            elif mood:
                change = "Clear the mood or choose other people."
            raise HTTPException(status_code=422, detail=f"{made.message or 'No film qualifies.'} {change}")
        picks = made.titles
    accounts = {p.plex_account_id for p in chosen_people}
    with state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        owner = session.scalar(select(User).where(User.user_type == "owner"))
        collection = _new_row(session, state.secrets, user_ids, mood, owner and owner.plex_account_id in accounts)
        collection.movie_night = True
        collection.ends_at = ends_at
        records.save_film_list(session, collection.id, NAME, picks)
        if tokens:
            add_row_tokens(session, collection, tokens)
        add_audit(
            session,
            "movie_night.create",
            "info",
            collection_id=collection.id,
            people=len(accounts),
            ends_at=iso_utc(ends_at),
            actor=actor,
        )
        session.commit()
        return collection.id


def _new_row(session: Session, secrets, user_ids: list[int], mood: str, owner_watching: bool) -> Collection:
    """The shared row, under the first free name. It is on the owner's Home only when the owner is watching."""
    night = row_name(MOVIE_NIGHT, NAME, row_language(session))
    names = [night, *([f"{NAME} together"] if night == NAME else []), *(f"{night} {n}" for n in range(2, 8))]
    for name in names:
        body = CollectionIn(
            name=name,
            build="shared",
            audience="subset",
            audience_user_ids=list(dict.fromkeys(user_ids)),
            size=SIZE,
            media="movie",
            agent_prompt=mood,
            placement="both" if owner_watching else "off",
            placement_friends="both",
        )
        try:
            return create_row_in_session(session, secrets, body)
        except HTTPException:
            if name == names[-1]:
                raise
    raise AssertionError("unreachable")


def due(session: Session, now: datetime | None = None) -> list[tuple[int, str]]:
    """(row id, why) for each movie night that is over."""
    now = now or datetime.now(UTC)
    found = []
    for row in session.query(Collection).filter(Collection.movie_night.is_(True)).all():
        if row.ends_at is not None and row.ends_at <= now:
            found.append((row.id, "its time is up"))
        elif len(audience_users(session, row)) < 2:
            found.append((row.id, "fewer than two of its people are left"))
    return found


def end_due(state) -> int:
    """Remove every movie night that is over, the way deleting the row does. Returns how many.

    In safe mode none is: the row would go from here and stay on Plex, with nothing left to remove it later.
    """
    if force_dry_run():
        return 0
    with state.sessions() as session:
        ending = due(session)
    ended = 0
    for collection_id, why in ending:
        with state.sessions() as session:
            row = session.get(Collection, collection_id)
            if row is None:
                continue
            slug = row.slug
            template = title_clashes.row_template(session, slug, state.secrets)
        _deleted, steps = delete_row_and_queue(state, collection_id, template=template, max_attempts=REMOVE_ATTEMPTS)
        apply_local_steps(state, steps)
        logger.info("movie night '{}' ended: {}", slug, why)
        ended += 1
    return ended
