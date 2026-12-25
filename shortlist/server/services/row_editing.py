"""Row validation, serialisation and patching, shared by the collections API and the assistant.

Below both transports so neither imports the other. The request models (`CollectionIn`) live here because the
checks read them; the HTTP routes and their response models stay in `shortlist.server.api.collections`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from typing import Literal

from fastapi import HTTPException
from loguru import logger
from pydantic import Field, field_validator
from sqlalchemy import func, text
from sqlalchemy.orm import Session

import shortlist.server.services.context_builder as context_builder
from shortlist.engine import seasons as seasons_mod
from shortlist.engine.candidates import KNOWN_SOURCES
from shortlist.engine.delivery import target_sections
from shortlist.engine.models import (
    COLD_STARTS,
    LANGUAGE_MODES,
    MAX_MAX_SEEDS,
    MAX_PAST_COUNT,
    MAX_RECENT_COUNT,
    MAX_REFRESH_DAYS,
    MAX_REQUEST_YEAR,
    MAX_REQUESTS_PER_RUN,
    MAX_ROW_SIZE,
    MAX_RUNTIME_MINUTES,
    MAX_SEASON_COUNT,
    MAX_TITLE_YEAR,
    MIN_PAST_COUNT,
    MIN_RECENT_COUNT,
    MIN_ROW_MAX_SEEDS,
    MIN_ROW_SIZE,
    MIN_SEASON_COUNT,
    MIN_TITLE_YEAR,
    PLEX_SORTS,
    SONARR_MONITOR_MODES,
    SORTED_BY_PLEX,
    SORTED_BY_SHORTLIST,
    SORTERS,
    RowSpec,
    dedupe_slug,
    is_language_code,
    normalise_languages,
    row_language_mode_or_inherit,
    row_languages_or_inherit,
    row_monitor_or_inherit,
    row_season_count_or_inherit,
)
from shortlist.engine.placeholders import refusal
from shortlist.engine.rows import ROW_ORDERS, row_shown_today
from shortlist.engine.themes import ThemeSpec
from shortlist.engine.web_guidance import INSTRUCTION_MODES, MAX_INSTRUCTIONS_CHARS
from shortlist.server.db.models import (
    DEFAULT_SLUG,
    Collection,
    CollectionAudience,
    Delivery,
    Job,
    PickRow,
    RequestCandidate,
    RowDeliverySnapshot,
    RunSharedRow,
    SharedRowWatch,
    Theme,
    User,
    iso_utc,
)
from shortlist.server.scheduler import crontab_trigger
from shortlist.server.schema_base import StrictRequestModel
from shortlist.server.services import collection_reconcile as reconcile
from shortlist.server.services import poster_service
from shortlist.server.services.audit import add_audit
from shortlist.server.services.report_service import last_delivered
from shortlist.server.services.row_changes import (
    RowChange,
)
from shortlist.server.services.row_views import ai_instructions_view, live_avoid_rows, row_display_name
from shortlist.server.services.season_catalogue import load_catalogue
from shortlist.server.services.secrets import SecretBox
from shortlist.server.services.year_range import refuse_reversed_years
from shortlist.server.settings_store import SettingsStore

# Slugs reserved by the engine: `shared` prefixes every shared collection's label, and `probe` is
# kept reserved for backward compatibility. A user-defined collection may not claim either.
RESERVED_SLUGS = {"probe", "shared"}


BUILDS = {"per_person", "shared"}


AUDIENCES = {"everyone", "subset"}


MEDIA = {"movie", "show", "both"}


# "off" = neither surface. promote() browse-hides unconditionally, so an "off" row still exists and
# stays reachable from the library's Collections tab — it just claims no Home or Recommended slot.
PLACEMENTS = {"both", "home", "library", "off"}


#: How a row's picks are ordered in the delivered collection.
ORDERS = frozenset(ROW_ORDERS)
PLEX_ORDER_REFUSAL = (
    "Plex can only sort by rating, release date or shuffle. Pick one of those orders, or let Shortlist sort the row."
)


# "" (Plex default), "upload", "text" (built-in Pillow), "ai" (image model). "generate" is the
# pre-text-engine name for "ai", accepted for backward compatibility.
POSTER_MODES = {"", "upload", "text", "ai", "generate"}


def closed_set(values: frozenset[str] | set[str], default: str, description: str) -> Field:
    """A string field whose accepted values are ADVERTISED in the OpenAPI schema.

    `validate_row` below is what actually rejects a bad value, and it stays the enforcement point — it
    raises one plain-English 422 naming the valid options, which a Pydantic enum error does not.
    But a schema that says only `str` is a schema that lies by omission: the SPA's types are
    generated from it, so every one of these closed sets arrived in TypeScript as a bare `string`
    and the UI had to re-declare the union by hand to get any checking at all.
    Sorted so the emitted schema is stable — `tests/unit/test_openapi_snapshot.py` compares it
    byte-for-byte, and a set's iteration order is not something to hang that on.
    """
    return Field(default=default, description=description, json_schema_extra={"enum": sorted(values)})


def closed_set_out(values: frozenset[str] | set[str], description: str) -> Field:
    """`closed_set` for a RESPONSE field: same advertised set, no default.

    Required rather than defaulted on purpose. A response model with a default can INVENT the key
    when a handler stops sending it — the mirror image of the drop that `extra="allow"` prevents —
    so every field a handler always returns is declared required, and a missing one fails loudly.
    """
    return Field(description=description, json_schema_extra={"enum": sorted(values)})


class HubAnchorIn(StrictRequestModel):
    """A per-library shelf placement for one row: the very top (`top`), or after or before another Shortlist
    row (`row`, a row slug) or a foreign collection (`anchor`, a title).

    `top` needs neither. Otherwise exactly one of `row` and `anchor` must be set. `enabled` false means
    never position this row, and needs neither.
    """

    # row is a slug, not a title, because a per-person row is one Plex collection per person and a title names one
    # account's copy (issue #81).

    anchor: str = Field(default="", max_length=255)
    row: str = Field(default="", max_length=255)
    before: bool = False
    top: bool = False
    #: The owner's per-row switch for this library. False means Shortlist never positions this row,
    #: so it sits wherever Plex put it — a new row starts at the bottom of the shelf.
    enabled: bool = True


class PosterIn(StrictRequestModel):
    """A row's custom poster settings.

    `mode` "" leaves Plex artwork alone. "upload" uses the image stored through the upload endpoint. "text"
    renders `title` and `subtitle` with the built-in text renderer (no AI). "ai" renders them with the AI
    provider's image model. The text fields accept the row-name placeholders {user}, {library_name} and
    {top_seed}.
    """

    mode: str = closed_set(POSTER_MODES, "", 'Poster source; "" leaves Plex artwork alone.')
    title: str = Field(default="", max_length=120)
    subtitle: str = Field(default="", max_length=120)
    style: str = Field(default="", max_length=400)


class AiInstructionsIn(StrictRequestModel):
    """What AI web search should look for on this row.

    `default` uses the built-in wording plus the server-wide instructions. `add` appends `text` to them.
    `own` replaces them.
    """

    # Issue #138.

    mode: str = closed_set(set(INSTRUCTION_MODES), "default", "AI instructions must be default, add or own")
    text: str = Field(default="", max_length=MAX_INSTRUCTIONS_CHARS)


class CollectionIn(StrictRequestModel):
    name: str = Field(
        min_length=1,
        max_length=255,
        description="The row's name. It is also the collection title unless name_template is set.",
    )
    build: str = closed_set(BUILDS, "per_person", "Who the row is built for: one per person, or one shared row.")
    audience: str = closed_set(AUDIENCES, "everyone", "Everyone, or the subset named by audience_user_ids.")
    audience_user_ids: list[int] = Field(
        default_factory=list, description="The people a subset row is for, as ids from GET /api/users."
    )
    enabled: bool = Field(default=True, description="Whether the row is active.")
    # New rows default to a nightly 03:30 so they work out of the box; there is no global schedule.
    schedule: str = Field(
        default="30 3 * * *",
        max_length=64,
        description="This row's own run schedule, as a 5-field cron. Empty means it never runs on a schedule.",
    )
    size: int = Field(
        default=15, ge=MIN_ROW_SIZE, le=MAX_ROW_SIZE, description="How many titles the row holds in each library."
    )
    media: str = closed_set(MEDIA, "both", "Which library types this row builds in.")
    sort_order: int = Field(default=0, description="The row's place in your Rows order, lowest first.")
    name_template: str = Field(
        default="",
        description=(
            "The collection title; takes {user}, {library_name}, {top_seed} and the season or theme "
            "placeholders. Empty uses name."
        ),
    )
    # With no fallback the row is simply not built for them: Shortlist never invents a name (issue #84).
    fallback_name: str = Field(
        default="",
        max_length=255,
        description=(
            "What to call this row for someone whose name can't be filled in. Empty means the row is not "
            "built for them."
        ),
    )

    @field_validator("fallback_name")
    @classmethod
    def _a_fallback_cannot_need_a_seed(cls, value: str) -> str:
        """The fallback is what a row is called when `{top_seed}` CANNOT be filled — so one that also
        needs a seed is no fallback at all. `render_row_name` refuses it, which was the whole of the
        behaviour: the API accepted it, the "no name for newcomers" alert saw a non-empty value and
        went quiet, and the row still was not built. The operator does exactly what the alert asks and
        is told it worked. That is issue #84's symptom re-entering through the field built to fix it.
        """
        if why := refusal(value, "fallback"):
            raise ValueError(why)
        return value

    min_watchers: int = Field(
        default=2,
        ge=2,
        description=(
            "On a shared row, how many different people must have watched a title before that watch can shape the row."
        ),
    )  # a public row must never be shaped by one person
    request_tag: str = Field(default="", max_length=64, description="Tag added to titles requested through this row.")
    candidate_sources: list[str] = Field(
        default_factory=list,
        description="Where this row's candidates come from. Empty inherits the global candidates.sources.",
    )
    watched_pct: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "The largest share of the row that may be already watched, 0 to 1; null inherits "
            "recommendations.watched_pct."
        ),
    )
    # Set by a caller that is about to stream the rename itself (the rename page). The PATCH then
    # saves the template but leaves the Plex work alone, instead of renaming everything inline and
    # leaving the stream to report "renamed 0 collections" for a rename that did happen.
    defer_rename: bool = Field(
        default=False,
        description="PATCH only: save a new name_template without renaming the row's collections on Plex.",
    )
    # Preview only: validate this edit, work out what it would owe Plex, and write NOTHING — not the
    # row, not the audience, not `row.name_template`, not the job queue (plex-safety rule 8).
    # Implemented by PROJECTING the post-edit snapshot (`projected_snapshot`), never by applying the
    # edit and rolling back: a preview must write nothing and hold no write transaction.
    # Composes with `defer_rename` rather than clashing with it — a deferred rename simply plans no
    # RENAME, in the preview exactly as in the save.
    dry_run: bool = Field(
        default=False, description="PATCH only: preview what the edit would do to Plex and write nothing."
    )
    rewatch: bool = Field(default=False, description="Lead the row with titles the person has already finished.")
    rewatch_cooldown_days: int = Field(
        default=30,
        ge=0,
        le=MAX_REFRESH_DAYS,
        description="Rewatch rows only: leave out titles finished within this many days. 0 is no cooldown.",
    )
    unstarted_only: bool = Field(
        default=False, description="Shows only: leave out every series the person has started."
    )
    refresh_days: int | None = Field(
        default=None,
        ge=0,
        le=MAX_REFRESH_DAYS,
        description=(
            "How often the row is rebuilt, in days; 0 freezes it. Null inherits recommendations.refresh_days."
        ),
    )
    idle_hold_days: int | None = Field(
        default=None,
        ge=0,
        le=MAX_REFRESH_DAYS,
        description=(
            "How long the row waits to rebuild while its person has watched nothing; 0 never waits. Null "
            "inherits recommendations.idle_hold_days."
        ),
    )
    recency: float | None = Field(
        default=None,
        ge=-1.0,
        le=1.0,
        description=(
            "How much release date counts when ranking: -1 leans older, 0 ignores age, 1 leans newer. Null "
            "inherits recommendations.recency."
        ),
    )
    recent_count: int | None = Field(
        default=None,
        ge=MIN_RECENT_COUNT,
        le=MAX_RECENT_COUNT,
        description="How many recent watches the AI web search draws on; null inherits recommendations.recent_count.",
    )
    # Long-time favourites and older watches the web search also looks up (#152); None -> inherit the global.
    favourite_count: int | None = Field(
        default=None,
        ge=MIN_PAST_COUNT,
        le=MAX_PAST_COUNT,
        description=(
            "How many long-time favourites the AI web search also draws on; null inherits "
            "recommendations.favourite_count."
        ),
    )
    older_count: int | None = Field(
        default=None,
        ge=MIN_PAST_COUNT,
        le=MAX_PAST_COUNT,
        description=(
            "How many older watches the AI web search also draws on; null inherits recommendations.older_count."
        ),
    )
    max_seeds: int | None = Field(
        default=None,
        ge=MIN_ROW_MAX_SEEDS,
        le=MAX_MAX_SEEDS,
        description="How many watched titles the row is built from; null inherits recommendations.max_seeds.",
    )
    # Per-row limits on what may be picked; None = no limit (#138). Year order is checked in `validate_row`.
    max_runtime: int | None = Field(
        default=None,
        ge=1,
        le=MAX_RUNTIME_MINUTES,
        description="Longest title in minutes (a show's episode runtime); null is no limit.",
    )
    min_year: int | None = Field(
        default=None, ge=MIN_TITLE_YEAR, le=MAX_TITLE_YEAR, description="Earliest release year; null is no limit."
    )
    max_year: int | None = Field(
        default=None, ge=MIN_TITLE_YEAR, le=MAX_TITLE_YEAR, description="Latest release year; null is no limit."
    )
    min_rating: float | None = Field(default=None, ge=0.0, le=10.0, description="Lowest TMDB rating; null is no limit.")
    # "popular" | "skip" | None -> inherit the global recommendations.cold_start. Enforced in
    # `validate_row`, like every other closed set here.
    cold_start: str | None = Field(
        default=None,
        json_schema_extra={"enum": [*sorted(COLD_STARTS), None]},
        description="What this row does for someone with too little watch history; null inherits the global setting.",
    )
    # This row's own Sonarr/Radarr settings; null -> inherit the global `requests.*` setting. Only
    # the profile and root folder are per row — URL and API key stay global (one Radarr, different
    # folders). `max_per_run` and the rating source are deliberately NOT here: they are the run's
    # ceiling and its one MDBList account, and `req_max_per_row` may only restrict below the former.
    # Meaningless on a shared row, which surfaces nothing missing to request.
    req_min_rating: float | None = Field(
        default=None,
        ge=0.0,
        le=10.0,
        description="Lowest rating for a title this row requests; null inherits requests.min_rating.",
    )
    req_min_votes: int | None = Field(
        default=None,
        ge=0,
        description="Fewest rating votes for a title this row requests; null inherits requests.min_votes.",
    )
    req_min_demand: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Fewest people who must want a title before this row requests it; null inherits requests.min_demand."
        ),
    )
    req_min_year: int | None = Field(
        default=None,
        ge=0,
        le=MAX_REQUEST_YEAR,
        description="Earliest release year this row requests; null inherits requests.min_year.",
    )
    req_max_year: int | None = Field(
        default=None,
        ge=0,
        le=MAX_REQUEST_YEAR,
        description="Latest release year this row requests; null inherits requests.max_year.",
    )
    req_auto_send: bool | None = Field(
        default=None,
        description="Whether this row's requests are sent without approval; null inherits requests.auto_send.",
    )
    req_auto_min_demand: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Fewest people who must want a title for it to auto-send; null inherits requests.auto_min_demand."
        ),
    )
    req_auto_min_rating: float | None = Field(
        default=None,
        ge=0.0,
        le=10.0,
        description="Lowest rating for a title to auto-send; null inherits requests.auto_min_rating.",
    )
    req_max_per_row: int | None = Field(
        default=None,
        ge=0,
        le=MAX_REQUESTS_PER_RUN,
        description="The most titles this row may request in one run; null allows up to requests.max_per_run.",
    )
    req_radarr_quality_profile_id: int | None = Field(
        default=None, ge=1, description="Radarr quality profile for this row's requests; null inherits the global one."
    )
    req_radarr_root_folder: str | None = Field(
        default=None,
        max_length=512,
        description="Radarr root folder for this row's requests; null inherits the global one.",
    )
    req_sonarr_quality_profile_id: int | None = Field(
        default=None, ge=1, description="Sonarr quality profile for this row's requests; null inherits the global one."
    )
    req_sonarr_root_folder: str | None = Field(
        default=None,
        max_length=512,
        description="Sonarr root folder for this row's requests; null inherits the global one.",
    )
    # Enforced in `validate_row` (a plain-English 422 naming the modes, which a Pydantic enum error is
    # not). The enum is ADVERTISED so the SPA's generated type is the union rather than a bare
    # string — the row editor picks from it, and a bare string there checks nothing.
    req_sonarr_monitor: str | None = Field(
        default=None,
        max_length=32,
        json_schema_extra={"enum": [*SONARR_MONITOR_MODES, None]},
        description=(
            "How much of a show Sonarr monitors for this row's requests (Sonarr's Add Series 'Monitor' "
            "choice); null inherits the global requests.sonarr.monitor."
        ),
    )
    req_season_count: int | None = Field(
        default=None,
        ge=MIN_SEASON_COUNT,
        le=MAX_SEASON_COUNT,
        description=(
            "How many seasons 'firstSeason'/'lastSeason' take for this row's requests; null inherits the "
            "global requests.season_count."
        ),
    )
    # Same advertised-enum reasoning as `req_sonarr_monitor` above.
    req_language_mode: str | None = Field(
        default=None,
        max_length=16,
        json_schema_extra={"enum": [*LANGUAGE_MODES, None]},
        description=(
            "How this row treats a title's original language when requesting: 'any' (one bar for "
            "everything), 'prefer' (other languages need a higher rating to auto-send), or 'only' (never "
            "request another language); null inherits the global requests.language_mode."
        ),
    )
    # null inherits the owner's list; [] is a row that CLEARED its languages and means it (in "only"
    # mode it requests nothing). The two must stay distinct all the way to the column — see 0085.
    req_preferred_languages: list[str] | None = Field(
        default=None,
        max_length=50,
        description=(
            "ISO 639-1 codes this row treats as preferred; null inherits the global "
            "requests.preferred_languages. An empty list is a row that cleared its languages."
        ),
    )
    # Issue #169.
    req_skip_library_keys: list[str] | None = Field(
        default=None,
        max_length=100,
        description=(
            "Keys of this row's libraries it does not request titles for; null or empty requests for all of "
            "them. A library added to Plex later is on by default."
        ),
    )
    # null means "follow this row's own req_min_rating + 1.5", not "unset" — so a row that raises its
    # base floor carries this bar up with it.
    req_min_rating_other: float | None = Field(
        default=None,
        ge=0.0,
        le=10.0,
        description=(
            "Rating another language must reach for this row to auto-send it. Null uses the global "
            "requests.min_rating_other. If that is also unset, the row uses its own req_min_rating plus 1.5."
        ),
    )
    req_auto_user_tag: bool | None = Field(
        default=None,
        description=(
            "Tag this row's Sonarr/Radarr requests with the wanting person's slug; null inherits the global "
            "requests.auto_user_tag."
        ),
    )
    # Capped at 20: past that the "recent" the row's title claims stops being true, and the cycle takes
    # three weeks to come round — indistinguishable from the stuck row this exists to fix.
    seed_window: int = Field(
        default=1,
        ge=1,
        le=20,
        description="How many recent watches the row cycles between, one per day. 1 is always the most recent.",
    )
    pick_order: str = closed_set(ORDERS, "best", "How the delivered collection is ordered.")
    sorted_by: str = closed_set(SORTERS, SORTED_BY_SHORTLIST, "Who sorts the delivered row: Shortlist or Plex.")
    library_keys: list[str] = Field(
        default_factory=list,
        description="Plex library keys the row builds in. Empty means every library of its media type.",
    )
    placement: str = closed_set(PLACEMENTS, "both", "Where the owner's own collection appears.")
    placement_friends: str = closed_set(PLACEMENTS, "both", "Where each friend's own collection appears.")
    # WHICH DAYS the row appears, as ISO weekdays (1=Mon .. 7=Sun). [] -> every day. The pair with
    # `placement` is the whole of "When it appears" (issue #102): placement is WHERE, this is WHEN.
    show_days: list[int] = Field(
        default_factory=list,
        description="Days this row appears, as ISO weekdays (1=Monday .. 7=Sunday). Empty means every day.",
    )
    # The web editor turns it into a per-library "Top" in `hub_anchor`.
    pin_top: bool = Field(default=False, description="Legacy: the engine ignores it. Use hub_anchor to place the row.")
    hub_anchor: dict[str, HubAnchorIn] = Field(
        default_factory=dict,
        description=(
            "Where the row sits on each library's Recommended shelf, keyed by Plex section key. "
            "Empty is the top of the shelf."
        ),
    )
    poster: PosterIn = Field(default_factory=PosterIn, description="The row's custom poster.")
    ai_instructions: AiInstructionsIn = Field(
        default_factory=AiInstructionsIn, description="What AI web search should look for on this row."
    )
    # The collection's Plex summary and sort title (issue #120). "" leaves that field on Plex alone.
    description: str = Field(
        default="",
        max_length=2000,
        description="The collection's Plex summary; takes {user}, {library_name} and {top_seed}. "
        "Empty leaves the summary on Plex alone.",
    )
    sort_title_prefix: str = Field(
        default="",
        max_length=64,
        description="Put before the row's name to make its Plex sort title, e.g. '!010_'. Orders the row "
        "in the library's Collections tab, not on Home. Empty leaves the sort title alone.",
    )

    @field_validator("description", "sort_title_prefix")
    @classmethod
    def _blank_is_empty(cls, value: str) -> str:
        """Whitespace alone is no value. Anything else is kept verbatim — a prefix's trailing space
        (`01 `) is part of how it sorts."""
        return value if value.strip() else ""

    # A "Your requests" row (issue #127): what each person asked for in Overseerr/Radarr/Sonarr, never
    # the candidate pool. Always per-person, never rewatch, never seasonal — `validate_row` says so.
    requests_row: bool = Field(
        default=False,
        description="Make this a 'Your requests' row: what each person asked for that is now on Plex and unwatched.",
    )
    requests_window_days: int = Field(
        default=90,
        ge=0,
        le=3650,
        description=(
            "Requests rows only: drop titles that arrived more than this many days ago. 0 keeps them until watched."
        ),
    )
    requests_tag_pattern: str = Field(
        default="",
        max_length=128,
        description=(
            "Requests rows only: the Radarr/Sonarr tag pattern that credits a person, with {username} or {name} in it."
        ),
    )
    # Issue #191. Saved off for a non-requests row.
    requests_early_refresh: bool = Field(
        default=True, description="Requests rows only: rebuild soon after one of its requests arrives on Plex."
    )
    # A "From your watchlist" row: each person's own watchlist titles that are in the library and unwatched.
    # Always per-person, never rewatch, never seasonal, never an AI row, never also a requests row.
    watchlist_row: bool = Field(
        default=False,
        description=(
            "Make this a 'From your watchlist' row: each person's own watchlist titles that are in the "
            "library and unwatched."
        ),
    )

    # The seasons this row follows (discussion #124); [] -> not seasonal. Out of season the row is hidden,
    # and it shows from `season_lead_days` before each season's day to `season_after_days` after it.
    seasons: list[str] = Field(
        default_factory=list,
        description="Seasons this row follows (see GET /api/seasons). Empty means it is not seasonal.",
    )
    season_lead_days: int = Field(
        default=30,
        ge=0,
        le=seasons_mod.MAX_LEAD_DAYS,
        description="How many days before each season's day the row starts showing.",
    )
    season_after_days: int = Field(
        default=0,
        ge=0,
        le=seasons_mod.MAX_AFTER_DAYS,
        description="How many days after each season's day the row stays up.",
    )

    # An AI row (#138): the theme it is filled from. Set it on create and the row is made disabled, so the
    # owner sees the theme before the first build. Null is an ordinary row.
    theme_id: int | None = Field(
        default=None, description="The theme this AI row follows (see POST /api/themes). Null for an ordinary row."
    )

    # Explore (#138): an AI row that gives each person a new theme every ``theme_days`` days. These and the
    # three controls below exist only on an AI row; every default is today's behaviour.
    theme_mode: Literal["fixed", "explore"] = Field(
        default="fixed", description="fixed keeps one theme; explore picks a new one for each person on a schedule."
    )
    explore_brief: str = Field(
        default="", max_length=500, description="What kind of themes Explore should look for; blank lets the AI choose."
    )
    theme_days: int | None = Field(
        default=None, ge=1, le=90, description="How many days a theme lasts in Explore; null is 7."
    )
    refresh_share: float | None = Field(
        default=None, gt=0, le=1, description="The share of picks swapped on a refresh night; null keeps two thirds."
    )
    repeat_cooldown_days: int | None = Field(
        default=None, ge=1, le=365, description="Don't pick a title again within this many days; null is off."
    )
    avoid_rows: list[str] | None = Field(
        default=None, description="Slugs of other per-person rows whose titles this row keeps out; null is none."
    )

    @field_validator("avoid_rows")
    @classmethod
    def _check_avoid_rows(cls, slugs: list[str] | None) -> list[str] | None:
        return list(dict.fromkeys(slugs)) if slugs else None

    @field_validator("show_days")
    @classmethod
    def _check_show_days(cls, days: list[int]) -> list[int]:
        return normalise_show_days(days)


def normalise_show_days(days: list[int]) -> list[int]:
    """Sorted, de-duplicated ISO weekdays. Raises ValueError for anything outside 1..7.

    0 is the one to care about: JavaScript's `Date.getDay()` calls Sunday 0, so an untyped client
    would send it and the row would silently never appear on a Sunday — a bug with no error message
    and no visible cause.
    """
    bad = sorted({d for d in days if d < 1 or d > 7})
    if bad:
        raise ValueError(f"show_days must be ISO weekdays 1 (Monday) to 7 (Sunday); got {bad}")
    chosen = sorted(set(days))
    # ALL SEVEN collapses to "every day", so there is ONE stored form for one meaning. Otherwise the
    # midnight job treats the row as scheduled and converges the whole server nightly for a row that is
    # never hidden, and the Rows page badges it as an override of the default it actually is.
    return [] if len(chosen) == 7 else chosen


def stored_instructions(body: AiInstructionsIn) -> dict[str, str]:
    """What `Collection.prompt` holds: {} for the default, so an untouched row stores exactly what it did."""
    if body.mode == "default":
        return {}
    return {"mode": body.mode, "text": body.text.strip()}


def validate_row(body: CollectionIn) -> None:
    if body.ai_instructions.mode not in INSTRUCTION_MODES:
        raise HTTPException(status_code=422, detail="AI instructions must be default, add or own")
    # A row that names its sources without AI web search has no instructions field on screen to fill in.
    web_search_off = bool(body.candidate_sources) and "llm_web" not in body.candidate_sources
    if body.ai_instructions.mode != "default" and not body.ai_instructions.text.strip() and not web_search_off:
        raise HTTPException(status_code=422, detail="Write the AI instructions, or choose Use the default.")
    if body.build not in BUILDS:
        raise HTTPException(status_code=422, detail=f"build must be one of {sorted(BUILDS)}")
    if body.audience not in AUDIENCES:
        raise HTTPException(status_code=422, detail=f"audience must be one of {sorted(AUDIENCES)}")
    if body.media not in MEDIA:
        raise HTTPException(status_code=422, detail=f"media must be one of {sorted(MEDIA)}")
    unknown = [s for s in body.candidate_sources if s not in KNOWN_SOURCES]
    if unknown:
        raise HTTPException(
            status_code=422, detail=f"unknown candidate source(s) {unknown}; valid: {sorted(KNOWN_SOURCES)}"
        )
    refuse_reversed_years(body.min_year, body.max_year)
    if body.pick_order not in ORDERS:
        raise HTTPException(status_code=422, detail=f"pick_order must be one of {sorted(ORDERS)}")
    if body.sorted_by not in SORTERS:
        raise HTTPException(status_code=422, detail=f"sorted_by must be one of {sorted(SORTERS)}")
    if body.sorted_by == SORTED_BY_PLEX:
        if body.requests_row or body.watchlist_row:
            raise HTTPException(
                status_code=422,
                detail="Plex can't sort a requests or watchlist row. Set Who sorts this row to Shortlist.",
            )
        if body.pick_order not in PLEX_SORTS:
            raise HTTPException(status_code=422, detail=PLEX_ORDER_REFUSAL)
    if body.cold_start is not None and body.cold_start not in COLD_STARTS:
        raise HTTPException(status_code=422, detail=f"cold_start must be null or one of {sorted(COLD_STARTS)}")
    if body.req_sonarr_monitor is not None and body.req_sonarr_monitor not in SONARR_MONITOR_MODES:
        raise HTTPException(
            status_code=422,
            detail=f"req_sonarr_monitor must be null or one of {sorted(SONARR_MONITOR_MODES)}",
        )
    if body.req_language_mode is not None and body.req_language_mode not in LANGUAGE_MODES:
        raise HTTPException(
            status_code=422,
            detail=f"req_language_mode must be null or one of {sorted(LANGUAGE_MODES)}",
        )
    if body.req_preferred_languages is not None:
        bad = [c for c in body.req_preferred_languages if not is_language_code(str(c))]
        if bad:
            more = f" (+{len(bad) - 5} more)" if len(bad) > 5 else ""
            raise HTTPException(
                status_code=422,
                # Only the first few, but the rest are COUNTED — otherwise an owner fixes what they
                # were shown and is rejected again for values the message implied were fine.
                detail=(
                    f"req_preferred_languages must be ISO 639-1 codes (two letters, e.g. 'en'); got {bad[:5]}{more}"
                ),
            )
        # Normalised on the way IN as well as on the way out. This is defence in depth, not a guard
        # anything currently depends on: `serialize_row` normalises this column on the way out, so the
        # editor never sees a raw value and the run reads through `row_languages_or_inherit` anyway.
        # It is here so the stored value matches what every reader assumes, for anything that reaches
        # the column without going through those — a SQL query, a support bundle, a future consumer.
        body.req_preferred_languages = list(normalise_languages(body.req_preferred_languages))
    if body.req_skip_library_keys is not None:
        keys = (str(key).strip() for key in body.req_skip_library_keys)
        body.req_skip_library_keys = list(dict.fromkeys(key for key in keys if key))
    if body.placement not in PLACEMENTS:
        raise HTTPException(status_code=422, detail=f"placement must be one of {sorted(PLACEMENTS)}")
    if body.placement_friends not in PLACEMENTS:
        raise HTTPException(status_code=422, detail=f"placement_friends must be one of {sorted(PLACEMENTS)}")
    if body.poster.mode not in POSTER_MODES:
        raise HTTPException(status_code=422, detail=f"poster mode must be one of {sorted(POSTER_MODES)}")
    if body.schedule.strip():
        try:
            crontab_trigger(body.schedule.strip())
        except ValueError as e:
            raise HTTPException(
                status_code=422, detail=f"Invalid schedule. It needs a 5-field cron (e.g. '30 3 * * *'): {e}"
            ) from e
    for lib, anchor in body.hub_anchor.items():
        if not anchor.enabled:
            continue  # "never position this row" needs no anchor of any kind
        if not anchor.top and not anchor.anchor.strip() and not anchor.row.strip():
            raise HTTPException(
                status_code=422, detail=f"hub_anchor[{lib}]: needs 'top', a 'row' slug, or a non-empty 'anchor'"
            )
        if anchor.row.strip() and anchor.anchor.strip():
            # The engine resolves `row` first, so accepting both would silently ignore one of them and
            # leave the editor showing a placement that is not the one in force.
            raise HTTPException(status_code=422, detail=f"hub_anchor[{lib}]: set either 'row' or 'anchor', not both")
    validate_pairing(rewatch=body.rewatch, unstarted_only=body.unstarted_only, media=body.media)
    pattern = body.requests_tag_pattern.strip()
    if pattern and "{username}" not in pattern and "{name}" not in pattern:
        raise HTTPException(status_code=422, detail="Tag pattern needs {username} or {name} in it")
    validate_ledger_row(
        requests_row=body.requests_row,
        watchlist_row=body.watchlist_row,
        build=body.build,
        rewatch=body.rewatch,
        seasons=body.seasons,
        has_theme=body.theme_id is not None,
    )


def ai_row_refusal(kind: str) -> str:
    """Why an AI row can't be a "requests" or "watchlist" row, worded once for both checks that refuse it."""
    return f"An AI row can't also be a {kind} row"


