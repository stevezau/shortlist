"""Authoritative row-template catalog shared with the frontend and assistants."""

from __future__ import annotations

from copy import deepcopy

from shortlist.engine.themes.season_names import DEFAULT_ROW_LANGUAGE
from shortlist.server.catalogs.models import Capability, RowTemplateDefinition
from shortlist.server.catalogs.row_names import (
    DEFAULT_ROW,
    MOVIE_NIGHT,
    ROW_NAMES,
    WATCHED_AT_HOME,
    WATCHED_AT_HOME_NAME,
    row_name,
)
from shortlist.server.services.rows.models import CollectionIn, RowTriggerIn
from shortlist.server.settings_store import DEFAULTS

# The row fields a new assistant row takes, in the order the frontend and assistants list them. Browser-only
# transient controls such as defer_rename are deliberately absent: template values must be round-trippable.
_ROW_FIELDS = (
    "name",
    "build",
    "audience",
    "audience_user_ids",
    "enabled",
    "schedule",
    "size",
    "media",
    "sort_order",
    "name_template",
    "fallback_name",
    "description",
    "sort_title_prefix",
    "min_watchers",
    "request_tag",
    "candidate_sources",
    "library_keys",
    "watched_pct",
    "rewatch",
    "rewatch_cooldown_days",
    "requests_row",
    "requests_window_days",
    "requests_tag_pattern",
    "requests_early_refresh",
    "watchlist_row",
    "trailer_row",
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
    "seed_window",
    "pick_order",
    "sorted_by",
    "hide_watched",
    "popular_days",
    "triggers",
    "trigger_gap_minutes",
    "placement",
    "placement_friends",
    "show_days",
    "seasons",
    "season_lead_days",
    "season_after_days",
    "hub_anchor",
    "poster",
    "ai_instructions",
    "theme_id",
    "theme_mode",
    "agent_prompt",
    "agent_scope",
    "agent_tools",
    "agent_max_steps",
    "agent_max_tokens",
    "agent_max_searches",
    "agent_history",
    "agent_ask_missing",
    "explore_brief",
    "theme_days",
    "min_titles",
    "refresh_share",
    "repeat_cooldown_days",
    "avoid_rows",
)
# The model requires a name, so it has no default there: a blank one stands for "not chosen yet".
_MODEL_DEFAULTS = {"name": "", **CollectionIn.model_construct().model_dump()}


def _refresh_on(event: str) -> dict:
    """A trigger with every field at its default, as the editor holds it."""
    return RowTriggerIn(event=event).model_dump()


# Template values are deliberately partial; effective_values resolves them over this mapping for
# assistant planning.
ROW_INPUT_DEFAULTS: dict[str, object] = {key: _MODEL_DEFAULTS[key] for key in _ROW_FIELDS}

# The browser's ``CollectionInput`` also carries this transient request control so its normal
# create form can use the REST endpoint without supplying a special-case value.  It is not a
# stored row field and must stay out of the assistant catalog, template effective values, and
# row-plan input contract above.
BROWSER_ROW_INPUT_DEFAULTS: dict[str, object] = {**ROW_INPUT_DEFAULTS, "defer_rename": False}

# Fields whose description an assistant needs beyond what `CollectionIn` advertises.
_ROW_FIELD_DESCRIPTIONS: dict[str, str] = {
    "enabled": "Whether the row is active. Assistant-created rows default to inactive until explicitly enabled.",
    "schedule": "Five-field cron in the installation timezone. The stored cron is inactive while enabled is false.",
    "audience": "Who may receive the row: everyone, or an explicit audience_user_ids subset.",
    "audience_user_ids": "User IDs used when audience is an explicit subset; ignored when audience is everyone.",
    "library_keys": "Permitted Plex library keys used by the row.",
    "poster": "Poster source and optional text fields. Text posters use the built-in renderer and no AI.",
    "hub_anchor": "Optional placement after a row or foreign collection, or at the top of a Recommended shelf.",
    "ai_instructions": "Instructions for provider-backed web search: default, add, or own.",
}


