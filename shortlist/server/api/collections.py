"""Collections API: define curated rows — how each is built (per-person | shared), who it's for
(audience), and its recipe (size, media, name). Owner-only."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from queue import Queue
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from loguru import logger
from pydantic import Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse, StreamingResponse

import shortlist.server.services.runs.context_builder as context_builder
from shortlist.engine.clients.http_retry import describe_error, redact
from shortlist.engine.models import (
    COLD_STARTS,
    LANGUAGE_MODES,
    MAX_SEASON_COUNT,
    MIN_SEASON_COUNT,
    SONARR_MONITOR_MODES,
    TitlesFrom,
)
from shortlist.engine.picking.web_guidance import INSTRUCTION_MODES
from shortlist.server.api.offload import off_loop
from shortlist.server.auth import require_owner
from shortlist.server.db.models import (
    DEFAULT_SLUG,
    Collection,
    RowRefresh,
    Run,
    Theme,
    ThemeHistory,
    User,
    iso_utc,
)
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services import jobs, report_service
from shortlist.server.services.audit import actor_of, add_audit, write_audit
from shortlist.server.services.convergence import (
    poster_reset_step,
    queue_convergence_in_session,
    row_rename_step,
    schedule_rebuild_step,
)
from shortlist.server.services.local_effects import apply_local_steps
from shortlist.server.services.people.person_up_next import (
    apply_up_next_in_session,
    prepare_up_next_in_session,
    rotating_person,
)
from shortlist.server.services.rows import collection_reconcile as reconcile
from shortlist.server.services.rows import poster_service, title_clashes, wizard_facts
from shortlist.server.services.rows.changes import (
    POSTER_RESET,
    PRIVACY_SYNC,
    RECONCILE,
    RENAME,
    VISIBILITY,
    PlannedWork,
    RowChange,
    plan_row_changes,
)
from shortlist.server.services.rows.editing import SORTERS, rows_anchored_to, stranded_sections
from shortlist.server.services.rows.models import (
    AUDIENCES,
    BUILDS,
    MEDIA,
    ORDERS,
    PLACEMENTS,
    POSTER_MODES,
    AgentTool,
    CollectionIn,
    PosterIn,
    closed_set_out,
)
from shortlist.server.services.rows.mutations import (
    apply_row_edit,
    create_row_in_session,
    delete_row_and_queue,
    prepare_row_edit,
    save_row_edit,
    set_ai_paused_in_session,
)
from shortlist.server.services.rows.serialize import preview_titles, rows_on_plex, serialize_row
from shortlist.server.services.rows.views import current_name
from shortlist.server.services.themes import theme_rotation, theme_store
from shortlist.server.services.themes.season_catalogue import load_catalogue
from shortlist.server.services.themes.theme_author import PREVIEW_MAX_DETAILS, ThemeAuthorError
from shortlist.server.services.themes.theme_store import PAUSED, THEMES_REMEMBERED
from shortlist.server.services.watching import refresh as watch_refresh
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/collections", tags=["collections"], dependencies=[Depends(require_owner)])


class HubAnchorOut(PassthroughModel):
    """A stored shelf placement for one library."""

    # Defaulted, unlike the other response fields: a stored placement may carry only some keys, and the
    # HubAnchorIn default is what a missing one means.

    anchor: str = ""
    row: str = ""
    before: bool = False
    top: bool = False
    enabled: bool = True


class PosterOut(PassthroughModel):
    """A row's poster settings as the editor reads them. Never includes the image bytes."""

    mode: str = closed_set_out(POSTER_MODES, 'Poster source; "" leaves Plex artwork alone.')
    title: str
    subtitle: str
    style: str
    has_image: bool  # whether the image endpoint has something to serve for this row right now
    image_version: str | None  # changes when the uploaded image does, to defeat a cached picture; else null


class PlanEntryOut(PassthroughModel):
    """One unit of Plex work an edit would cause."""

    kind: str = closed_set_out({RECONCILE, PRIVACY_SYNC, RENAME, POSTER_RESET, VISIBILITY}, "What this step would do.")
    #: The audit scope the real edit would use — why this step is owed.
    reason: str
    #: The collection titles a RECONCILE would remove from Plex. Empty for every other kind, and
    #: empty on a RECONCILE whose Plex walk failed (`preview_incomplete` then says so).
    collections: list[str]
    #: WHOSE copies a RECONCILE would remove; empty means everyone who has the row. Reported rather
    #: than left implicit because it is what an audience shrink turns on, and a preview that names
    #: the right KIND of work against the wrong people is the shape of bug this whole item exists to
    #: prevent.
    only_user_ids: list[int]
    #: WHICH libraries a RECONCILE is limited to (Plex section keys); empty means every library.
    in_sections: list[str]


class SeasonWindowOut(PassthroughModel):
    """One season's run for a row: which season, and the first and last days the row shows it."""

    slug: str
    name: str
    emoji: str
    starts: str  # ISO date, on the server's clock
    ends: str


class SeasonStatusOut(PassthroughModel):
    """Where a seasonal row is in its calendar today, judged on the server's clock."""

    #: The season it shows today, or null between seasons (the row is hidden).
    showing: SeasonWindowOut | None
    #: The next season to start after today, or null when it follows none.
    next: SeasonWindowOut | None


class PreviewTitleOut(PassthroughModel):
    """One title from a row's latest delivery, for the Rows list's poster collage."""

    #: The Plex ratingKey, which `/api/picks/{rating_key}/poster` serves the artwork for.
    rating_key: int
    title: str


class NightFilmOut(PassthroughModel):
    title: str
    year: int | None


class AiInstructionsOut(PassthroughModel):
    """A row's AI web search instructions as the editor reads them."""

    mode: str = closed_set_out(set(INSTRUCTION_MODES), "default, add or own")
    text: str


def _row_field_text(field: str) -> str:
    """The description `CollectionIn` gives this field, so a row reads the same going in and coming out."""
    return CollectionIn.model_fields[field].description or ""


class RowTriggerOut(PassthroughModel):
    event: Literal["finished_film", "finished_episode", "finished_season", "finished_show"]
    genres: list[str]
    genre_rule: Literal["only", "except"] = "only"
    libraries: list[str]
    any_library: bool = False
    in_row: bool = False


class RowRefreshOut(PassthroughModel):
    id: int
    user_id: int | None = Field(description="Null for a shared row.")
    person: str | None
    event: Literal["finished_film", "finished_episode", "finished_season", "finished_show"]
    title: str = Field(description="What was finished. For the owner only: a shared row never says it.")
    year: int | None
    status: Literal["waiting", "running", "done", "unchanged", "skipped"]
    reason: str = Field(description="Why nothing changed, or part of the row did not; blank otherwise.")
    added: int
    removed: int
    changed: int = Field(description="How many titles changed: the larger of added and removed.")
    at: str
    due_at: str | None = Field(description="When a waiting refresh is due to run; null for any other.")
    run_id: int | None = Field(description="The run that did it, or is doing it; null before one starts.")


class RowRefreshesOut(PassthroughModel):
    refreshes: list[RowRefreshOut]


class AgentChangeOut(PassthroughModel):
    text: str
    added_at: str


