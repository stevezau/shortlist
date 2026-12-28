"""The picks email: the account it comes from, who would get it, a preview and a test to the owner.

The account is connected here; the other settings are saved through `PUT /api/settings`. No response here holds a
person's whole address: only the owner's own sending address is returned.

``stop_router`` is the one part with no sign-in: the "Stop these emails" link in each message.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import Field

from shortlist.engine.clients.plextv import MailContact
from shortlist.server.auth import require_owner
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.scheduler import crontab_trigger, effective_cron
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.email import account, lookup, microsoft, providers, sender, stop
from shortlist.server.services.email.message import MAX_NOTE_CHARS, MAX_SUBJECT_CHARS, MailTitle
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/email", tags=["email"], dependencies=[Depends(require_owner)])
#: No sign-in: the link's signed token is the only credential. Nothing else belongs here.
stop_router = APIRouter(prefix="/email", tags=["email"])

_STOP_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"}


def _stop_page(known: bool, done: str) -> HTMLResponse:
    return HTMLResponse(stop.page(done if known else "bad"), status_code=200 if known else 400, headers=_STOP_HEADERS)


@stop_router.get("/stop", response_class=HTMLResponse, response_model=None)
def stop_email_page(request: Request, t: str = "") -> HTMLResponse:
    """The page behind "Stop these emails". Changes nothing, because mail scanners open links."""
    return _stop_page(stop.stop_emails(request.app.state, t, change=False), "ask")


@stop_router.post("/stop", response_class=HTMLResponse, response_model=None)
def stop_email(request: Request, t: str = "") -> HTMLResponse:
    """Stop one person's emails. A mail app's one-click unsubscribe posts here too (RFC 8058)."""
    return _stop_page(stop.stop_emails(request.app.state, t, change=True), "done")


class EmailPersonOut(PassthroughModel):
    user_id: int
    name: str
    chosen: bool | None  # `email_picks`: null follows who gets it, false is never
    restricted: bool  # a restriction profile or an age rating limit on Plex: they are offered nothing
    address: str | None  # masked, e.g. a***@example.com; null when there is none
    stopped: bool  # off because they pressed the link in an email


class EmailProviderOut(PassthroughModel):
    id: str
    name: str
    how: Literal["app_password", "sign_in", "manual"]
    password_url: str | None


class EmailStatusOut(PassthroughModel):
    #: "" when nothing is set up, else one of `providers[].id`.
    provider: str
    #: The sending address, once an account is set up.
    connected_as: str | None
    providers: list[EmailProviderOut]
    #: `requests.watchlist_mode`, or "off" while requests are off: the email cannot be switched on then.
    watchlist_mode: str
    safe_mode: bool
    #: False when plex.tv could not be read, so every `address` is null without meaning there is none.
    addresses_read: bool
    people: list[EmailPersonOut]
    #: Who the email is from while `email.from_name` is empty.
    default_sender_name: str
    #: The time of day the send job runs, "HH:MM" on the server's clock. Null if its schedule never fires.
    send_time: str | None


class EmailTitleOut(PassthroughModel):
    title: str
    year: int | None
    media: str
    reason: str
    poster_url: str = Field(
        description='"" for a title in a library: its poster is at GET /api/picks/{rating_key}/poster.'
    )
    genres: str
    rating_key: int = Field(
        description="0 for a title the server lacks. Any other's poster is at GET /api/picks/{rating_key}/poster."
    )


class EmailPreviewOut(PassthroughModel):
    subject: str
    heading: str
    intro: str
    button: str
    more: str
    footer: str
    note: str
    watch_button: str
    ready_heading: str = Field(description='"" unless the email has both kinds of title, like the next three.')
    ready_text: str
    ask_heading: str
    ask_text: str
    standard_intro: str = Field(description="How to ask for a title, without the owner's own words.")
    titles: list[EmailTitleOut] = Field(description="Titles the server lacks.")
    ready: list[EmailTitleOut] = Field(description="Titles from the person's own rows, ready to watch.")


class EmailTestOut(PassthroughModel):
    ok: bool
    message: str


class EmailConnectIn(StrictRequestModel):
    provider: str
    address: str
    password: str = ""
    server: str | None = None
    port: int | None = None
    security: str | None = None
    username: str | None = None


class EmailPreviewIn(StrictRequestModel):
    user_id: int
    count: int | None = Field(default=None, ge=0, le=8, description="Titles the server lacks.")
    ready_count: int | None = Field(default=None, ge=0, le=8, description="Titles ready to watch.")
    request_in: Literal["plex", "overseerr"] | None = None
    subject: str | None = Field(default=None, max_length=MAX_SUBJECT_CHARS)
    note: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)
    intro: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)


class EmailLookupIn(StrictRequestModel):
    address: str = Field(max_length=254)


class EmailServerOut(PassthroughModel):
    server: str
    port: int
    security: str
    username: str
    #: Set when the address belongs to a provider in `providers`, or to one that takes no password.
    provider: str | None = None


class MicrosoftStartOut(PassthroughModel):
    user_code: str
    verification_uri: str
    expires_in: int


class MicrosoftCheckOut(PassthroughModel):
    status: Literal["waiting", "connected", "failed"]
    message: str


def _offered() -> list[dict]:
    return [
        {"id": p.id, "name": p.name, "how": p.how, "password_url": p.password_url}
        for p in providers.PROVIDERS.values()
        if p.id != providers.OUTLOOK or microsoft.CLIENT_ID
    ]


def _send_time(app) -> str | None:
    midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    first = crontab_trigger(effective_cron(app, "email.send_cron")).get_next_fire_time(None, midnight)
    return f"{first:%H:%M}" if first else None


@router.get("", response_model=EmailStatusOut)
async def email_status(request: Request) -> dict:
    state = request.app.state

    def read() -> dict:
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            cfg = sender.saved_config(store)
            token = store.get("plex.token")
            everyone = sender.people(session)
        found: dict[int, MailContact] = {}
        read_ok = False
        if token:
            try:
                found = sender.addresses(state, token, everyone, for_page=True)
                read_ok = True
            except RuntimeError:
                pass  # said by `addresses_read`
        return {
            "provider": cfg.provider,
            "connected_as": cfg.connected_as,
            "providers": _offered(),
            "watchlist_mode": cfg.mode,
            "safe_mode": force_dry_run(),
            "addresses_read": read_ok,
            "send_time": _send_time(request.app),
            "people": [
                {
                    "user_id": p.id,
                    "name": p.name,
                    "chosen": p.chosen,
                    "restricted": p.restricted or bool(contact and contact.rated),
                    "address": sender.mask(contact.address) if contact and contact.address else None,
                    "stopped": p.stopped,
                }
                for p in everyone
                for contact in [found.get(p.account_id)]
            ],
        }

    # Together, so a page that opens while both Plex and plex.tv are down waits for one of them.
    page, server = await asyncio.gather(
        asyncio.to_thread(read), asyncio.to_thread(sender.server_name, state, for_page=True)
    )
    return {**page, "default_sender_name": sender.sender_name("", server)}


def _title_out(title: MailTitle) -> dict:
    return {
        "title": title.title,
        "year": title.year,
        "media": title.media,
        "reason": title.reason,
        "poster_url": title.poster_url,
        "genres": title.kind,
        "rating_key": title.rating_key,
    }


@router.post("/preview", response_model=EmailPreviewOut)
async def email_preview(request: Request, body: EmailPreviewIn) -> dict:
    """Everything but ``user_id`` is what is chosen and not saved yet; left out, the saved one is used."""
    built = await asyncio.to_thread(sender.preview, request.app.state, **body.model_dump())
    if built is None:
        raise HTTPException(status_code=404, detail="user not found")
    return {
        **vars(built.words),
        "standard_intro": built.standard_intro,
        "titles": [_title_out(title) for title in built.titles],
        "ready": [_title_out(title) for title in built.ready],
    }


@router.post("/test", response_model=EmailTestOut)
async def email_test(request: Request) -> dict:
    ok, message = await asyncio.to_thread(sender.send_test, request.app.state)
    return {"ok": ok, "message": message}


@router.post("/connect", response_model=EmailTestOut)
async def email_connect(request: Request, body: EmailConnectIn) -> dict:
    """Sign in to the account, sending nothing, and save it only if that works."""
    given = {key: value for key, value in body.model_dump().items() if value is not None}
    ok, message = await asyncio.to_thread(account.connect, request.app.state, **given)
    return {"ok": ok, "message": message}


@router.post("/lookup", response_model=EmailServerOut | None)
async def email_lookup(body: EmailLookupIn) -> dict | None:
    """The mail server for an address, or null. Only its domain is ever sent anywhere.

    A POST so the address stays out of the web server's access log.
    """
    return await asyncio.to_thread(lookup.server_for, body.address)


def _require_microsoft() -> None:
    if not microsoft.CLIENT_ID:
        raise HTTPException(status_code=404, detail="Outlook sign-in is not available.")


@router.post("/microsoft/start", response_model=MicrosoftStartOut)
async def microsoft_start(request: Request) -> dict:
    _require_microsoft()
    try:
        return await asyncio.to_thread(microsoft.start, request.app.state)
    except microsoft.SignInError as e:
        raise HTTPException(status_code=502, detail=str(e)) from None


@router.post("/microsoft/check", response_model=MicrosoftCheckOut)
async def microsoft_check(request: Request) -> dict:
    _require_microsoft()
    status, message = await asyncio.to_thread(microsoft.check, request.app.state)
    return {"status": status, "message": message}


@router.post("/disconnect", response_model=EmailTestOut)
async def email_disconnect(request: Request) -> dict:
    await asyncio.to_thread(account.disconnect, request.app.state)
    return {"ok": True, "message": "Disconnected. The email is off."}
