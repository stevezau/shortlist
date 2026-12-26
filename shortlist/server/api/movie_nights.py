"""Movie night (#291): preview a row for a chosen group, make it, and change when it ends.

Ending one early is `DELETE /api/collections/{id}`, as for any row.
"""

from __future__ import annotations

import asyncio
from datetime import date as date_type
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from shortlist.server.auth import require_owner
from shortlist.server.db.models import Collection, iso_utc
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services import movie_night
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.services.convergence import schedule_rebuild_step
from shortlist.server.services.local_effects import apply_local_steps

router = APIRouter(prefix="/movie-nights", tags=["movie night"], dependencies=[Depends(require_owner)])

Ends = Literal["tonight", "sunday", "next_sunday", "date"]
MOOD_MAX = 500


class MovieNightPreviewRequest(StrictRequestModel):
    user_ids: list[int] = Field(description="Who is watching: two or more people, as ids from GET /api/users.")
    mood: str = Field(default="", max_length=MOOD_MAX, description="What they are in the mood for; needs an AI.")
    skip: list[int] = Field(default_factory=list, max_length=500, description="TMDB ids already shown.")


class MovieNightPick(StrictRequestModel):
    tmdb_id: int
    title: str = Field(default="", max_length=255)
    year: int | None = None
    reason: str = Field(default="", max_length=140)


class MovieNightRequest(StrictRequestModel):
    user_ids: list[int] = Field(description="Who is watching: two or more people. Only they see the row.")
    mood: str = Field(default="", max_length=MOOD_MAX, description="What they are in the mood for; needs an AI.")
    ends: Ends = Field(default="tonight", description="When the row is removed.")
    date: date_type | None = None
    picks: list[MovieNightPick] = Field(
        default_factory=list, max_length=60, description="The previewed titles; each is checked again."
    )


class MovieNightEndsRequest(StrictRequestModel):
    ends: Ends
    date: date_type | None = None


class MovieNightTitleOut(PassthroughModel):
    tmdb_id: int
    title: str
    year: int | None
    minutes: int | None
    rating_key: int | None = Field(description="The film in your library, for GET /api/picks/{rating_key}/poster.")
    reason: str


class MovieNightPreviewOut(PassthroughModel):
    titles: list[MovieNightTitleOut] = Field(description="Best first.")
    unreadable: list[str] = Field(description="People whose history or visibility could not be read.")
    message: str | None = Field(description="Why there are no titles.")


class MovieNightOut(PassthroughModel):
    collection_id: int
    ends_at: str
    run_id: int | None = Field(default=None, description="The run that builds the row.")


@router.post("/preview", response_model=MovieNightPreviewOut)
def preview_movie_night(body: MovieNightPreviewRequest, request: Request) -> dict:
    """What a movie night would hold. Writes nothing to Plex and saves nothing. A mood costs AI tokens."""
    made = movie_night.preview(request.app.state, body.user_ids, body.mood.strip(), body.skip)
    return {"titles": made.titles, "unreadable": made.unreadable, "message": made.message}


@router.post("", status_code=201, response_model=MovieNightOut)
async def create_movie_night(
    body: MovieNightRequest, request: Request, auth: Annotated[dict, Depends(require_owner)]
) -> dict:
    """Make the row, then start a run of that row alone."""
    state = request.app.state
    ends_at = movie_night.ends_at_for(body.ends, body.date)
    collection_id = await asyncio.to_thread(
        movie_night.create,
        state,
        user_ids=body.user_ids,
        mood=body.mood.strip(),
        ends_at=ends_at,
        picks=[pick.model_dump() for pick in body.picks],
    )
    with state.sessions() as session:
        add_audit(
            session,
            "movie_night.create",
            "info",
            collection_id=collection_id,
            people=len(set(body.user_ids)),
            ends_at=iso_utc(ends_at),
            actor=actor_of(auth, request),
        )
        session.commit()
    apply_local_steps(state, [schedule_rebuild_step()])
    run_id = await state.run_service.start_run(trigger="manual", dry_run=False, collection_ids=[collection_id])
    return {"collection_id": collection_id, "ends_at": iso_utc(ends_at), "run_id": run_id}


@router.patch("/{collection_id}", response_model=MovieNightOut)
def change_movie_night_end(
    collection_id: int,
    body: MovieNightEndsRequest,
    request: Request,
    auth: Annotated[dict, Depends(require_owner)],
) -> dict:
    """Change when a movie night is removed."""
    ends_at = movie_night.ends_at_for(body.ends, body.date)
    with request.app.state.sessions() as session:
        row = session.get(Collection, collection_id)
        if row is None or not row.movie_night:
            raise HTTPException(status_code=404, detail="That row isn't a movie night.")
        row.ends_at = ends_at
        add_audit(
            session,
            "movie_night.ends",
            "info",
            slug=row.slug,
            ends_at=iso_utc(ends_at),
            actor=actor_of(auth, request),
        )
        session.commit()
    return {"collection_id": collection_id, "ends_at": iso_utc(ends_at)}