def validate_ledger_row(
    *, requests_row: bool, watchlist_row: bool, build: str, rewatch: bool, seasons: list[str], has_theme: bool = False
) -> None:
    """The shapes a "Your requests" or "From your watchlist" row cannot take. What a person asked for or saved
    is theirs alone, so the row is always per-person; it holds titles they have NOT seen, so it cannot lead
    with finished ones; a title arrives when it arrives, so no season decides whether the row shows; and it
    has one source, so it is neither the other ledger kind nor an AI row.

    Keyword-only like `validate_pairing`, and for the same reason: a PATCH judges the MERGED row, so flipping
    `rewatch` on a requests row is refused as surely as flipping `requests_row` on a rewatch row.
    """
    if requests_row and watchlist_row:
        raise HTTPException(status_code=422, detail="A watchlist row can't also be a requests row")
    if requests_row:
        kind, whenever = "requests", "what they asked for whenever it lands"
    elif watchlist_row:
        kind, whenever = "watchlist", "what they saved whenever it arrives"
    else:
        return
    if build != "per_person":
        raise HTTPException(status_code=422, detail=f"A {kind} row is always one row per person")
    if rewatch:
        raise HTTPException(status_code=422, detail=f"A {kind} row can't also be a rewatch row")
    if seasons:
        raise HTTPException(status_code=422, detail=f"A {kind} row can't be seasonal. It shows {whenever}.")
    if has_theme:
        raise HTTPException(status_code=422, detail=ai_row_refusal(kind))


