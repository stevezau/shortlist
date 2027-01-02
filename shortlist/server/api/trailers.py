"""The Titles to ask for row: what it is doing, and turning it on and off."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field

from shortlist.engine.models import MediaType
from shortlist.server.api.offload import off_loop
from shortlist.server.auth import require_owner
from shortlist.server.db.models import TRAILER_ON_DISK, Job, MissingPick, TrailerFile
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services import jobs
from shortlist.server.services.audit import actor_of
from shortlist.server.services.email.sender import account_connected
from shortlist.server.services.local_effects import apply_local_steps
from shortlist.server.services.trailers import card, setup
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/trailers", tags=["trailers"], dependencies=[Depends(require_owner)])


class TrailerLastOut(PassthroughModel):
    at: str
    added: int
    removed: int
    problems: list[str]


class TrailerStatusOut(PassthroughModel):
    on: bool
    libraries: list[str] = Field(description="The libraries the clips are in, by name.")
    folder: str = Field(description="The clips folder, as Shortlist sees it.")
    films: int = Field(description="Film clips on disk.")
    shows: int = Field(description="TV clips on disk.")
    waiting: int = Field(description="Clips on disk that Plex has not listed yet.")
    removing: bool = Field(description="The row is off, and its clips are still being taken away.")
    missing_on_file: bool = Field(description="Rows have found missing titles, which clips are made from.")
    no_access: int = Field(description="People who can open none of the libraries, at the last preparation.")
    safe_mode: bool
    paused: bool = Field(description="Shortlist is paused, so no clip is added or removed until it is resumed.")
    preparing: bool = Field(description="A preparation is waiting or running.")
    last: TrailerLastOut | None
    email_account: bool = Field(description="An email account is connected, so people can be emailed.")


class TrailerLibraryOut(PassthroughModel):
    key: str
    title: str


class TrailerLookOut(PassthroughModel):
    films: list[TrailerLibraryOut] = Field(description="The film libraries to choose from.")
    shows: list[TrailerLibraryOut] = Field(description="The TV libraries to choose from.")
    film_library: str | None = Field(description="The one in use or suggested, by key.")
    show_library: str | None
    folder: str = Field(description="A folder Shortlist and Plex can both open, as Shortlist sees it. Blank for none.")
    to_share: str = Field(description="With no such folder: one of Plex's to add to Shortlist.")
    needs: list[str] = Field(description="What has to be sorted out before the row can be turned on.")


class TrailerOnIn(StrictRequestModel):
    film_library: str | None = Field(default=None, max_length=64, description="By key. None leaves films out.")
    show_library: str | None = Field(default=None, max_length=64, description="By key. None leaves TV out.")
    folder: str = Field(default="", max_length=500, description="The shared folder as Shortlist sees it, if typed.")
    emails: bool = Field(
        default=False,
        description="Also switch on the emails that say a request came in, and that it is ready to watch.",
    )


@router.get("", response_model=TrailerStatusOut)
def trailer_status(request: Request) -> dict:
    """What the Titles to ask for row has on file. Reads Shortlist's own database only."""
    return _status(request.app.state)


def _status(state) -> dict:
    with state.sessions() as session:
        return _status_from(session, SettingsStore(session, state.secrets))


def _status_from(session, store: SettingsStore) -> dict:
    saved, found = trailer_state.read(session), trailer_state.setup_of(session)
    held = session.query(TrailerFile.media).filter(TrailerFile.state.in_(TRAILER_ON_DISK)).all()
    names = saved.get("names") or {}
    making = ("trailers.choose", "trailers.prepare")
    preparing = session.query(Job.id).filter(Job.kind.in_(making), Job.status.in_(("queued", "running")))
    return {
        "on": found.on,
        "libraries": [names.get(media.value, "") for media in found.libraries] if found.on else [],
        "folder": found.local,
        "films": sum(1 for (media,) in held if media == "movie"),
        "shows": sum(1 for (media,) in held if media == "show"),
        "waiting": int(saved.get("waiting") or 0),
        "removing": not found.on and bool(found.local or held),
        "missing_on_file": session.query(MissingPick.user_id).first() is not None,
        "no_access": int(saved.get("no_access") or 0),
        "safe_mode": force_dry_run(),
        "paused": bool(store.get("paused_all")),
        "preparing": preparing.first() is not None,
        "last": saved.get("last"),
        "email_account": account_connected(store.get, store),
    }


@router.get("/setup", response_model=TrailerLookOut)
async def look_for_trailer_setup(
    request: Request,
    folder: str = Query(default="", max_length=500, description="The shared folder as Shortlist sees it, if typed."),
) -> dict:
    """Find the libraries and a folder Plex and Shortlist can both open. Writes nothing."""
    state = request.app.state

    def read() -> dict:
        ctx = state.run_service.build_context(dry_run=False, plex_only=True)
        found = setup.look(state, ctx, given=folder)
        listed = {media: [{"key": k, "title": t} for k, t in found.libraries[media]] for media in MediaType}
        return {
            "films": listed[MediaType.MOVIE],
            "shows": listed[MediaType.SHOW],
            "film_library": found.chosen.get(MediaType.MOVIE),
            "show_library": found.chosen.get(MediaType.SHOW),
            "folder": found.shared[0].local if found.shared else "",
            "to_share": "" if found.shared else found.to_share,
            "needs": found.needs,
        }

    return await off_loop(read, "Looking for a shared folder")


@router.post("/on", response_model=TrailerStatusOut)
async def turn_trailers_on(body: TrailerOnIn, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Turn the Titles to ask for row on, or change its libraries. Queues the first clips."""
    state = request.app.state
    chosen = {MediaType.MOVIE: body.film_library, MediaType.SHOW: body.show_library}

    def write() -> list[dict]:
        ctx = state.run_service.build_context(dry_run=False, plex_only=True)
        libraries = {media: key for media, key in chosen.items() if key}
        try:
            return setup.turn_on(
                state, ctx, libraries=libraries, given=body.folder, emails=body.emails, actor=actor_of(auth, request)
            )
        except setup.NotReady as e:
            raise HTTPException(status_code=409, detail=str(e)) from e

    apply_local_steps(state, await off_loop(write, "Turning on the Titles to ask for row"))
    jobs.drain_in_background(state, "Titles to ask for row turned on")
    jobs.drain_kind_in_background(state, "trailers.choose")
    return _status(state)


@router.post("/off", response_model=TrailerStatusOut)
async def turn_trailers_off(request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Turn the Titles to ask for row off. Queues the removal of the row, every clip and the clips folder."""
    state = request.app.state
    if force_dry_run():
        raise HTTPException(status_code=409, detail=setup.SAFE_MODE)
    apply_local_steps(state, await asyncio.to_thread(setup.turn_off, state, actor=actor_of(auth, request)))
    jobs.drain_in_background(state, "Titles to ask for row turned off")
    return _status(state)


@router.get("/clip.png", response_class=Response, responses={200: {"content": {"image/png": {}}}})
def clip_picture(
    heading: str = Query(default="", max_length=card.MAX_HEADING_CHARS),
    line: str = Query(default="", max_length=card.MAX_LINE_CHARS),
) -> Response:
    """What the clip shows with this wording. A blank line is the standard one."""
    return Response(card.picture(card.card_from(heading, line)), media_type="image/png")
