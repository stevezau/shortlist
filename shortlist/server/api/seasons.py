"""Seasons API (issue #137): every season a Seasonal row can follow — the built-ins and the owner's own — and
what the season editor reads while the owner makes one. Owner-only.

A custom season reads TMDB and the owner's Plex libraries, and writes neither: a Plex collection it names is
only ever listed and read (plex-safety rule 4).
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field
from sqlalchemy import select

import shortlist.server.services.runs.context_builder as context_builder
from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.models import MediaType
from shortlist.engine.themes import seasons as seasons_mod
from shortlist.engine.themes.season_names import season_name
from shortlist.engine.themes.seasons import (
    PRESET_TAG_NAMES,
    PRESETS,
    CollectionRef,
    Preset,
    Season,
)
from shortlist.server.api.offload import MIN_SEARCH_CHARS, SearchText, off_loop, plex_reader, tmdb_or_503
from shortlist.server.auth import require_owner
from shortlist.server.db.models import SeasonDef
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services import jobs
from shortlist.server.services.themes.library_index import library_index, row_sections
from shortlist.server.services.themes.season_catalogue import (
    load_catalogue,
    row_language,
    rule_from_body,
    unrenamed_builtins,
)
from shortlist.server.services.themes.season_changes import (
    SeasonMutation,
    apply_season_in_session,
    prepare_season_in_session,
    rename_builtin_in_session,
    season_view_in_session,
)
from shortlist.server.services.themes.season_models import (
    DateRuleIO,
    SeasonIn,
    SeasonNameIn,
    SeasonNameIO,
    SeasonSourcesIO,
)
from shortlist.server.services.themes.season_rules import (
    month_windows,
    rows_by_season,
    season_view,
)

router = APIRouter(prefix="/seasons", tags=["seasons"], dependencies=[Depends(require_owner)])

#: Titles one library search returns.
_LIBRARY_SEARCH_LIMIT = 10
#: Pages of one TMDB list the editor reads at once. A run reads with the client's default: only an owner
#: waiting on a page is worth the burst.
_PREVIEW_PAGE_WORKERS = 6


class UsedByOut(PassthroughModel):
    """A row that follows the season."""

    id: int
    name: str


class SeasonWindowOut(PassthroughModel):
    """Inclusive calendar dates for a month-long season."""

    start: str
    end: str


class SeasonOut(SeasonSourcesIO):
    """A season a row can follow. A built-in's sources live in code and are not listed."""

    slug: str
    name: str
    emoji: str
    description: str
    builtin: bool
    #: A renamed built-in's original name and emoji. Null while a built-in has them, and for a custom season.
    original_name: SeasonNameIO | None = None
    rule: DateRuleIO
    #: The rule in plain English: "4th Thursday of November".
    rule_label: str
    #: ISO dates: the season's next two days on or after today, on the server's clock.
    next_dates: list[str]
    #: Exact month windows; empty for day rules, whose timing comes from the season or its row.
    next_windows: list[SeasonWindowOut] = Field(default_factory=list)
    #: ISO date on the server's clock, which the dates above and every season's status follow.
    today: str
    #: None for a built-in, which follows its row's "Built-in seasons show from…" timing.
    lead_days: int | None
    after_days: int | None
    preset: str | None
    used_by: list[UsedByOut]


class PresetOut(SeasonIn, PassthroughModel):
    """A ready-made season's save fields plus catalogue metadata. `preset` equals `key`."""

    key: str
    #: What the editor calls the preset, region included: "Mother's Day (US, CA, AU, NZ)". ``name`` has none,
    #: because a row's title renders it.
    label: str
    #: What to add when TMDB's tags fall short, e.g. "TMDB tags very few films as Father's Day — add a…".
    note: str
    category: Literal["holidays", "film_days", "spotlights"] = "holidays"
    description: str = ""


