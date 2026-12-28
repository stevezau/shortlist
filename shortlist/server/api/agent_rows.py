"""AI agent rows (#291): try a request, make a list now, see what was looked up, and ask for changes.

A list takes minutes, so it is made after the reply: the POSTs answer 202 with a run id to poll.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from loguru import logger
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.agent.prompt import system_prompt
from shortlist.engine.breaker import Breaker
from shortlist.engine.curator import provider_configured
from shortlist.engine.models import MAX_ROW_SIZE, MIN_ROW_SIZE, RowLimits
from shortlist.server.auth import ViaApiToken, require_owner
from shortlist.server.db.models import AgentRun, Collection, User
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.agents import lists, records
from shortlist.server.services.agents.rotation import NO_LIST_STOPPED
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.services.chatgpt.plan import connected, scheduled_allowed
from shortlist.server.services.rows.models import AgentTool
from shortlist.server.services.runs.context_builder import make_search_client
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.similar_titles import popular_recent
from shortlist.server.services.themes.season_catalogue import ai_name_language
from shortlist.server.services.themes.theme_rotation import call_once, rotating_users, target_lock
from shortlist.server.services.themes.year_range import refuse_reversed_years
from shortlist.server.settings_store import SettingsStore

router = APIRouter(tags=["agent rows"], dependencies=[Depends(require_owner)])

CHANGES_KEPT = 10
CHANGE_MAX = 300
NOT_ANSWERING = "The AI provider isn't answering, so no new list was made."
STOPPED = "The list could not be made. Check the log, then try again."


class AgentTryRequest(StrictRequestModel):
    collection_id: int | None = Field(
        default=None, description="The saved row being edited; the tokens the try uses are added to its count."
    )
    prompt: str = Field(min_length=10, max_length=2000)
    scope: Literal["everyone", "person"] = "everyone"
    tools: list[AgentTool] = Field(default_factory=list)
    max_steps: int = Field(default=10, ge=4, le=30)
    max_tokens: int = Field(default=150_000, ge=20_000, le=500_000)
    max_searches: int = Field(default=6, ge=1, le=20)
    history: int = Field(default=50, ge=10, le=200)
    ask_missing: bool = False
    watched_pct: float | None = Field(
        default=None, ge=0, le=1, description="The row's share of watched titles; 0 leaves out what they have watched."
    )
    media: Literal["movie", "show", "both"] = "both"
    library_keys: list[str] = Field(default_factory=list)
    user_id: int | None = Field(default=None, description="Who to try it on; needed when scope is person.")
    size: int | None = Field(
        default=None, ge=MIN_ROW_SIZE, le=MAX_ROW_SIZE, description="The row's size; null is the server's."
    )
    max_runtime: int | None = Field(default=None, ge=1, description="Longest title in minutes; null is no limit.")
    min_year: int | None = Field(default=None, description="Earliest release year; null is no limit.")
    max_year: int | None = Field(default=None, description="Latest release year; null is no limit.")
    min_rating: float | None = Field(
        default=None, ge=0, le=10, description="Lowest TMDB rating, out of 10; null is no limit."
    )
    recency: float | None = Field(
        default=None,
        ge=-1,
        le=1,
        description="-1 leans older, 0 ignores release date, 1 leans newer; null is the server's.",
    )


class AgentRunRequest(StrictRequestModel):
    user_id: int | None = Field(
        default=None, description="On a row made for each person, only this one. Null is everyone it builds for."
    )


class AgentChangeRequest(StrictRequestModel):
    text: str = Field(min_length=1, max_length=CHANGE_MAX)


class AgentStartedOut(PassthroughModel):
    run_id: int


class AgentStartedManyOut(PassthroughModel):
    run_ids: list[int]


class AgentStepOut(PassthroughModel):
    tool: str
    asked: str = Field(description="What was asked, shortened. For build_row, the row's name.")
    found: int = Field(description="How many titles or results came back.")
    held: int | None = Field(
        default=None, description="For check_titles: how many names the libraries hold, usable in the row or not."
    )
    order: str | None = Field(default=None, description="For a search given only a sort order: that order.")
    names: list[str] = Field(
        default_factory=list,
        description="The first 40 titles or web pages found. Empty for the finished list and for older runs.",
    )


class AgentPickOut(PassthroughModel):
    tmdb_id: int
    media: Literal["movie", "show"]
    title: str
    year: int | None
    reason: str
    rating_key: int = Field(description="Its Plex key, for its poster.")


class AgentMissingOut(PassthroughModel):
    tmdb_id: int
    media: Literal["movie", "show"]
    title: str
    year: int | None
    reason: str


class AgentRunOut(PassthroughModel):
    id: int
    collection_id: int | None = Field(description="Null for a try of a row that isn't saved yet.")
    user_id: int | None = Field(description="Null for a list made for everyone.")
    person: str | None
    status: Literal["running", "ok", "failed", "capped"]
    cause: Literal["schedule", "try", "event", "owner"]
    name: str
    idea: str
    picks: list[AgentPickOut]
    missing: list[AgentMissingOut] = Field(description="Titles it named that your libraries don't have.")
    steps: list[AgentStepOut]
    tokens: int
    error: str | None
    started_at: str
    finished_at: str | None


class AgentRunsOut(PassthroughModel):
    runs: list[AgentRunOut] = Field(description="Newest first.")


class AgentChangesOut(PassthroughModel):
    changes: list[dict[str, str]] = Field(description="Oldest first; each has text and added_at.")


class AgentStatusOut(PassthroughModel):
    ai_ready: bool = Field(description="An AI provider is set up.")
    plan_ready: bool = Field(description="A ChatGPT plan is signed in. It makes lists for everyone only.")
    plan_scheduled: bool = Field(description="The owner lets rows for everyone use the plan on a schedule.")
    web_search_available: bool = Field(description="A web search provider is set up, so a row can search the web.")
    trending_available: bool = Field(description="A TMDB key is set, so a row can read the trending lists.")
    library_indexed: bool = Field(description="The libraries are indexed, so there is something to search.")
    popular_available: bool = Field(description="Two or more people here watched the same title lately.")
    requests_on: bool = Field(description="Find missing titles is on, so the AI can name titles to ask for.")


class AgentInstructionsOut(PassthroughModel):
    text: str = Field(description="What the AI is told before the request, word for word.")


def _agent_row(session: Session, collection_id: int) -> Collection:
    collection = session.get(Collection, collection_id)
    if collection is None or collection.theme_mode != "agent":
        raise HTTPException(status_code=404, detail="The AI doesn't choose that row's list.")
    return collection


def _claim(session: Session, **kwargs) -> int:
    try:
        return records.claim(session, **kwargs)
    except records.Busy as e:
        raise HTTPException(status_code=409, detail=str(e)) from None


def _make_locked(deps: lists.AgentDeps, claimed: list[tuple[int, int, int | None]]) -> list[int | None]:
    """Make each claimed list in turn. One that fails is recorded and released, and the rest carry on.

    Returns:
        Who got a new list (None for a row for everyone).
    """
    made: list[int | None] = []
    deps = replace(deps, tools=call_once(deps.tools))
    breaker = Breaker()
    failed_in_a_row = 0
    for run_id, collection_id, user_id in claimed:
        try:
            if breaker.open:
                lists.record_failure(deps, run_id, NOT_ANSWERING)
                continue
            if failed_in_a_row >= records.FAILING_AFTER:
                lists.record_failure(deps, run_id, NO_LIST_STOPPED)
                continue
            with target_lock(collection_id, user_id or 0):
                result = lists.make_list(deps, run_id)
            lists.note_answer(breaker, result)
            # A provider that never answered costs nothing, and the breaker counts those.
            failed_in_a_row = 0 if result.status == "ok" else failed_in_a_row + bool(result.tokens)
            if result.status == "ok":
                made.append(user_id)
        except Exception as e:
            log_failure("agent row: making a list stopped", e, "WARNING", with_message=False)
            lists.record_failure(deps, run_id, STOPPED)
        finally:
            records.release(run_id)
    return made


async def _make_then_build(
    state, collection_id: int, claimed: list[tuple[int, int, int | None]], by_token: bool
) -> None:
    """Make the lists, then build the row for whoever got one. A run already going is queued behind."""
    made = await asyncio.to_thread(_make_locked, lists.deps_from(state, by_api_token=by_token), claimed)
    if not made:
        return
    with state.sessions() as session:
        collection = session.get(Collection, collection_id)
        if collection is None or not collection.enabled or SettingsStore(session).get("paused_all"):
            logger.info("agent row {}: not built now; it is off or all runs are paused", collection_id)
            return
    user_ids = None if None in made else sorted(user for user in made if user is not None)
    try:
        await state.run_service.start_run(
            trigger="manual",
            dry_run=False,
            user_ids=user_ids,
            collection_ids=[collection_id],
            by_api_token=by_token,
        )
    except Exception as e:
        log_failure("agent row: could not start the run that builds the new list", e, "WARNING", with_message=False)


def _claim_each(session: Session, collection_id: int, people: list[int | None]) -> list[tuple[int, int, int | None]]:
    """Claim a run for everyone in ``people`` whose list is not already being made; 409 when that is nobody.

    A failure part-way releases what was claimed, or those people would be refused until a restart.
    """
    claimed: list[tuple[int, int, int | None]] = []
    busy = ""
    try:
        for user_id in people:
            try:
                run_id = records.claim(session, collection_id=collection_id, user_id=user_id, cause="owner")
            except records.Busy as e:
                busy = str(e)
                continue
            claimed.append((run_id, collection_id, user_id))
    except Exception:
        for run_id, _row, _user in claimed:
            records.release(run_id)
        raise
    if not claimed:
        raise HTTPException(status_code=409, detail=busy)
    return claimed


@router.get("/agent-rows/status", response_model=AgentStatusOut)
def agent_status(request: Request) -> dict:
    """What an AI agent row can use on this install."""
    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        provider = str(store.get("curator.provider") or "").strip().lower()
        search = make_search_client(store.get) is not None
        tmdb = bool(store.get("tmdb.apikey"))
        requests_on = bool(store.get("requests.enabled"))
    table = state.run_service.library_table
    return {
        "ai_ready": provider_configured(provider),
        "plan_ready": connected(state),
        "plan_scheduled": scheduled_allowed(state),
        "web_search_available": search,
        "trending_available": tmdb,
        "library_indexed": bool(table and table.section_keys()),
        "popular_available": bool(popular_recent(state.sessions)),
        "requests_on": requests_on,
    }


@router.get("/agent-rows/instructions", response_model=AgentInstructionsOut)
def agent_instructions(
    request: Request,
    scope: Literal["everyone", "person"] = "everyone",
    size: Annotated[int, Query(ge=MIN_ROW_SIZE, le=MAX_ROW_SIZE)] = 15,
    ask_missing: bool = False,
) -> dict:
    """What the AI is told before the request, so the owner can read the rules it works to."""
    with request.app.state.sessions() as session:
        name_language = ai_name_language(session)
    text = system_prompt(
        today=datetime.now().date(),
        size=size,
        person=scope == "person",
        ask_missing=ask_missing,
        name_language=name_language,
    )
    return {"text": text}


@router.post("/agent-rows/try", status_code=202, response_model=AgentStartedOut)
def try_agent_row(body: AgentTryRequest, request: Request, background: BackgroundTasks, by_token: ViaApiToken) -> dict:
    """Make a list without saving it or touching Plex. It costs AI tokens. One at a time."""
    state = request.app.state
    refuse_reversed_years(body.min_year, body.max_year)
    person = body.scope == "person"
    if reason := lists.unusable(state, body.scope, "try", by_api_token=by_token):
        raise HTTPException(status_code=409, detail=reason)
    with state.sessions() as session:
        if person and (body.user_id is None or session.get(User, body.user_id) is None):
            raise HTTPException(status_code=422, detail="Pick a person to try it on.")
        user_id = body.user_id if person else None
        store = SettingsStore(session, state.secrets)
        size = body.size or int(store.get("row.size"))
        recency = lists.row_recency(store, body.recency)
        saved = None if body.collection_id is None else session.get(Collection, body.collection_id)
        if body.collection_id is not None and saved is None:
            raise HTTPException(status_code=404, detail="No such row.")
        if saved is not None and saved.ai_paused:
            raise HTTPException(status_code=409, detail=lists.PAUSED)
        run_id = _claim(session, collection_id=body.collection_id, user_id=user_id, cause="try")
    brief = lists.Brief(
        prompt=body.prompt,
        scope=body.scope,
        tools=tuple(body.tools),
        max_steps=body.max_steps,
        max_tokens=body.max_tokens,
        max_searches=body.max_searches,
        history=body.history,
        ask_missing=body.ask_missing,
        watched_pct=body.watched_pct,
        media=body.media,
        library_keys=tuple(body.library_keys),
        size=size,
        limits=RowLimits(body.max_runtime, body.min_year, body.max_year, body.min_rating),
        recency=recency,
    )
    background.add_task(lists.try_it, lists.deps_from(state, by_api_token=by_token), run_id, brief, user_id)
    return {"run_id": run_id}


@router.get("/agent-rows/runs/{run_id}", response_model=AgentRunOut)
def get_agent_run(run_id: int, request: Request) -> dict:
    """One run, to poll while its status is "running"."""
    with request.app.state.sessions() as session:
        run = session.get(AgentRun, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="No such run.")
        return records.view(session, run)


@router.get("/collections/{collection_id}/agent-runs", response_model=AgentRunsOut)
def list_agent_runs(collection_id: int, request: Request, user_id: int | None = None) -> dict:
    """A row's recent lists and what was looked up for each, one person's with ``user_id``. Tries are not listed."""
    with request.app.state.sessions() as session:
        _agent_row(session, collection_id)
        runs = session.scalars(
            select(AgentRun)
            .where(
                AgentRun.collection_id == collection_id,
                AgentRun.cause != "try",
                *([] if user_id is None else [AgentRun.user_id == user_id]),
            )
            .order_by(AgentRun.id.desc())
            .limit(records.RUNS_LISTED)
        )
        return {"runs": [records.view(session, run) for run in runs]}


@router.post("/collections/{collection_id}/agent-runs", status_code=202, response_model=AgentStartedManyOut)
def make_agent_list(
    collection_id: int,
    request: Request,
    background: BackgroundTasks,
    by_token: ViaApiToken,
    body: AgentRunRequest | None = None,
) -> dict:
    """Make a new list now, then build the row with it. It costs AI tokens."""
    state = request.app.state
    wanted = None if body is None else body.user_id
    with state.sessions() as session:
        collection = _agent_row(session, collection_id)
        if SettingsStore(session).get("paused_all"):
            raise HTTPException(
                status_code=409,
                detail="Everyone is paused, so no list was made. Press Resume all under Settings, System first.",
            )
        if reason := lists.unusable(state, collection.agent_scope, "owner", by_api_token=by_token):
            raise HTTPException(status_code=409, detail=reason)
        if collection.agent_scope == "person":
            people = [u.id for u in rotating_users(session, collection) if wanted in (None, u.id)]
            if not people:
                raise HTTPException(status_code=422, detail="This row builds for nobody you asked for.")
        else:
            people = [None]
        claimed = _claim_each(session, collection_id, people)
    background.add_task(_make_then_build, state, collection_id, claimed, by_token)
    return {"run_ids": [run_id for run_id, _row, _user in claimed]}


@router.post("/collections/{collection_id}/agent-changes", response_model=AgentChangesOut)
def add_agent_change(
    collection_id: int,
    body: AgentChangeRequest,
    request: Request,
    auth: Annotated[dict, Depends(require_owner)],
) -> dict:
    """Ask for something different from now on. It applies to the next list made. The newest 10 are kept."""
    with request.app.state.sessions() as session:
        collection = _agent_row(session, collection_id)
        text = " ".join(body.text.split())
        if not text:
            raise HTTPException(status_code=422, detail="Say what should change.")
        entry = {"text": text, "added_at": datetime.now(UTC).isoformat()}
        collection.agent_changes = [*(collection.agent_changes or []), entry][-CHANGES_KEPT:]
        add_audit(session, "collection.agent_changes", "info", slug=collection.slug, actor=actor_of(auth, request))
        changes = collection.agent_changes
        session.commit()
        return {"changes": changes}


@router.delete("/collections/{collection_id}/agent-changes", response_model=AgentChangesOut)
def remove_agent_change(
    collection_id: int, added_at: str, request: Request, auth: Annotated[dict, Depends(require_owner)]
) -> dict:
    """Forget one change, named by its added_at."""
    with request.app.state.sessions() as session:
        collection = _agent_row(session, collection_id)
        kept = [c for c in collection.agent_changes or [] if c.get("added_at") != added_at]
        collection.agent_changes = kept
        add_audit(session, "collection.agent_changes", "info", slug=collection.slug, actor=actor_of(auth, request))
        session.commit()
        return {"changes": kept}