def _build_row_field_definitions() -> dict[str, dict[str, object]]:
    """Each row field's JSON schema, from the model the assistant create adapter validates with.

    One validation contract keeps the advertised enums, bounds, unions and nested shapes the accepted ones.
    """
    canonical = CollectionIn.model_json_schema()
    schema_defs = canonical.get("$defs", {})

    def resolve(node: object) -> object:
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            return resolve(schema_defs[ref.rsplit("/", 1)[-1]])
        return {key: resolve(value) for key, value in node.items() if key != "$ref"}

    definitions: dict[str, dict[str, object]] = {}
    for key in ROW_INPUT_DEFAULTS:
        definition = resolve(canonical["properties"][key])
        definition.setdefault("default", deepcopy(ROW_INPUT_DEFAULTS[key]))
        if key in _ROW_FIELD_DESCRIPTIONS:
            definition["description"] = _ROW_FIELD_DESCRIPTIONS[key]
        definitions[key] = definition
    # Not a `CollectionIn` field: it pauses a themed row's AI top-ups.
    definitions["ai_paused"] = {
        "type": "boolean",
        "default": False,
        "description": "Stops recurring AI top-ups for a themed row while retaining its saved picks.",
        "effects": {"true": "prevents recurring provider top-ups", "false": "allows them"},
    }
    return definitions


ROW_FIELD_DEFINITIONS = _build_row_field_definitions()

# `schedule` remains the catalog's stored cron default, but creation deliberately leaves it
# inactive. This avoids implying that a newly planned row will run before activation.
MCP_CREATION_DEFAULTS = {
    "enabled": False,
    "schedule_active": False,
    "stored_schedule": ROW_INPUT_DEFAULTS["schedule"],
    "supplied_values_override_template_defaults": True,
    "description": "A planned row is inactive until explicitly enabled; supplied values replace template defaults.",
}


_ONE_ROW_EACH = "One row for each selected person."
_ONE_SHARED_ROW = "One row for the selected audience."