class SeasonPreviewIn(SeasonSourcesIO):
    """A draft season to count, for the row the editor was opened from. Undeclared fields are let through, not
    refused: the editor posts its whole draft, and a preview stores nothing that a misspelt field could
    silently fail to set."""

    rule: DateRuleIO
    #: The row's ``media``: only titles of its type count, because a films row never draws a show.
    media: Literal["movie", "show", "both"] = "both"
    #: The row's ``library_keys``: only titles in those libraries count. Empty is every library of its type.
    library_keys: list[str] = Field(default_factory=list)


class SeasonDateOut(PassthroughModel):
    """When a date rule next falls (ISO date). When `next_date` is null, says why the rule cannot be used."""

    next_date: str | None
    rule_error: str | None
    next_windows: list[SeasonWindowOut] = Field(default_factory=list)


class CollectionCountOut(PassthroughModel):
    title: str
    section_key: str
    #: False when the library has no collection of that title right now.
    found: bool
    #: Its titles the season would use: in a library, known to TMDB, and not of a left-out genre.
    in_library: int


class SeasonPreviewOut(PassthroughModel):
    """What the editor's summary shows. Every count is of titles in the libraries."""

    #: ISO date; None while the date rule is invalid.
    next_date: str | None
    #: Why the date rule is invalid, worded for the owner.
    rule_error: str | None
    total: int
    #: ``total``'s films and shows. A row fills each library from its own type, so a row of both needs each
    #: half to be enough. None for a type the row builds in no library of.
    movies: int | None
    shows: int | None
    #: The total split by the first of these sources, in this order, to give each title.
    from_tags: int
    from_genre: int
    from_collections: int
    from_picks: int
    #: Tag id -> titles that tag alone gives.
    per_tag: dict[int, int]
    per_collection: list[CollectionCountOut]
    #: Up to 10 titles, the most voted on TMDB first.
    sample: list[str]


class TagOut(PassthroughModel):
    id: int
    name: str
    #: Films on TMDB with the tag, in or out of the libraries. Null when the search counted shows instead.
    movies: int | None = None
    #: Shows on TMDB with the tag, for a ``media=show`` search (the request holds' Shows panel); else null.
    shows: int | None = None


class PlexCollectionOut(PassthroughModel):
    section_key: str
    section_title: str
    title: str
    count: int
    smart: bool
    #: Its library's type, so the editor counts a TV collection in shows.
    media_type: Literal["movie", "show"]


class LibraryTitleOut(PassthroughModel):
    tmdb_id: int
    media_type: Literal["movie", "show"]
    title: str
    year: int | None


@router.get("", response_model=list[SeasonOut])
def list_seasons(request: Request) -> list[dict]:
    """Every season a row can follow, in calendar order: the built-ins and the owner's own."""
    today = context_builder.local_now().date()
    with request.app.state.sessions() as session:
        catalogue = load_catalogue(session)
        stored = {row.slug: row for row in session.scalars(select(SeasonDef))}
        used_by = rows_by_season(session, catalogue)
        unrenamed = unrenamed_builtins(session)
        return [
            season_view(
                catalogue[slug], None if catalogue[slug].builtin else stored[slug], used_by, today, unrenamed=unrenamed
            )
            for slug in seasons_mod.normalise_slugs(list(catalogue), catalogue=catalogue)
        ]


@router.get("/presets", response_model=list[PresetOut])
def list_presets(request: Request) -> list[dict]:
    """The ready-made seasons not added yet."""
    with request.app.state.sessions() as session:
        added = set(session.scalars(select(SeasonDef.preset).where(SeasonDef.preset.is_not(None))))
        language = row_language(session)
    return [_preset_view(preset, language) for preset in PRESETS if preset.key not in added]


@router.post("", status_code=201, response_model=SeasonOut)
async def create_season(body: SeasonIn, request: Request) -> dict:
    """Save a new season. Its slug is made from its name now and never changes (D14)."""
    return await _save_season(request.app.state, "create", body=body)


