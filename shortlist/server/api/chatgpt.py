"""The owner's ChatGPT plan: sign in, choose a model, sign out. Owner browser session only.

No route answers with a token. The sign-in address is returned to the owner's browser to open, and never logged.
"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from shortlist.engine.curator.base import PlanError
from shortlist.engine.curator.chatgpt import plan_models
from shortlist.server.auth import require_browser_owner
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.chatgpt import oauth, tokens
from shortlist.server.services.plans import connection
from shortlist.server.services.plans.plan import PlanUse, plan_curator
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/chatgpt", tags=["chatgpt"], dependencies=[Depends(require_browser_owner)])


class ChatGPTOut(PassthroughModel):
    status: Literal["signed_out", "connected", "sign_in_again"]
    email: str
    model: str = Field(description='"" means the first model the account lists.')
    background: bool = Field(description="Scheduled rows for everyone may use the plan.")


class SignInOut(PassthroughModel):
    url: str


class SignInFinishIn(StrictRequestModel):
    address: str = Field(description="The whole address the browser landed on.")


class SignInFinishOut(ChatGPTOut):
    first_time: bool


class SignOutOut(PassthroughModel):
    revoked: bool = Field(description="False when ChatGPT did not confirm it; disconnect in ChatGPT's settings.")


class ChatGPTIn(StrictRequestModel):
    model: str | None = Field(default=None, max_length=200)
    background: bool | None = None


class ChatGPTModelOut(PassthroughModel):
    slug: str
    display_name: str


class ChatGPTTestOut(PassthroughModel):
    ok: bool
    message: str


def _view(state) -> dict:
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        status = tokens.connection_status(store)
        client = store.get(tokens.CLIENT_KEY) or {}
        return {
            "status": status,
            "email": "" if status == tokens.SIGNED_OUT else client.get("email", ""),
            "model": str(store.get(tokens.MODEL_KEY) or ""),
            "background": bool((store.get(tokens.CONSENT_KEY) or {}).get("background")),
        }


@router.get("", response_model=ChatGPTOut)
def chatgpt_status(request: Request) -> dict:
    return _view(request.app.state)


@router.post("/sign-in", response_model=SignInOut)
def sign_in(request: Request) -> dict:
    return {"url": tokens.start_sign_in(request.app.state)}


@router.post("/sign-in/finish", response_model=SignInFinishOut)
def sign_in_finish(body: SignInFinishIn, request: Request) -> dict:
    state = request.app.state
    try:
        first_time = tokens.finish_sign_in(state, body.address)
    except oauth.SignInError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    connection.sign_out(state)  # The owner has one plan at a time.
    return {**_view(state), "first_time": first_time}


@router.post("/sign-out", response_model=SignOutOut)
def sign_out(request: Request) -> dict:
    return {"revoked": tokens.sign_out(request.app.state)}


@router.delete("", response_model=SignOutOut)
def forget(request: Request) -> dict:
    return {"revoked": tokens.sign_out(request.app.state, forget=True)}


@router.put("", response_model=ChatGPTOut)
def update_chatgpt(body: ChatGPTIn, request: Request) -> dict:
    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        if body.background and tokens.connection_status(store) != tokens.CONNECTED:
            raise HTTPException(status_code=409, detail="Sign in to ChatGPT first.")
        if body.model is not None:
            store.set_in_transaction(tokens.MODEL_KEY, body.model.strip())
        if body.background is not None:
            consent = {"background": body.background, "at": datetime.now(UTC).isoformat()}
            store.set_in_transaction(tokens.CONSENT_KEY, consent)
        session.commit()
    return _view(state)


@router.get("/models", response_model=list[ChatGPTModelOut])
def chatgpt_models(request: Request) -> list[dict]:
    try:
        return plan_models(partial(tokens.access_token, request.app.state))
    except PlanError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@router.post("/test", response_model=ChatGPTTestOut)
def test_chatgpt(request: Request) -> dict:
    try:
        curator = plan_curator(request.app.state, PlanUse.ASK)
        if curator is None:
            return {"ok": False, "message": "Sign in to ChatGPT first."}
        curator.ping()
    except PlanError as error:
        return {"ok": False, "message": str(error)}
    return {"ok": True, "message": "ChatGPT answered."}