_TEMPLATES: tuple[dict[str, object], ...] = (
    {
        "id": "picked-for-you",
        "kind": "picked",
        "emoji": "✨",
        "title": "Picked for You",
        "summary": "Blends their recent watches",
        "description": "One row per person, built from their recent watch history.",
        "highlights": ("15 picks",),
        "values": {"name": "✨ {library_name} Picks", "build": "per_person", "size": 15},
        "required_services": ("Plex", "TMDB"),
        "prerequisites": (),
        "audience_behavior": _ONE_ROW_EACH,
    },
    {
        "id": "because-you-just-finished",
        "kind": "finished",
        "emoji": "🏁",
        "title": "Because you just finished",
        "summary": "Changes soon after they finish",
        "description": "What to watch after the last thing they finished: the rest of its series, then titles like it.",
        "highlights": ("Refreshes after a watch", "15 picks"),
        "values": {
            "name": "🏁 Because you just finished {top_seed}",
            "build": "per_person",
            "candidate_sources": ["just_finished"],
            "watched_pct": 0.0,
            "size": 15,
            "triggers": [
                _refresh_on("finished_film"),
                _refresh_on("finished_show"),
            ],
            "trigger_gap_minutes": 10,
        },
        "required_services": ("Plex", "TMDB"),
        "prerequisites": ("Each person needs a finished film or show in their watch history.",),
        "audience_behavior": "One row for each selected person, following the newest thing they finished.",
    },
    {
        "id": "because-you-watched",
        "kind": "byw",
        "emoji": "🎯",
        "title": "Because you watched…",
        "summary": "Similar to their latest watch",
        "description": "Takes their latest film and fills the row with similar ones. The row title names that film.",
        "highlights": ("Films only", "20 picks"),
        "values": {
            "name": "🎯 Because you watched {top_seed}",
            "build": "per_person",
            "max_seeds": 1,
            "recent_count": 1,
            "media": "movie",
            "size": 20,
            "refresh_days": 1,
            "seed_window": 1,
        },
        "required_services": ("Plex", "TMDB"),
        "prerequisites": ("Each person needs a recent film in their watch history.",),
        "audience_behavior": "One row for each selected person, following their latest watch.",
    },
    {
        "id": "seen-it-already",
        "kind": "again",
        "emoji": "☕",
        "title": "Watch it again",
        "summary": "Rewatches",
        "description": "Films and shows they have already finished, shown again.",
        "highlights": ("Changes slowly",),
        "values": {
            "name": "☕ {library_name} you've already seen",
            "build": "per_person",
            "rewatch": True,
            "watched_pct": 1,
            "refresh_days": 11,
            "size": 15,
        },
        "required_services": ("Plex",),
        "prerequisites": ("Each person needs finished titles in their watch history.",),
        "audience_behavior": _ONE_ROW_EACH,
    },
    {
        "id": "your-requests",
        "kind": "requests",
        "emoji": "📬",
        "title": "Your requests",
        "summary": "Requested titles now on Plex",
        "description": (
            "Titles a person requested, shown once they are on Plex. "
            "Each title leaves the row when they have watched it."
        ),
        "highlights": ("Newest first",),
        "values": {
            "name": "📬 {library_name} you asked for",
            "build": "per_person",
            "requests_row": True,
            "requests_window_days": 90,
            "requests_early_refresh": True,
            "size": 20,
        },
        "required_services": ("Plex", "Overseerr or Radarr/Sonarr request tags"),
        "prerequisites": ("Requests need to be tied to a person, through Overseerr or request tags.",),
        "audience_behavior": _ONE_ROW_EACH,
    },
    {
        "id": "from-your-watchlist",
        "kind": "watchlist",
        "emoji": "🔖",
        "title": "From your watchlist",
        "summary": "Watchlist titles now in your library",
        "description": (
            "Titles on a person's own Plex watchlist that are now in your library. "
            "Each title leaves the row when they have watched it."
        ),
        "highlights": ("Watchlist order",),
        "values": {
            "name": "🔖 {library_name} from your watchlist",
            "build": "per_person",
            "watchlist_row": True,
            "size": 20,
        },
        "required_services": ("Plex",),
        "prerequisites": ("Plex shows your list and your friends'. Overseerr covers others who signed in to it.",),
        "audience_behavior": _ONE_ROW_EACH,
    },
    {
        "id": "trailers",
        "kind": "picked",
        "emoji": "🎬",
        "title": "Titles to ask for",
        "summary": "Titles your server does not have",
        "description": (
            "Titles picked for each person that your server does not have. Adding one to their Plex Watchlist "
            "asks for it."
        ),
        "highlights": ("Clip libraries",),
        "values": {
            "name": "{library_name}: add to your Watchlist to get it",
            "build": "per_person",
            "trailer_row": True,
            "size": 15,
        },
        "required_services": ("Plex", "TMDB"),
        "prerequisites": (
            "Watchlist requests switched on under Settings, Requests, Basics, "
            "and a clip library set up under Settings, Requests, Row in Plex.",
        ),
        "audience_behavior": _ONE_ROW_EACH,
    },
    {
        "id": "fresh-finds",
        "kind": "picked",
        "emoji": "🌱",
        "title": "Fresh finds",
        "summary": "New titles each night",
        "description": "Refreshed every night with titles they have not seen.",
        "highlights": ("Nightly",),
        "values": {
            "name": "🌱 New {library_name} to try",
            "build": "per_person",
            "refresh_days": 1,
            "idle_hold_days": 0,
            "watched_pct": 0,
            "size": 15,
        },
        "required_services": ("Plex", "TMDB"),
        "prerequisites": (),
        "audience_behavior": _ONE_ROW_EACH,
    },
    {
        "id": "seasonal",
        "kind": "seasonal",
        "emoji": "🗓️",
        "title": "Seasonal",
        "summary": "Holiday films, in season",
        "description": (
            "The most-watched seasonal films on your server. The row follows the holidays you choose and is "
            "hidden between seasons."
        ),
        "highlights": (
            "Needs 2 watchers",
            "Halloween, Christmas & Valentine's, or your own",
            "Shows a month before",
        ),
        "values": {
            "name": "{season_emoji} {season} picks",
            "build": "shared",
            "min_watchers": 2,
            "media": "movie",
            "size": 15,
            "seasons": ["valentines", "halloween", "christmas"],
            "season_lead_days": 30,
            "season_after_days": 0,
            "refresh_days": 1,
            "recency": 0,
        },
        "required_services": ("Plex", "TMDB"),
        "prerequisites": ("The film library needs titles that match the chosen seasons.",),
        "audience_behavior": _ONE_SHARED_ROW,
    },
    {
        "id": "from-the-vault",
        "kind": "picked",
        "emoji": "🕰️",
        "title": "From the vault",
        "summary": "Built once, rarely changes",
        "description": "Built once and not re-picked on a schedule. Titles they watch are replaced; the rest stays.",
        "highlights": ("20 picks",),
        "values": {
            "name": "🕰️ {library_name} from the vault",
            "build": "per_person",
            "refresh_days": 0,
            "watched_pct": 0,
            "size": 20,
        },
        "required_services": ("Plex", "TMDB"),
        "prerequisites": (),
        "audience_behavior": _ONE_ROW_EACH,
    },
    {
        "id": "popular-here",
        "kind": "popular",
        "emoji": "👥",
        "title": "Popular on this server",
        "summary": "Most-watched titles, shared",
        "description": "One row for everyone, built from titles that several people have watched.",
        "highlights": ("Needs 3 watchers",),
        "values": {
            "name": "👥 Popular {library_name} on this server",
            "build": "shared",
            "min_watchers": 3,
            "popular_days": 30,
            "size": 20,
        },
        "required_services": ("Plex",),
        "prerequisites": ("At least three people must have watched a title before it qualifies.",),
        "audience_behavior": _ONE_SHARED_ROW,
    },
    {
        "id": "movie-night",
        "kind": "picked",
        "emoji": "🍿",
        "title": "Weekly films",
        "summary": "Ten films, refreshed weekly",
        "description": "Ten films picked for each person.",
        "highlights": ("Movies only", "Weekly"),
        "values": {
            "name": "🍿 Tonight's {library_name}",
            "build": "per_person",
            "media": "movie",
            "size": 10,
            "refresh_days": 7,
            "idle_hold_days": 0,
        },
        "required_services": ("Plex", "TMDB"),
        "prerequisites": ("A film library the person can see.",),
        "audience_behavior": _ONE_ROW_EACH,
    },
    {
        "id": "more-tv",
        "kind": "picked",
        "emoji": "📺",
        "title": "More TV to watch",
        "summary": "Shows they have not started",
        "description": "Series they have never opened. Shows they are part-way through are excluded.",
        "highlights": ("TV only",),
        "values": {
            "name": "📺 More {library_name} to watch",
            "build": "per_person",
            "media": "show",
            "unstarted_only": True,
            "watched_pct": 0,
            "size": 10,
        },
        "required_services": ("Plex", "TMDB"),
        "prerequisites": ("A TV library the person can see.",),
        "audience_behavior": _ONE_ROW_EACH,
    },
    {
        "id": "describe-a-row",
        "kind": "ai",
        "emoji": "🪄",
        "title": "AI row, same list",
        "summary": "A row from your own description",
        "description": (
            "Say what the row should be in your own words, like “films with a twist ending”. The AI writes one "
            "list, and each person gets the titles from it that suit them."
        ),
        "highlights": ("The AI writes the list once",),
        "values": {
            "name": "{theme_emoji} {theme}",
            "build": "per_person",
            "enabled": True,
            "size": 15,
            "recency": 0,
        },
        "required_services": ("Plex", "TMDB", "AI provider or plan"),
        "prerequisites": ("An AI provider or an AI plan must be set up to write the first list.",),
        "audience_behavior": "One row for each selected person, all picking from the same AI-written list.",
        "required_capabilities": (Capability.ROWS_CREATE, Capability.AI_GENERATE),
    },
    {
        "id": "ai-agent",
        "kind": "agent",
        "emoji": "✨",
        "title": "AI row, new list on a schedule",
        "summary": "The AI looks things up, then picks",
        "description": (
            "Say what the row should be in your own words. Each time it is due, the AI looks things up and makes "
            "a new list from titles your libraries hold."
        ),
        "highlights": ("The AI looks things up for each list",),
        "values": {
            "name": "✨ {theme}",
            "build": "shared",
            "theme_mode": "agent",
            "agent_prompt": "Films and shows people are talking about right now that we already have.",
            "agent_tools": ["trending"],
            "size": 15,
            "recency": 0,
        },
        "required_services": ("Plex", "TMDB", "AI provider or plan"),
        "prerequisites": ("An AI provider must be set up, or an AI plan when everyone gets the same list.",),
        "audience_behavior": "One shared row, or one row each when the list is made for each person.",
        "required_capabilities": (Capability.ROWS_CREATE, Capability.AI_GENERATE),
    },
)