@router.put("/{slug}", response_model=SeasonOut)
async def update_season(slug: str, body: SeasonIn, request: Request) -> dict:
    """Replace a custom season and atomically record owed visibility work."""
    return await _save_season(request.app.state, "update", slug=slug, body=body)


@router.put("/{slug}/name", response_model=SeasonOut)
def rename_season(slug: str, body: SeasonNameIn, request: Request) -> dict:
    """Give a built-in season a name in the owner's language. Sending its original name and emoji restores it."""
    state = request.app.state
    with state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        rename_builtin_in_session(session, state, slug, body)
        result = season_view_in_session(session, slug)
        session.commit()
        return result


@router.delete("/{slug}", status_code=204)
async def delete_season(slug: str, request: Request) -> Response:
    """Untick a custom season and save its required visibility work in one transaction."""
    await _save_season(request.app.state, "delete", slug=slug)
    return Response(status_code=204)


async def _save_season(state, action: str, *, slug: str | None = None, body=None) -> dict | None:
    from shortlist.server.services.convergence import queue_convergence_in_session

    def save() -> tuple[SeasonMutation, dict | None]:
        with state.sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            mutation = prepare_season_in_session(session, action, slug=slug, body=body)
            row = apply_season_in_session(session, state, mutation)
            if mutation.steps:
                queue_convergence_in_session(session, mutation.steps, domain="seasons")
            session.flush()
            result = season_view_in_session(session, mutation.slug) if row is not None else None
            session.commit()
            return mutation, result

    mutation, result = await asyncio.to_thread(save)
    if mutation.steps:
        jobs.drain_in_background(
            state, f"season '{mutation.slug}' was deleted" if action == "delete" else f"season '{mutation.slug}' moved"
        )
    return result


@router.post("/preview", response_model=SeasonPreviewOut)
async def preview_season(body: SeasonPreviewIn, request: Request) -> dict:
    """Count a draft season's titles in one row's libraries, as a run would, without saving anything.

    Only the row's own media type and libraries count. An invalid date rule still counts, and the editor
    shows the date problem beside the count.
    """
    state = request.app.state
    tmdb = tmdb_or_503(state)
    draft = _draft(body)
    today = context_builder.local_now().date()

    def count() -> tuple[seasons_mod.SeasonPreview, set[MediaType]]:
        plex = plex_reader(state)
        index = library_index(plex, state.sessions, media=body.media, library_keys=body.library_keys)
        kinds = {section_kind(s) for s in row_sections(plex, media=body.media, library_keys=body.library_keys)}
        return seasons_mod.preview(tmdb, plex, draft, index, today=today, workers=_PREVIEW_PAGE_WORKERS), kinds

    result, kinds = await off_loop(count, "season preview")
    return {
        **dataclasses.asdict(result),
        "movies": result.movies if MediaType.MOVIE in kinds else None,
        "shows": result.shows if MediaType.SHOW in kinds else None,
        "next_date": result.next_date.isoformat() if result.next_date else None,
        "per_collection": [dataclasses.asdict(c) for c in result.per_collection],
        "sample": list(result.sample),
    }


@router.post("/next-date", response_model=SeasonDateOut)
def next_date(body: DateRuleIO) -> dict:
    """When a draft date rule next falls, or why it cannot be used.

    Depends on the rule alone, so a failed count (no TMDB key, Plex down) does not stop the date from
    showing. Uses only the server's clock.
    """
    rule = rule_from_body(body)
    try:
        rule.validate()
    except ValueError as e:
        return {"next_date": None, "rule_error": str(e)}
    today = context_builder.local_now().date()
    season = Season(slug="draft", name="Draft", emoji="", rule=rule, description="")
    return {
        "next_date": seasons_mod.next_anchors(season, today, 1)[0].isoformat(),
        "rule_error": None,
        "next_windows": month_windows(season, today),
    }