def followed_rows(hub_anchor: object) -> dict[str, str]:
    """Section key -> the row each stored ``hub_anchor`` entry positions its row against.

    Read with the engine's own parser, so an entry that is switched off or set to top follows nothing,
    whatever ``row`` it still carries.
    """
    parsed = context_builder.ContextBuilder.parse_hub_anchors(hub_anchor)
    return {library: anchor.anchor_row for library, anchor in parsed.items() if anchor.anchor_row}


def validate_anchor_rows(session: Session, body: CollectionIn, editing_slug: str) -> None:
    """Refuse a row anchor that names a row which doesn't exist, itself, or a cycle.

    Checked HERE and not only in the engine because the engine's only sane response to a cycle is to
    drop the placement and fall back to the library default — so the row lands somewhere the owner
    did not choose. It is recorded (`placed: False` in the run's shelf audit) rather than silent, but
    the moment to say "these two rows point at each other" is still while someone is looking at the
    screen that created it.

    ``editing_slug`` is "" when creating: a brand-new row has no slug yet and nothing can point at it,
    so it cannot be part of a cycle — only its own outgoing edges need checking.
    """
    wanted = followed_rows({lib: a.model_dump() for lib, a in body.hub_anchor.items()})
    if not wanted:
        return
    rows = {c.slug: followed_rows(c.hub_anchor) for c in session.query(Collection).all()}
    for lib, target in wanted.items():
        if target == editing_slug:
            raise HTTPException(status_code=422, detail=f"hub_anchor[{lib}]: a row can't be positioned after itself")
        if target not in rows:
            raise HTTPException(status_code=422, detail=f"hub_anchor[{lib}]: there's no row called '{target}'")
        # Walk the chain this edge would create. Every row's own anchor for THIS library is the next
        # hop; landing back on the row being edited means the chain closes on itself.
        seen, hop = set(), target
        while hop:
            if hop == editing_slug:
                raise HTTPException(
                    status_code=422,
                    detail=f"hub_anchor[{lib}]: that would make a loop. '{target}' already leads back here",
                )
            if hop in seen:
                # A loop further down the chain that this edit did not create. Refusing here would
                # blame the person for someone else's tangle and give them nothing to act on; the
                # engine already declines to place a cycle, and this edit is genuinely fine.
                logger.warning(
                    "row placement: library {} already contains a loop at '{}' — leaving it to the engine "
                    "to skip; the row being saved is not part of it",
                    lib,
                    hop,
                )
                break
            seen.add(hop)
            hop = rows.get(hop, {}).get(lib, "")


