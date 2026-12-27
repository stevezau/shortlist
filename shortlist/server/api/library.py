"""The searchable copy of the libraries: how much of it is ready, and the owner's search of it."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field

from shortlist.engine.models import MediaType
from shortlist.server.auth import require_owner
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services.library import find, index

router = APIRouter(prefix="/library", tags=["library"], dependencies=[Depends(require_owner)])


class LibraryStatusOut(PassthroughModel):
    enabled: bool = Field(description="Shortlist works out which titles are alike.")
    titles: int = Field(description="Titles held.")
    films: int = Field(description="How many of the titles held are films. The rest are shows.")
    ready: int = Field(description="Titles it has read what they are about.")
    problem: str | None = Field(description="Why titles are not being read, in words for the owner.")
    reading: bool = Field(description="It is reading the libraries now.")
    live: bool = Field(description="Plex is telling it about changes as they happen.")
    checked_at: str | None = Field(description="When it last went through the libraries.")
    updated_at: str | None = Field(description="When it last read a title again because Plex reported a change.")


class LibraryMatchOut(PassthroughModel):
    tmdb_id: int
    media: Literal["movie", "show"]
    title: str
    year: int | None
    genres: list[str]
    summary: str
    rating_key: int


class LibraryFoundOut(PassthroughModel):
    named: list[LibraryMatchOut] = Field(description="Titles with every searched word in their name.")
    close: list[LibraryMatchOut] = Field(description="When no name has them: titles spelled almost like the words.")
    found: list[LibraryMatchOut] = Field(description="The other titles, best match first.")
    how: Literal["description", "words", "alike"] = Field(
        description="How `found` was made: by what titles are about, by the words in them, or by likeness to one title."
    )


Media = Annotated[MediaType | None, Query(description="Only films or only shows.")]


@router.get("/status", response_model=LibraryStatusOut)
def library_status(request: Request) -> dict:
    """What Shortlist holds of the libraries. Reads its own files only."""
    return index.status(request.app.state)


@router.get("/search", response_model=LibraryFoundOut)
def search_library(
    request: Request, words: Annotated[str, Query(min_length=1, max_length=300)], media: Media = None
) -> dict:
    """Search the libraries by a title or a plain description. No AI and no Plex call."""
    words = " ".join(words.split())
    if not words:
        raise HTTPException(status_code=422, detail="Type a title, a person or a description.")
    return find.search(request.app.state, words, media)


@router.get("/alike/{of}/{tmdb_id}", response_model=LibraryFoundOut)
def alike_titles(of: MediaType, tmdb_id: int, request: Request, media: Media = None) -> dict:
    """The titles in the libraries most like one of them. No AI and no Plex call."""
    found = find.alike(request.app.state, of, tmdb_id, media)
    if found is None:
        raise HTTPException(
            status_code=409,
            detail="Shortlist can't compare this title yet. Try again once your libraries have been read.",
        )
    return found
