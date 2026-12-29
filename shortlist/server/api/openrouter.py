"""Signing in to OpenRouter as the AI provider. Owner browser session only.

No route answers with the key, the code or the verifier.
"""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import StringConstraints

from shortlist.server.auth import BrowserOwnerDep, require_browser_owner
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services import openrouter
from shortlist.server.services.audit import actor_of
from shortlist.server.services.settings.connection_checks import probe_connection
from shortlist.server.services.settings.connection_results import run_connection_test

router = APIRouter(prefix="/openrouter", tags=["openrouter"], dependencies=[Depends(require_browser_owner)])


class OpenRouterSignInOut(PassthroughModel):
    url: str


class OpenRouterSignInFinishIn(StrictRequestModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class OpenRouterSignInFinishOut(PassthroughModel):
    """The saved sign-in was tested: ``message`` is the same sentence the AI Test button shows."""

    ok: bool
    message: str


@router.post("/sign-in", response_model=OpenRouterSignInOut)
def sign_in(request: Request) -> dict:
    return {"url": openrouter.start_sign_in(request.app.state)}


@router.post("/sign-in/finish", response_model=OpenRouterSignInFinishOut)
async def sign_in_finish(body: OpenRouterSignInFinishIn, request: Request, owner: BrowserOwnerDep) -> dict:
    state = request.app.state
    actor = actor_of({"account_id": owner.account_id}, request)
    try:
        await asyncio.to_thread(openrouter.finish_sign_in, state, body.code, actor)
    except openrouter.SignInError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return await run_connection_test(state, "llm", probe_connection)