class CollectionOut(PassthroughModel):
    """A curated row definition."""

    # Response shape of serialize_row (services/rows/serialize.py).

    id: int
    slug: str
    # The DEFAULT row's title is the global template, not its own stale `name` column — see `serialize_row`.
    name: str
    last_delivered_at: str | None  # the row's most recent delivery; None until it has delivered
    on_plex: bool = Field(description="It has a collection on the server. False after it is switched off and on again.")
    #: Up to four titles from the row's most recent delivery, best ranked first. Empty until it has built.
    preview_titles: list[PreviewTitleOut]
    build: str = closed_set_out(BUILDS, "Who the row is built for: one per person, or one shared row.")
    audience: str = closed_set_out(AUDIENCES, "Everyone, or the subset named by audience_user_ids.")
    audience_user_ids: list[int]
    enabled: bool
    schedule: str
    size: int
    media: str = closed_set_out(MEDIA, "Which library types this row builds in.")
    sort_order: int
    name_template: str
    fallback_name: str
    description: str
    sort_title_prefix: str
    min_watchers: int
    request_tag: str
    candidate_sources: list[str]
    watched_pct: float | None
    rewatch: bool
    rewatch_cooldown_days: int
    requests_row: bool
    requests_window_days: int
    requests_tag_pattern: str
    requests_early_refresh: bool
    watchlist_row: bool
    trailer_row: bool
    titles_from: TitlesFrom = Field(description=_row_field_text("titles_from"))
    unstarted_only: bool
    refresh_days: int | None
    idle_hold_days: int | None
    recency: float | None
    recent_count: int | None
    favourite_count: int | None
    older_count: int | None
    max_seeds: int | None
    max_runtime: int | None
    min_year: int | None
    max_year: int | None
    min_rating: float | None
    cold_start: str | None = Field(
        json_schema_extra={"enum": [*sorted(COLD_STARTS), None]},
        description=_row_field_text("cold_start"),
    )
    seed_window: int
    req_min_rating: float | None
    req_min_votes: int | None
    req_min_demand: int | None
    req_min_year: int | None
    req_max_year: int | None
    req_auto_send: bool | None
    req_auto_min_demand: int | None
    req_auto_min_rating: float | None
    req_max_per_row: int | None
    req_radarr_quality_profile_id: int | None
    req_radarr_root_folder: str | None
    req_sonarr_quality_profile_id: int | None
    req_sonarr_root_folder: str | None
    # Required, not defaulted (see `closed_set_out`): every one of these comes from `serialize_row`,
    # and a default would let a handler that stopped sending it INVENT the key instead of failing.
    req_sonarr_monitor: str | None = Field(
        description=_row_field_text("req_sonarr_monitor"),
        json_schema_extra={"enum": [*SONARR_MONITOR_MODES, None]},
    )
    req_season_count: int | None = Field(
        description=_row_field_text("req_season_count"),
        ge=MIN_SEASON_COUNT,
        le=MAX_SEASON_COUNT,
    )
    req_language_mode: str | None = Field(
        description=_row_field_text("req_language_mode"),
        json_schema_extra={"enum": [*LANGUAGE_MODES, None]},
    )
    req_preferred_languages: list[str] | None = Field(description=_row_field_text("req_preferred_languages"))
    req_skip_library_keys: list[str] | None = Field(description=_row_field_text("req_skip_library_keys"))
    req_min_rating_other: float | None = Field(description=_row_field_text("req_min_rating_other"))
    req_auto_user_tag: bool | None = Field(
        description=_row_field_text("req_auto_user_tag"),
    )
    pick_order: str = closed_set_out(ORDERS, "How the delivered collection is ordered.")
    sorted_by: str = closed_set_out(SORTERS, "Who sorts the delivered row: Shortlist or Plex.")
    hide_watched: bool = Field(description=_row_field_text("hide_watched"))
    popular_days: int | None = Field(description=_row_field_text("popular_days"))
    triggers: list[RowTriggerOut] = Field(description=_row_field_text("triggers"))
    trigger_gap_minutes: int | None = Field(description=_row_field_text("trigger_gap_minutes"))
    placement: str = closed_set_out(PLACEMENTS, "Where the owner's own collection appears.")
    placement_friends: str = closed_set_out(PLACEMENTS, "Where each friend's own collection appears.")
    show_days: list[int] = Field(description=_row_field_text("show_days"))
    shown_today: bool = Field(
        description=(
            "Whether this row is on its surfaces today, judged on the server's clock. That is the "
            "clock the midnight schedule and Plex follow, not your browser's."
        )
    )
    seasons: list[str] = Field(description=_row_field_text("seasons"))
    season_lead_days: int = Field(description=_row_field_text("season_lead_days"))
    season_after_days: int = Field(description=_row_field_text("season_after_days"))
    season_status: SeasonStatusOut | None = Field(
        description="Where the row is in its calendar today; null for a row that follows no season."
    )
    hub_anchor: dict[str, HubAnchorOut]  # keyed by Plex section key, so the KEYS vary by library
    library_keys: list[str]
    poster: PosterOut
    ai_instructions: AiInstructionsOut
    theme_id: int | None = Field(description="The theme an AI row follows; null for an ordinary row.")
    theme_name: str | None = Field(description="The fixed theme's name; null for an ordinary row or an Explore row.")
    theme_emoji: str | None = Field(description="The fixed theme's emoji; null when it has none, or for Explore.")
    ai_paused: bool = Field(description="Whether the row's AI is paused: it keeps its theme but spends no tokens.")
    ai_tokens: int = Field(description="Tokens the AI has spent writing this row's themes.")
    theme_mode: Literal["fixed", "explore", "agent"] = Field(
        description="Whether an AI row keeps one theme, explores, or is an AI agent row."
    )
    movie_night: bool = Field(description="A one-off row for a chosen group (POST /api/movie-nights).")
    night_films: list[NightFilmOut] = Field(description="A movie night's fixed films; empty for every other row.")
    ends_at: str | None = Field(description="When a movie night is removed; null on every other row.")
    agent_prompt: str = Field(description=_row_field_text("agent_prompt"))
    agent_scope: Literal["everyone", "person"] = Field(description=_row_field_text("agent_scope"))
    agent_tools: list[AgentTool] = Field(description=_row_field_text("agent_tools"))
    agent_max_steps: int = Field(description=_row_field_text("agent_max_steps"))
    agent_max_tokens: int = Field(description=_row_field_text("agent_max_tokens"))
    agent_max_searches: int = Field(description=_row_field_text("agent_max_searches"))
    agent_history: int = Field(description=_row_field_text("agent_history"))
    agent_ask_missing: bool = Field(description=_row_field_text("agent_ask_missing"))
    agent_changes: list[AgentChangeOut] = Field(
        description="What the owner asked an AI agent row to do differently since, oldest first."
    )
    explore_brief: str = Field(description="What Explore is asked to look for; blank lets the AI choose.")
    theme_days: int | None = Field(description="Days a theme lasts in Explore; null is 7.")
    min_titles: int | None = Field(
        description="Fewest titles an Explore or Titles to ask for row shows with; null is off."
    )
    refresh_share: float | None = Field(description="Share of picks swapped on a refresh night; null keeps two thirds.")
    repeat_cooldown_days: int | None = Field(description="No repeats within this many days; null is off.")
    avoid_rows: list[str] | None = Field(description="Slugs of rows whose titles this row keeps out; null is none.")
    # The three keys below exist ONLY on a dry-run PATCH, where the row comes back unchanged and the
    # preview rides alongside it. Optional-with-None is a deliberate exception to `closed_set_out`'s
    # "declare responses required so a dropped field fails loudly": these are genuinely absent on a
    # live edit, and making them required would force every real save to invent them.
    #: True on a preview. Absent on a live edit, which HAS written by the time it answers.
    dry_run: bool | None = None
    #: What this edit would owe Plex, in the order it would happen. Empty means it owes Plex nothing.
    plan: list[PlanEntryOut] | None = None
    #: Why this preview may UNDER-report, in plain English, or null when it is complete.
    #:
    #: The third state, and the reason it is a field rather than an inference. With Plex unreadable a preview
    #: plans no library removal, so "this edit is harmless" and "I could not find out" would arrive as the
    #: same empty plan. Nothing can be read back off `plan` to tell them apart, so it is said here.
    preview_incomplete: str | None = None