def anchored_to(hub_anchor: object, gone: str) -> set[str]:
    """The libraries where a stored ``hub_anchor`` positions its row relative to row ``gone``.

    The single definition of that match, so the DELETE preview's warning and the delete that carries
    it out cannot disagree about which rows lose their placement. Only an entry that FOLLOWS the row
    counts: an off or top entry with a leftover ``row`` stays, because dropping it would put the row at
    the top of a library the owner said never to position it in. A placement anchored to a foreign
    collection TITLE names no row and survives the delete.
    """
    return {library for library, target in followed_rows(hub_anchor).items() if target == gone}


def rows_anchored_to(session: Session, gone: str) -> list[str]:
    """Slugs of the rows whose shelf placement is positioned relative to row ``gone`` — read only."""
    return [row.slug for row in session.query(Collection).all() if anchored_to(row.hub_anchor, gone)]


def validate_pairing(*, rewatch: bool, unstarted_only: bool, media: str) -> None:
    """Refuse the two combinations of these three fields that a row cannot honour.

    Its own function because a PATCH must check the MERGED row, not the request body — `CollectionIn`
    hands `validate_row` its DEFAULTS for anything the request omitted, so a row already set to rewatch
    could be sent `unstarted_only: true` alone, `body.rewatch` would read as its default False, no
    contradiction would be seen, and the invalid pair would land in the database one field at a time.
    Same for `unstarted_only` surviving a narrowing to a movies-only row.
    """
    # Contradictory, and it fails SILENTLY rather than loudly: `unstarted_only` leaves the pool holding
    # only never-opened series, so the rewatch ordering finds nothing finished to lead with and the row
    # fills entirely with new titles — a shelf of unseen shows under a "things you've already seen"
    # title. Refusing is the only outcome that can't mislead.
    if rewatch and unstarted_only:
        raise HTTPException(
            status_code=422,
            detail="A rewatch row can't also exclude everything already started. They ask for opposite things.",
        )
    # "Shows only" in the field's own docs, and structurally: `started_shows` yields only show keys, so
    # on a movies row the flag is inert. Storing an inert setting the editor won't even show is how a
    # row ends up behaving unlike what its settings say.
    if unstarted_only and media == "movie":
        raise HTTPException(
            status_code=422,
            detail="unstarted_only applies to shows only.",
        )


