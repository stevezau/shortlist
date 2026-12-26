"""Events API: live SSE stream + the structured audit feed (the 'what changed at 03:31' answer)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field
from sqlalchemy import func
from starlette.responses import StreamingResponse

from shortlist.server.api.schemas_events import (
    RunFinishedEvent,
    RunProgressEvent,
    SyncFinishedEvent,
    SyncProgressEvent,
    UninstallProgressEvent,
)
from shortlist.server.api.schemas_runs import RunLogLineOut
from shortlist.server.auth import require_owner
from shortlist.server.db.models import Event, iso_utc
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.audit import ERRORS_CLEARED_KEY, PLEX_WRITE_SCOPES, service_error_filters
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/events", tags=["events"], dependencies=[Depends(require_owner)])

#: The payload of one SSE frame's `data:`, by event name — see `api/schemas_events.py`. Declared as a
#: union under the route's `responses` because that is the only hook FastAPI gives for putting a
#: schema into `components.schemas` when no handler returns it: an endless `text/event-stream` has no
#: response model, so without this the SPA is left hand-writing all five shapes.
#:
#: It documents; it never validates. The handler returns a `StreamingResponse`, which FastAPI hands
#: back untouched, so nothing here can reject a frame.
SseEventPayload = (
    RunLogLineOut | RunProgressEvent | RunFinishedEvent | UninstallProgressEvent | SyncProgressEvent | SyncFinishedEvent
)


class _EventStreamResponse(StreamingResponse):
    """Never instantiated — it exists so the OpenAPI response is labelled `text/event-stream`.

    FastAPI takes the media type of a documented response from the route's `response_class`, and
    `StreamingResponse` declares none, so `SseEventPayload` would otherwise be published under
    `application/json` — a lie about an endpoint that never sends one. The handler builds its own
    `StreamingResponse` and FastAPI returns a `Response` untouched, so this only affects the schema.
    """

    media_type = "text/event-stream"


@router.get(
    "",
    response_class=_EventStreamResponse,
    responses={
        200: {
            "description": (
                "An endless `text/event-stream`. Each frame names its event (`run.user.stage`, "
                "`run.progress`, `run.finished`, `uninstall.progress`, `sync.progress`, "
                "`sync.finished`) and carries one of these payloads as JSON in `data:`."
            ),
            "model": SseEventPayload,
        }
    },
)
async def stream(request: Request) -> StreamingResponse:
    return StreamingResponse(
        request.app.state.bus.stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class EventOut(PassthroughModel):
    """One audit row. `message` is the writer's structured diff, and its keys depend on `scope`."""

    id: int
    ts: str  # UTC with an explicit offset
    level: str
    scope: str
    message: dict[str, Any]


@router.get("/log", response_model=list[EventOut])
async def audit_log(
    request: Request,
    scope: str | None = None,
    scope_prefix: str | None = Query(
        None,
        description="Only scopes starting with this, e.g. `run.`. Case-insensitive on SQLite (a LIKE match).",
    ),
    plex_writes: bool = Query(
        False,
        description="Only the scopes that record a write to Plex or plex.tv. Includes dry-run audit rows "
        "(`message.dry_run` true), which changed nothing on Plex; the UI labels them as dry runs.",
    ),
    errors: bool = Query(
        False,
        description="Only the errors recorded outside a run that no other alert covers: what the bell's error "
        "count counts, without its one-day window.",
    ),
    include_cleared: bool = Query(False, description="With `errors`, also list the errors you have cleared."),
    limit: int = Query(200, ge=1, le=1000),
    before_id: int | None = None,
) -> list[dict]:
    """The audit trail, newest first.

    `before_id` is a cursor: pass the id of the oldest entry you already have to get the next older page.
    Every filter given applies.
    """
    with request.app.state.sessions() as session:
        query = session.query(Event).order_by(Event.id.desc())
        if scope:
            query = query.filter(Event.scope == scope)
        if scope_prefix:
            # Escaped, because LIKE reads `_` as "any one character" and most of our scopes have one.
            query = query.filter(Event.scope.startswith(scope_prefix, autoescape=True))
        if plex_writes:
            query = query.filter(Event.scope.in_(PLEX_WRITE_SCOPES))
        if errors:
            query = query.filter(*service_error_filters(session, include_cleared=include_cleared))
        if before_id is not None:
            query = query.filter(Event.id < before_id)
        return [
            {"id": e.id, "ts": iso_utc(e.ts), "level": e.level, "scope": e.scope, "message": e.message}
            for e in query.limit(limit).all()
        ]


class ClearErrors(StrictRequestModel):
    through_id: int = Field(ge=0, description="The newest error id on screen. Newer errors are kept in view.")


class ClearedErrorsOut(PassthroughModel):
    cleared_through_id: int


class ClearedErrorsStatusOut(PassthroughModel):
    cleared_through_id: int
    hidden: bool  # is any error being left out of `errors=true`?


@router.get("/errors/cleared", response_model=ClearedErrorsStatusOut)
def cleared_errors(request: Request) -> dict:
    """Whether clearing is hiding any error, and up to which event id."""
    with request.app.state.sessions() as session:
        mark = int(SettingsStore(session).get(ERRORS_CLEARED_KEY) or 0)
        # The mark alone won't do: retention can have pruned everything under it.
        cleared = session.query(Event.id).filter(
            Event.id <= mark, *service_error_filters(session, include_cleared=True)
        )
        return {"cleared_through_id": mark, "hidden": cleared.first() is not None}


@router.post("/errors/clear", response_model=ClearedErrorsOut)
def clear_errors(body: ClearErrors, request: Request) -> dict:
    """Hide the errors up to `through_id` from `errors=true` and from the bell's error alert.

    Nothing is deleted: the audit feed still lists them. The mark only moves up, and never past the newest
    event, so an error recorded later always shows.
    """
    with request.app.state.sessions() as session:
        # Read and write under one write lock, or two clears could leave the lower mark.
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        store = SettingsStore(session)
        current = int(store.get(ERRORS_CLEARED_KEY) or 0)
        newest = session.query(func.max(Event.id)).scalar() or 0
        cleared = max(current, min(body.through_id, newest))
        if cleared != current:
            store.set(ERRORS_CLEARED_KEY, cleared)
    return {"cleared_through_id": cleared}
