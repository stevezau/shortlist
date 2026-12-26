"""The searchable copy of the libraries: how much of it is ready."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from shortlist.server.auth import require_owner
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services.library import index

router = APIRouter(prefix="/library", tags=["library"], dependencies=[Depends(require_owner)])


class LibraryStatusOut(PassthroughModel):
    enabled: bool = Field(description="Shortlist works out which titles are alike.")
    titles: int = Field(description="Titles held.")
    ready: int = Field(description="Titles it has read what they are about.")
    problem: str | None = Field(description="Why titles are not being read, in words for the owner.")


@router.get("/status", response_model=LibraryStatusOut)
def library_status(request: Request) -> dict:
    """What Shortlist holds of the libraries. Reads its own files only."""
    return index.status(request.app.state)