class RowDeletePreviewOut(PassthroughModel):
    """What `DELETE /collections/{id}?dry_run=true` would do. Nothing is written."""

    dry_run: bool
    #: Collection titles that would be removed from Plex, for everyone who has this row.
    collections: list[str]
    #: Slugs of OTHER rows that would lose their shelf placement because it is positioned relative to
    #: this one. `delete_row_in_session` clears these; nothing warned about it before the fact.
    anchors_cleared: list[str]
    #: Whether every account's share filter would be recomputed (this row's label stops being
    #: declared shared, so the exclude has to come out of all of them).
    privacy_sync: bool
    #: Whether this row's cron schedule would stop firing.
    schedule_cleared: bool
    #: Why this preview may under-report, in plain English, or null when it is complete.
    preview_incomplete: str | None
    message: str


class CleanupOut(PassthroughModel):
    """What `POST /collections/{id}/cleanup` removed (or would remove, on a dry run)."""

    removed: list[str]
    dry_run: bool
    message: str


class PosterUploadOut(PassthroughModel):
    ok: bool
    mode: str


def _require_collection(session, collection_id: int) -> Collection:
    collection = session.get(Collection, collection_id)
    if collection is None:
        raise HTTPException(status_code=404, detail="collection not found")
    return collection


async def _take_writer_lock(state) -> asyncio.Lock | None:
    """The one-writer lock the job worker and every run take, or None while one of them keeps it.

    Every route here that writes to Plex itself holds it. A RUN holds it for many minutes, so that is not
    waited for; a writer JOB takes seconds, so that is.
    """
    if state.run_service.is_running():
        return None
    writer = jobs.plex_writer_lock()
    try:
        await asyncio.wait_for(writer.acquire(), timeout=jobs.WRITER_LOCK_WAIT_S)
    except TimeoutError:
        return None
    return writer


def _moves_libraries(collection: Collection, body: CollectionIn, sent: set[str]) -> bool:
    """Whether this PATCH changes where the row builds. The editor re-sends both fields on every save."""
    media = body.media if "media" in sent else collection.media
    old_keys = sorted(str(k) for k in collection.library_keys or [])
    keys = sorted(str(k) for k in body.library_keys) if "library_keys" in sent else old_keys
    return (media, keys) != (collection.media, old_keys)


def _library_sections(state) -> list | None:
    """The server's libraries, or None when Plex can't be read. Blocks: call it off the event loop."""
    try:
        return state.run_service.build_context(dry_run=True, plex_only=True).plex.sections()
    except Exception as e:
        logger.warning("could not read libraries to narrow row scope ({})", type(e).__name__)
        return None


@router.get("", response_model=list[CollectionOut])
def list_collections(request: Request) -> list[dict]:
    with request.app.state.sessions() as session:
        collections = session.query(Collection).order_by(Collection.sort_order, Collection.id).all()
        # ONE clock read for the whole response, the same rule `_build_rows` follows: served a
        # millisecond either side of midnight, two rows in one list would otherwise report different
        # days.
        now = context_builder.local_now()
        catalogue = load_catalogue(session)
        previews = preview_titles(session, [c.slug for c in collections])
        delivered = report_service.last_delivered(session, [c.slug for c in collections])
        on_plex = rows_on_plex(session, [c.slug for c in collections])
        return [
            serialize_row(session, c, now, catalogue=catalogue, previews=previews, delivered=delivered, on_plex=on_plex)
            for c in collections
        ]


class WizardSeasonOut(PassthroughModel):
    """The season the Seasonal row is showing now, or the next one it will show."""

    name: str
    emoji: str
    starts: date = Field(description="The first day the row shows for it, on the server's calendar.")
    day: date = Field(description="The season's own day.")


class WizardFactsOut(PassthroughModel):
    """What "Choose your rows" knows about this server. Null means it could not be told."""

    people: int = Field(description="How many people get rows: switched on, on the server, not paused.")
    home_people: int = Field(description="How many of those are in your Plex Home, you included.")
    films: int | None = Field(description="Films in your libraries. Null until the libraries have been read.")
    shows: int | None = Field(description="Shows in your libraries. Null until the libraries have been read.")
    watched_by_two: int | None = Field(description="Titles two or more of those people watched in the last 30 days.")
    watched_by_three: int | None = Field(description="The same for three or more people.")
    watchlists: int | None = Field(
        description="How many of those people have a title on their Watchlist. Null if no Watchlist was ever read."
    )
    next_season: WizardSeasonOut | None
    ai: bool = Field(description="An AI row for everyone can be made on a schedule.")


@router.get("/wizard-facts", response_model=WizardFactsOut)
def get_wizard_facts(request: Request) -> dict:
    """The facts "Choose your rows" suggests rows from. Writes nothing."""
    return wizard_facts.read_wizard_facts(request.app.state)


@router.post("", status_code=201, response_model=CollectionOut)
async def create_collection(body: CollectionIn, request: Request) -> dict:
    # `CollectionIn` is the body model for PATCH as well, which is where `dry_run` belongs — but that
    # makes it part of the POST schema too, and creation has nothing to preview. Silently ignoring it
    # would mean `POST {"dry_run": true}` answers 201 having created the row: a documented preview
    # flag that writes, which is the exact shape plex-safety rule 8 exists to prevent.

    def create() -> dict:
        with request.app.state.sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # the name checks and the insert are one write
            collection = create_row_in_session(session, request.app.state.secrets, body)
            catalogue = load_catalogue(session)
            session.commit()
            return serialize_row(session, collection, catalogue=catalogue)

    result = await asyncio.to_thread(create)
    apply_local_steps(request.app.state, [schedule_rebuild_step()])
    return result


