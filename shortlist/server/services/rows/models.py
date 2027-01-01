"""The shape of a row as a caller sends it, and the closed sets its fields accept."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from shortlist.engine.models import (
    COLD_STARTS,
    LANGUAGE_MODES,
    MAX_LIST_ROW_SIZE,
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
    SONARR_MONITOR_MODES,
    SORTED_BY_SHORTLIST,
    SORTERS,
    TitlesFrom,
    max_row_size,
)
from shortlist.engine.picking.web_guidance import INSTRUCTION_MODES, MAX_INSTRUCTIONS_CHARS
from shortlist.engine.rows.order import ROW_ORDERS
from shortlist.engine.rows.placeholders import refusal
from shortlist.engine.themes import seasons as seasons_mod
from shortlist.server.schema_base import StrictRequestModel

#: Longest collection title, placeholders included.
MAX_TITLE_CHARS = 512
BUILDS = {"per_person", "shared"}


AUDIENCES = {"everyone", "subset"}


MEDIA = {"movie", "show", "both"}


# "off" = neither surface. promote() browse-hides unconditionally, so an "off" row still exists and
# stays reachable from the library's Collections tab — it just claims no Home or Recommended slot.
PLACEMENTS = {"both", "home", "library", "off"}


#: How a row's picks are ordered in the delivered collection.
ORDERS = frozenset(ROW_ORDERS)


# "" (Plex default), "upload", "text" (built-in Pillow), "ai" (image model).
POSTER_MODES = {"", "upload", "text", "ai"}


def size_refusal(row) -> str:
    """Why this row can't hold as many titles as asked, worded once for a row's size and one person's."""
    most = max_row_size(row)
    refusal = f"This row can hold up to {most} titles. Choose {most} or fewer."
    if most < MAX_LIST_ROW_SIZE:
        refusal += f" Only a From your watchlist or Your requests row can hold more, up to {MAX_LIST_ROW_SIZE}."
    return refusal


