"""Suggested changes to the rows. Nothing changes until one is accepted."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from shortlist.server.auth import require_owner
from shortlist.server.db.models import Suggestion
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.services.suggestions import apply, rules, store

router = APIRouter(prefix="/suggestions", tags=["suggestions"], dependencies=[Depends(require_owner)])

SuggestionKind = Literal["fewer_people", "refresh_days", "turn_off", "new_agent_row"]


class SuggestionOut(PassthroughModel):
    id: int
    kind: SuggestionKind
    collection_id: int | None = Field(description="The row it is about; null for a row that does not exist yet.")
    title: str
    reason: str
    made_at: str


class SuggestionsOut(PassthroughModel):
    suggestions: list[SuggestionOut]


class NewRowOut(PassthroughModel):
    name: str
    agent_prompt: str


class AcceptedOut(PassthroughModel):
    kind: SuggestionKind
    collection_id: int | None
    new_row: NewRowOut | None = Field(description="What to fill the row editor with; nothing is saved yet.")


def _view(state) -> dict:
    with state.sessions() as session:
        shown = store.open_views(session) if store.enabled(session) else []
        return {"suggestions": shown}


@router.get("", response_model=SuggestionsOut)
def list_suggestions(request: Request) -> dict:
    """The open suggestions; none while weekly suggestions are switched off."""
    return _view(request.app.state)


@router.post("/check", response_model=SuggestionsOut)
def check_suggestions(request: Request) -> dict:
    """Check the rows now. With an AI provider set up this makes one small AI call."""
    state = request.app.state
    with state.sessions() as session:
        if not store.enabled(session):
            raise HTTPException(status_code=409, detail="Weekly suggestions are switched off in Settings.")
    if store.check(state).busy:
        raise HTTPException(status_code=409, detail="A check is already running. Try again in a moment.")
    return _view(state)


def _open(session, suggestion_id: int) -> Suggestion:
    suggestion = session.get(Suggestion, suggestion_id)
    if suggestion is None:
        raise HTTPException(status_code=404, detail="That suggestion no longer exists.")
    if suggestion.status != "open":
        raise HTTPException(status_code=409, detail="That suggestion was already answered.")
    return suggestion


def _decide(state, suggestion_id: int, status: str, actor: dict) -> None:
    with state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # still open, then answered
        suggestion = _open(session, suggestion_id)
        suggestion.status = status
        suggestion.decided_at = datetime.now(UTC)
        add_audit(
            session,
            "suggestion.accepted" if status == "accepted" else "suggestion.declined",
            "info",
            actor=actor,
            kind=suggestion.kind,
            collection_id=suggestion.collection_id,
        )
        session.commit()


@router.post("/{suggestion_id}/accept", response_model=AcceptedOut)
async def accept_suggestion(
    suggestion_id: int, request: Request, auth: Annotated[dict, Depends(require_owner)]
) -> dict:
    """Accept one. Turning a row off or refreshing it weekly is saved as an ordinary row edit and answers it.

    Choosing people and adding a row change nothing here: the answer says what to open, and the suggestion stays
    open. A later check drops it once it no longer holds; a new row's goes when a row of that name is created.
    """
    state = request.app.state

    def read() -> tuple[str, int | None, dict]:
        with state.sessions() as session:
            suggestion = _open(session, suggestion_id)
            if not store.holds(session, state.secrets, suggestion):
                session.delete(suggestion)
                session.commit()
                raise HTTPException(status_code=409, detail="This no longer applies, so it was removed.")
            return suggestion.kind, suggestion.collection_id, dict(suggestion.payload or {})

    kind, collection_id, payload = await asyncio.to_thread(read)
    changes = {rules.TURN_OFF: {"enabled": False}, rules.REFRESH_DAYS: {"refresh_days": payload.get("refresh_days")}}
    if kind in changes and collection_id is not None:
        await apply.edit_row(state, collection_id, changes[kind], actor=actor_of(auth, request))
        await asyncio.to_thread(_decide, state, suggestion_id, "accepted", actor_of(auth, request))
    new_row = (
        {"name": payload.get("name", ""), "agent_prompt": payload.get("prompt", "")}
        if kind == rules.NEW_AGENT_ROW
        else None
    )
    return {"kind": kind, "collection_id": collection_id, "new_row": new_row}


@router.post("/{suggestion_id}/decline", status_code=204)
def decline_suggestion(suggestion_id: int, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> None:
    """Not now. The same suggestion for the same row stays away for 90 days."""
    _decide(request.app.state, suggestion_id, "declined", actor_of(auth, request))
