"""The Ask Shortlist panel's three routes. Owner browser session only: no bearer token reaches any of them."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from loguru import logger
from pydantic import Field
from starlette.responses import StreamingResponse

from shortlist.engine.curator import provider_configured
from shortlist.engine.curator.base import PlanError
from shortlist.server.assistant.ask import AskResult, run_ask
from shortlist.server.assistant.changes import ChangeError
from shortlist.server.assistant_auth import StoredGrantIdentity
from shortlist.server.assistant_auth.repository import ask_grant_id
from shortlist.server.assistant_auth.types import ASK_CLIENT_ID
from shortlist.server.auth import BrowserOwnerDep, require_browser_owner
from shortlist.server.db.assistant_models import AssistantChange
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services import jobs
from shortlist.server.services.agents.lists import NO_PROVIDER
from shortlist.server.services.plans.plan import PlanUse, plan_curator, plan_of
from shortlist.server.services.runs.context_builder import saved_curator
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/assistant/ask", tags=["assistant"], dependencies=[Depends(require_browser_owner)])

BUSY = "A question is already being answered. Wait for it to finish."
_FAILED = "Couldn't answer that. Try again, or check the log."
_PING_S = 10.0


class AskMessage(StrictRequestModel):
    role: Literal["owner", "assistant"]
    text: str


class AskIn(StrictRequestModel):
    """The conversation as the browser holds it, ending with the owner's new question."""

    messages: list[AskMessage] = Field(min_length=1, max_length=500)
    page: str = Field(default="", max_length=200)


class AskStatusOut(PassthroughModel):
    available: bool
    provider: str


class AskApplyIn(StrictRequestModel):
    content_hash: str = Field(min_length=1, max_length=128)


class AskApplyOut(PassthroughModel):
    operation_id: str
    status: str


class _AskStream(StreamingResponse):
    """A stream that says when it is over, including when the browser went away mid-answer."""

    def __init__(self, content: AsyncIterator[str], on_close: Callable[[], None]) -> None:
        super().__init__(
            content, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )
        self.on_close = on_close

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.on_close()


@router.get("", response_model=AskStatusOut)
def ask_status(request: Request) -> dict:
    state = request.app.state
    # An ended sign-in still answers here: the question then says to sign in again, and nothing uses the API key.
    if (plan := plan_of(state)) is not None:
        # Marked, because Google's plan and its API key would both be "google".
        return {"available": True, "provider": f"plan:{plan.id}"}
    with state.sessions() as session:
        provider = str(SettingsStore(session, state.secrets).get("curator.provider") or "")
    return {"available": provider_configured(provider), "provider": provider}


@router.post("", response_model=None)
async def ask_question(body: AskIn, request: Request) -> StreamingResponse:
    """Answer one question as server-sent events: ``status`` lines, then exactly one ``done``."""
    question = body.messages[-1]
    if question.role != "owner" or not question.text.strip() or len(question.text) > 2000:
        raise HTTPException(status_code=422, detail="Ask a question of up to 2,000 characters.")
    state = request.app.state
    running: asyncio.Task | None = getattr(state, "ask_task", None)
    if running is not None and not running.done():
        raise HTTPException(status_code=409, detail=BUSY)
    # No `await` from the check above to the task below, so two requests cannot both pass it.
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        try:
            curator = plan_curator(state, PlanUse.ASK) or saved_curator(store.get, agent=True)
        except PlanError as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        except Exception as error:
            logger.warning("ask: could not set up the AI provider ({})", type(error).__name__)
            raise HTTPException(
                status_code=409, detail="The AI provider settings are invalid. Check them in Settings."
            ) from None
    if curator is None:
        raise HTTPException(status_code=409, detail=NO_PROVIDER)

    queue: asyncio.Queue[dict] = asyncio.Queue()
    cancelled = asyncio.Event()
    messages = [message.model_dump() for message in body.messages]

    async def work() -> None:
        try:
            result = await run_ask(
                state,
                curator,
                messages,
                body.page,
                lambda line: queue.put_nowait({"type": "status", "text": line}),
                cancelled,
            )
        except Exception as error:
            logger.warning("ask: the question failed ({})", type(error).__name__)
            result = AskResult(error=_FAILED)
        queue.put_nowait(
            {
                "type": "done",
                "text": result.text,
                "change_ids": result.change_ids,
                "tokens": result.tokens,
                "error": result.error,
            }
        )

    # Kept on the app: it holds the task, and it is what says a question is running.
    state.ask_task = asyncio.create_task(work())

    async def events() -> AsyncIterator[str]:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), _PING_S)
            except TimeoutError:
                yield ": ping\n\n"
                continue
            yield f"data: {json.dumps(event)}\n\n"
            if event["type"] == "done":
                return

    return _AskStream(events(), cancelled.set)


@router.post("/changes/{change_id}/apply", response_model=AskApplyOut)
async def apply_ask_change(change_id: str, body: AskApplyIn, request: Request, owner: BrowserOwnerDep) -> dict:
    """The owner's "Do it" click: approve the exact change shown, then apply it like any assistant change."""
    state = request.app.state
    service = state.assistant_changes

    def apply() -> dict:
        with state.sessions() as session:
            change = session.get(AssistantChange, change_id)
            if (
                change is None
                or change.client_id != ASK_CLIENT_ID
                or change.grant_id != ask_grant_id(owner.account_id)
                or change.owner_account_id != owner.account_id
            ):
                raise HTTPException(status_code=404, detail="change not found")
            if change.content_hash != body.content_hash:
                raise ChangeError("stale_plan", "This change is no longer the one you were shown. Ask again.")
            principal = StoredGrantIdentity(
                change.grant_id, change.owner_account_id, change.client_id, change.grant_revision
            )
            applied = change.operation_id is not None
        if not applied:
            service.approve(change_id, owner_account_id=owner.account_id)
        return service.apply(principal, change_id, f"ask-{change_id}")

    try:
        receipt = await asyncio.to_thread(apply)
    except (ChangeError, ValueError) as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    jobs.drain_in_background(state, "an Ask Shortlist change was applied")
    return {"operation_id": receipt["operation_id"], "status": receipt["status"]}