def poster_view(session: Session, collection: Collection) -> dict:
    """The row's poster config for the editor — never the image bytes, just what's set plus whether an
    image is viewable (so the editor/row card can show a thumbnail via the image endpoint).

    A "text" poster is always renderable; "upload"/"ai" report an image only when one is stored/cached.
    """
    cfg = collection.poster or {}
    mode = (cfg.get("mode") or "").strip()
    if mode == "upload":
        has_image = poster_service.has_upload(session, collection.id)
    elif mode == "text":
        has_image = True
    elif mode in ("ai", "generate"):
        has_image = poster_service.has_preview(
            session, mode, cfg.get("title") or "", cfg.get("subtitle") or "", cfg.get("style") or ""
        )
    else:
        has_image = False
    return {
        "mode": mode,
        "title": cfg.get("title") or "",
        "subtitle": cfg.get("subtitle") or "",
        "style": cfg.get("style") or "",
        "has_image": has_image,
    }


def season_window_view(window: seasons_mod.SeasonWindow | None) -> dict | None:
    if window is None:
        return None
    return {
        "slug": window.season.slug,
        "name": window.season.name,
        "emoji": window.season.emoji,
        "starts": window.starts.isoformat(),
        "ends": window.ends.isoformat(),
    }


def season_status(collection: Collection, now: datetime, *, catalogue: seasons_mod.Catalogue) -> dict | None:
    """Which season a seasonal row shows today and which comes next, on the server's clock; None if not seasonal."""
    if not collection.seasons:
        return None
    args = (list(collection.seasons), collection.season_lead_days, collection.season_after_days, now.date())
    showing = seasons_mod.shown_on(*args, catalogue=catalogue)
    if showing is not None:
        # Its last day on screen, which is not its window's end when a following season takes over first.
        showing = replace(showing, ends=seasons_mod.last_shown_day(*args, catalogue=catalogue))
    upcoming = seasons_mod.next_after(*args, catalogue=catalogue)
    return {"showing": season_window_view(showing), "next": season_window_view(upcoming)}


#: How many titles the Rows list's collage shows for a row.
PREVIEW_TITLE_COUNT = 4


def preview_titles(session: Session, slugs: list[str]) -> dict[str, list[dict]]:
    """Up to four titles from each row's most recent delivery, keyed by slug, for the Rows list.

    Read confirmed current delivery snapshots, independently of diagnostic run history. Personal
    titles are deduplicated at their best rank; shared titles retain their delivered order. Picks
    without a matched Plex rating key have no artwork to show and are left out.

    Args:
        session: An open database session.
        slugs: The rows to read.

    Returns:
        slug -> `{"rating_key", "title"}` dicts, best ranked first. A row that never built is absent.
    """
    from shortlist.server.services.delivery_snapshots import current_pick_ids, current_snapshots

    snapshots = current_snapshots(session)
    ids = {pick_id for picks in current_pick_ids(session, snapshots=snapshots).values() for pick_id in picks}
    best_rank = func.min(PickRow.rank)
    per_person = (
        session.query(PickRow.collection_slug, PickRow.rating_key, func.min(PickRow.title), best_rank)
        .filter(PickRow.id.in_(ids), PickRow.collection_slug.in_(slugs), PickRow.rating_key > 0)
        .group_by(PickRow.collection_slug, PickRow.rating_key)
        .order_by(PickRow.collection_slug, best_rank, PickRow.rating_key)
        .all()
    )
    previews: dict[str, list[dict]] = {}
    for slug, rating_key, title, _rank in per_person:
        titles = previews.setdefault(slug, [])
        if len(titles) < PREVIEW_TITLE_COUNT:
            titles.append({"rating_key": rating_key, "title": title})

    for snapshot in snapshots:
        if not snapshot.shared or snapshot.collection_slug not in slugs:
            continue
        titles = previews.setdefault(snapshot.collection_slug, [])
        seen = {pick["rating_key"] for pick in titles}
        for pick in snapshot.picks:
            rating_key = pick.get("rating_key") or 0
            if rating_key <= 0 or rating_key in seen or len(titles) >= PREVIEW_TITLE_COUNT:
                continue
            seen.add(rating_key)
            titles.append({"rating_key": rating_key, "title": pick.get("title") or ""})

    return previews


def serialize_row(
    session: Session,
    collection: Collection,
    now: datetime | None = None,
    *,
    catalogue: seasons_mod.Catalogue,
    previews: dict[str, list[dict]] | None = None,
    delivered: dict[str, datetime] | None = None,
) -> dict:
    """One row as the API renders it.

    Args:
        session: An open database session.
        collection: The row.
        now: The one clock read for the whole response; read here when omitted.
        catalogue: The season catalogue, for the season status.
        previews: `preview_titles` for a whole list, read once by the caller; read here for this one
            row when omitted.
        delivered: `report_service.last_delivered` for a whole list, read and omitted like `previews`.

    Returns:
        The `CollectionOut` payload.
    """
    # One clock read for everything this row reports about today: the badge and the season status must
    # describe the same day, even for a response built across midnight.
    now = now or context_builder.local_now()
    if previews is None:
        previews = preview_titles(session, [collection.slug])
    if delivered is None:
        delivered = last_delivered(session, [collection.slug])
    last_built = delivered.get(collection.slug)
    audience_ids = [
        row.user_id for row in session.query(CollectionAudience).filter_by(collection_id=collection.id).all()
    ]
    name = row_display_name(session, collection)
    # An Explore row wears a different theme each period, so only a fixed row has one name to show.
    fixed_theme = (
        session.get(Theme, collection.theme_id)
        if collection.theme_id is not None and (collection.theme_mode or "fixed") == "fixed"
        else None
    )
    # The most recent run that delivered picks for THIS row — so the Rows UI can link straight to what
    # happened (the run detail groups its results by row). None until the row has ever built.
    last_run_id = session.query(func.max(PickRow.run_id)).filter(PickRow.collection_slug == collection.slug).scalar()
    return {
        "id": collection.id,
        "slug": collection.slug,
        "name": name,
        "last_run_id": last_run_id,
        "preview_titles": previews.get(collection.slug, []),
        "last_delivered_at": None if last_built is None else iso_utc(last_built),
        "build": collection.build,
        "audience": collection.audience,
        "audience_user_ids": audience_ids,
        "enabled": collection.enabled,
        "schedule": collection.schedule or "",
        "size": collection.size,
        "media": collection.media,
        "sort_order": collection.sort_order,
        # Never ship the DEFAULT row's own column: its title is the global `row.name_template`,
        # already rendered into `name` above. A database written before the API guarded that column
        # still carries a stale value, and the SPA reads `name_template || name` in three places —
        # so the editor would show a title Plex no longer uses, and the rename screen would send it
        # as `old_template`, match nothing, report "renamed 0
        # collections", and leave the next run to build a second collection beside the old one.
        # Neutralising it here rather than in a migration keeps one place responsible for the rule.
        "name_template": "" if collection.slug == DEFAULT_SLUG else collection.name_template,
        "fallback_name": collection.fallback_name or "",
        "description": collection.description or "",
        "sort_title_prefix": collection.sort_title_prefix or "",
        "min_watchers": collection.min_watchers,
        "request_tag": collection.request_tag or "",
        "candidate_sources": list(collection.candidate_sources or []),
        "watched_pct": collection.watched_pct,
        "rewatch": bool(collection.rewatch),
        "rewatch_cooldown_days": collection.rewatch_cooldown_days,
        "requests_row": bool(collection.requests_row),
        "requests_window_days": collection.requests_window_days,
        "requests_tag_pattern": collection.requests_tag_pattern or "",
        "requests_early_refresh": bool(collection.requests_early_refresh),
        "watchlist_row": bool(collection.watchlist_row),
        "unstarted_only": bool(collection.unstarted_only),
        "refresh_days": collection.refresh_days,
        "idle_hold_days": collection.idle_hold_days,
        "recency": collection.recency,
        "recent_count": collection.recent_count,
        "favourite_count": collection.favourite_count,
        "older_count": collection.older_count,
        "max_seeds": collection.max_seeds,
        "max_runtime": collection.max_runtime,
        "min_year": collection.min_year,
        "max_year": collection.max_year,
        "min_rating": collection.min_rating,
        "cold_start": collection.cold_start,
        "seed_window": int(collection.seed_window or 1),
        "req_min_rating": collection.req_min_rating,
        "req_min_votes": collection.req_min_votes,
        "req_min_demand": collection.req_min_demand,
        "req_min_year": collection.req_min_year,
        "req_max_year": collection.req_max_year,
        "req_auto_send": collection.req_auto_send,
        "req_auto_min_demand": collection.req_auto_min_demand,
        "req_auto_min_rating": collection.req_auto_min_rating,
        "req_max_per_row": collection.req_max_per_row,
        "req_radarr_quality_profile_id": collection.req_radarr_quality_profile_id,
        "req_radarr_root_folder": collection.req_radarr_root_folder,
        "req_sonarr_quality_profile_id": collection.req_sonarr_quality_profile_id,
        "req_sonarr_root_folder": collection.req_sonarr_root_folder,
        # Not the raw column: a mode this build no longer offers is served as null ("inherits"),
        # which is also what the run does with it. Serving it raw let the editor PATCH it straight
        # back and be refused by the closed-set check, so a row holding a retired mode could not be
        # saved at all — not even renamed.
        "req_sonarr_monitor": row_monitor_or_inherit(collection.req_sonarr_monitor),
        "req_season_count": row_season_count_or_inherit(collection.req_season_count),
        "req_language_mode": row_language_mode_or_inherit(collection.req_language_mode),
        "req_preferred_languages": row_languages_or_inherit(collection.req_preferred_languages),
        "req_min_rating_other": collection.req_min_rating_other,
        "req_skip_library_keys": list(collection.req_skip_library_keys or []) or None,
        "req_auto_user_tag": collection.req_auto_user_tag,
        "pick_order": collection.pick_order or "best",
        "sorted_by": collection.sorted_by,
        "placement": collection.placement or "both",
        "show_days": list(collection.show_days or []),
        # Resolved HERE, on the server's clock — the same one the midnight job and Plex follow. A
        # badge computed in the browser reads the admin's timezone, which can disagree with what
        # Plex is actually showing for as long as the offset lasts.
        "shown_today": row_shown_today(
            collection.show_days,
            collection.seasons,
            collection.season_lead_days,
            collection.season_after_days,
            now,
            catalogue=catalogue,
        ),
        "seasons": list(collection.seasons or []),
        "season_lead_days": collection.season_lead_days,
        "season_after_days": collection.season_after_days,
        "season_status": season_status(collection, now, catalogue=catalogue),
        "placement_friends": collection.placement_friends or "both",
        "pin_top": bool(collection.pin_top),
        "hub_anchor": collection.hub_anchor or {},
        "library_keys": [str(k) for k in (collection.library_keys or [])],
        "poster": poster_view(session, collection),
        "ai_instructions": ai_instructions_view(collection.prompt),
        "theme_id": collection.theme_id,
        "theme_name": None if fixed_theme is None else fixed_theme.name,
        "theme_emoji": None if fixed_theme is None else fixed_theme.emoji or None,
        "ai_paused": bool(collection.ai_paused),
        "ai_tokens": collection.ai_tokens or 0,
        "theme_mode": collection.theme_mode or "fixed",
        "explore_brief": collection.explore_brief or "",
        "theme_days": collection.theme_days,
        "refresh_share": collection.refresh_share,
        "repeat_cooldown_days": collection.repeat_cooldown_days,
        "avoid_rows": live_avoid_rows(session, collection),
    }


