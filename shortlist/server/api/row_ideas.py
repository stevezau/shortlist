"""Ideas for new rows from the owner's AI: start a search, watch it, and read what it found.

Owner browser session only, since a search can spend the owner's AI plan. It takes about a minute, so the POST answers
202 and the GET is asked again until the run has ended.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import Field

from shortlist.server.auth import require_browser_owner
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services.agents import records
from shortlist.server.services.agents.lists import NOT_INDEXED
from shortlist.server.services.agents.owner_ai import NoOwnerAI, owner_curator
from shortlist.server.services.agents.run_models import AgentStartedOut, AgentStepOut
from shortlist.server.services.ideas import finder

router = APIRouter(prefix="/row-ideas", tags=["row ideas"], dependencies=[Depends(require_browser_owner)])


class IdeaTitleOut(PassthroughModel):
    tmdb_id: int
    media: Literal["movie", "show"]
    title: str
    year: int | None
    rating_key: int = Field(description="Its Plex key, for its poster.")


class RowIdeaOut(PassthroughModel):
    name: str
    scope: Literal["everyone", "person"] = Field(
        description="everyone is an AI row with one list for all; person is a row picked for each person."
    )
    why: str = Field(description="The AI's reason, in one sentence.")
    facts: list[str] = Field(description="What Shortlist counted that the idea rests on.")
    prompt: str = Field(description="Which titles belong: the request of an AI row.")
    titles: list[IdeaTitleOut] = Field(description="Up to 8 titles from the libraries that show what it would hold.")
    media: Literal["movie", "show", "both"]
    max_runtime: int | None = Field(description="Longest title in minutes; null is no limit.")
    min_year: int | None
    max_year: int | None
    show_days: list[int] = Field(description="ISO weekdays it would be shown on, 1 is Monday; empty is every day.")


class IdeasRunOut(PassthroughModel):
    id: int
    status: Literal["running", "ok", "failed", "capped"]
    steps: list[AgentStepOut]
    tokens: int
    error: str | None
    started_at: str
    finished_at: str | None


class RowIdeasOut(PassthroughModel):
    run: IdeasRunOut | None = Field(description="The newest search; null when there was none.")
    ideas: list[RowIdeaOut] = Field(description="From the newest search that found some, best first.")
    found_at: str | None = Field(description="When those ideas were found.")


@router.get("", response_model=RowIdeasOut)
def get_row_ideas(request: Request) -> dict:
    """The newest search and the ideas found last. Ask again while its status is "running"."""
    with request.app.state.sessions() as session:
        return finder.newest(session)


@router.post("", status_code=202, response_model=AgentStartedOut)
def find_row_ideas(request: Request, background: BackgroundTasks) -> dict:
    """Look for ideas now. It costs AI tokens, writes nothing to Plex and saves no row. One at a time."""
    state = request.app.state
    table = state.run_service.library_table
    if table is None or not table.section_keys():
        raise HTTPException(status_code=409, detail=NOT_INDEXED)
    try:
        curator = owner_curator(state)
        with state.sessions() as session:
            run_id = records.claim(session, collection_id=None, user_id=None, cause=records.IDEAS)
    except (NoOwnerAI, records.Busy) as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    background.add_task(finder.find_ideas, state, run_id, curator)
    return {"run_id": run_id}
