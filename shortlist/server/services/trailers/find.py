"""The first part of the ``trailers.choose`` job: an AI looks for titles that nobody's rows found.

Only for a row whose titles come from an AI, and only for people who are short of films or of shows, or of new ones
when the row leans newer. What it finds goes into the person's pool (`requests/pool.py`), where it is chosen from and
checked like every other title. Writes only Shortlist's own database.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from math import ceil

from loguru import logger
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.agent.history import viewer_of
from shortlist.engine.agent.loop import run_agent
from shortlist.engine.agent.missing_search import Absent
from shortlist.engine.agent.missing_titles import titles_finish, titles_message, titles_prompt, titles_tool
from shortlist.engine.agent.prompt import run_facts
from shortlist.engine.agent.tools import Toolbox
from shortlist.engine.breaker import Breaker
from shortlist.engine.context import EngineContext
from shortlist.engine.curator.base import Curator
from shortlist.engine.models import MediaType, PoolTitle, title_with_year
from shortlist.engine.picking.limits import LookupGuard
from shortlist.engine.picking.ranking import new_from
from shortlist.engine.requests.missing import language_allowed
from shortlist.engine.requests.offers import MIN_VOTES
from shortlist.server.db.models import Collection, PickOffer, TrailerPick, User
from shortlist.server.services import jobs
from shortlist.server.services.requests.offering import (
    OFFER_AGAIN_AFTER,
    AppCheck,
    left_to_offer,
    limits_of,
    may_be_offered,
)
from shortlist.server.services.requests.pool import drop_finds, found_for_others, pool_of, save_finds
from shortlist.server.services.runs.context_builder import dislike_threshold, make_search_client
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.themes.theme_store import add_row_tokens
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.answers import forget_choice
from shortlist.server.services.trailers.choose import access_of, only_kind, standing, still_on, still_theirs
from shortlist.server.services.trailers.state import Key
from shortlist.server.settings_store import SettingsStore

#: The titles already found are chosen from after this long. Whoever is left is looked for on the next pass.
FIND_FOR_S = 45 * 60.0
#: Nobody is looked for again sooner, so a row whose limits fit few titles doesn't cost a search every night.
_AGAIN_AFTER = timedelta(days=3)
#: Most titles asked for at once.
_MOST = 30
_MAX_STEPS = 10
_MAX_TOKENS = 150_000
_MAX_SEARCHES = 4
#: How many of a person's newest watched titles the AI reads.
_HISTORY = 60


@dataclass(frozen=True)
class _Low:
    """One person who is short of titles for a row."""

    #: How many they have of what they are short of, and of anything.
    left: int
    have: int
    row: Collection
    user_id: int
    size: int
    #: The kind they are short of, or None for both.
    media: MediaType | None
    #: The row's lean on release date.
    lean: float
    #: Search only titles from this year on.
    since: int | None
    #: What `_short_of` needs to tell whether a search was enough: the kinds they can be shown, the first year that
    #: counts as new, and the titles nobody can be offered.
    usable: AbstractSet[MediaType]
    cut: int | None
    out: AbstractSet[Key]


def find_titles(
    state: State,
    ctx: EngineContext,
    curator: Curator,
    libraries: dict[MediaType, str],
    owned: Callable[[], set[Key]],
) -> str:
    """Have the AI look for titles for everyone who is short of them, fewest first. Returns what the job says about it.

    Args:
        state: The app state.
        ctx: The pass's engine context.
        curator: An AI that can look things up.
        libraries: The library clips of each kind go into.
        owned: Reads which titles the libraries hold, as `choose.standing` takes it.

    Raises:
        JobPostponed: The app is closing. The job goes on with whoever is left once it is back.
    """
    cfg, tmdb = state.run_service.build_requests_context()
    if cfg is None:
        return ""
    with state.sessions() as session:
        drop_finds(session, unless=lambda language: language_allowed(cfg, language))
        session.commit()
    languages = cfg.preferred_languages if cfg.language_mode == "only" else ()
    if cfg.language_mode == "only" and not languages:
        return ""
    low = _running_low(state, ctx, owned(), libraries)
    if not low:
        return ""
    allow, lookups, breaker = AppCheck(cfg, tmdb), LookupGuard(), Breaker()
    until = ctx.clock() + FIND_FOR_S
    found, people, why = 0, set(), ""
    for need in low:
        if getattr(state, "shutting_down", False):
            raise jobs.JobPostponed("Shortlist is closing")
        if breaker.open or lookups.open or ctx.clock() >= until or not still_on(state):
            break
        with state.sessions() as session:
            if not still_theirs(session, need.row, need.user_id):
                continue

        def refuse(titles: list[PoolTitle], need: _Low = need) -> dict[tuple[int, MediaType], str]:
            with state.sessions() as session:
                user = session.get(User, need.user_id)
                fit = may_be_offered(session, user, titles, row=need.row) if user else []
                known = found_for_others(session, need.user_id, need.row)
                known |= {(title.media_type.value, title.tmdb_id) for title in pool_of(session, need.user_id, need.row)}
            fit = [title for title in fit if (title.media_type.value, title.tmdb_id) not in known]
            fit = [title for title in fit if language_allowed(cfg, title.language)]
            free = allow(fit) if fit else []
            # Not said more exactly: the reason can be what someone else here watched or asked for.
            return {
                (title.tmdb_id, title.media_type): "can't be offered"
                if language_allowed(cfg, title.language)
                else "in another language"
                for title in titles
                if title not in free
            }

        try:
            titles, why = _look_for(state, curator, tmdb, need, Absent(MIN_VOTES, languages, refuse, lookups), breaker)
        except (LookupError, RuntimeError) as e:
            log_failure("titles to ask for: could not read what someone watched", e, "WARNING", with_message=False)
            why = "Shortlist couldn't read their watch history"
            continue
        if titles:
            found += len(titles)
            people.add(need.user_id)
    if people:
        return f"The AI found {found} titles for {len(people)} {'person' if len(people) == 1 else 'people'}"
    return f"The AI found no titles ({why.rstrip('.')})" if why else ""


def _look_for(
    state: State,
    curator: Curator,
    tmdb,
    need: _Low,
    absent: Absent,
    breaker: Breaker,
) -> tuple[list[PoolTitle], str]:
    """Look for one person's titles and save them. Returns them, and what went wrong if there are none.

    Raises:
        LookupError, RuntimeError: Their watch history could not be read.
    """
    table, wanted = state.run_service.library_table, min(_MOST, need.size * 2)
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        search = make_search_client(store.get)
        disliked_at = dislike_threshold(store) if store.get("recommendations.use_plex_ratings") else None
        had = _shown_lately(session, need.user_id)
        profile = state.run_service.profile_with_history(session, need.user_id)
    kinds = (need.media,) if need.media else (MediaType.MOVIE, MediaType.SHOW)
    viewer = viewer_of(
        profile,
        table,
        share=0.0,
        media=need.media.value if need.media else "both",
        unstarted_only=False,
        titles=_HISTORY,
        today=date.today(),
        dislike_threshold=disliked_at,
    )
    limits = limits_of(need.row)
    if need.since:
        limits = replace(limits, min_year=max(limits.min_year or need.since, need.since))
    tools = Toolbox(
        table,
        media=kinds,
        tmdb=tmdb,
        search=search,
        viewer=viewer,
        limits=limits,
        max_searches=_MAX_SEARCHES,
        finish=titles_tool(),
        absent=absent,
    )
    facts = run_facts(
        [spec.name for spec in tools.specs()],
        max_steps=_MAX_STEPS,
        max_searches=_MAX_SEARCHES,
        size=wanted,
        limits=limits,
        recency=need.lean,
    )
    finish, titles = titles_finish(wanted, watched=viewer.names, refuse=absent.refuse)
    failures = absent.lookups.failures
    result = run_agent(
        curator,
        tools,
        system=titles_prompt(today=date.today(), wanted=wanted),
        message=titles_message(need.row.agent_prompt.strip(), had=had, languages=absent.languages, facts=facts),
        max_steps=_MAX_STEPS,
        max_tokens=_MAX_TOKENS,
        finish=finish,
    )
    breaker.succeeded() if result.answered else breaker.failed()
    no_tmdb = not titles and absent.lookups.failures > failures
    with state.sessions() as session:
        # Held from the check to the save, so the row can't be changed, turned off or deleted in between.
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if not still_theirs(session, need.row, need.user_id):
            return [], ""
        row = session.get(Collection, need.row.id)
        save_finds(session, need.user_id, row, titles)
        if titles and not _short_of(_left(session, need.user_id, row, need.out), need.usable, need.size, need.cut):
            # Enough now, so this job picks their row again with these in it. Too few wait for a place instead: a
            # row picked again after every search would change every 3 days.
            forget_choice(session, row.id, need.user_id)
        if result.answered and not no_tmdb:
            _searched_now(session, need)
        if result.tokens:
            add_row_tokens(session, row, result.tokens)
        session.commit()
    logger.info("titles to ask for: the AI found {} of {} wanted, {} tokens", len(titles), wanted, result.tokens)
    return titles, "TMDB didn't answer" if no_tmdb else result.error


def _running_low(state: State, ctx: EngineContext, owned: set[Key], libraries: dict[MediaType, str]) -> list[_Low]:
    """Who is short of titles for a row (`_short_of`), those with fewest first."""
    now = standing(state, owned)
    rows = [row for row in now.rows if row.titles_from != "rows"]
    if not rows:
        return []
    access, since = access_of(ctx, now, libraries), datetime.now(UTC) - _AGAIN_AFTER
    out = owned | now.failed
    low = []
    for row in rows:
        with state.sessions() as session:
            searched = trailer_state.searched(session).get(str(row.id), {})
        lean = now.leans[row.id]
        cut = new_from(datetime.now(UTC).year, lean)
        if cut and row.max_year and row.max_year < cut:
            cut = None  # the row takes nothing that new
        for user in now.people[row.id]:
            last = searched.get(str(user.id))
            if not (usable := access.get(user.id)) or (last and datetime.fromisoformat(last) > since):
                continue
            size = now.size(row, user)
            with state.sessions() as session:
                titles = _left(session, user.id, row, out)
            if not (short := _short_of(titles, usable, size, cut)):
                continue
            only_new = all(new_only for _count, new_only in short.values())
            low.append(
                _Low(
                    left=sum(count for count, _new_only in short.values()),
                    have=len(titles),
                    row=row,
                    user_id=user.id,
                    size=size,
                    media=only_kind(short.keys()),
                    lean=lean,
                    since=cut if only_new else None,
                    usable=usable,
                    cut=cut,
                    out=out,
                )
            )
    # With as few of what is short, whoever has fewer titles of any kind comes first.
    return sorted(low, key=lambda need: (need.left, need.have))


def _left(session: Session, user_id: int, row: Collection, out: AbstractSet[Key]) -> list[PoolTitle]:
    """What someone can still be offered in the row. ``out`` is what nobody can be offered."""
    return left_to_offer(session, session.get(User, user_id), owned=out, row=row)


def _short_of(
    titles: list[PoolTitle], usable: AbstractSet[MediaType], size: int, cut: int | None
) -> dict[MediaType, tuple[int, bool]]:
    """The kinds of title someone is short of: each with fewer than its share of the row.

    Args:
        titles: What they can still be offered in the row.
        usable: The kinds they can be shown.
        size: Their row's size.
        cut: The first year that counts as new, when new titles matter.

    Returns:
        Per short kind, how many they have of what is short, and whether only new ones are.
    """
    share = ceil(size / len(usable))
    short = {}
    for media in (kind for kind in MediaType if kind in usable):
        mine = [title for title in titles if title.media_type is media]
        new = sum(1 for title in mine if cut and (title.year is None or title.year >= cut))
        if len(mine) < share:
            short[media] = len(mine), False
        elif cut and new < share:
            short[media] = new, True
    return short


def _shown_lately(session: Session, user_id: int) -> list[str]:
    """The names of the titles this person was offered or holds, newest first."""
    offered = session.query(PickOffer.title, PickOffer.year).filter(
        PickOffer.user_id == user_id, PickOffer.offered_at > datetime.now(UTC) - OFFER_AGAIN_AFTER
    )
    holds = session.query(TrailerPick.title, TrailerPick.year).filter_by(user_id=user_id)
    listed = [*holds.order_by(TrailerPick.id.desc()), *offered.order_by(PickOffer.offered_at.desc())]
    return list(dict.fromkeys(title_with_year(title, year) for title, year in listed if title))


def _searched_now(session: Session, need: _Low) -> None:
    """Note that an AI looked for them now. Searches too old to count are dropped."""
    now, searched = datetime.now(UTC), trailer_state.searched(session)
    recent = {
        user_id: at
        for user_id, at in searched.get(str(need.row.id), {}).items()
        if datetime.fromisoformat(at) > now - _AGAIN_AFTER
    }
    changed = {**searched, str(need.row.id): {**recent, str(need.user_id): now.isoformat()}}
    trailer_state.update_in_transaction(session, searched=changed)