def reject_season_name_without_seasons(template: str, seasons: list[str], *, row_has_theme: bool = False) -> None:
    """Refuse a name that uses the season on a row that follows none, or the theme on a row that is not an AI
    row: it could never be filled in, so the row would never be built for anyone (discussion #124, #138)."""
    if why := refusal(template or "", "row_name", row_has_seasons=bool(seasons), row_has_theme=row_has_theme):
        raise HTTPException(status_code=422, detail=why)


def validate_theme(
    session: Session,
    theme_id: int | None,
    *,
    build: str,
    seasons: list[str],
    rewatch: bool = False,
    requests_row: bool = False,
    watchlist_row: bool = False,
    trusted_theme: Theme | None = None,
) -> Theme | None:
    """The theme an AI row follows, or None for an ordinary row; 422 for a row a theme cannot drive.

    Keyword-only on what the row will be, like `validate_ledger_row`: a PATCH judges the MERGED row.
    AI rows are per-person in v1, and a theme has no calendar, so a season is refused too.
    """
    if trusted_theme is not None:
        from sqlalchemy import inspect

        if theme_id is not None or not inspect(trusted_theme).transient:
            raise ValueError("A trusted theme projection must be transient and cannot replace a saved theme ID.")
    if theme_id is None and trusted_theme is None:
        return None
    theme = trusted_theme if trusted_theme is not None else session.get(Theme, theme_id)
    if theme is None:
        raise HTTPException(status_code=422, detail="That theme doesn't exist. Write or pick one first.")
    if build != "per_person":
        raise HTTPException(status_code=422, detail="An AI row is always one row per person.")
    if seasons:
        raise HTTPException(status_code=422, detail="An AI row can't also follow seasons.")
    if rewatch:
        raise HTTPException(status_code=422, detail="An AI row can't also be a rewatch row")
    if requests_row:
        raise HTTPException(status_code=422, detail=ai_row_refusal("requests"))
    if watchlist_row:
        raise HTTPException(status_code=422, detail=ai_row_refusal("watchlist"))
    return theme


EXPLORE_DEFAULTS = {
    "theme_mode": "fixed",
    "explore_brief": "",
    "theme_days": None,
    "refresh_share": None,
    "repeat_cooldown_days": None,
    "avoid_rows": None,
}
EXPLORE_COLUMNS = tuple(EXPLORE_DEFAULTS)


def validate_explore(
    session: Session,
    values: dict,
    *,
    theme_id: int | None,
    own_slug: str,
    only: set[str] | None = None,
    already_avoided: tuple[str, ...] = (),
    has_theme: bool | None = None,
) -> None:
    """422 for Explore settings or over-time controls a row cannot use (#138).

    ``values`` is the merged row. They exist only on an AI row, so each needs a theme; ``only`` limits the
    "needs a theme" check to the fields a PATCH actually sent. ``avoid_rows`` must name other, existing
    per-person rows, but only a slug the request newly ADDS is checked: ``already_avoided`` are the row's stored
    ones, which a row deleted since then must not make unsavable.
    """
    if not (theme_id is not None if has_theme is None else has_theme):
        stray = [c for c in (only if only is not None else EXPLORE_COLUMNS) if values[c] != EXPLORE_DEFAULTS[c]]
        if stray:
            raise HTTPException(
                status_code=422,
                detail="Explore and the over-time controls only apply to an AI row. Give the row a theme.",
            )
    for slug in values["avoid_rows"] or []:
        if slug in already_avoided:
            continue
        if slug == own_slug:
            raise HTTPException(status_code=422, detail=f"A row can't keep out its own titles (“{slug}”).")
        other = session.query(Collection).filter(Collection.slug == slug).first()
        if other is None:
            raise HTTPException(status_code=422, detail=f"There is no row “{slug}” to keep out.")
        if other.build != "per_person":
            raise HTTPException(
                status_code=422, detail=f"“{slug}” is a shared row. Only per-person rows can be kept out."
            )


def unattributed_theme_tokens(session: Session, theme: Theme | None, *, exclude_id: int | None) -> int:
    """The tokens a theme cost that no row has been charged for yet: all of them while no other row follows it.

    A new row's list is saved before the row exists, so those tokens had no row to land on. Computed, not
    stored: a theme another row already follows has had its tokens counted by that row, and counting them
    again would double them.
    """
    if theme is None or not theme.ai_tokens:
        return 0
    others = session.query(Collection.id).filter(Collection.theme_id == theme.id)
    if exclude_id is not None:
        others = others.filter(Collection.id != exclude_id)
    return 0 if others.first() else int(theme.ai_tokens)


def reject_duplicate_name(
    session: Session,
    secrets: SecretBox | None,
    template: str,
    *,
    exclude_slug: str = "",
    build: str = "",
    fallback_name: str = "",
    media: str = "both",
    library_keys: Iterable[str | int] = (),
    already_clashing: frozenset[str] = frozenset(),
    theme: ThemeSpec | None = None,
) -> None:
    """Refuse a row title another row is already titled from — see `reconcile.rows_titled_from` for
    what "already titled from" means and why the `name` column is the wrong thing to compare.

    ``template`` is the EFFECTIVE template being proposed (`name_template or name`), not the raw name:
    a row that carries its own template is titled from that, so changing only its `name` cannot clash
    with anything, and changing only its `name_template` very much can.

    ``media``/``library_keys`` are where the row builds: a title only has to be unique among rows that
    could build in one library with it (issue #121). ``already_clashing`` holds the slugs this row
    clashed with BEFORE the edit, which are not refused again — the rule is "no NEW clashes".
    """
    clash = next(
        (
            row
            for row in reconcile.rows_titled_from(
                session,
                template,
                secrets=secrets,
                exclude_slug=exclude_slug,
                build=build,
                fallback_name=fallback_name,
                media=media,
                library_keys=library_keys,
                theme=theme,
            )
            if row.slug not in already_clashing
        ),
        None,
    )
    if clash is None:
        return
    # Name the row by SLUG as well. The clashing row's `name` is usually the very string being
    # rejected, so the message read "'Friday Films' is already the title of the row 'Friday Films'" —
    # a tautology that named nothing the owner could go and find.
    whose = (
        "your default row, whose title is the template in Settings → Defaults"
        if clash.slug == DEFAULT_SLUG
        else f"the row {clash.name!r} ({clash.slug})"
    )
    # Name the FIELD that collided, not just the row. Quoting only the row name ("'More like {top_seed}' is already
    # the title of …") on a fallback clash sends the operator to the box that isn't the problem.
    culprit = template
    where = "name"
    if fallback_name and reconcile.title_key(fallback_name) in reconcile.row_title_keys(
        session, clash, secrets, catalogue=load_catalogue(session)
    ):
        culprit = fallback_name
        where = "\u201cName for new people\u201d"
    raise HTTPException(
        status_code=422,
        detail=f"{culprit!r} is already the title of {whose}, which can build in the same library. "
        f"Rows in one library need different titles. Pick a different {where} "
        "or build the two rows in different libraries.",
    )


#: PATCH fields that can move a row's title for a person, or the libraries and people it shares with another row.
TITLE_MOVING_FIELDS = {
    "name",
    "name_template",
    "media",
    "library_keys",
    "audience",
    "audience_user_ids",
    "theme_mode",
    "theme_id",
    "enabled",
    "fallback_name",
}


