"""Ask your AI to change your own template for an email.

Owner browser session only, since it can spend your AI plan.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from shortlist.server.api.offload import off_loop
from shortlist.server.auth import require_browser_owner
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.agents.owner_ai import NoOwnerAI, owner_curator
from shortlist.server.services.email import template_ai
from shortlist.server.services.email.template import MAX_TEMPLATE_CHARS

router = APIRouter(prefix="/email/template", tags=["email"], dependencies=[Depends(require_browser_owner)])


class EmailTemplateAskIn(StrictRequestModel):
    template: str = Field(max_length=MAX_TEMPLATE_CHARS)
    change: str = Field(min_length=1, max_length=1000, description="What to change, in your own words.")
    email: Literal["picks", "asked", "arrived"] = Field(default="picks", description="Which email it is for.")


class EmailTemplateAskOut(PassthroughModel):
    template: str
    said: str = Field(description="One sentence about what changed.")


@router.post("/ask", response_model=EmailTemplateAskOut)
async def email_template_ask(request: Request, body: EmailTemplateAskIn) -> dict:
    """Ask your AI to change a template. Nothing is saved. Owner browser session only, since it can spend your AI
    plan.

    409 without a working AI, 422 when its answer is not a template that works.
    """
    state = request.app.state

    def ask() -> template_ai.Changed:
        try:
            return template_ai.change(owner_curator(state), body.template, body.change, email=body.email)
        except NoOwnerAI as e:
            raise HTTPException(status_code=409, detail=str(e)) from None
        except template_ai.TemplateAIError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None

    changed = await off_loop(ask, "changing the email template")
    return {"template": changed.template, "said": changed.said}
