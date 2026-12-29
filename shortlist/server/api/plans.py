"""The AI plans an owner can sign in to, and the sign-in under way. Owner browser session only.

ChatGPT has a sign-in for apps and its own routes (`api/chatgpt`). Every other company is reached through its own
program (`services/plans`). No route answers with a sign-in, and a sign-in page or code is never logged.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, StringConstraints

from shortlist.engine.curator.base import PlanError
from shortlist.server.auth import require_browser_owner
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.plans import connection, install, sign_in
from shortlist.server.services.plans.plan import CHATGPT, PlanUse, plan_curator, plan_of
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/plans", tags=["plans"], dependencies=[Depends(require_browser_owner)])


class PlanChoiceOut(PassthroughModel):
    id: str = Field(description='"chatgpt", "claude", "copilot", "grok" or "google".')
    title: str
    available: bool = Field(description="False when the company has no program for this kind of server.")
    download_mb: int = Field(description="What the first sign-in downloads, 0 for nothing.")
    pastes_code: bool = Field(description="The owner copies something from the company's page back into Shortlist.")


class PlanOut(PassthroughModel):
    id: str
    title: str
    connected: bool = Field(description="False once the company ended the sign-in.")
    account: str = Field(description="Whose sign-in it is, or blank when the company's program doesn't say.")
    model: str = Field(description='"" means the usual one.')
    background: bool = Field(description="Scheduled rows for everyone may use the plan.")


class PlanSignInOut(PassthroughModel):
    id: str
    phase: Literal["downloading", "opening", "waiting", "checking", "done", "failed"]
    percent: int = Field(description="How much of the program is downloaded.")
    url: str = Field(description="The company's sign-in page, once `phase` is waiting.")
    code: str = Field(description="What to type there, or blank when the page needs nothing.")
    message: str = Field(description="Why it failed or, once done, why the plan can't be used just now.")


class PlansOut(PassthroughModel):
    choices: list[PlanChoiceOut]
    plan: PlanOut | None = Field(description="The one signed in to. Signing in to another takes its place.")
    sign_in: PlanSignInOut | None


class PlanCodeIn(StrictRequestModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class PlanIn(StrictRequestModel):
    model: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] | None = None
    background: bool | None = None


class PlanTestOut(PassthroughModel):
    ok: bool
    message: str


def _sign_in_view(state) -> dict | None:
    under_way = sign_in.current(state)
    if under_way is None:
        return None
    return {
        "id": under_way.program.id,
        "phase": under_way.phase,
        "percent": under_way.percent,
        "url": under_way.url,
        "code": under_way.code,
        "message": under_way.message,
    }


def _view(state) -> dict:
    plan = plan_of(state)
    here = install.arch() is not None
    chatgpt = {"id": CHATGPT, "title": "ChatGPT", "available": True, "download_mb": 0, "pastes_code": True}
    return {
        "choices": [
            chatgpt,
            *(
                {
                    "id": p.id,
                    "title": p.title,
                    "available": here,
                    "download_mb": p.size_mb,
                    "pastes_code": p.pastes_code,
                }
                for p in PROGRAMS.values()
            ),
        ],
        "plan": None if plan is None else {name: getattr(plan, name) for name in PlanOut.model_fields},
        "sign_in": _sign_in_view(state),
    }


@router.get("", response_model=PlansOut)
def plans(request: Request) -> dict:
    return _view(request.app.state)


@router.post("/{plan_id}/sign-in", response_model=PlanSignInOut, status_code=202)
def start_sign_in(plan_id: str, request: Request) -> dict:
    """Fetch the company's program if needed and open its sign-in, in place of any sign-in under way."""
    program = PROGRAMS.get(plan_id)
    if program is None:
        raise HTTPException(status_code=404, detail="Shortlist doesn't know that plan.")
    if install.arch() is None:
        raise HTTPException(status_code=409, detail=f"{program.title} has no program for this kind of server.")
    sign_in.begin(request.app.state, program)
    return _sign_in_view(request.app.state)


@router.get("/sign-in", response_model=PlanSignInOut | None)
def sign_in_status(request: Request) -> dict | None:
    return _sign_in_view(request.app.state)


@router.post("/sign-in/code", response_model=PlanSignInOut)
def paste_code(body: PlanCodeIn, request: Request) -> dict:
    try:
        sign_in.paste(request.app.state, body.code)
    except PlanError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return _sign_in_view(request.app.state)


@router.delete("/sign-in", status_code=204)
def cancel_sign_in(request: Request) -> None:
    sign_in.cancel(request.app.state)


def _program_plan(session, state) -> connection.Connection:
    saved = connection.read(SettingsStore(session, state.secrets))
    if saved is None:
        raise HTTPException(status_code=409, detail="Sign in to a plan first.")
    return saved


@router.put("/current", response_model=PlansOut)
def update_plan(body: PlanIn, request: Request) -> dict:
    state = request.app.state
    with state.sessions() as session:
        saved = _program_plan(session, state)
    if body.background and saved.ended:
        raise HTTPException(status_code=409, detail=f"Sign in to {saved.program.title} again first.")
    if body.model is not None:
        saved = replace(saved, model=body.model)
    if body.background is not None:
        saved = connection.allow_background(saved, body.background)
    connection.save(state, saved)
    return _view(state)


@router.get("/current/models", response_model=list[str])
def plan_models(request: Request) -> list[str]:
    state = request.app.state
    with state.sessions() as session:
        _program_plan(session, state)
    try:
        return plan_curator(state, PlanUse.ASK).list_models()
    except PlanError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@router.post("/current/test", response_model=PlanTestOut)
def test_plan(request: Request) -> dict:
    state = request.app.state
    try:
        curator = plan_curator(state, PlanUse.ASK)
        if curator is None:
            return {"ok": False, "message": "Sign in to a plan first."}
        curator.ping()
    except PlanError as error:
        return {"ok": False, "message": str(error)}
    return {"ok": True, "message": f"{plan_of(state).title} answered."}


@router.post("/current/sign-out", response_model=PlansOut)
def sign_out(request: Request) -> dict:
    state = request.app.state
    with state.sessions() as session:
        _program_plan(session, state)
    connection.sign_out(state)
    return _view(state)