@router.patch("/{collection_id}", response_model=CollectionOut)
async def update_collection(
    collection_id: int, body: CollectionIn, request: Request, auth: Annotated[dict, Depends(require_owner)]
) -> dict:
    """Edit a row. Validates the change, applies it, then queues and runs the Plex work it needs."""
    # The table of what an edit owes Plex lives in services/rows/changes.py.
    # Only touch fields the request actually sent, so a partial PATCH (e.g. an enable toggle) never
    # resets the columns it omitted back to CollectionIn's defaults.
    sent = body.model_fields_set
    state = request.app.state
    # A library narrowing needs Plex's current section list. Read it before the
    # database transaction; the mutation service only consumes this bounded
    # snapshot and never performs network I/O while local writes are pending.
    # Unreadable libraries still save: nothing is removed on a guess.
    section_snapshot = None
    reads_libraries = False
    if not body.dry_run:
        with state.sessions() as session:
            reads_libraries = _moves_libraries(_require_collection(session, collection_id), body, sent)
    if reads_libraries:
        section_snapshot = await run_in_threadpool(_library_sections, state)

    def edit() -> tuple[dict, list[dict], bool, str, RowChange | None]:
        """The checks and, unless this is a preview, the writes: ``(row, steps, queued, slug, preview)``.

        ``preview`` is the change a dry run would make, and None for a save.
        """
        with state.sessions() as session:
            values = {field: getattr(body, field) for field in sent}
            if body.dry_run:
                row_edit = prepare_row_edit(session, state.secrets, collection_id, values)
                applied = apply_row_edit(session, state.secrets, row_edit, apply=False, actor=actor_of(auth, request))
                row = serialize_row(session, row_edit.collection, catalogue=load_catalogue(session))
                return row, [], False, "", applied.change
            collection, steps, queued_effects = save_row_edit(
                session,
                state.secrets,
                collection_id,
                values,
                actor=actor_of(auth, request),
                library_sections=section_snapshot,
            )
            updated_slug = collection.slug
            result = serialize_row(session, collection, catalogue=load_catalogue(session))
            session.commit()
            return result, steps, queued_effects, updated_slug, None

    if body.dry_run:
        preview_row, _steps, _queued, _slug, preview_change = await asyncio.to_thread(edit)
    else:
        result, steps, queued_effects, updated_slug, _preview = await asyncio.to_thread(edit)

    if body.dry_run:
        warnings: list[str] = []

        def preview_stranded() -> set[str]:
            stranded = stranded_sections(
                _library_sections(state),
                old_media=preview_change.media_before,
                old_keys=list(preview_change.libraries_before),
                new_media=preview_change.media_after,
                new_keys=list(preview_change.libraries_after),
            )
            if stranded is None:
                warnings.append(
                    "Plex could not be reached, so which libraries this row would leave is unknown. "
                    "It may remove collections this preview does not list. Check the connection and preview again."
                )
                return set()
            return stranded

        plan = await run_in_threadpool(plan_row_changes, preview_change, preview_stranded)
        return {
            **preview_row,
            "dry_run": True,
            "plan": await _plan_view(state, plan, preview_change, warnings=warnings),
            "preview_incomplete": " ".join(warnings) or None,
        }

    apply_local_steps(state, steps)
    if queued_effects:
        await jobs.drain_briefly(state, f"row '{updated_slug}' was edited")
    return result


async def _plan_view(state, plan: list[PlannedWork], change: RowChange, *, warnings: list[str]) -> list[dict]:
    """`PlannedWork` rendered as the would-be diff, resolving the removals against Plex.

    A reconcile is the only kind that DELETES, so it is the only one that pays for a real read — the
    same walk, at the same cost, that `POST /{id}/cleanup?dry_run=true` already makes. The other
    kinds are declarative and need no read, which is why an edit that owes Plex nothing destructive
    previews for free.

    A failed walk appends to ``warnings`` rather than raising: the rest of the plan is still worth
    showing, but the entry's empty ``collections`` must not read as "this would remove nothing".

    Titles are resolved against the row's CURRENT template, because that is what the collections on
    Plex are wearing at the moment the operator is looking at them. The live job resolves the same
    question after the edit has committed, so an edit that renames AND narrows in one save previews
    the old titles and removes the new ones. Both find the same collections — `reconcile_row_removal`
    matches on rendered titles UNIONED with the delivery ledger's recorded ones — but the strings
    shown here are the ones on the server today, which is the pair a person can actually check.
    """
    view: list[dict] = []
    for work in plan:
        entry = {
            "kind": work.kind,
            "reason": work.scope,
            "collections": [],
            "only_user_ids": list(work.only_user_ids or ()),
            "in_sections": list(work.in_sections or ()),
        }
        if work.kind != RECONCILE:
            view.append(entry)
            continue
        removed, error = await reconcile.preview_row_removal(
            state,
            slug=change.slug,
            build=change.build_before,  # the collections at stake are the OLD build's
            only_user_ids=set(work.only_user_ids) if work.only_user_ids is not None else None,
            in_sections=set(work.in_sections) if work.in_sections is not None else None,
        )
        if error:
            warnings.append(
                f"Plex could not be read all the way through, so this list may be incomplete ({error}). "
                "Check the connection and preview again."
            )
        view.append({**entry, "collections": removed})
    return view


# `response_model=None` because the return annotation is a union: FastAPI would otherwise try to
# build a body model from it, which a 204 route may not have. The preview's shape is documented via
# `responses` instead, so the SPA's generated types still know about it.
@router.delete(
    "/{collection_id}",
    status_code=204,
    response_model=None,
    responses={200: {"model": RowDeletePreviewOut, "description": "A dry-run preview; nothing was deleted."}},
)
async def delete_collection(
    collection_id: int, request: Request, dry_run: bool = False, only_if_off: bool = False
) -> Response | None:
    """Delete a row. With `dry_run=true`, report what deleting it would do and write nothing.

    A preview answers 200 with the preview body instead of the delete's 204. `POST
    /{id}/cleanup?dry_run=true` previews the Plex side. This preview shows the local side, including that
    deleting a row removes the shelf placement of every other row positioned relative to it, which can
    change where other people's rows appear.

    With `only_if_off=true`, a row that is switched on is left alone and the answer is 409.
    """
    # dry_run is a query parameter because DELETE bodies are awkward through fetch and FastAPI.
    state = request.app.state
    with state.sessions() as session:
        collection = _require_collection(session, collection_id)
        # The default row is deletable like any other: rows are user-created,
        # `EngineConfig.rows_defined` means an empty list is "everything is off" rather than
        # "resurrect the default", and an un-deletable item with no visible reason is its own bug
        # report. Disabling it is still the reversible option; this is the permanent one.
        slug, build = collection.slug, collection.build
        # Captured while the row still exists and carried in the job payload: after the DB row is gone
        # there is nothing left to resolve the title its collections were built under, so a retry
        # (Plex down at this moment, container killed mid-write) would have nothing to address.
        template = title_clashes.row_template(session, slug, state.secrets)
        if dry_run:
            # The same walk `delete_row_in_session` does, minus the write — one shared predicate, so the
            # warning and the delete that carries it out cannot disagree.
            anchors = rows_anchored_to(session, slug)
            has_schedule = bool((collection.schedule or "").strip())
            # Resolved, not read off the column: the DEFAULT row's `name` is stale seed data and its
            # real title is the global template — `serialize_row` substitutes it for exactly this
            # reason, so naming the raw column here would preview a title the UI shows nowhere.
            name = template if slug == DEFAULT_SLUG else collection.name

    if dry_run:
        removed, error = await reconcile.preview_row_removal(state, slug=slug, build=build, template=template)
        # Built through the model rather than as a bare dict: a hand-written `JSONResponse` is not
        # validated by FastAPI, so a renamed key or an inverted flag would ship silently while
        # `RowDeletePreviewOut` went on describing the old shape in the schema the SPA generates from.
        return JSONResponse(
            RowDeletePreviewOut(
                dry_run=True,
                collections=removed,
                anchors_cleared=anchors,
                privacy_sync=build == "shared",
                schedule_cleared=has_schedule,
                preview_incomplete=(
                    f"Plex could not be read all the way through, so this list may be incomplete ({error}). "
                    "Check the connection and preview again."
                    if error
                    else None
                ),
                message=f"Would remove {len(removed)} collection(s) from Plex for “{name}”.",
            ).model_dump()
        )

    deleted, steps = await asyncio.to_thread(
        delete_row_and_queue, state, collection_id, template=template, only_if_off=only_if_off
    )
    apply_local_steps(state, steps)
    if deleted.anchors_cleared:
        logger.info(
            "row '{}' was deleted — {} row(s) positioned relative to it now follow the library default instead: {}",
            slug,
            len(deleted.anchors_cleared),
            ", ".join(deleted.anchors_cleared),
        )
    # Drained in the BACKGROUND, not awaited. The row is gone from the DB the moment this returns,
    # which is what the page is waiting to hear — while the Plex side is a per-user walk over every
    # library, and for a shared row a privacy pass across every account on the server. Awaiting that
    # held the request open for the length of both and left the UI sitting on a spinner.
    #
    # Nothing is lost by not waiting: the jobs are committed rows, the worker retries them with
    # backoff, and they are visible in the header's activity popover and on the Jobs page while they
    # run. A restart mid-drain re-queues them.
    jobs.drain_in_background(state, f"row '{slug}' was deleted")