@router.get("/tmdb-tags", response_model=list[TagOut])
async def tmdb_tags(request: Request, q: SearchText = "", media: Literal["movie", "show"] = "movie") -> list[dict]:
    """TMDB tags whose name matches `q`, each with how many films (or, for `media=show`, shows) carry it.

    Tags are one id space for both, so only the count differs: a tag's film count says little about how
    many shows it would hold.
    """
    query = q.strip()
    if len(query) < MIN_SEARCH_CHARS:
        return []
    tmdb = tmdb_or_503(request.app.state)
    return await off_loop(lambda: tmdb.search_keywords(query, media_type=MediaType(media)), "TMDB tag search")


@router.get("/plex-collections", response_model=list[PlexCollectionOut])
async def plex_collections(request: Request, q: SearchText = "") -> list[dict]:
    """The libraries' collections whose title contains `q` (any case), ordered by title. Collections owned by
    Shortlist are excluded.
    """
    query = q.strip().casefold()
    if len(query) < MIN_SEARCH_CHARS:
        return []
    state = request.app.state
    found = await off_loop(lambda: plex_reader(state).list_collections(), "Plex collection list")
    matches = sorted(
        (c for c in found if query in c.title.casefold()), key=lambda c: (c.title.casefold(), c.section_title)
    )
    return [
        {
            "section_key": c.section_key,
            "section_title": c.section_title,
            "title": c.title,
            "count": c.count,
            "smart": c.smart,
            "media_type": c.media_type.value,
        }
        for c in matches
    ]


@router.get("/library-search", response_model=list[LibraryTitleOut])
async def library_search(request: Request, q: SearchText = "") -> list[dict]:
    """Films and shows in the libraries whose title contains `q`, for picking by hand."""
    query = q.strip()
    if len(query) < MIN_SEARCH_CHARS:
        return []
    state = request.app.state
    titles = await off_loop(lambda: plex_reader(state).search_titles(query, _LIBRARY_SEARCH_LIMIT), "library search")
    return [{"tmdb_id": t.tmdb_id, "media_type": t.media_type.value, "title": t.title, "year": t.year} for t in titles]


def _draft(body: SeasonPreviewIn) -> Season:
    """The engine's view of a draft. Built field by field, never from an unsaved `SeasonDef`, whose int columns
    are None until the database fills its defaults."""
    return Season(
        slug="draft",
        name="Draft",
        emoji="",
        rule=rule_from_body(body.rule),
        description="",
        keywords=tuple(dict.fromkeys(tag.id for tag in body.tags)),
        movie_genres=(body.genre,) if body.genre is not None else (),
        keyword_excluded_genres=tuple(dict.fromkeys(body.excluded_genres)),
        collections=tuple(dict.fromkeys(CollectionRef(c.section_key, c.title) for c in body.collections)),
        picks=tuple(dict.fromkeys((p.tmdb_id, MediaType(p.media_type)) for p in body.picks)),
    )


def _preset_view(preset: Preset, language: str) -> dict:
    season = preset.season
    return {
        "key": preset.key,
        "label": preset.label,
        "note": preset.note,
        "category": preset.category,
        "description": preset.description,
        "preset": preset.key,
        "name": season_name(preset.key, season.name, language),
        "emoji": season.emoji,
        "rule": dataclasses.asdict(season.rule),
        "lead_days": season.lead_days,
        "after_days": season.after_days,
        "tags": [{"id": tag, "name": PRESET_TAG_NAMES[tag]} for tag in season.keywords],
        "genre": season.movie_genres[0] if season.movie_genres else None,
        "excluded_genres": list(season.keyword_excluded_genres),
        "collections": [],
        "picks": [
            {"tmdb_id": pick.tmdb_id, "media_type": "movie", "title": pick.title, "year": pick.year}
            for pick in preset.picks
        ],
    }
