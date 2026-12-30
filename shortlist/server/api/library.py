"""The searchable copy of the libraries: how much of it is ready, and the owner's search of it."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field

from shortlist.engine.models import MAX_RUNTIME_MINUTES, MediaType
from shortlist.server.auth import require_browser_owner, require_owner
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.agents.owner_ai import NoOwnerAI
from shortlist.server.services.library import ai_read, find, index
from shortlist.server.settings_store import SettingsStore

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
    imdb: float | None = Field(description="IMDb score, 0 to 10.")
    rt_critic: float | None = Field(description="Rotten Tomatoes critics score, 0 to 10.")
    rt_audience: float | None = Field(description="Rotten Tomatoes audience score, 0 to 10.")
    content_rating: str = Field(description="Age rating as Plex gives it, or empty.")
    minutes: int | None = Field(description="A film's length, or a show's usual episode length.")


class LibraryAskedPartOut(PassthroughModel):
    kind: Literal["like", "without", "media"]
    name: str = Field(description="The title, genre, person or words it names, or Films or Shows.")
    rest: str = Field(description="The search that is left when this part is taken off. Empty when nothing is.")


class LibraryUnderstoodOut(PassthroughModel):
    words: str = Field(description="The words left to search for once the parts are read. May be empty.")
    parts: list[LibraryAskedPartOut]


class LibraryAlikeToOut(PassthroughModel):
    title: str
    year: int | None


class LibraryFoundOut(PassthroughModel):
    named: list[LibraryMatchOut] = Field(description="Titles with every searched word in their name.")
    close: list[LibraryMatchOut] = Field(description="When no name has them: titles spelled almost like the words.")
    found: list[LibraryMatchOut] = Field(description="The other titles, best match first.")
    alike: list[LibraryMatchOut] = Field(
        default_factory=list,
        description="When the words are exactly the name of a title held: up to 12 titles like it.",
    )
    alike_to: LibraryAlikeToOut | None = Field(default=None, description="The title `alike` is like, else null.")
    how: Literal["description", "words", "alike", "filters"] = Field(
        description=(
            "How `found` was made: by what titles are about, by the words in them, by likeness to one title, "
            "or by the filters alone."
        )
    )
    total: int | None = Field(
        default=None, description="With filters alone, how many titles fit them. `found` lists the first."
    )
    understood: LibraryUnderstoodOut | None = Field(
        default=None, description="What was read out of words such as “films like Heat, without Ronin”."
    )


class LibraryReadPartOut(PassthroughModel):
    key: str = Field(description="What to send in `leave_out` to take this part off.")
    name: str = Field(description="The part as the page shows it, such as Thriller or Without gore.")


class LibraryReadOut(PassthroughModel):
    found: list[LibraryMatchOut] = Field(description="Titles held that fit, best match first.")
    read: list[LibraryReadPartOut] = Field(description="What the AI read in the words, less anything already chosen.")


class LibraryFiltersOut(PassthroughModel):
    genres: list[str]
    age_ratings: list[str]
    countries: list[str]
    year_min: int | None
    year_max: int | None
    rated: int = Field(description="How many titles have an IMDb score.")


Media = Annotated[MediaType | None, Query(description="Only films or only shows.")]


@router.get("/status", response_model=LibraryStatusOut)
def library_status(request: Request) -> dict:
    """What Shortlist holds of the libraries. Reads its own files only."""
    return index.status(request.app.state)


Year = Annotated[int | None, Query(ge=1850, le=2200)]


def _filters(
    min_rating: Annotated[float, Query(ge=0, le=10, description="Lowest IMDb score. 0 is none.")] = 0,
    genre: str | None = None,
    age_rating: str | None = None,
    country: str | None = None,
    year_from: Year = None,
    year_to: Year = None,
    max_minutes: Annotated[
        int | None,
        Query(ge=1, le=MAX_RUNTIME_MINUTES, description="Longest film, or longest usual episode of a show."),
    ] = None,
) -> find.Filters:
    if year_from is not None and year_to is not None and year_from > year_to:
        raise HTTPException(status_code=422, detail="The first year is after the last year.")
    return find.Filters(
        min_rating=min_rating or None,
        genre=genre or None,
        age_rating=age_rating or None,
        country=country or None,
        year_from=year_from,
        year_to=year_to,
        max_minutes=max_minutes,
    )


Narrowed = Annotated[find.Filters, Depends(_filters)]


@router.get("/search", response_model=LibraryFoundOut)
def search_library(
    request: Request,
    filters: Narrowed,
    words: Annotated[str, Query(max_length=find.WORDS_MAX)] = "",
    media: Media = None,
    sort: find.Sort = "best",
) -> dict:
    """Search the libraries by a title, a plain description or filters. No AI and no Plex call."""
    words = " ".join(words.split())
    if not words and not filters.active:
        raise HTTPException(status_code=422, detail="Type something to search for, or pick a filter.")
    return find.search(request.app.state, words, media, filters, sort)


class LibraryReadIn(StrictRequestModel):
    words: str = Field(min_length=1, max_length=find.WORDS_MAX)
    media: MediaType | None = None
    min_rating: float | None = Field(default=None, ge=0, le=10)
    genre: str | None = Field(default=None, max_length=100)
    age_rating: str | None = Field(default=None, max_length=100)
    country: str | None = Field(default=None, max_length=100)
    year_from: int | None = Field(default=None, ge=1850, le=2200)
    year_to: int | None = Field(default=None, ge=1850, le=2200)
    max_minutes: int | None = Field(default=None, ge=1, le=MAX_RUNTIME_MINUTES)
    sort: find.Sort = "best"
    leave_out: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=50, description="The `key` of each part taken off."
    )


# It can spend the owner's money or plan, so an API token is refused.
@router.post("/search/read", response_model=LibraryReadOut, dependencies=[Depends(require_browser_owner)])
def read_search(body: LibraryReadIn, request: Request) -> dict:
    """Search the libraries by what the owner's AI reads in the words. One AI call, kept for the same search again."""
    state = request.app.state
    with state.sessions() as session:
        if not SettingsStore(session, state.secrets).get("library.ai_search"):
            raise HTTPException(
                status_code=409,
                detail="Your AI isn't helping with Library searches. Turn that on under Settings → Connections, in AI.",
            )
    words = " ".join(body.words.split())
    if not words:
        raise HTTPException(status_code=422, detail="Type something to search for.")
    filters = _filters(
        min_rating=body.min_rating or 0,
        genre=body.genre,
        age_rating=body.age_rating,
        country=body.country,
        year_from=body.year_from,
        year_to=body.year_to,
        max_minutes=body.max_minutes,
    )
    try:
        return ai_read.search(state, words, body.media, filters, body.sort, body.leave_out)
    except NoOwnerAI as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@router.get("/alike/{of}/{tmdb_id}", response_model=LibraryFoundOut)
def alike_titles(
    of: MediaType,
    tmdb_id: int,
    request: Request,
    filters: Narrowed,
    media: Media = None,
    sort: find.Sort = "best",
) -> dict:
    """The titles in the libraries most like one of them. No AI and no Plex call."""
    found = find.alike(request.app.state, of, tmdb_id, media, filters, sort)
    if found is None:
        raise HTTPException(status_code=409, detail=find.why_not_alike(request.app.state, of, tmdb_id))
    return found


@router.get("/filters", response_model=LibraryFiltersOut)
def library_filters(request: Request, media: Media = None) -> dict:
    """What the library can be filtered by. Reads its own files only."""
    return asdict(find.filter_options(request.app.state, media))
