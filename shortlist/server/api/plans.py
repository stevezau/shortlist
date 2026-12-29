"""The AI plans an owner can sign in to, the one signed in to, and the sign-in under way.

Owner browser session only. No route answers with a token, and a sign-in page or code is never logged.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, StringConstraints

from shortlist.engine.curator.base import PlanError
from shortlist.server.auth import require_browser_owner
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.plans import install, plan, sign_in
from shortlist.server.services.plans.plan import CHATGPT, Plan, plan_of
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.services.plans.programs.codex import CODEX

router = APIRouter(prefix="/plans", tags=["plans"], dependencies=[Depends(require_browser_owner)])


class PlanChoiceOut(PassthroughModel):
    id: str = Field(
        description='"codex" is ChatGPT, "chatgpt" is ChatGPT without its program, or '
        '"claude", "copilot", "grok" or "google".'
    )
    title: str
    available: bool = Field(description="False when the company has no program for this kind of server.")
    download_mb: int = Field(description="What the first sign-in downloads, 0 for nothing.")
    pastes_code: bool = Field(
        description="The owner copies something back into Shortlist: a code, or for chatgpt the whole address."
    )
    other_way_to: str = Field(
        description="Set on a second way to sign in to a plan that is also listed: that one's id. Else blank."
    )


class PlanOut(PassthroughModel):
    id: str
    title: str
    connected: bool = Field(description="False once the company ended the sign-in.")
    account: str = Field(description="Whose sign-in it is, or blank when the company's program doesn't say.")
    model: str = Field(description='"" means the usual one.')
    background: bool = Field(
        description="Scheduled rows for everyone may use the plan. False only on a sign-in from an older version."
    )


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
    background: Literal[True] | None = Field(
        default=None,
        description="Let scheduled rows for everyone use the plan. Signing in does this too.",
    )


class PlanModelOut(PassthroughModel):
    id: str
    name: str


class PlanSignOutOut(PassthroughModel):
    revoked: bool = Field(description="False when the company didn't confirm it; disconnect in its own settings.")


class PlanTestOut(PassthroughModel):
    ok: bool
    message: str


def _sign_in_view(state) -> dict | None:
    under_way = sign_in.current(state)
    if under_way is None:
        return None
    return {
        "id": under_way.id,
        "phase": under_way.phase,
        "percent": under_way.percent,
        "url": under_way.url,
        "code": under_way.code,
        "message": under_way.message,
    }


def _view(state) -> dict:
    mine = plan_of(state)
    here = install.arch() is not None
    programs = [
        {
            "id": p.id,
            "title": p.title,
            "available": here,
            "download_mb": p.size_mb,
            "pastes_code": p.pastes_code,
            "other_way_to": "",
        }
        for p in PROGRAMS.values()
        if here or p is not CODEX  # ChatGPT works without its program, so it is never shown as missing.
    ]
    chatgpt = {
        "id": CHATGPT,
        "title": CODEX.title,
        "available": True,
        "download_mb": 0,
        "pastes_code": True,
        "other_way_to": CODEX.id if here else "",
    }
    return {
        "choices": [chatgpt, *programs],
        "plan": None if mine is None else {name: getattr(mine, name) for name in PlanOut.model_fields},
        "sign_in": _sign_in_view(state),
    }


@router.get("", response_model=PlansOut)
def plans(request: Request) -> dict:
    return _view(request.app.state)


@router.post("/{plan_id}/sign-in", response_model=PlanSignInOut, status_code=202)
def start_sign_in(plan_id: str, request: Request) -> dict:
    """Open the company's sign-in, in place of any sign-in under way. Its program is fetched first if needed."""
    program = PROGRAMS.get(plan_id)
    if program is None and plan_id != CHATGPT:
        raise HTTPException(status_code=404, detail="Shortlist doesn't know that plan.")
    if program is not None and install.arch() is None:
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


def _mine(state) -> Plan:
    mine = plan_of(state)
    if mine is None:
        raise HTTPException(status_code=409, detail="Sign in to a plan first.")
    return mine


@router.put("/current", response_model=PlansOut)
def update_plan(body: PlanIn, request: Request) -> dict:
    state = request.app.state
    mine = _mine(state)
    if body.background and not mine.connected:
        raise HTTPException(status_code=409, detail=f"Sign in to {mine.title} again first.")
    plan.choose(state, mine, model=body.model, allow_background=bool(body.background))
    return _view(state)


@router.get("/current/models", response_model=list[PlanModelOut])
def plan_models(request: Request) -> list[dict]:
    """The plan's own list. A blank model means its usual one."""
    state = request.app.state
    try:
        return [{"id": model, "name": name} for model, name in plan.models(state, _mine(state))]
    except PlanError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@router.post("/current/test", response_model=PlanTestOut)
def test_plan(request: Request) -> dict:
    state = request.app.state
    mine = _mine(state)
    try:
        plan.test(state)
    except PlanError as error:
        return {"ok": False, "message": str(error)}
    return {"ok": True, "message": f"{mine.title} answered."}


@router.post("/current/sign-out", response_model=PlanSignOutOut)
def sign_out(request: Request) -> dict:
    sign_in.cancel(request.app.state)
    return {"revoked": plan.sign_out(request.app.state)}