class RenameRequest(StrictRequestModel):
    name_template: str = ""
    # The title this row rendered as BEFORE the rename. It is the only thing that tells this row's
    # collection apart from the person's other rows (they all share one label), so without it the
    # reconcile skips the user rather than renaming whatever it finds.
    old_template: str = ""
    #: Preview only — report what would be renamed and write nothing (plex-safety rule 8).
    dry_run: bool = False


def _save_rename(session, secrets, collection: Collection, body: RenameRequest) -> str:
    """Check and save a name sent to /rename, and return the template the row's collections should wear.

    The caller commits, except for the default row's title, which `SettingsStore.set` commits here. A name in the
    body is saved here for standalone use without the dialog's PATCH, which has already saved the same one. A
    dry run only previews it.
    """
    is_default = collection.slug == DEFAULT_SLUG
    new_template = body.name_template.strip()
    if not new_template:
        title = current_name(collection, SettingsStore(session).get("row.name_template"))
        return title or collection.name_template or collection.name
    # /rename retitles the collections on Plex and works without a PATCH first, so it runs the same checks as
    # one, BEFORE either write: a refusal renames nothing here or on Plex.
    try:
        prepare_row_edit(session, secrets, collection.id, {"name" if is_default else "name_template": new_template})
    except ValidationError as e:
        raise RequestValidationError(e.errors()) from None
    if not body.dry_run:
        store = SettingsStore(session)
        old = current_name(collection, str(store.get("row.name_template") or ""))
        poster_service.follow_name(collection, old, new_template)
        # The DEFAULT row's title IS the global setting, and its own column must stay empty, as in PATCH.
        if is_default:
            store.set("row.name_template", new_template)
        else:
            collection.name_template = new_template
    return new_template


@router.post("/{collection_id}/rename")
async def rename_collection_stream(
    collection_id: int, body: RenameRequest, request: Request, auth: Annotated[dict, Depends(require_owner)]
) -> StreamingResponse:
    """Rename this row's collections on Plex, streaming SSE events as each user's collection is
    renamed. Returns a text/event-stream: one 'rename' event per user, then a 'done' event. While Shortlist is
    busy changing Plex the rename is queued, and the stream is one event with `queued` set and the reason in `error`."""
    # While a run or a writer job is changing Plex, the rename is queued to follow it instead. The message goes
    # in `error`, which API clients already read, and `queued` tells it apart from a failure.
    state = request.app.state
    writer = None
    queued = False
    # A preview, and anything in safe mode, writes nothing to Plex.
    if not (body.dry_run or force_dry_run()):
        writer = await _take_writer_lock(state)
        queued = writer is None

    def save() -> tuple[str, str, str]:
        with state.sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # the title checks and the write are one
            collection = _require_collection(session, collection_id)
            slug = collection.slug
            build = collection.build
            new_template = _save_rename(session, state.secrets, collection, body)
            if queued:
                step = row_rename_step(
                    slug,
                    build=build,
                    new_template=new_template,
                    old_template=body.old_template.strip(),
                    scope="collection.rename",
                )
                queue_convergence_in_session(session, [step], domain="rows", effect_key=f"row-{collection_id}-rename")
            session.commit()
            return slug, build, new_template

    try:
        slug, build, new_template = await asyncio.to_thread(save)
    except BaseException:
        if writer is not None:
            writer.release()
        raise

    if queued:
        jobs.drain_in_background(state, f"row '{slug}' was renamed")
        busy = (
            "The new name is saved. Shortlist is busy changing Plex, so the rename is queued and runs when "
            "that work finishes."
        )
        return _event_stream(iter([f"data: {json.dumps({'error': busy, 'queued': True})}\n\n"]))

    old_template = body.old_template.strip() or None
    q: Queue = Queue()
    actor = actor_of(auth, request)
    loop = asyncio.get_running_loop()

    def _run():
        renames: list[dict] = []
        failures: list[str] = []
        error: str | None = None
        # Floor of safe mode: if the iterator never reaches its done event, assume the preview was forced.
        effective_dry_run = force_dry_run()
        try:
            for event in reconcile.reconcile_row_rename_iter(
                state,
                slug=slug,
                new_template=new_template,
                old_template=old_template,
                # A shared row is ONE collection under a different label; walking the per-user labels
                # found nothing and reported success.
                build=build,
                dry_run=body.dry_run,
            ):
                if event.get("error"):
                    failures.append(f"{event.get('user', '?')}: {event['error']}")
                elif event.get("done"):
                    effective_dry_run = bool(event.get("dry_run", effective_dry_run))
                else:
                    renames.append(event)
                q.put(event)
        except Exception as e:
            # Redacted: this catches anything the generator raises BEFORE its own per-collection
            # handler — a `plex.sections()` failure carrying a tokened URL — and it goes straight to
            # the browser (rule 9).
            error = describe_error(e)
            q.put({"error": error})
        finally:
            # Rule 10: the stream does real editTitle writes, so it leaves the same audit row as
            # `run_row_rename_from_plex`. Before the sentinel, so the audit exists once the stream ends.
            try:
                write_audit(
                    state,
                    "collection.rename",
                    "info",
                    slug=slug,
                    renames=renames,
                    new_template=new_template,
                    dry_run=effective_dry_run,
                    error=error or ("; ".join(failures) or None),
                    actor=actor,
                )
            except Exception as audit_error:
                logger.warning("rename audit not written: {}", redact(str(audit_error)))
            # Held until the last write, however early the browser disconnects.
            if writer is not None:
                loop.call_soon_threadsafe(writer.release)
            q.put(None)  # sentinel

    loop.run_in_executor(None, _run)

    async def generate():
        while True:
            # `Queue.get` is a BLOCKING stdlib call. A plain call with a
            # 0.1s timeout would freeze the event loop for that long on every empty tick — and a
            # rename walks every user over plex.tv, so the loop (SSE, other requests, the Docker
            # HEALTHCHECK) was unavailable roughly two thirds of the time. The wait belongs on a
            # worker thread. `_run`'s `finally` always puts the sentinel, so this can't hang.
            event = await loop.run_in_executor(None, q.get)
            if event is None:
                break
            yield f"data: {json.dumps(event)}\n\n"

    return _event_stream(generate())


