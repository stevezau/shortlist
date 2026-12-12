"""Authoritative row-template catalog shared with the frontend and assistants."""

from __future__ import annotations

from copy import deepcopy

from shortlist.engine.models import SORTED_BY_SHORTLIST
from shortlist.engine.seasons import PRESETS

from .models import Capability, RowTemplateDefinition, SeasonPresetReference

# Mirrors the persistent CollectionInput shape used for a new assistant row. Browser-only transient
# controls such as defer_rename are deliberately absent: template values must be round-trippable.
# Template values are deliberately partial; effective_values resolves them over this mapping for
# assistant planning.
ROW_INPUT_DEFAULTS: dict[str, object] = {
    "name": "",
    "build": "per_person",
    "audience": "everyone",
    "audience_user_ids": [],
    "enabled": True,
    "schedule": "30 3 * * *",
    "size": 15,
    "media": "both",
    "sort_order": 0,
    "name_template": "",
    "fallback_name": "",
    "description": "",
    "sort_title_prefix": "",
    "min_watchers": 2,
    "request_tag": "",
    "candidate_sources": [],
    "library_keys": [],
    "watched_pct": None,
    "rewatch": False,
    "rewatch_cooldown_days": 30,
    "requests_row": False,
    "requests_window_days": 90,
    "requests_tag_pattern": "",
    "requests_early_refresh": True,
    "watchlist_row": False,
    "unstarted_only": False,
    "refresh_days": None,
    "idle_hold_days": None,
    "recency": None,
    "recent_count": None,
    "favourite_count": None,
    "older_count": None,
    "max_seeds": None,
    "max_runtime": None,
    "min_year": None,
    "max_year": None,
    "min_rating": None,
    "cold_start": None,
    "req_min_rating": None,
    "req_min_votes": None,
    "req_min_demand": None,
    "req_min_year": None,
    "req_max_year": None,
    "req_auto_send": None,
    "req_auto_min_demand": None,
    "req_auto_min_rating": None,
    "req_max_per_row": None,
    "req_radarr_quality_profile_id": None,
    "req_radarr_root_folder": None,
    "req_sonarr_quality_profile_id": None,
    "req_sonarr_root_folder": None,
    "req_sonarr_monitor": None,
    "req_season_count": None,
    "req_language_mode": None,
    "req_preferred_languages": None,
    "req_min_rating_other": None,
    "req_skip_library_keys": None,
    "req_auto_user_tag": None,
    "seed_window": 1,
    "pick_order": "best",
    "sorted_by": SORTED_BY_SHORTLIST,
    "placement": "both",
    "placement_friends": "both",
    "show_days": [],
    "seasons": [],
    "season_lead_days": 30,
    "season_after_days": 0,
    "pin_top": False,
    "hub_anchor": {},
    "poster": {"mode": "", "title": "", "subtitle": "", "style": ""},
    "ai_instructions": {"mode": "default", "text": ""},
    "theme_id": None,
    "theme_mode": "fixed",
    "explore_brief": "",
    "theme_days": None,
    "refresh_share": None,
    "repeat_cooldown_days": None,
    "avoid_rows": None,
}

# The browser's ``CollectionInput`` also carries this transient request control so its normal
# create form can use the REST endpoint without supplying a special-case value.  It is not a
# stored row field and must stay out of the assistant catalog, template effective values, and
# row-plan input contract above.
BROWSER_ROW_INPUT_DEFAULTS: dict[str, object] = {**ROW_INPUT_DEFAULTS, "defer_rename": False}

# The MCP catalog needs one compact description of row values.  Keep this alongside the
# accepted defaults so the list of names cannot drift from RowIntent's creation contract.
_ROW_FIELD_DESCRIPTIONS: dict[str, str] = {
    "enabled": "Whether the row is active. Assistant-created rows default to inactive until explicitly enabled.",
    "schedule": "Five-field cron in the installation timezone. The stored cron is inactive while enabled is false.",
    "audience": "Who may receive the row: everyone, or an explicit audience_user_ids subset.",
    "audience_user_ids": "User IDs used when audience is an explicit subset; ignored when audience is everyone.",
    "library_keys": "Permitted Plex library keys used by the row.",
    "poster": "Poster source and optional text fields. Text posters use the built-in renderer and no AI.",
    "hub_anchor": "Optional placement after a row or foreign collection, or at the top of a library shelf.",
    "ai_instructions": "Instructions for provider-backed web search: default, add, or own.",
    "ai_paused": "Stops recurring AI top-ups for a themed row while retaining its saved picks.",
}


def _row_field_type(value: object) -> str:
    """Return the JSON type advertised for a row field default."""
    if value is None:
        return "string | number | boolean | object | array | null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "unknown"


