"""Ask the agent for one list, and save it as the theme its row delivers from.

A run that fails, is refused or hits a limit saves nothing, so the row keeps its last list.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial

from fastapi import HTTPException
from loguru import logger
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.agent.history import viewer_of
from shortlist.engine.agent.loop import AgentResult, run_agent
from shortlist.engine.agent.prompt import first_message, run_facts, system_prompt
from shortlist.engine.agent.tools import Toolbox
from shortlist.engine.breaker import Breaker
from shortlist.engine.curator import provider_configured
from shortlist.engine.curator.base import Curator, PlanError
from shortlist.engine.library.similar import SimilarTitles
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import MediaType, RowLimits, UserProfile
from shortlist.server.db.models import AgentRun, Collection, Theme, ThemeHistory, WatchlistTitle
from shortlist.server.services.agents import records
from shortlist.server.services.audit import add_audit
from shortlist.server.services.people.person_row_overrides import base_row_values
from shortlist.server.services.plans.plan import PlanUse, plan_curator, plan_use, signed_in
from shortlist.server.services.requests.filing import file_waiting
from shortlist.server.services.runs.context_builder import dislike_threshold, make_search_client, saved_curator
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.similar_titles import popular_recent, watcher_counts
from shortlist.server.services.themes.season_catalogue import ai_name_language
from shortlist.server.services.themes.theme_models import BRIEF_MAX, ThemeIn, ThemePickIO, ThemeSaveIn
from shortlist.server.services.themes.theme_rotation import DEFAULT_THEME_DAYS, set_current
from shortlist.server.services.themes.theme_store import (
    RowPaused,
    ThemeStoreError,
    add_row_tokens,
    reject_person_title_clash,
    reject_title_clashes,
    save_theme,
)
from shortlist.server.settings_store import SettingsStore

PAUSED = "AI is paused for this row. Turn off Pause AI for this row on the row's page."
NO_PROVIDER = "No AI provider is set up. Add one in Settings."
NOT_INDEXED = "Shortlist hasn't read your libraries yet. Press Check now on the Library page, then try again."
NO_HISTORY = "Shortlist couldn't read their watch history. Check the Plex connection."
_UNEXPECTED = "Something went wrong while making the list. The log has the details."
_CHANGED = "The row changed while the list was being made, so it was not saved."
NEEDS_KEY_PERSON = "A list for each person needs an API key, OpenRouter or your own AI server. Connect one in Settings."
NEEDS_KEY = "Your AI plan can't make this list. Connect an API key, OpenRouter or your own AI server in Settings."
NEEDS_CONSENT = "Scheduled rows can't use your AI plan yet. Allow it in Settings, Connections."


@dataclass(frozen=True)
class AgentTools:
    """The clients one list needs. ``unavailable`` says why none can be made."""

    curator: Curator | None = None
    tmdb: object | None = None
    search: object | None = None
    unavailable: str = ""
    #: Puts titles a saved list asked for on the Requests page (`file_waiting`).
    file_missing: Callable[..., int] | None = None


def agent_tools(state, for_lists: bool = False) -> AgentTools:
    """The AI provider (on the agent rows' model), TMDB and the owner's web search. Touches no network.

    ``for_lists`` is making a row's list, where signing in to a plan is enough on its own: ``curator`` is
    then None, and `ask_agent` chooses per list whether the plan may be used.
    """
    plan_chosen = for_lists and signed_in(state)
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        try:
            curator = saved_curator(store.get, agent=True)
            search = make_search_client(store.get)
        except Exception as e:
            log_failure("agent row: could not set up the AI provider", e, "WARNING", with_message=False)
            if not plan_chosen:
                return AgentTools(unavailable="The AI provider settings are invalid. Check them in Settings.")
            curator = search = None
    if curator is None and not plan_chosen:
        return AgentTools(unavailable=NO_PROVIDER)
    tmdb = state.run_service.build_tmdb_only()
    return AgentTools(curator=curator, tmdb=tmdb, search=search, file_missing=partial(file_waiting, state))


@dataclass(frozen=True)
class AgentDeps:
    """What making lists needs from the app. ``tools`` is only called once a list is really wanted."""

    sessions: Callable[[], Session]
    secrets: object
    tools: Callable[[], AgentTools]
    library: LibraryTable | None
    profile_for: Callable[[Session, int], UserProfile]
    #: None when the owner switched it off; the AI then searches by words alone.
    similar_titles: SimilarTitles | None = None
    #: The owner's AI plan for one use, or None.
    plan: Callable[[PlanUse], Curator | None] = lambda _use: None
    #: (scope, cause) -> why no list can be made with a plan and no API key, else "".
    unusable: Callable[[str, str], str] = lambda _scope, _cause: ""
    by_api_token: bool = False


def unusable(state, scope: str, cause: str, *, by_api_token: bool = False) -> str:
    """Why nothing can make this list, for an install that signed in to a plan; "" when something can.

    Without a plan it is always "", and a missing provider is reported by the run as before. Asked
    before a run is claimed, so a list that was never going to be made does not count towards `backing_off`.
    """
    use = plan_use(scope, cause, by_api_token=by_api_token)
    try:
        if use is not None and plan_curator(state, use) is not None:
            return ""
    except PlanError as error:
        return str(error)
    with state.sessions() as session:
        provider = str(SettingsStore(session, state.secrets).get("curator.provider") or "")
    if provider_configured(provider) or not signed_in(state):
        return ""
    if scope != "everyone":
        return NEEDS_KEY_PERSON
    return NEEDS_CONSENT if use is PlanUse.SCHEDULED_LIST else NEEDS_KEY


def deps_from(state, *, by_api_token: bool = False) -> AgentDeps:
    """``by_api_token`` is a request made with the API token, not by the owner in the app (`plan_use`)."""
    return AgentDeps(
        sessions=state.sessions,
        secrets=state.secrets,
        tools=lambda: agent_tools(state, for_lists=True),
        library=state.run_service.library_table,
        profile_for=state.run_service.profile_with_history,
        similar_titles=state.run_service.similar_titles(),
        plan=partial(plan_curator, state),
        unusable=partial(unusable, state, by_api_token=by_api_token),
        by_api_token=by_api_token,
    )


@dataclass(frozen=True)
class Brief:
    """What one list is asked for."""

    prompt: str
    scope: str
    tools: tuple[str, ...]
    max_steps: int
    max_tokens: int
    media: str
    library_keys: tuple[str, ...]
    size: int
    changes: tuple[str, ...] = ()
    limits: RowLimits = field(default_factory=RowLimits)
    max_searches: int = 6
    #: How many of the person's newest watched titles the AI reads.
    history: int = 50
    ask_missing: bool = False
    #: The row's share of watched titles; 0 leaves them out, None is the server's setting.
    watched_pct: float | None = None
    unstarted_only: bool = False
    #: -1 leans older, 0 ignores release date, 1 leans newer.
    recency: float = 0.0


def brief_of(session: Session, secrets, collection: Collection) -> Brief:
    store = SettingsStore(session, secrets)
    return Brief(
        prompt=collection.agent_prompt,
        scope=collection.agent_scope,
        tools=tuple(collection.agent_tools or ()),
        max_steps=collection.agent_max_steps,
        max_tokens=collection.agent_max_tokens,
        media=collection.media or "both",
        library_keys=tuple(str(k) for k in collection.library_keys or []),
        size=int(base_row_values(collection, store)["row_size"]),
        changes=tuple(str(c["text"]) for c in collection.agent_changes or []),
        limits=RowLimits(collection.max_runtime, collection.min_year, collection.max_year, collection.min_rating),
        max_searches=collection.agent_max_searches,
        history=collection.agent_history,
        ask_missing=collection.agent_ask_missing,
        watched_pct=collection.watched_pct,
        unstarted_only=bool(collection.unstarted_only),
        recency=row_recency(store, collection.recency),
    )


def row_recency(store: SettingsStore, own: float | None) -> float:
    """The row's own lean on release date, else the server's."""
    return float(store.get("recommendations.recency") or 0.0) if own is None else own


def _watchlist(session: Session, user_id: int) -> list[tuple[MediaType, int]]:
    """Their Watchlist as last read, newest first. Never reads plex.tv."""
    rows = session.execute(
        select(WatchlistTitle.media, WatchlistTitle.tmdb_id)
        .where(WatchlistTitle.user_id == user_id, WatchlistTitle.gone_at.is_(None))
        .order_by(WatchlistTitle.first_seen_at.desc(), WatchlistTitle.id.desc())
    )
    return [(MediaType(media), tmdb_id) for media, tmdb_id in rows]


def _kinds(media: str) -> tuple[MediaType, ...]:
    return (MediaType(media),) if media in ("movie", "show") else (MediaType.MOVIE, MediaType.SHOW)


def ask_agent(
    deps: AgentDeps,
    brief: Brief,
    user_id: int | None,
    previous: Sequence[records.LastList] = (),
    finished: tuple[str, int | None] | None = None,
    on_step: Callable[[AgentResult], None] = lambda _result: None,
    cause: str = "",
) -> AgentResult:
    """Run the agent once. Never raises: every way it can fail is a result with a sentence.

    Watch history is read only for a brief whose scope is "person". ``cause`` is what the run records; with the
    scope it decides whether the owner's AI plan may make this list.
    """
    try:
        built = deps.tools()
        if built.unavailable:
            return AgentResult(error=built.unavailable)
        use = plan_use(brief.scope, cause, by_api_token=deps.by_api_token)
        curator = (deps.plan(use) if use is not None else None) or built.curator
        if curator is None:
            return AgentResult(error=NEEDS_KEY_PERSON if brief.scope == "person" else NEEDS_KEY)
        if deps.library is None or not deps.library.section_keys():
            return AgentResult(error=NOT_INDEXED)
        person = brief.scope == "person"
        viewer = watchlist = disliked_at = None
        share = 0.0
        if person:
            try:
                with deps.sessions() as session:
                    store = SettingsStore(session, deps.secrets)
                    share = brief.watched_pct
                    if share is None:
                        share = float(store.get("recommendations.watched_pct") or 0.0)
                    disliked_at = dislike_threshold(store) if store.get("recommendations.use_plex_ratings") else None
                    if "watchlist" in brief.tools:
                        watchlist = _watchlist(session, user_id)
                    profile = deps.profile_for(session, user_id)
            except (LookupError, RuntimeError) as e:
                log_failure("agent row: could not read watch history", e, "WARNING", with_message=False)
                return AgentResult(error=NO_HISTORY)
            viewer = viewer_of(
                profile,
                deps.library,
                share=share,
                media=brief.media,
                unstarted_only=brief.unstarted_only,
                titles=brief.history,
                today=datetime.now().date(),
                dislike_threshold=disliked_at,
            )
        tools = Toolbox(
            deps.library,
            media=_kinds(brief.media),
            section_keys=brief.library_keys,
            tmdb=built.tmdb,
            trending="trending" in brief.tools,
            search=built.search if "web" in brief.tools else None,
            similar="similar" in brief.tools,
            similar_titles=deps.similar_titles,
            popular=popular_recent(deps.sessions) if "popular" in brief.tools else None,
            watched_by=watcher_counts(deps.sessions) if "popular" in brief.tools and not person else None,
            watchlist=watchlist,
            viewer=viewer,
            limits=brief.limits,
            max_searches=brief.max_searches,
            ask_missing=brief.ask_missing,
        )
        with deps.sessions() as session:
            name_language = ai_name_language(session)
        facts = run_facts(
            [spec.name for spec in tools.specs()],
            max_steps=brief.max_steps,
            max_searches=brief.max_searches,
            size=brief.size,
            watched_share=share,
            limits=brief.limits,
            recency=brief.recency,
        )
        return run_agent(
            curator,
            tools,
            system=system_prompt(
                today=datetime.now().date(),
                size=brief.size,
                person=person,
                ask_missing=tools.ask_missing,
                name_language=name_language,
            ),
            message=first_message(
                brief.prompt,
                changes=brief.changes,
                finished=finished,
                previous=[(last.name, last.idea) for last in previous],
                had=previous[0].titles if previous else (),
                facts=facts,
            ),
            max_steps=brief.max_steps,
            max_tokens=brief.max_tokens,
            on_step=on_step,
        )
    except PlanError as e:
        return AgentResult(error=str(e))
    except Exception as e:
        log_failure("agent row: making a list failed", e, "WARNING", with_message=False)
        return AgentResult(error=_UNEXPECTED)


def try_it(deps: AgentDeps, run_id: int, brief: Brief, user_id: int | None) -> None:
    """A "Try it": the same agent, and nothing written but its own `agent_runs` row and the row's token count."""
    try:
        result = ask_agent(deps, brief, user_id, on_step=partial(records.progress, deps.sessions, run_id), cause="try")
        with deps.sessions() as session:
            records.finish(session, run_id, result)
            run = session.get(AgentRun, run_id)
            if result.tokens and run is not None and run.collection_id is not None:
                # A try of a saved row is part of what that row has cost.
                add_row_tokens(session, session.get(Collection, run.collection_id), result.tokens)
            session.commit()
    finally:
        records.release(run_id)


def still_wanted(collection: Collection, user_id: int | None) -> bool:
    """Whether the row still keeps a list for this person, or for everyone when None.

    The owner can switch that while lists are being made. Without this check one person's last list would go into
    the request for everyone's, which may use the owner's AI plan.
    """
    return (user_id is None) == (collection.agent_scope == "everyone")


def make_list(deps: AgentDeps, run_id: int, finished: tuple[str, int | None] | None = None) -> AgentResult:
    """Make and save the list for the claimed run ``run_id``. The caller holds the (row, person) lock.

    ``finished`` is the (title, year) the person just finished, when that is why. Never pass it for a row for
    everyone.
    """
    try:
        with deps.sessions() as session:
            run = session.get(AgentRun, run_id)
            collection = None if run is None else session.get(Collection, run.collection_id)
            if collection is None:
                return AgentResult(error=_CHANGED)
            collection_id, user_id, cause = collection.id, run.user_id, run.cause
            paused, wanted = bool(collection.ai_paused), still_wanted(collection, user_id)
            brief = brief_of(session, deps.secrets, collection)
            previous = records.last_lists(session, collection_id, user_id)
        if paused:
            result = AgentResult(error=PAUSED)
        elif not wanted:
            result = AgentResult(error=_CHANGED)
        else:
            on_step = partial(records.progress, deps.sessions, run_id)
            result = ask_agent(deps, brief, user_id, previous, finished, on_step, cause=cause)
        _record(deps, run_id, collection_id, user_id, brief.scope, result)
        if result.status == "ok" and result.missing:
            _file_missing(deps, collection_id, user_id, result.missing)
        return result
    finally:
        records.release(run_id)


def _file_missing(deps: AgentDeps, collection_id: int, user_id: int | None, titles: list[dict]) -> None:
    """Ask the owner for what a saved list named. Never raises: the list is already saved."""
    try:
        if (file := deps.tools().file_missing) is not None:
            file(collection_id=collection_id, user_id=user_id, titles=titles)
    except Exception as e:
        log_failure("agent row: could not add titles to Requests", e, "WARNING", with_message=False)


def note_answer(breaker: Breaker, result: AgentResult) -> None:
    """Tell ``breaker`` whether the AI provider answered for this list."""
    if result.provider_failed:
        breaker.failed()
    elif result.tokens:
        breaker.succeeded()


def record_failure(deps: AgentDeps, run_id: int, error: str) -> None:
    """End a claimed run that could not be made, with its reason. Never raises."""
    try:
        with deps.sessions() as session:
            run = session.get(AgentRun, run_id)
            if run is None or run.status != "running":
                return
            collection_id, user_id = run.collection_id, run.user_id
        _record(deps, run_id, collection_id, user_id, "", AgentResult(error=error))
    except Exception as e:
        log_failure("agent row: could not record a failed run", e, "WARNING", with_message=False)


def _record(
    deps: AgentDeps, run_id: int, collection_id: int, user_id: int | None, scope: str, result: AgentResult
) -> None:
    """Save a good list, charge the tokens whatever happened, and record the run."""
    theme_id = None
    if result.status == "ok":
        try:
            with deps.sessions() as session:
                collection = session.get(Collection, collection_id)
                if collection is None or (collection.theme_mode, collection.agent_scope) != ("agent", scope):
                    result.status, result.error = "failed", _CHANGED
                else:
                    theme_id = _save(session, deps, collection, user_id, result).id
                    records.finish(session, run_id, result, theme_id=theme_id)
                    _audit(session, collection_id, user_id, result)
                    session.commit()
                    return
        except RowPaused:
            result.status, result.error = "failed", PAUSED
        except (ThemeStoreError, ValidationError, HTTPException) as e:
            result.status = "failed"
            result.error = str(e) if isinstance(e, ThemeStoreError) else "The AI's list could not be saved."
        except Exception as e:
            log_failure("agent row: could not save a list", e, "WARNING", with_message=False)
            result.status, result.error = "failed", _UNEXPECTED
    with deps.sessions() as session:
        collection = session.get(Collection, collection_id)
        if collection is not None:
            if result.tokens:
                add_row_tokens(session, collection, result.tokens)
            records.finish(session, run_id, result)
            session.flush()
            note = _wait_note(session, run_id, collection, user_id)
            _audit(session, collection_id, user_id, result, note, had_list=has_list(session, collection, user_id))
            session.commit()


def current_since(session: Session, collection_id: int, user_id: int) -> datetime | None:
    """When the list a person's row holds became theirs; None when they have none."""
    return session.scalars(
        select(ThemeHistory.started_at)
        .where(
            ThemeHistory.collection_id == collection_id,
            ThemeHistory.user_id == user_id,
            ThemeHistory.state == "current",
            ThemeHistory.theme_id.is_not(None),
        )
        .order_by(ThemeHistory.id.desc())
        .limit(1)
    ).first()


def has_list(session: Session, collection: Collection, user_id: int | None) -> bool:
    """Whether a run has a list to build this row (for this person) from."""
    if user_id is None:
        return collection.theme_id is not None
    return current_since(session, collection.id, user_id) is not None


def backing_off(session: Session, collection: Collection, user_id: int | None, now: datetime) -> bool:
    """Whether automatic tries wait: the last ones all failed, less than the row's number of days ago.

    Counted by the day, as the schedule is, so a pass that starts a little earlier than the last still tries.
    """
    failing = records.failing_since(session, collection.id, user_id)
    days = timedelta(days=collection.theme_days or DEFAULT_THEME_DAYS)
    return failing is not None and now.date() < (failing + days).date()


def _wait_note(session: Session, run_id: int, collection: Collection, user_id: int | None) -> str:
    """What the audit says when this failed run is the one that makes the schedule wait."""
    run = session.get(AgentRun, run_id)
    if (
        run is None
        or run.cause not in ("schedule", "event")
        or records.failing_since(session, collection.id, user_id) is None
    ):
        return ""
    return (
        f" It has failed {records.FAILING_AFTER} or more times in a row, so the next automatic try is in "
        f"{collection.theme_days or DEFAULT_THEME_DAYS} days. Making a new list now still works."
    )


def _audit(
    session: Session,
    collection_id: int,
    user_id: int | None,
    result: AgentResult,
    note: str = "",
    *,
    had_list: bool = True,
) -> None:
    """One `agent.list` event. ``had_list`` is whether a failure leaves a list in place."""
    ok = result.status == "ok"
    if not ok:
        logger.warning("agent row {}: kept its last list ({})", collection_id, result.error)
    add_audit(
        session,
        "agent.list",
        "info" if ok else "error",
        collection_id=collection_id,
        user_id=user_id,
        action="made" if ok else result.status,
        theme=result.name if ok else "",
        detail="" if ok else result.error + note,
        tokens=result.tokens,
        had_list=had_list,
    )


def _save(session: Session, deps: AgentDeps, collection: Collection, user_id: int | None, result: AgentResult) -> Theme:
    """Store the list as a theme through the theme store, so its limits and title-clash checks hold.

    A row for everyone keeps one theme and rewrites it. A person gets a new one each time, in `theme_history`.
    """
    existing = None
    if user_id is None and collection.theme_id is not None:
        ours = session.scalars(
            select(AgentRun.id).where(AgentRun.collection_id == collection.id, AgentRun.theme_id == collection.theme_id)
        ).first()
        others = session.scalars(
            select(Collection.id).where(Collection.theme_id == collection.theme_id, Collection.id != collection.id)
        ).first()
        if ours is not None and others is None:
            existing = session.get(Theme, collection.theme_id)
    draft = ThemeIn(
        name=result.name,
        brief=collection.agent_prompt[:BRIEF_MAX],
        origin="ai",
        media=[kind.value for kind in _kinds(collection.media)],
        picks=[
            ThemePickIO(
                tmdb_id=pick.key.tmdb_id,
                media=pick.key.media_type.value,
                origin="ai",
                reason=pick.reason or None,
                title=pick.title,
                year=pick.year,
            )
            for pick in result.picks
        ],
    )
    body = ThemeSaveIn(draft=draft, tokens=result.tokens, collection_id=collection.id)
    theme = save_theme(session, deps.secrets, body, existing=existing)
    if user_id is None:
        if existing is None:
            collection.theme_id = theme.id
            session.flush()
            reject_title_clashes(session, deps.secrets, theme)
    else:
        reject_person_title_clash(session, deps.secrets, collection, user_id, theme)
        set_current(session, collection, user_id, theme, datetime.now(UTC))
    return theme
