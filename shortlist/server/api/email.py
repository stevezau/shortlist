"""The missing-picks email: who would get it, what one person would see, and a test to the owner.

The settings themselves are saved through `PUT /api/settings`. No response here holds a whole address.
"""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from shortlist.engine.clients.plextv import MailContact
from shortlist.server.auth import require_owner
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services.email import sender
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/email", tags=["email"], dependencies=[Depends(require_owner)])


class EmailPersonOut(PassthroughModel):
    user_id: int
    name: str
    chosen: bool | None  # `email_picks`: null follows who gets it, false is never
    restricted: bool  # a restriction profile or an age rating limit on Plex: they are offered nothing
    address: str | None  # masked, e.g. a***@example.com; null when their account has none


class EmailStatusOut(PassthroughModel):
    #: `requests.watchlist_mode`, or "off" while requests are off: the email cannot be switched on then.
    watchlist_mode: str
    safe_mode: bool
    #: False when plex.tv could not be read, so every `address` is null without meaning there is none.
    addresses_read: bool
    people: list[EmailPersonOut]


class EmailTitleOut(PassthroughModel):
    title: str
    year: int | None
    media: str
    reason: str
    poster_url: str


class EmailPreviewOut(PassthroughModel):
    subject: str
    heading: str
    intro: str
    button: str
    footer: str
    titles: list[EmailTitleOut]


class EmailTestOut(PassthroughModel):
    ok: bool
    message: str


@router.get("", response_model=EmailStatusOut)
async def email_status(request: Request) -> dict:
    state = request.app.state

    def read() -> dict:
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            cfg = sender.read_config(store)
            token = store.get("plex.token")
            everyone = sender.people(session)
        found: dict[int, MailContact] = {}
        read_ok = False
        if token:
            try:
                found = sender.addresses(state, token, everyone)
                read_ok = True
            except RuntimeError:
                pass  # said by `addresses_read`
        return {
            "watchlist_mode": cfg.mode,
            "safe_mode": force_dry_run(),
            "addresses_read": read_ok,
            "people": [
                {
                    "user_id": p.id,
                    "name": p.name,
                    "chosen": p.chosen,
                    "restricted": p.restricted or (p.account_id in found and found[p.account_id].rated),
                    "address": sender.mask(found[p.account_id].address) if p.account_id in found else None,
                }
                for p in everyone
            ],
        }

    return await asyncio.to_thread(read)


@router.get("/preview", response_model=EmailPreviewOut)
async def email_preview(request: Request, user_id: int, count: Annotated[int | None, Query(ge=1, le=8)] = None) -> dict:
    state = request.app.state
    built = await asyncio.to_thread(sender.preview, state, user_id, count)
    if built is None:
        raise HTTPException(status_code=404, detail="user not found")
    return {
        **vars(built.words),
        "titles": [
            {"title": t.title, "year": t.year, "media": t.media, "reason": t.reason, "poster_url": t.poster_url}
            for t in built.titles
        ],
    }


@router.post("/test", response_model=EmailTestOut)
async def email_test(request: Request) -> dict:
    ok, message = await asyncio.to_thread(sender.send_test, request.app.state)
    return {"ok": ok, "message": message}