def _event_stream(events) -> StreamingResponse:
    return StreamingResponse(
        events, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


class CleanupRequest(StrictRequestModel):
    dry_run: bool = False  # preview which collections would be removed (rule 8)


@router.post("/{collection_id}/cleanup", response_model=CleanupOut)
async def cleanup_collection(collection_id: int, body: CleanupRequest, request: Request) -> dict:
    """Remove this row's collections from Plex for everyone who has it, without waiting for a run.

    Removal only: it never creates or promotes, so it cannot expose a row. A per-person row's collection for
    each person is found by the ratingKey Shortlist recorded when it delivered it, by the title the row renders
    for them, and by the title the last run used. A shared row is found by its own label. `dry_run` previews
    the plan.
    """
    if force_dry_run():
        body.dry_run = True  # safe mode: report a preview, and take no writer lock for it
    state = request.app.state
    with state.sessions() as session:
        collection = _require_collection(session, collection_id)
        slug, build, name = collection.slug, collection.build, collection.name

    # Without the lock, a cleanup overlapping a run that delivers this row could forget the ledger key the run
    # had just written, leaving that row's plays uncredited until a later delivery found it by label again.
    # A preview writes nothing and never takes it.
    writer = None if body.dry_run else await _take_writer_lock(state)
    if writer is None and not body.dry_run:
        raise HTTPException(
            status_code=409,
            detail="A run is updating Plex right now, so nothing was removed. Try again once it finishes."
            if state.run_service.is_running()
            else "Shortlist is busy making other changes on Plex, so nothing was removed. Try again in a minute.",
        )
    try:
        removed, error = await reconcile.run_reconcile(
            state, slug=slug, build=build, dry_run=body.dry_run, scope="collection.cleanup"
        )
    finally:
        if writer is not None:
            writer.release()
    if error:
        raise HTTPException(status_code=502, detail=f"Cleanup failed part-way; removed {len(removed)} before: {error}")
    verb = "Would remove" if body.dry_run else "Removed"
    return {
        "removed": removed,
        "dry_run": body.dry_run,
        "message": f"{verb} {len(removed)} collection(s) for “{name}”.",
    }


class AiPauseRequest(StrictRequestModel):
    paused: bool


@router.post("/{collection_id}/ai-pause", response_model=CollectionOut)
def pause_ai(
    collection_id: int, body: AiPauseRequest, request: Request, auth: Annotated[dict, Depends(require_owner)]
) -> dict:
    """Pause or resume an AI row's AI. A paused row keeps its theme and keeps building from it; it just never
    spends tokens writing or refining one (409 from the theme endpoints until resumed)."""
    with request.app.state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        collection = _require_collection(session, collection_id)
        set_ai_paused_in_session(session, collection, body.paused, actor=actor_of(auth, request))
        session.commit()
        return serialize_row(session, collection, catalogue=load_catalogue(session))


class ThemeRefOut(PassthroughModel):
    """A theme as one person's rotation holds it: which one, and when it was started or queued."""

    theme_id: int | None = Field(description="The stored theme; null once it has been deleted.")
    name: str
    emoji: str | None
    started_at: str


class RotationTargetOut(PassthroughModel):
    user_id: int
    name: str
    muted: bool = Field(description="They muted this row, so no new theme is written for them.")
    current: ThemeRefOut | None
    next: ThemeRefOut | None = Field(description="The theme queued to start when the current one ends.")
    started_at: str | None = Field(description="When the current theme started.")
    next_due_at: str | None = Field(description="When the current theme ends and the next one starts.")
    history: list[ThemeRefOut] = Field(description="Their earlier themes on this row, newest first.")


class ThemeRotationOut(PassthroughModel):
    mode: Literal["fixed", "explore", "agent"]
    days: int = Field(description="How many days a theme lasts.")
    targets: list[RotationTargetOut]


class UpNextRequest(StrictRequestModel):
    user_id: int
    theme_id: int


class RegenerateRequest(StrictRequestModel):
    user_id: int


def _ai_row(session, collection_id: int) -> Collection:
    """The row, or 404 when it is not an AI row: only those have a theme to rotate."""
    collection = _require_collection(session, collection_id)
    if collection.theme_id is None:
        raise HTTPException(status_code=404, detail="That row isn't an AI row.")
    return collection


def _theme_ref(row, themes: dict[int, Theme]) -> dict:
    theme = themes.get(row.theme_id) if row.theme_id is not None else None
    return {
        "theme_id": row.theme_id,
        "name": theme.name if theme is not None else row.theme_name,
        "emoji": theme.emoji if theme is not None else None,
        "started_at": iso_utc(row.started_at),
    }


def _shown_history(session, collection_id: int, user_ids: list[int]) -> dict[int, list]:
    """Each person's newest history entries of every state, newest first: all the rotation view shows.

    One query, cut in SQL: history grows by a row per person per theme period.
    """
    newest_first = (ThemeHistory.started_at.desc(), ThemeHistory.id.desc())
    ranked = (
        select(
            ThemeHistory.id,
            func.row_number()
            .over(partition_by=(ThemeHistory.user_id, ThemeHistory.state), order_by=newest_first)
            .label("age"),
        )
        .where(ThemeHistory.collection_id == collection_id, ThemeHistory.user_id.in_(user_ids))
        .subquery()
    )
    query = (
        select(ThemeHistory)
        .join(ranked, ranked.c.id == ThemeHistory.id)
        .where(ranked.c.age <= THEMES_REMEMBERED)
        .order_by(*newest_first)
    )
    by_person: dict[int, list] = {}
    for row in session.scalars(query):
        by_person.setdefault(row.user_id, []).append(row)
    return by_person


@router.get("/{collection_id}/theme-rotation", response_model=ThemeRotationOut)
def get_theme_rotation(collection_id: int, request: Request) -> dict:
    """Where each person's Explore rotation stands: their current theme, the one queued next, and what came before."""
    with request.app.state.sessions() as session:
        collection = _ai_row(session, collection_id)
        days = collection.theme_days or theme_rotation.DEFAULT_THEME_DAYS
        people = theme_rotation.audience_users(session, collection)
        muted = theme_rotation.muted_user_ids(session, collection)
        rows_by_person = _shown_history(session, collection.id, [person.id for person in people])
        theme_ids = {row.theme_id for rows in rows_by_person.values() for row in rows if row.theme_id}
        # Not the whole Theme: each carries its full list of picks.
        themes = {
            theme.id: theme
            for theme in session.execute(select(Theme.id, Theme.name, Theme.emoji).where(Theme.id.in_(theme_ids)))
        }
        targets = []
        for person in people:
            rows = rows_by_person.get(person.id, [])
            current = next((r for r in rows if r.state == "current"), None)
            upcoming = next((r for r in rows if r.state == "next"), None)
            targets.append(
                {
                    "user_id": person.id,
                    "name": person.display_name,
                    "muted": person.id in muted,
                    "current": None if current is None else _theme_ref(current, themes),
                    "next": None if upcoming is None else _theme_ref(upcoming, themes),
                    "started_at": None if current is None else iso_utc(current.started_at),
                    "next_due_at": None if current is None else iso_utc(current.started_at + timedelta(days=days)),
                    "history": [_theme_ref(r, themes) for r in rows if r.state == "past"],
                }
            )
        return {"mode": collection.theme_mode or "fixed", "days": days, "targets": targets}


@router.put("/{collection_id}/up-next", response_model=ThemeRefOut)
async def set_up_next(
    collection_id: int, body: UpNextRequest, request: Request, auth: Annotated[dict, Depends(require_owner)]
) -> dict:
    """Point a person's "Up next" at a saved theme, replacing any theme already queued. Changes no Plex state."""
    state = request.app.state

    def write() -> dict:
        # Under the person's rotation lock: a nightly pass may be mid-write for the same person.
        with theme_rotation.target_lock(collection_id, body.user_id), state.sessions() as session:
            try:
                selection = prepare_up_next_in_session(
                    session, collection_id, body.user_id, body.theme_id, secrets=state.secrets
                )
                queued = apply_up_next_in_session(session, selection)
            except LookupError as error:
                raise HTTPException(status_code=404, detail=str(error)) from None
            except (theme_store.TitleClash, ValueError) as error:
                raise HTTPException(status_code=422, detail=str(error)) from None
            collection, person, theme = selection.collection, selection.person, selection.theme
            add_audit(
                session,
                "collection.up_next",
                "info",
                slug=collection.slug,
                user=person.slug,
                theme=theme.slug,
                actor=actor_of(auth, request),
            )
            session.commit()
            return _theme_ref(queued, {theme.id: theme})

    return await off_loop(write, "up-next")


@router.post("/{collection_id}/up-next/regenerate", response_model=ThemeRefOut)
async def regenerate_up_next(collection_id: int, body: RegenerateRequest, request: Request) -> dict:
    """Write a new "Up next" theme for one person now, with one AI call, replacing any theme queued.

    409 while the row's AI is paused, 422 without an AI provider or when the row isn't set to Explore.
    """
    state = request.app.state
    with state.sessions() as session:
        collection = _ai_row(session, collection_id)
        if collection.theme_mode != "explore":
            raise HTTPException(status_code=422, detail="Turn on Explore for this row first.")
        if collection.ai_paused:
            raise HTTPException(status_code=409, detail=PAUSED)
        # Before the AI call, so a person who cannot be given a theme costs nothing.
        try:
            rotating_person(session, collection, body.user_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from None
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None

    def write() -> dict:
        tools = theme_rotation.authoring_tools(state, owner=True)
        if tools.unavailable:
            raise HTTPException(status_code=tools.status, detail=tools.unavailable)
        spent: list[int] = []

        def profile_for(session, user_id: int):
            # Translated here so only the history read is reported this way: any other error reaches off_loop,
            # which logs it.
            try:
                return state.run_service.profile_with_history(session, user_id)
            except (KeyError, IndexError):
                raise  # a bug, not a missing person
            except LookupError:
                raise HTTPException(status_code=422, detail="That person is no longer on the server.") from None
            except RuntimeError as error:
                logger.warning("could not read watch history for a theme ({})", type(error).__name__)
                raise HTTPException(
                    status_code=502, detail="Shortlist couldn't read their watch history. Check the Plex connection."
                ) from None

        try:
            with theme_rotation.target_lock(collection_id, body.user_id), state.sessions() as session:
                collection = session.get(Collection, collection_id)
                try:
                    theme = theme_rotation.author_for_person(
                        session,
                        sessions=state.sessions,
                        secrets=state.secrets,
                        collection=collection,
                        user_id=body.user_id,
                        author=theme_rotation.author_theme,
                        tools=tools,
                        profile_for=profile_for,
                        spent=spent,
                        max_details=PREVIEW_MAX_DETAILS,
                    )
                except ThemeAuthorError as e:
                    raise HTTPException(status_code=422, detail=str(e)) from None
                except theme_store.RowPaused:
                    raise HTTPException(status_code=409, detail=PAUSED) from None
                except theme_store.TitleClash as e:
                    raise HTTPException(status_code=422, detail=str(e)) from None
                queued = theme_rotation.queue_next(
                    session, collection, body.user_id, theme, datetime.now(UTC), checked=True
                )
                session.commit()
                return _theme_ref(queued, {theme.id: theme})
        except Exception:
            # The AI call ran, so its cost stands even though the save rolled back.
            if spent:
                with state.sessions() as session:
                    row = session.get(Collection, collection_id)
                    if row is not None:
                        theme_store.add_row_tokens(session, row, sum(spent))
                        session.commit()
            raise

    return await off_loop(write, "theme authoring")


@router.post("/{collection_id}/poster/upload", response_model=PosterUploadOut)
async def upload_poster_image(
    collection_id: int,
    request: Request,
    file: Annotated[UploadFile, File()],
    auth: Annotated[dict, Depends(require_owner)],
) -> dict:
    """Store an uploaded poster image for a row and switch the row to upload mode.

    The image is downscaled to poster size and saved as JPEG. Any text the person typed for a generated
    poster is kept.
    """
    # `body_limit` has already refused a body far over this. Just over it, this saves reading the upload into
    # memory; the size check on the bytes is the guard. The 4 KB allowance is the multipart envelope (boundaries
    # and part headers), which Content-Length counts and the image bytes do not.
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > poster_service.MAX_UPLOAD_BYTES + 4096:
        raise HTTPException(status_code=413, detail="The image is over 8 MB. Use a smaller one.")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=422, detail="no file was uploaded")
    if len(raw) > poster_service.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The image is over 8 MB. Use a smaller one.")
    try:
        image, content_type = await run_in_threadpool(poster_service.normalize_upload, raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    def store() -> None:
        with request.app.state.sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # `poster` is read, changed and written back
            collection = _require_collection(session, collection_id)
            poster_service.store_upload(session, collection_id, image, content_type)
            cfg = dict(collection.poster or {})
            cfg["mode"] = "upload"
            collection.poster = cfg
            add_audit(
                session,
                "collection.poster",
                "info",
                slug=collection.slug,
                mode="upload",
                actor=actor_of(auth, request),
            )
            session.commit()

    await asyncio.to_thread(store)
    return {"ok": True, "mode": "upload"}


@router.get("/{collection_id}/poster/image")
async def get_poster_image(collection_id: int, request: Request) -> Response:
    """Serve a row's current poster image: the uploaded original, or a rendered preview.

    A text poster is rendered on demand if it is not cached. An AI poster is served only if one was
    generated before. This call never generates one.
    """
    state = request.app.state
    with state.sessions() as session:
        collection = _require_collection(session, collection_id)
        cfg = collection.poster or {}
        mode = (cfg.get("mode") or "").strip()
        # The row's mode decides: an upload is kept across a mode change but is not what Plex gets then.
        if mode == "upload":
            stored = poster_service.load_upload(session, collection_id)
            if stored is not None:
                return Response(stored[0], media_type=stored[1])
        elif mode in ("text", "ai"):
            # Off the event loop: a personal AI poster's text is drawn onto its artwork here.
            cached = await run_in_threadpool(
                poster_service.load_preview,
                session,
                mode,
                cfg.get("title") or "",
                cfg.get("subtitle") or "",
                cfg.get("style") or "",
            )
            if cached is not None:
                return Response(cached, media_type="image/png")
            if poster_service.preview_engine(mode) == "text":
                studio = poster_service.make_studio(SettingsStore(session, state.secrets), state.sessions)
                image = await run_in_threadpool(
                    poster_service.preview_poster,
                    studio,
                    mode,
                    cfg.get("title") or "",
                    cfg.get("subtitle") or "",
                    cfg.get("style") or "",
                )
                if image:
                    return Response(image, media_type="image/png")
    raise HTTPException(status_code=404, detail="no poster image for this row")


@router.post("/{collection_id}/poster/preview")
async def preview_poster(collection_id: int, body: PosterIn, request: Request) -> Response:
    """Render a sample poster from the given text and return the image.

    Uses sample placeholder values (a name + the Movies library) so the owner can see what a poster
    will look like. A "text" poster always renders (no provider needed); an "ai" poster needs an
    image-capable provider. The result is cached, so warming the preview also speeds the next run.
    """
    state = request.app.state
    with state.sessions() as session:
        _require_collection(session, collection_id)
        store = SettingsStore(session, state.secrets)
        mode = body.mode or "text"
        if poster_service.preview_engine(mode) == "ai":
            status = poster_service.image_provider_status(store)
            if not status["capable"]:
                raise HTTPException(status_code=422, detail=status["reason"])
        studio = poster_service.make_studio(store, state.sessions)
        missing_model = poster_service.missing_model_message(store)
    try:
        image = await run_in_threadpool(
            poster_service.preview_poster, studio, mode, body.title, body.subtitle, body.style
        )
    except Exception as exc:
        # Type only in both the log and the response — an image-provider error can carry the API key
        # (Google embeds it in the URL). Without this line the operator sees only a browser 502.
        logger.warning("poster preview failed (mode {!r}, {})", mode, type(exc).__name__)
        reason = missing_model if poster_service.is_missing_model(exc) else f"({type(exc).__name__})"
        raise HTTPException(status_code=502, detail=f"couldn't generate a preview. {reason}") from exc
    if not image and poster_service.preview_engine(mode) == "text" and poster_service.title_unreadable(body.title):
        raise HTTPException(
            status_code=422,
            detail="The poster font can't draw some letters in this title. Use Latin, Greek or Cyrillic letters, or "
            "pick another poster.",
        )
    if not image:
        raise HTTPException(status_code=502, detail="couldn't produce a poster image")
    return Response(image, media_type="image/png")


@router.delete("/{collection_id}/poster/image", status_code=204)
async def delete_poster_image(collection_id: int, request: Request) -> None:
    """Remove a row's uploaded poster image and put the Plex artwork back to default.

    The image is removed from both Shortlist and Plex.
    """
    state = request.app.state

    def clear() -> tuple[str, str, bool]:
        with state.sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # `poster` is read, changed and written back
            collection = _require_collection(session, collection_id)
            slug, build = collection.slug, collection.build
            had_custom = bool((collection.poster or {}).get("mode"))
            poster_service.clear_assets(session, collection_id)
            collection.poster = {**(collection.poster or {}), "mode": ""}
            # Queued like the same revert from the row editor, so it takes its turn behind a run or writer job.
            if had_custom:
                step = poster_reset_step(slug, build=build, scope="collection.poster")
                queue_convergence_in_session(session, [step], domain="rows", effect_key=f"row-{collection_id}-poster")
            session.commit()
            return slug, build, had_custom

    slug, _build, had_custom = await asyncio.to_thread(clear)
    if had_custom:
        await jobs.drain_briefly(state, f"the poster of row '{slug}' was removed")


class RowLibraryEffectiveness(PassthroughModel):
    """One library's share of a row's matured cohort. A row built in two libraries is two Plex collections,
    each reported on its own line."""

    library: str
    delivered: int
    watched: int
    #: Of the watched, the ones they saw out. A TV library finishes far less of what it lands than a
    #: movie library does, for reasons that have nothing to do with the row — so the two numbers are
    #: shown side by side rather than one being presented as the row's score.
    finished: int
    rate: float | None  # None when nothing was delivered there


class RowMaturedCohort(PassthroughModel):
    """The picks old enough to be judged: delivered at least `matured_days` ago, so each has had its full
    window to be watched.
    """

    delivered: int
    watched: int
    finished: int
    rate: float | None
    cohort_to: str


class RowEffectivenessOut(PassthroughModel):
    """Whether one row is working, for the panel beside its settings."""

    delivered: int  # all time, distinct person+title
    watched: int
    finished: int
    # Runs still on record that built this row — counted exactly as `/api/runs?collection=<slug>`
    # selects them, since the panel's Runs tile links there. Pruned runs are in neither.
    runs: int
    first_delivered_at: str | None  # None = this row has never delivered anything
    last_delivered_at: str | None  # None = same; otherwise the most recent delivery
    matured_days: int
    matured: RowMaturedCohort | None  # None = nothing is old enough to judge yet
    per_library: list[RowLibraryEffectiveness]


@router.get("/{collection_id}/effectiveness", response_model=RowEffectivenessOut)
def collection_effectiveness(collection_id: int, request: Request) -> dict:
    """How this row has performed: delivered, watched, and the landing rate."""
    # Separate from /api/report/effectiveness: this reads one row's picks instead of the whole report. A plain
    # def, so Starlette runs it in a worker thread: it scans those picks, which are never pruned. Both read the
    # same columns through report_service, so they agree on what counts as a hit.
    with request.app.state.sessions() as session:
        collection = _require_collection(session, collection_id)
        # Keyed on the SLUG, which is what picks are stamped with — a row renamed or re-created keeps
        # its slug, and that is the identity its history hangs off.
        return report_service.row_effectiveness(session, collection.slug)


def _existing_run(session: Session, run_id: int | None) -> int | None:
    """``run_id`` while the run is still on record, so a link to it works."""
    return run_id if run_id and session.get(Run, run_id) is not None else None


@router.get("/{collection_id}/refreshes", response_model=RowRefreshesOut)
def list_refreshes(collection_id: int, request: Request) -> dict:
    """The row's newest 20 refreshes after a watch, waiting ones included."""
    with request.app.state.sessions() as session:
        collection = session.get(Collection, collection_id)
        if collection is None:
            raise HTTPException(status_code=404, detail="No such row.")
        entries = session.execute(
            select(RowRefresh, User)
            .outerjoin(User, User.id == RowRefresh.user_id)
            .where(RowRefresh.collection_id == collection_id)
            .order_by(RowRefresh.at.desc(), RowRefresh.id.desc())
            .limit(20)
        ).all()
        return {
            "refreshes": [
                {
                    "id": entry.id,
                    "user_id": entry.user_id,
                    "person": None if user is None else user.nickname or user.friendly_name or user.username,
                    "event": entry.cause.get("event", "finished_film"),
                    "title": entry.cause.get("title", ""),
                    "year": entry.cause.get("year"),
                    "status": entry.status,
                    "reason": entry.cause.get("reason", ""),
                    "added": entry.added,
                    "removed": entry.removed,
                    "changed": max(entry.added, entry.removed),
                    "at": iso_utc(entry.at),
                    "due_at": iso_utc(watch_refresh.due_at(session, collection, entry))
                    if entry.status == "waiting"
                    else None,
                    "run_id": _existing_run(session, entry.cause.get("run_id")),
                }
                for entry, user in entries
            ]
        }