def _build_row_field_definitions() -> dict[str, dict[str, object]]:
    definitions = {
        key: {
            "type": _row_field_type(value),
            "default": deepcopy(value),
            "nullable": value is None,
            "description": _ROW_FIELD_DESCRIPTIONS.get(
                key,
                "Nullable row value; null clears or inherits according to the field. Omit it to preserve "
                "the template default.",
            ),
        }
        for key, value in ROW_INPUT_DEFAULTS.items()
    }
    definitions["ai_paused"] = {
        "type": "boolean",
        "default": False,
        "description": _ROW_FIELD_DESCRIPTIONS["ai_paused"],
    }
    definitions["audience"]["enum"] = ["everyone", "explicit"]
    definitions["build"]["enum"] = ["per_person", "shared"]
    definitions["poster"]["shape"] = {
        "mode": {"type": "string", "enum": ["", "upload", "text", "ai", "generate"], "default": ""},
        "title": {"type": "string", "max_length": 120},
        "subtitle": {"type": "string", "max_length": 120},
        "style": {"type": "string", "max_length": 400},
    }
    definitions["poster"]["effects"] = {
        "text": "local rendering only; no AI or provider call",
        "ai": "provider image generation; requires the run's image allowance",
        "upload": "reuses an image uploaded through the owner UI; no URL or path is accepted",
    }
    definitions["ai_paused"]["effects"] = {"true": "prevents recurring provider top-ups", "false": "allows them"}
    definitions["hub_anchor"]["shape"] = {
        "anchor": {"type": "string", "default": ""},
        "row": {"type": "string", "default": ""},
        "before": {"type": "boolean", "default": False},
        "top": {"type": "boolean", "default": False},
        "enabled": {"type": "boolean", "default": True},
    }
    definitions["ai_instructions"]["shape"] = {
        "mode": {"type": "string", "enum": ["default", "add", "own"], "default": "default"},
        "text": {"type": "string", "default": "", "max_length": 2000},
    }
    # Replace default-inferred types with the accepted REST model's JSON schema.  The assistant
    # create adapter uses this same model after applying its inactive-row default, so this keeps
    # enums, bounds, unions and nested object shapes in one validation contract.
    from shortlist.server.services.row_editing import CollectionIn

    canonical = CollectionIn.model_json_schema()
    schema_defs = canonical.get("$defs", {})

    def resolve(node: object) -> object:
        if not isinstance(node, dict):
            return node
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            return resolve(schema_defs[ref.rsplit("/", 1)[-1]])
        return {key: resolve(value) for key, value in node.items() if key != "$ref"}

    for key in ROW_INPUT_DEFAULTS:
        property_schema = canonical.get("properties", {}).get(key)
        if property_schema is None:
            continue
        merged = resolve(property_schema)
        if isinstance(merged, dict):
            merged.setdefault("default", deepcopy(ROW_INPUT_DEFAULTS[key]))
            if key in _ROW_FIELD_DESCRIPTIONS:
                merged["description"] = _ROW_FIELD_DESCRIPTIONS[key]
            definitions[key] = merged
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
        "summary": "Overseerr requests now on Plex",
        "description": (
            "Titles a person requested in Overseerr, shown once they are on Plex. "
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
        "required_services": ("Plex", "Overseerr"),
        "prerequisites": ("Each person must have signed in to Overseerr with Plex. Anyone who hasn't gets no row.",),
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
        "title": "Movie night",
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
        "title": "Describe a row",
        "summary": "A row from your own description",
        "description": (
            "Describe a row in your own words, like “films with a twist ending”. The AI writes the list once, "
            "and Shortlist picks from it for each person every run."
        ),
        "highlights": ("The AI writes the list once",),
        "values": {
            "name": "{theme_emoji} {theme}",
            "build": "per_person",
            "enabled": True,
            "size": 15,
            "recency": 0,
        },
        "required_services": ("Plex", "TMDB", "Configured AI provider"),
        "prerequisites": ("An AI provider must be configured to write the first list.",),
        "audience_behavior": "One row for each selected person, all picking from the same AI-written list.",
        "required_capabilities": (Capability.ROWS_CREATE, Capability.AI_GENERATE),
    },
)


def _template(definition: dict[str, object]) -> RowTemplateDefinition:
    values = deepcopy(definition["values"])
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


def get_template_catalog() -> tuple[RowTemplateDefinition, ...]:
    """Return independent typed copies of every row template.

    Returns:
        Templates in the frontend gallery's display order. Mutating a returned nested value cannot
        change later calls.
    """
    return tuple(_template(definition) for definition in _TEMPLATES)


def get_template_definition(template_id: str) -> RowTemplateDefinition:
    """Return a row template or fail closed for an unknown ID.

    Args:
        template_id: Stable template identifier returned by the catalog.

    Returns:
        The requested row template.

    Raises:
        KeyError: If the template is not classified in this catalog.
    """
    for template in get_template_catalog():
        if template.id == template_id:
            return template
    raise KeyError(f"unknown row template {template_id!r}")


def get_season_preset_catalog() -> tuple[SeasonPresetReference, ...]:
    """Return descriptive references to the existing engine-owned season presets."""
    return tuple(
        SeasonPresetReference(
            key=preset.key,
            label=preset.label,
            description=preset.description,
            category=preset.category,
            note=preset.note,
        )
        for preset in PRESETS
    )