_ENGLISH_NAMES: dict[str, str] = {
    **{str(definition["id"]): str(definition["values"]["name"]) for definition in _TEMPLATES},
    DEFAULT_ROW: DEFAULTS["row.name_template"],
    WATCHED_AT_HOME: WATCHED_AT_HOME_NAME,
}
#: Every name Shortlist has given a row, in every language, and which row it is. A movie night keeps its own.
_READY_MADE_NAMES: dict[str, str] = {
    name: key for names in (_ENGLISH_NAMES, *ROW_NAMES.values()) for key, name in names.items() if key != MOVIE_NIGHT
}


def name_in_language(name: str, language: str) -> str:
    """``name`` as Shortlist would have given it in ``language``, or ``name`` itself when the owner chose it.

    Args:
        name: A row's name, in any language Shortlist names rows in.
        language: A code from `season_names.ROW_LANGUAGES`.
    """
    key = _READY_MADE_NAMES.get(name)
    return name if key is None else row_name(key, _ENGLISH_NAMES[key], language)


def _template(definition: dict[str, object], language: str) -> RowTemplateDefinition:
    values = deepcopy(definition["values"])
    values["name"] = row_name(definition["id"], values["name"], language)
    effective = deepcopy(ROW_INPUT_DEFAULTS)
    effective.update(values)
    metadata = {key: value for key, value in definition.items() if key != "values"}
    return RowTemplateDefinition(
        **metadata,
        values=values,
        effective_values=effective,
        changed_fields=tuple(values),
        editable_fields=tuple(ROW_INPUT_DEFAULTS),
    )


def get_template_catalog(language: str = DEFAULT_ROW_LANGUAGE) -> tuple[RowTemplateDefinition, ...]:
    """Return independent typed copies of every row template.

    Args:
        language: What the rows are named in (`season_names.ROW_LANGUAGES`). The rest stays English.

    Returns:
        Templates in the frontend gallery's display order. Mutating a returned nested value cannot
        change later calls.
    """
    return tuple(_template(definition, language) for definition in _TEMPLATES)


def get_template_definition(template_id: str, language: str = DEFAULT_ROW_LANGUAGE) -> RowTemplateDefinition:
    """Return a row template or fail closed for an unknown ID.

    Args:
        template_id: Stable template identifier returned by the catalog.
        language: What the row is named in, as in `get_template_catalog`.

    Returns:
        The requested row template.

    Raises:
        KeyError: If the template is not classified in this catalog.
    """
    for template in get_template_catalog(language):
        if template.id == template_id:
            return template
    raise KeyError(f"unknown row template {template_id!r}")