def reject_new_person_title_clash(
    session: Session,
    secrets: SecretBox | None,
    collection: Collection,
    body: CollectionIn,
    sent: set[str],
    *,
    media: str,
    library_keys: list[str],
    theme: ThemeSpec | None,
) -> None:
    """422 when this edit would give one person two rows of one title in a library both build in.

    An explore row wears each person's own theme, which the server-wide title check never sees (#121). So the
    edit is judged per person: the clashes that exist now against those that would exist after it. Only a clash
    the edit ADDS is refused, so a row that already clashes stays editable for anything unrelated.
    """
    account_by_user, audience_by_collection = context_builder.ContextBuilder.audience_maps(session)
    audience_sent = bool(sent & {"audience", "audience_user_ids"})
    if audience_sent:
        subset = (body.audience if "audience" in sent else collection.audience) == "subset"
        members = audience_after_set(session, collection, body)
        accounts = frozenset(account_by_user[uid] for uid in members if uid in account_by_user) if subset else None
    else:
        accounts = reconcile.frozenset_or_none(
            context_builder.ContextBuilder.subset_audience(collection, account_by_user, audience_by_collection)
        )
    theme_mode = body.theme_mode if "theme_mode" in sent else collection.theme_mode
    after = reconcile.RowView(
        slug=collection.slug,
        name=collection.name,
        template=merged_template(collection, body, sent),
        fallback_name=(body.fallback_name if "fallback_name" in sent else collection.fallback_name) or "",
        media=media or "both",
        library_keys=tuple(str(k) for k in library_keys),
        audience=accounts,
        base_theme=theme,
        explore=theme_mode == "explore",
        row_id=collection.id,
    )
    clash = reconcile.new_person_clash(session, secrets, collection, after)
    if clash is None:
        return
    other, person, title = clash
    who = person.display_name
    raise HTTPException(
        status_code=422,
        detail=f"{title!r} would be the title of this row for {who}"
        f" and of the row {other.name!r} ({other.slug}) too, in a library both build in. "
        "Rows in one library need different titles. Pick a different name, theme or library.",
    )


def unique_slug(session: Session, base: str) -> str:
    """A slug no row has now AND no history still names.

    The slug is a row's identity in every history table, and deleting a row frees it in `collections`
    alone. A new row that took it over inherited the deleted row's last picks (redelivered as "not due
    to rebuild"), its delivery ledger, its shared-row picks and watch credits, and its queued requests —
    seen live on 2026-09-13. A delivered row's history is kept (run pruning leaves picks, deliveries and
    watch credits alone), so in practice its slug stays reserved for good.

    Skipped/pending run outcomes and retained delivery snapshots also reserve the identity even
    when no pick or current delivery remains. Otherwise a replacement inherits another row's reports.

    A pending `row.reconcile` for the slug counts too, including one inside `assistant.converge`.
    DELETE queues it before dropping the row, and it
    cannot start while a run is in flight — a run that still holds the old row, and persists its picks
    under the slug as each person finishes. When the job does start it removes by the slug's ledger
    keys, which would by then be the NEW row's collections.

    The default row's slug is never handed out: `picked` makes a row the default one everywhere,
    titled from the global template and credited with legacy picks stored under a blank slug.
    """
    base = base if base not in RESERVED_SLUGS | {DEFAULT_SLUG} else f"{base}_row"
    columns = (
        Collection.slug,
        PickRow.collection_slug,
        Delivery.collection_slug,
        RunSharedRow.collection_slug,
        SharedRowWatch.collection_slug,
        RequestCandidate.row_slug,
        RowDeliverySnapshot.collection_slug,
    )

    def is_taken(slug: str) -> bool:
        if any(session.query(column).filter(column == slug).first() is not None for column in columns):
            return True
        # These are structured JSON identities, not free text. Bind the exact slug so
        # punctuation and prefix matches cannot attach one row's history to another.
        histories = (
            "SELECT 1 FROM run_users, json_each(run_users.rows_considered) AS outcome "
            "WHERE outcome.key = :slug LIMIT 1",
            "SELECT 1 FROM runs, json_each(runs.stats, '$.expected_rows') AS expected "
            "WHERE expected.type = 'object' AND json_extract(expected.value, '$.slug') = :slug LIMIT 1",
            "SELECT 1 FROM jobs, json_each(jobs.payload, '$.steps') AS step "
            "WHERE jobs.kind = 'assistant.converge' AND jobs.status IN ('queued', 'running') "
            "AND step.type = 'object' AND json_extract(step.value, '$.kind') = 'row.reconcile' "
            "AND json_extract(step.value, '$.payload.slug') = :slug LIMIT 1",
        )
        if any(session.execute(text(query), {"slug": slug}).first() is not None for query in histories):
            return True
        pending_removal = session.query(Job.id).filter(
            Job.kind == "row.reconcile",
            Job.status.in_(("queued", "running")),
            func.json_extract(Job.payload, "$.slug") == slug,
        )
        return pending_removal.first() is not None

    return dedupe_slug(base, is_taken)


def set_audience(session: Session, collection: Collection, body: CollectionIn) -> None:
    """Replace this row's audience with the requested user ids, refusing any that don't exist
    (see :func:`validate_audience_ids`) before anything is deleted."""
    validate_audience_ids(session, body)
    members = audience_after_set(session, collection, body)  # read before the delete: it may be the stored list
    session.query(CollectionAudience).filter_by(collection_id=collection.id).delete()
    for user_id in members:
        session.add(CollectionAudience(collection_id=collection.id, user_id=user_id))


def audience_after_set(session: Session, collection: Collection, body: CollectionIn) -> list[int]:
    """The membership :func:`set_audience` leaves behind, deduped and in request order.

    Each half of the audience comes from the request when the request sent it and from the row when it
    did not, so a PATCH naming only the people, or only "subset", never reads the other half's default.
    """
    sent = body.model_fields_set
    if (body.audience if "audience" in sent else collection.audience) != "subset":
        return []
    if "audience_user_ids" in sent:
        return list(dict.fromkeys(body.audience_user_ids))  # dedupe, keep order
    stored = session.query(CollectionAudience.user_id).filter_by(collection_id=collection.id)
    return sorted(user_id for (user_id,) in stored)


def validate_audience_ids(session: Session, body: CollectionIn) -> None:
    """Refuse an audience naming a user who does not exist.

    Its own function so the PATCH handler can run it before its first write, and so a preview, which
    writes nothing, refuses the same ids the save would.

    Raises:
        HTTPException: 422 naming the unknown ids. `CollectionAudience.user_id` is a foreign key and
            the connection runs with ``PRAGMA foreign_keys=ON``, so an unknown id otherwise surfaces
            as an `IntegrityError` at commit — an unhandled 500 carrying a SQL string, where every
            other bad input on this router is a 422. And on a SHARED row this list decides who is
            excluded from the share filter, so silently dropping an unrecognised id is the wrong
            direction to fail in.
    """
    if "audience" in body.model_fields_set and body.audience != "subset":
        return
    wanted = list(dict.fromkeys(body.audience_user_ids))
    if not wanted:
        return
    known = {user_id for (user_id,) in session.query(User.id).filter(User.id.in_(wanted)).all()}
    if unknown := [user_id for user_id in wanted if user_id not in known]:
        raise HTTPException(status_code=422, detail=f"No such user(s): {unknown}. The audience must be existing users.")


def known_seasons(slugs: list[str], *, catalogue: seasons_mod.Catalogue) -> list[str]:
    """Known seasons only, de-duplicated and in calendar order, so equal choices compare equal.

    In the handlers rather than a field validator on ``CollectionIn``: the catalogue holds the owner's own
    seasons (issue #137), which live in the database, and a validator has no session to read them with.
    """
    try:
        return seasons_mod.normalise_slugs(slugs, catalogue=catalogue)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


#: This row's own request floors and Arr target; null on any of them means inherit the global. Named once
#: for create and edit alike: the create constructor listed columns by hand and missed every one of these.
REQUEST_COLUMNS = (
    "req_min_rating",
    "req_min_votes",
    "req_min_demand",
    "req_min_year",
    "req_max_year",
    "req_auto_send",
    "req_auto_min_demand",
    "req_auto_min_rating",
    "req_max_per_row",
    "req_radarr_quality_profile_id",
    "req_radarr_root_folder",
    "req_sonarr_quality_profile_id",
    "req_sonarr_root_folder",
    "req_sonarr_monitor",
    "req_season_count",
    "req_language_mode",
    "req_preferred_languages",
    "req_min_rating_other",
    "req_skip_library_keys",
    "req_auto_user_tag",
)


# Columns a PATCH may set directly, name (needs a dup check) and audience (needs shaping)
# handled separately.
PATCHABLE_COLUMNS = (
    "build",
    "audience",
    "enabled",
    "schedule",
    "size",
    "media",
    "sort_order",
    "name_template",
    "fallback_name",
    # Reach Plex on the row's next run, like its poster — they owe Plex nothing at save time.
    "description",
    "sort_title_prefix",
    "min_watchers",
    "request_tag",
    "candidate_sources",
    "watched_pct",
    "rewatch",
    "rewatch_cooldown_days",
    "requests_row",
    "requests_window_days",
    "requests_tag_pattern",
    "requests_early_refresh",
    "watchlist_row",
    "unstarted_only",
    "refresh_days",
    "idle_hold_days",
    "recency",
    "recent_count",
    "favourite_count",
    "older_count",
    "max_seeds",
    "max_runtime",
    "min_year",
    "max_year",
    "min_rating",
    "cold_start",
    "seed_window",
    *REQUEST_COLUMNS,
    "pick_order",
    "sorted_by",
    "placement",
    "placement_friends",
    "show_days",
    "seasons",
    "season_lead_days",
    "season_after_days",
    "pin_top",
    "library_keys",
    "theme_id",
    *EXPLORE_COLUMNS,
)


