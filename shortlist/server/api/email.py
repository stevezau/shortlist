"""The emails to people: the account they come from, who would get the picks email, previews and tests to the owner.

The account is connected here; the other settings are saved through `PUT /api/settings`. No response here holds a
person's whole address: only the owner's own sending address is returned.

``stop_router`` is the one part with no sign-in: the "Stop these emails" link in each message.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse
from loguru import logger
from pydantic import Field

from shortlist.engine.clients.plextv import MailContact
from shortlist.server.auth import require_owner
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.scheduler import crontab_trigger, effective_cron
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.audit import actor_of, write_audit
from shortlist.server.services.email import (
    account,
    image,
    lookup,
    microsoft,
    providers,
    recipients,
    request_emails,
    sender,
    stop,
    template_starter,
)
from shortlist.server.services.email.message import (
    MAX_MESSAGE_CHARS,
    MAX_NOTE_CHARS,
    MAX_SECTION_CHARS,
    MAX_SUBJECT_CHARS,
    STANDARD_READY_TEXT,
    MailTitle,
)
from shortlist.server.services.email.template import MAX_TEMPLATE_CHARS, values_in
from shortlist.server.services.jobs import AlreadyQueued, run_now
from shortlist.server.services.rows.poster_service import MAX_UPLOAD_BYTES
from shortlist.server.services.runs.context_builder import local_now
from shortlist.server.settings_store import EMAIL_TEMPLATES, SettingsStore

router = APIRouter(prefix="/email", tags=["email"], dependencies=[Depends(require_owner)])
#: No sign-in: the link's signed token is the only credential. Nothing else belongs here.
stop_router = APIRouter(prefix="/email", tags=["email"])

#: A colour as a colour box gives it, or "" for the standard one.
_COLOR = r"^(#[0-9a-fA-F]{6})?$"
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
    last_sent: str | None = Field(description="The day they were last sent the email, YYYY-MM-DD.")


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
    #: Null without an image. It changes when the image does, so `GET /api/email/image?v=` is never a stale one.
    image_version: str | None
    next_send: str | None = Field(
        description="When the next scheduled email goes, as a local date and time without a zone. Null when the "
        "email is off, paused, unscheduled or nobody gets it."
    )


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


class EmailTemplateProblemOut(PassthroughModel):
    line: int | None
    message: str
    refused: bool = Field(
        description="True: a save would refuse the template, and `html` is empty. False: it cannot be filled in for "
        "this person, and `html` is the standard email they would be sent."
    )


class EmailPageOut(PassthroughModel):
    html: str = Field(
        description="The email as it would be sent. Its image and library posters are read from this server. "
        '"" when `template_problem.refused`.'
    )
    template_problem: EmailTemplateProblemOut | None = Field(
        description="What is wrong with your own template; null without a problem, and with the standard look."
    )
    stop_line_added: bool = Field(
        description="Your own template left out the link that stops the emails, so its line was added."
    )


class EmailRequestPreviewOut(EmailPageOut):
    subject: str
    heading: str
    standard_subject: str = Field(description="What the email says where you leave a box empty.")
    standard_heading: str
    standard_text: str
    standard_button: str


class EmailPreviewOut(EmailPageOut):
    subject: str
    inbox_line: str = Field(description='What an inbox shows after the subject. "" is the start of the email.')
    heading: str
    standard_intro: str = Field(description="How to ask for a title, without the owner's own words.")
    standard_ready_text: str = Field(description="What is said over titles ready to watch, without the owner's words.")
    standard_ready_heading: str
    standard_ready_button: str
    standard_ask_heading: str
    standard_ask_button: str
    titles: list[EmailTitleOut] = Field(description="Titles the server lacks.")
    ready: list[EmailTitleOut] = Field(description="Titles from the person's own rows, ready to watch.")


class EmailImageOut(PassthroughModel):
    ok: bool
    image_version: str | None
    image_url: str = Field(description='``email.image_url`` now. "" once the image changes, as it named the old one.')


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
    # Every field but `user_id` is named as in `sender.EmailConfig`, over which it is laid.
    user_id: int
    count: int | None = Field(default=None, ge=0, le=8, description="Titles the server lacks.")
    ready_count: int | None = Field(default=None, ge=0, le=8, description="Titles ready to watch.")
    request_in: Literal["plex", "overseerr"] | None = None
    media: Literal["both", "movie", "show"] | None = None
    one_of_each: bool | None = None
    reasons: bool | None = None
    genres: bool | None = None
    ready_heading: str | None = Field(default=None, max_length=MAX_SECTION_CHARS)
    ready_button: str | None = Field(default=None, max_length=MAX_SECTION_CHARS)
    ask_heading: str | None = Field(default=None, max_length=MAX_SECTION_CHARS)
    ask_button: str | None = Field(default=None, max_length=MAX_SECTION_CHARS)
    image_url: str | None = Field(default=None, max_length=2000)
    subject: str | None = Field(default=None, max_length=MAX_SUBJECT_CHARS)
    note: str | None = Field(default=None, max_length=MAX_MESSAGE_CHARS)
    intro: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)
    style: Literal["light", "dark"] | None = None
    button_color: str | None = Field(default=None, pattern=_COLOR)
    image_position: Literal["full", "left", "center", "right"] | None = None
    request_button_color: str | None = Field(default=None, pattern=_COLOR)
    imdb_links: bool | None = None
    ready_text: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)
    standard_words: bool | None = None
    kind_labels: bool | None = None
    descriptions: bool | None = None
    heading: str | None = Field(
        default=None, max_length=MAX_SUBJECT_CHARS, description="{user} is what the email calls them."
    )
    inbox_line: str | None = Field(default=None, max_length=MAX_SUBJECT_CHARS)
    closing: str | None = Field(default=None, max_length=MAX_MESSAGE_CHARS)
    from_name: str | None = Field(default=None, max_length=MAX_SUBJECT_CHARS)
    public_url: str | None = Field(default=None, max_length=2000, description="Only whether there is one shows.")
    template_mode: Literal["standard", "own"] | None = None
    # Over the longest that can be saved, so one that is too long answers with its `template_problem`.
    template: str | None = Field(default=None, max_length=2 * MAX_TEMPLATE_CHARS)


class EmailRequestWordsIn(StrictRequestModel):
    # Named as in `sender.RequestEmail`, over which it is laid.
    subject: str | None = Field(default=None, max_length=MAX_SUBJECT_CHARS)
    heading: str | None = Field(default=None, max_length=MAX_SUBJECT_CHARS)
    note: str | None = Field(default=None, max_length=MAX_MESSAGE_CHARS)
    text: str | None = Field(
        default=None, max_length=MAX_NOTE_CHARS, description="In place of the standard lines under the headline."
    )
    button: str | None = Field(default=None, max_length=MAX_SECTION_CHARS, description='Only for "arrived".')
    closing: str | None = Field(default=None, max_length=MAX_MESSAGE_CHARS)
    template_mode: Literal["standard", "own"] | None = None
    template: str | None = Field(default=None, max_length=2 * MAX_TEMPLATE_CHARS)


class EmailRequestPreviewIn(StrictRequestModel):
    user_id: int
    email: Literal["asked", "arrived"] = Field(
        description='"asked" says a request came in, "arrived" that a title is ready to watch.'
    )
    own: EmailRequestWordsIn = Field(description="That email's own words and template.")
    # The rest is shared with the picks email, and named as in `sender.EmailConfig`.
    ready_button: str | None = Field(default=None, max_length=MAX_SECTION_CHARS)
    style: Literal["light", "dark"] | None = None
    button_color: str | None = Field(default=None, pattern=_COLOR)
    image_position: Literal["full", "left", "center", "right"] | None = None
    image_url: str | None = Field(default=None, max_length=2000)
    imdb_links: bool | None = None
    genres: bool | None = None
    from_name: str | None = Field(default=None, max_length=MAX_SUBJECT_CHARS)
    public_url: str | None = Field(default=None, max_length=2000, description="Only whether there is one shows.")
    on_ready: bool | None = Field(
        default=None, description='Whether "asked" can promise an email when the title is ready to watch.'
    )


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


def _next_send(app, cfg: sender.EmailConfig, last_on: dict[int, date], wanted: list[int]) -> str | None:
    cron = effective_cron(app, "email.send_cron")
    when = sender.next_send(cfg, last_on, wanted, crontab_trigger(cron) if cron else None, local_now())
    return when.isoformat(timespec="minutes") if when else None


@router.get("", response_model=EmailStatusOut)
async def email_status(request: Request) -> dict:
    state = request.app.state

    def read() -> dict:
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            cfg = sender.saved_config(store)
            token = store.get("plex.token")
            everyone = recipients.people(session)
            sent = sender.last_sent(store)
            tried = sender.scheduled_on(store)
            paused = bool(store.get("paused_all"))
        found: dict[int, MailContact] = {}
        read_ok = False
        if token:
            try:
                found = recipients.addresses(state, token, everyone, for_page=True)
                read_ok = True
            except RuntimeError:
                pass  # said by `addresses_read`
        saved = image.load(state.config_dir)
        return {
            "image_version": saved.version if saved else None,
            "provider": cfg.provider,
            "connected_as": cfg.connected_as,
            "providers": _offered(),
            "watchlist_mode": cfg.mode,
            "safe_mode": force_dry_run(),
            "addresses_read": read_ok,
            "send_time": _send_time(request.app),
            "next_send": _next_send(
                request.app, cfg, tried, [] if paused else sender.on_the_schedule(cfg, everyone, found)
            ),
            "people": [
                {
                    "user_id": p.id,
                    "name": p.name,
                    "chosen": p.chosen,
                    "restricted": p.restricted or bool(contact and contact.rated),
                    "address": recipients.mask(contact.address) if contact and contact.address else None,
                    "stopped": p.stopped,
                    "last_sent": sent.get(p.id),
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


def _page_out(page: sender.Page) -> dict:
    problem = page.template_problem
    return {
        "html": page.html,
        "template_problem": (
            {"line": problem.line, "message": problem.message, "refused": page.refused} if problem else None
        ),
        "stop_line_added": page.stop_line_added,
    }


@router.post("/preview", response_model=EmailPreviewOut)
async def email_preview(request: Request, body: EmailPreviewIn) -> dict:
    """Everything but ``user_id`` is what is chosen and not saved yet; left out, the saved one is used."""
    draft = body.model_dump(exclude_none=True, exclude={"user_id"})
    built = await asyncio.to_thread(sender.preview, request.app.state, body.user_id, draft)
    if built is None:
        raise HTTPException(status_code=404, detail="user not found")
    return {
        "subject": built.words.subject,
        "inbox_line": built.words.inbox_line,
        "heading": built.words.heading,
        "standard_intro": built.standard_intro,
        "standard_ready_text": STANDARD_READY_TEXT,
        "standard_ready_heading": built.standard_ready_heading,
        "standard_ready_button": built.standard_ready_button,
        "standard_ask_heading": built.standard_ask_heading,
        "standard_ask_button": built.standard_ask_button,
        "titles": [_title_out(title) for title in built.titles],
        "ready": [_title_out(title) for title in built.ready],
        **_page_out(built),
    }


def _request_draft(body: EmailRequestPreviewIn) -> dict:
    """What `request_emails` takes: whose email, which one, and what the page holds."""
    draft = body.model_dump(exclude_none=True, exclude={"user_id", "email", "own"})
    own = body.own.model_dump(exclude_none=True)
    return {"user_id": body.user_id, "kind": body.email, "own": own, "draft": draft}


@router.post("/requests/preview", response_model=EmailRequestPreviewOut)
async def email_request_preview(request: Request, body: EmailRequestPreviewIn) -> dict:
    """One of the two emails about a title someone asked for, as one person would get it. Everything but ``user_id``
    and ``email`` is what is chosen and not saved yet; left out, the saved one is used.
    """
    built = await asyncio.to_thread(request_emails.preview, request.app.state, **_request_draft(body))
    if built is None:
        raise HTTPException(status_code=404, detail="user not found")
    return {
        "subject": built.words.subject,
        "heading": built.words.heading,
        "standard_subject": built.standard.subject,
        "standard_heading": built.standard.heading,
        "standard_text": built.standard.intro,
        "standard_button": built.standard.watch_button,
        **_page_out(built),
    }


_TOO_BIG = f"The image is over {MAX_UPLOAD_BYTES // (1024 * 1024)} MB. Use a smaller one."


def _forget_image_url(state) -> None:
    """``email.image_url`` names the picture that was uploaded before, so it goes when that one does."""
    with state.sessions() as session:
        SettingsStore(session, state.secrets).set("email.image_url", "")


@router.post("/image", response_model=EmailImageOut)
async def upload_email_image(
    request: Request, file: Annotated[UploadFile, File()], auth: Annotated[dict, Depends(require_owner)]
) -> dict:
    """Keep an image for every email, a banner or a logo, in place of any there was.

    It is scaled to at most 1120 pixels wide and saved as a PNG if any of it is see-through, else as a JPEG.
    """
    # As the row poster upload: the 4 KB is the multipart envelope, which Content-Length counts.
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES + 4096:
        raise HTTPException(status_code=413, detail=_TOO_BIG)
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if not raw:
        raise HTTPException(status_code=422, detail="no file was uploaded")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=_TOO_BIG)
    state = request.app.state

    def store() -> str | None:
        image.save(state.config_dir, image.normalize(raw))
        _forget_image_url(state)
        write_audit(state, "email.image", "info", action="upload", actor=actor_of(auth, request))
        saved = image.load(state.config_dir)
        return saved.version if saved else None

    try:
        return {"ok": True, "image_version": await asyncio.to_thread(store), "image_url": ""}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OSError as exc:
        logger.warning("email: the image could not be saved ({})", type(exc).__name__)
        raise HTTPException(status_code=500, detail="The image could not be saved in the config folder.") from exc


@router.get("/image")
async def get_email_image(request: Request) -> Response:
    saved = await asyncio.to_thread(image.load, request.app.state.config_dir)
    if saved is None:
        raise HTTPException(status_code=404, detail="The email has no image.")
    return Response(saved.data, media_type=f"image/{saved.subtype}", headers={"Cache-Control": "private, no-cache"})


@router.delete("/image", response_model=EmailImageOut)
async def delete_email_image(request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    state = request.app.state

    def remove() -> None:
        _forget_image_url(state)
        if image.remove(state.config_dir):
            write_audit(state, "email.image", "info", action="remove", actor=actor_of(auth, request))

    await asyncio.to_thread(remove)
    return {"ok": True, "image_version": None, "image_url": ""}


@router.post("/test", response_model=EmailTestOut)
async def email_test(request: Request, body: EmailPreviewIn | None = None) -> dict:
    """Send one email to your own address. With a body, it shows what that person would be sent, with what you have
    not saved. Its stop link is your own.
    """
    user_id = body.user_id if body else None
    draft = body.model_dump(exclude_none=True, exclude={"user_id"}) if body else None
    result = await asyncio.to_thread(sender.send_test, request.app.state, user_id=user_id, draft=draft)
    if result is None:
        raise HTTPException(status_code=404, detail="user not found")
    ok, message = result
    return {"ok": ok, "message": message}


@router.post("/requests/test", response_model=EmailTestOut)
async def email_request_test(request: Request, body: EmailRequestPreviewIn) -> dict:
    """Send one of the two emails about a title someone asked for to your own address, as that person would get it,
    with what you have not saved. Its stop link is your own.
    """
    result = await asyncio.to_thread(request_emails.send_test, request.app.state, **_request_draft(body))
    if result is None:
        raise HTTPException(status_code=404, detail="user not found")
    ok, message = result
    return {"ok": ok, "message": message}


class EmailTemplateValueOut(PassthroughModel):
    name: str
    description: str


class EmailTemplateVersionOut(PassthroughModel):
    saved_at: str = Field(description="When it was replaced, in UTC.")
    template: str


class EmailTemplateOut(PassthroughModel):
    starter: str = Field(description="A template to start from, which looks like the Standard email.")
    values: list[EmailTemplateValueOut]
    title_values: list[EmailTemplateValueOut] = Field(description="What each title in `ready` and `ask` has.")
    versions: list[EmailTemplateVersionOut] = Field(description="Earlier saved templates, newest first.")


@router.get("/template", response_model=EmailTemplateOut)
async def email_template(
    request: Request,
    email: Literal["picks", "asked", "arrived"] = "picks",
    style: Literal["light", "dark"] | None = None,
    button_color: Annotated[str | None, Query(pattern=_COLOR)] = None,
    request_button_color: Annotated[str | None, Query(pattern=_COLOR)] = None,
    image_position: Literal["full", "left", "center", "right"] | None = None,
    descriptions: bool | None = None,
) -> dict:
    """What the template editor needs for one email. `starter` has the look you name, and the saved one for the rest."""
    state = request.app.state
    look = {
        "style": style,
        "button_color": button_color,
        "request_button_color": request_button_color,
        "image_position": image_position,
        "descriptions": descriptions,
    }

    def read() -> dict:
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            cfg = replace(sender.saved_config(store), **{k: v for k, v in look.items() if v is not None})
            versions = store.get(EMAIL_TEMPLATES[email].versions) or []
        design = sender.design_of(state, cfg)
        values, title_values = values_in(email)
        return {
            "starter": template_starter.starter(design, descriptions=cfg.descriptions, email=email),
            "values": [{"name": v.name, "description": v.description} for v in values],
            "title_values": [{"name": v.name, "description": v.description} for v in title_values],
            "versions": versions,
        }

    return await asyncio.to_thread(read)


class EmailSendIn(StrictRequestModel):
    user_ids: list[int] = Field(min_length=1, max_length=1000)


class EmailSendOut(PassthroughModel):
    job_id: int


@router.post("/send", response_model=EmailSendOut, status_code=202)
async def email_send(request: Request, body: EmailSendIn) -> dict:
    """Send the email now to these people, whether or not it is switched on or due. The Jobs page says how it went.

    Someone who pressed the link that stops the emails, or has an age limit on Plex, still gets nothing.
    """
    state = request.app.state

    def refusal() -> str:
        with state.sessions() as session:
            cfg = sender.saved_config(SettingsStore(session, state.secrets))
            known = {p.id for p in recipients.people(session)}
        if not cfg.connected_as:
            return "Connect your email account first."
        return "" if known.issuperset(body.user_ids) else "One of those people can't be emailed now. Reload the page."

    if problem := await asyncio.to_thread(refusal):
        raise HTTPException(status_code=409, detail=problem)
    payload = {"send": uuid4().hex, "user_ids": sorted(set(body.user_ids))}
    try:
        job = await run_now(state, "email.send", payload, background=True)
    except AlreadyQueued:
        raise HTTPException(
            status_code=409, detail="An email is being sent already. Try again when it has finished."
        ) from None
    return {"job_id": job.id}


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
    return {"ok": True, "message": "Disconnected. All emails are off."}
