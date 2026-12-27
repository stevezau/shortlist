"""The trailer row's setup: what is on file, and the Check of the folders and libraries."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field

from shortlist.server.api.offload import off_loop
from shortlist.server.auth import require_owner
from shortlist.server.db.models import TRAILER_ON_DISK, Collection, Job, MissingPick, TrailerFile
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services.requests.watchlists import effective_mode
from shortlist.server.services.trailers import card, prepare
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/trailers", tags=["trailers"], dependencies=[Depends(require_owner)])


class TrailerLastOut(PassthroughModel):
    at: str
    added: int
    removed: int
    problems: list[str]


class TrailerStatusOut(PassthroughModel):
    watchlist_on: bool = Field(description="Send Watchlist titles is on, which a trailer row needs.")
    rows: int = Field(description="Trailer rows that are switched on.")
    films: int = Field(description="Film clips on disk.")
    shows: int = Field(description="TV clips on disk.")
    missing_on_file: bool = Field(description="Rows have found missing titles, which trailers are made from.")
    no_access: int = Field(description="People with no access to a trailer library, at the last preparation.")
    safe_mode: bool
    preparing: bool = Field(description="A preparation is waiting or running.")
    last: TrailerLastOut | None


class TrailerStepOut(PassthroughModel):
    label: str
    ok: bool
    message: str


class TrailerCheckOut(PassthroughModel):
    media: Literal["movie", "show"]
    ok: bool
    steps: list[TrailerStepOut] = Field(description="In the order proved; stops at the first that failed.")
    notes: list[str]


class TrailerChecksOut(PassthroughModel):
    checks: list[TrailerCheckOut] = Field(description="One per kind with both folders set.")
    safe_mode: bool


@router.get("", response_model=TrailerStatusOut)
def trailer_status(request: Request) -> dict:
    """What the trailer row has on file. Reads Shortlist's own database only."""
    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        saved = trailer_state.read(session)
        held = session.query(TrailerFile.media).filter(TrailerFile.state.in_(TRAILER_ON_DISK)).all()
        return {
            "watchlist_on": effective_mode(store.get) != "off",
            "rows": session.query(Collection).filter(Collection.enabled, Collection.trailer_row).count(),
            "films": sum(1 for (media,) in held if media == "movie"),
            "shows": sum(1 for (media,) in held if media == "show"),
            "missing_on_file": session.query(MissingPick.user_id).first() is not None,
            "no_access": int(saved.get("no_access") or 0),
            "safe_mode": force_dry_run(),
            "preparing": session.query(Job.id)
            .filter(Job.kind == "trailers.prepare", Job.status.in_(("queued", "running")))
            .first()
            is not None,
            "last": saved.get("last"),
        }


@router.get("/clip.png", response_class=Response, responses={200: {"content": {"image/png": {}}}})
def clip_picture(
    heading: str = Query(default="", max_length=card.MAX_HEADING_CHARS),
    line: str = Query(default="", max_length=card.MAX_LINE_CHARS),
) -> Response:
    """What the clip shows with this wording. A blank line is the standard one."""
    return Response(card.picture(card.card_from(heading, line)), media_type="image/png")


@router.post("/check", response_model=TrailerChecksOut)
async def check_trailer_setup(request: Request) -> dict:
    """Prove each trailer folder and library. Writes nothing to Plex; sets up an empty folder."""
    state = request.app.state

    def read() -> dict:
        ctx = state.run_service.build_context(dry_run=False, plex_only=True)
        results = prepare.check(state, ctx, by_owner=True)
        return {
            "checks": [
                {"media": media.value, "ok": result.ok, "steps": result.steps, "notes": result.notes}
                for media, result in results.items()
            ],
            "safe_mode": ctx.config.dry_run,
        }

    return await off_loop(read, "Checking the trailer setup")