def closed_set(values: frozenset[str] | set[str], default: str, description: str) -> Field:
    """A string field whose accepted values are ADVERTISED in the OpenAPI schema.

    `validate_row` below is what actually rejects a bad value, and it stays the enforcement point — it
    raises one plain-English 422 naming the valid options, which a Pydantic enum error does not.
    But a schema that says only `str` is a schema that lies by omission: the SPA's types are
    generated from it, so every one of these closed sets arrived in TypeScript as a bare `string`
    and the UI had to re-declare the union by hand to get any checking at all.
    Sorted so the emitted schema is stable — `tests/unit/server/test_openapi_snapshot.py` compares it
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


#: How long a poster's title and subtitle can be. The setup wizard cuts a row's name to it.
POSTER_TITLE_MAX = 120


class PosterIn(StrictRequestModel):
    """A row's custom poster settings.

    `mode` "" leaves Plex artwork alone. "upload" uses the image stored through the upload endpoint. "text"
    renders `title` and `subtitle` with the built-in text renderer (no AI). "ai" renders them with the AI
    provider's image model. The text fields accept the row-name placeholders {user}, {library_name} and
    {top_seed}.
    """

    mode: str = closed_set(POSTER_MODES, "", 'Poster source; "" leaves Plex artwork alone.')
    title: str = Field(default="", max_length=POSTER_TITLE_MAX)
    subtitle: str = Field(default="", max_length=POSTER_TITLE_MAX)
    style: str = Field(default="", max_length=400)

    @field_validator("mode", mode="before")
    @classmethod
    def _current_mode_name(cls, mode: object) -> object:
        """API clients were told to send "generate", the old name of "ai", so it is translated here and
        nowhere else."""
        return "ai" if mode == "generate" else mode


class AiInstructionsIn(StrictRequestModel):
    """What AI web search should look for on this row.

    `default` uses the built-in wording plus the server-wide instructions. `add` appends `text` to them.
    `own` replaces them.
    """

    # Issue #138.

    mode: str = closed_set(set(INSTRUCTION_MODES), "default", "AI instructions must be default, add or own")
    text: str = Field(default="", max_length=MAX_INSTRUCTIONS_CHARS)


#: What an AI agent row may look at besides the library.
AgentTool = Literal["trending", "web", "popular", "similar", "watchlist"]


class RowTriggerIn(StrictRequestModel):
    """One kind of finished watch that refreshes a row early."""

    event: Literal["finished_film", "finished_episode", "finished_season", "finished_show"] = Field(
        description="A film, any episode, or the last episode someone had left of a season or a show."
    )
    genres: list[str] = Field(default_factory=list, description="Genres genre_rule applies to; [] is any genre.")
    genre_rule: Literal["only", "except"] = Field(
        default="only", description="Only titles with one of genres, or every title except those."
    )
    libraries: list[str] = Field(
        default_factory=list,
        description="Only titles from these library keys; [] is the libraries the row builds in.",
    )
    any_library: bool = Field(default=False, description="Titles from every library count, whatever libraries says.")
    in_row: bool = Field(default=False, description="Only when the title was in this row.")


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
        default=15,
        ge=MIN_ROW_SIZE,
        le=MAX_LIST_ROW_SIZE,
        description=f"How many titles the row holds in each library: up to {MAX_ROW_SIZE}, or {MAX_LIST_ROW_SIZE} on a "
        "watchlist or requests row.",
    )
    media: str = closed_set(MEDIA, "both", "Which library types this row builds in.")
    sort_order: int = Field(default=0, description="The row's place in your Rows order, lowest first.")
    name_template: str = Field(
        default="",
        max_length=MAX_TITLE_CHARS,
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
    hide_watched: bool = Field(
        default=False,
        description=(
            "Plex hides from each person the titles they have finished. Only on a row Plex sorts that is not a "
            "watch it again or Titles to ask for row."
        ),
    )
    popular_days: Literal[30, 90] | None = Field(
        default=None,
        description="On a shared row, count only what people watched in this many days. Null counts all time.",
    )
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

    # A row of stand-in clips of titles the server lacks, built in the libraries that hold the clips.
    trailer_row: bool = Field(
        default=False,
        description=(
            "Make this a Titles to ask for row: clips of titles the server does not have, which a person adds to their "
            "Plex Watchlist to ask for. Turning on Row in Plex under Settings, Requests adds one."
        ),
    )
    titles_from: TitlesFrom = Field(
        default="rows",
        description=(
            "Where a Titles to ask for row's titles come from: rows (what each person's rows found that the server "
            "does not have), ai (the AI searches for titles for each person) or both (the AI looks when someone has "
            "few left). ai and both need a connected AI."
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
    theme_mode: Literal["fixed", "explore", "agent"] = Field(
        default="fixed",
        description=(
            "fixed keeps one theme; explore picks a new one for each person on a schedule; agent is an AI agent "
            "row, whose list the AI makes from agent_prompt by looking things up."
        ),
    )
    agent_prompt: str = Field(
        default="",
        max_length=2000,
        description=(
            "What an AI agent row should do, in 10 to 2000 characters. On a Titles to ask for row, what the AI looks "
            "for when it picks titles; empty goes by what each person watches."
        ),
    )
    agent_scope: Literal["everyone", "person"] = Field(
        default="everyone",
        description="Who an AI agent row's list is for: everyone (build shared) or each person (build per_person).",
    )
    agent_tools: list[AgentTool] = Field(
        default_factory=list,
        description=(
            "What an AI agent row may look at besides the library: trending (TMDB charts), web (web search), popular "
            "(what several people here watch), similar (titles like one it names) and watchlist (that "
            "person's Plex Watchlist; only when the list is for each person)."
        ),
    )
    agent_history: int = Field(
        default=50,
        ge=10,
        le=200,
        description="How many of a person's newest watched titles the AI reads, when the list is for each person.",
    )
    agent_ask_missing: bool = Field(
        default=False,
        description=(
            "The AI may also name titles your libraries don't have. They wait on the Requests page and are never "
            "sent without you."
        ),
    )
    triggers: list[RowTriggerIn] = Field(
        default_factory=list,
        max_length=12,
        description="Refresh this row soon after someone in its audience finishes something; [] is never.",
    )
    trigger_gap_minutes: int | None = Field(
        default=None,
        ge=1,
        le=10080,
        description="Least time between those refreshes. Null is 10 (per person), 60 (shared) or 720 (AI agent). "
        "At least 60 on a shared row.",
    )
    agent_max_steps: int = Field(
        default=10, ge=4, le=30, description="Most AI replies for one list; one reply can look up several things."
    )
    agent_max_searches: int = Field(default=6, ge=1, le=20, description="Most web searches for one list.")
    agent_max_tokens: int = Field(
        default=150_000, ge=20_000, le=500_000, description="No further AI call once a list has used this many tokens."
    )
    explore_brief: str = Field(
        default="", max_length=500, description="What kind of themes Explore should look for; blank lets the AI choose."
    )
    theme_days: int | None = Field(
        default=None,
        ge=1,
        le=90,
        description="How many days a theme (Explore) or an agent row's list lasts; null is 7.",
    )
    min_titles: int | None = Field(
        default=None,
        ge=2,
        le=MAX_ROW_SIZE,
        description="Explore and Titles to ask for: not shown in a library with fewer titles than this; null is off.",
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

    @field_validator("agent_tools")
    @classmethod
    def _check_agent_tools(cls, tools: list[str]) -> list[str]:
        return list(dict.fromkeys(tools))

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