def stranded_sections(
    sections: list | None,
    *,
    old_media: str,
    old_keys: list[str],
    new_media: str,
    new_keys: list[str],
) -> set[str] | None:
    """Section keys this row USED to deliver into and no longer does.

    Narrowing a row is not the same as removing it: the collections in the libraries it still targets
    are live. So the set is a difference, computed with the engine's own `target_sections` so it can
    never drift from where delivery actually writes.

    Args:
        sections: The server's libraries, or None when they could not be read.
        old_media: The row's media before.
        old_keys: Its library keys before ([] = every library of the media type).
        new_media: The media after.
        new_keys: The library keys after.

    Returns:
        Empty when the row widened or nothing moved. None when the scope moved and ``sections`` is missing
        or empty: not knowing which libraries exist must never read as "nothing to remove" or "everything".
    """
    if (old_media, sorted(old_keys)) == (new_media, sorted(new_keys)):
        return set()
    if not sections:
        return None

    def targeted(media: str, keys: list[str]) -> set[str]:
        spec = RowSpec(slug="", name_template="", size=0, media=media, library_keys=list(keys))
        return {str(s.key) for s in target_sections(sections, spec)}

    return targeted(old_media, old_keys) - targeted(new_media, new_keys)


def apply_row_patch(
    session: Session,
    secrets: SecretBox | None,
    collection: Collection,
    body: CollectionIn,
    sent: set[str],
    *,
    is_default: bool,
    default_rename_to: str,
    actor: dict | None = None,
) -> None:
    """Write a validated PATCH onto the row. Every write the handler makes, and nothing else.

    Split out so the handler reads validate → (preview and stop) → apply: a preview must write nothing
    and hold no write transaction, so every write sits on this side of that line.

    Args:
        session: Open session; the caller commits.
        secrets: Secret store, for `SettingsStore`.
        collection: The row to write onto.
        body: The validated edit.
        sent: ``body.model_fields_set`` — only these fields move.
        is_default: Whether this is the DEFAULT row, whose title is a global setting.
        default_rename_to: The new global ``row.name_template`` a default-row rename resolved to,
            or "" for every other edit. Resolved by the caller before the preview branch.
    """
    was_requests_row = bool(collection.requests_row)  # read before the column loop overwrites it
    if default_rename_to:
        SettingsStore(session, secrets).set_in_transaction("row.name_template", default_rename_to)
    elif "name" in sent and not is_default:
        collection.name = body.name
    for column in PATCHABLE_COLUMNS:
        if column in sent:
            # The DEFAULT row must never carry its own `name_template`: its title IS the global
            # `row.name_template`, written just above, and every reader takes it from there, so a
            # stored value would only go stale. The rename screen sends `name` and `name_template`
            # together, which is right for every other row, so the guard belongs here rather than
            # in one caller.
            if column == "name_template" and is_default:
                continue
            setattr(collection, column, getattr(body, column))
    if not collection.requests_row:
        collection.requests_early_refresh = False  # only a requests row has requests to wait for
    elif not was_requests_row and "requests_early_refresh" not in sent:
        collection.requests_early_refresh = True  # a row turned into a requests row starts on
    if "theme_id" in sent and body.theme_id is None:
        # Without a theme the row is no longer an AI row, and these exist only on one.
        for column, default in EXPLORE_DEFAULTS.items():
            setattr(collection, column, default)
    if "schedule" in sent:
        collection.schedule = body.schedule.strip()  # a whitespace-only cron means "no schedule"
    if "poster" in sent:
        collection.poster = body.poster.model_dump()
        mode = body.poster.mode or "default"
        add_audit(session, "collection.poster", "info", slug=collection.slug, mode=mode, actor=actor)
    if "ai_instructions" in sent:
        collection.prompt = stored_instructions(body.ai_instructions)
        add_audit(
            session,
            "collection.ai_instructions",
            "info",
            slug=collection.slug,
            mode=body.ai_instructions.mode,
            chars=len(body.ai_instructions.text.strip()),
            actor=actor,
        )
    if "hub_anchor" in sent:
        collection.hub_anchor = {k: v.model_dump() for k, v in body.hub_anchor.items()}
    if sent & {"audience", "audience_user_ids"}:
        set_audience(session, collection, body)


def merged_template(collection: Collection, body: CollectionIn, sent: set[str]) -> str:
    """This row's effective title template once the PATCH lands.

    Delivery renders from ``name_template or name``, and a PATCH may send either half — so both are
    taken from the request when the request sent them and off the row when it did not. One
    definition because the duplicate-title check and the rename plan must agree on the title: a check
    that disagrees with the rename is a check of nothing.
    """
    return (body.name_template if "name_template" in sent else collection.name_template) or (
        body.name if "name" in sent else collection.name
    )


def row_snapshot(session: Session, collection: Collection) -> dict:
    """The fields a row edit is judged on, read off the row as it stands right now.

    Taken once before the patch and once after, so `plan_row_changes` compares two like-for-like
    pictures instead of the handler tracking eleven "did this change?" flags down its own body.
    """
    if collection.audience == "everyone":
        # "everyone" is not a stable set — it resolves to whoever is on the roster at this moment,
        # which is what makes a row switched from a subset to everyone drop nobody.
        audience = frozenset(user_id for (user_id,) in session.query(User.id).all())
    else:
        audience = frozenset(
            a.user_id for a in session.query(CollectionAudience).filter_by(collection_id=collection.id)
        )
    return {
        "slug": collection.slug,
        "build": collection.build,
        "enabled": bool(collection.enabled),
        # Narrowing either of these — "both" media down to movies only, or dropping a library from the
        # list — leaves the collections in the libraries it walked away from with nothing to ever
        # revisit them: delivery no longer targets those libraries, so they are never refreshed, never
        # removed, and re-promoted every run by promotion's no-spec fallback.
        "media": collection.media,
        "libraries": tuple(str(k) for k in (collection.library_keys or [])),
        "audience": audience,
        "poster_mode": (collection.poster or {}).get("mode") or "",
        "show_days": tuple(collection.show_days or []),
        "calendar": (
            tuple(collection.seasons or []),
            collection.season_lead_days,
            collection.season_after_days,
        ),
    }


def projected_snapshot(session: Session, collection: Collection, body: CollectionIn, sent: set[str]) -> dict:
    """What :func:`row_snapshot` WOULD return after this PATCH, computed without touching the row.

    The dry-run counterpart to `row_snapshot`, and deliberately NOT "apply it and roll back": a
    preview must write nothing and hold no write transaction.

    Every field here is one `row_snapshot` reads, resolved the way the apply path resolves it. A
    projection that drifts is a preview that lies about a deletion, which is worse than no preview at
    all, so `test_a_dry_run_projects_exactly_what_the_real_patch_produces` runs both over the matrix
    `plan_row_changes` branches on. Every row in that matrix is `audience="everyone"`, so the subset
    branch is pinned separately in `test_api_collections_audience_merge.py`.

    Args:
        session: Open session, for resolving the audience against the roster.
        collection: The row as it stands, unmodified.
        body: The requested edit.
        sent: ``body.model_fields_set`` — a PATCH only moves the fields it actually sent.

    Returns:
        The same shape `row_snapshot` returns.

    The caller must have run `validate_audience_ids` first; this projects a VALID edit and does not
    re-check one.
    """
    before = row_snapshot(session, collection)
    # The row's `audience` column takes the request's value only when the request sent it...
    audience_kind = body.audience if "audience" in sent else collection.audience
    if audience_kind == "everyone":
        # ...and "everyone" ignores the membership table entirely, resolving to whoever is on the
        # roster right now — which is what makes a row switched to everyone drop nobody.
        audience = frozenset(user_id for (user_id,) in session.query(User.id).all())
    elif sent & {"audience", "audience_user_ids"}:
        # The same function the save writes the membership with, so the preview cannot disagree with it.
        audience = frozenset(audience_after_set(session, collection, body))
    else:
        audience = before["audience"]
    return {
        "slug": collection.slug,
        "build": body.build if "build" in sent else before["build"],
        "enabled": bool(body.enabled) if "enabled" in sent else before["enabled"],
        "media": body.media if "media" in sent else before["media"],
        "libraries": tuple(str(k) for k in body.library_keys) if "library_keys" in sent else before["libraries"],
        "audience": audience,
        "poster_mode": (body.poster.mode or "") if "poster" in sent else before["poster_mode"],
        "show_days": tuple(body.show_days) if "show_days" in sent else before["show_days"],
        "calendar": (
            tuple(body.seasons) if "seasons" in sent else before["calendar"][0],
            body.season_lead_days if "season_lead_days" in sent else before["calendar"][1],
            body.season_after_days if "season_after_days" in sent else before["calendar"][2],
        ),
    }


def row_change(
    before: dict, after: dict, *, template_before: str, template_after: str, defer_rename: bool
) -> RowChange:
    """The before/after pair the planner reads, built the same way for a save and for a preview.

    One construction site on purpose: the two paths differ only in how ``after`` was obtained, and a
    second copy of this mapping is a place for a preview to describe a different edit from the one
    the save performs.
    """
    return RowChange(
        slug=before["slug"],
        build_before=before["build"],
        build_after=after["build"],
        enabled_before=before["enabled"],
        enabled_after=after["enabled"],
        media_before=before["media"],
        media_after=after["media"],
        libraries_before=before["libraries"],
        libraries_after=after["libraries"],
        audience_before=before["audience"],
        audience_after=after["audience"],
        template_before=template_before,
        template_after=template_after,
        poster_mode_before=before["poster_mode"],
        poster_mode_after=after["poster_mode"],
        days_before=before["show_days"],
        days_after=after["show_days"],
        calendar_before=before["calendar"],
        calendar_after=after["calendar"],
        defer_rename=defer_rename,
    )
