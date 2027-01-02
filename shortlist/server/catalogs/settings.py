"""Authoritative descriptive registry for public Shortlist settings."""

from __future__ import annotations

from pydantic import JsonValue

from shortlist.engine.clients.mdblist import KNOWN_SOURCES as RATING_SOURCES
from shortlist.engine.clients.search import EXA_SEARCH_TYPES
from shortlist.engine.models import (
    COLD_STARTS,
    LANGUAGE_MODES,
    MAX_MAX_SEEDS,
    MAX_MIN_HISTORY,
    MAX_PAST_COUNT,
    MAX_RECENT_COUNT,
    MAX_REFRESH_DAYS,
    MAX_REQUEST_YEAR,
    MAX_REQUESTS_PER_RUN,
    MAX_ROW_SIZE,
    MAX_SEASON_COUNT,
    MAX_WATCHLIST_WEEKLY,
    MIN_GLOBAL_MAX_SEEDS,
    MIN_MIN_HISTORY,
    MIN_PAST_COUNT,
    MIN_RECENT_COUNT,
    MIN_ROW_SIZE,
    MIN_SEASON_COUNT,
    REQUEST_TARGETS,
    SONARR_MONITOR_MODES,
    WATCHLIST_MODES,
)
from shortlist.engine.picking.candidates import KNOWN_SOURCES, SEARCH_PROVIDERS
from shortlist.engine.themes.season_names import ROW_LANGUAGES
from shortlist.logging_config import LOG_LEVELS
from shortlist.server.catalogs.models import (
    EFFECT_CAPABILITIES,
    Capability,
    Effect,
    EffectReference,
    EffectTiming,
    NumericRange,
    ResetBehavior,
    SettingDefinition,
    SettingGroup,
    SettingOption,
    SettingPrerequisite,
    ValueType,
)
from shortlist.server.schedule_defaults import DEFAULT_CRONS
from shortlist.server.services.email import mix
from shortlist.server.services.email.message import COUNTS, IMAGE_POSITIONS, STYLES
from shortlist.server.services.email.providers import PROVIDERS
from shortlist.server.services.notify import EVENTS as NOTIFICATION_EVENTS
from shortlist.server.settings_store import DEFAULTS, EMAIL_TEMPLATES, KNOWN_KEYS, SECRET_KEYS


def _effect(kind: Effect, timing: EffectTiming, description: str) -> EffectReference:
    return EffectReference(kind=kind, timing=timing, description=description)


LOCAL = _effect(Effect.LOCAL_CONFIG, EffectTiming.IMMEDIATE, "Saves configuration in Shortlist.")
FUTURE_ROW = _effect(
    Effect.PLEX_WRITE,
    EffectTiming.FUTURE_RUN,
    "Can change row contents or placement on a later real run.",
)
FUTURE_REQUEST = _effect(
    Effect.ACQUISITION_WRITE,
    EffectTiming.FUTURE_RUN,
    "Can change which titles a later real run sends to the configured request service.",
)


def _options(
    values: tuple[str, ...] | list[str] | set[str], labels: dict[str, str] | None = None
) -> tuple[SettingOption, ...]:
    labels = labels or {}
    return tuple(SettingOption(value=value, label=labels.get(value, value)) for value in values)


def _prerequisite(key: str, values: tuple[JsonValue, ...], description: str) -> SettingPrerequisite:
    return SettingPrerequisite(key=key, values=values, description=description)


def _value_type(key: str, explicit: ValueType | None) -> ValueType:
    if explicit is not None:
        return explicit
    value = DEFAULTS.get(key, "")
    if isinstance(value, bool):
        return ValueType.BOOLEAN
    if isinstance(value, int):
        return ValueType.INTEGER
    if isinstance(value, float):
        return ValueType.NUMBER
    if isinstance(value, list):
        return ValueType.STRING_LIST
    if isinstance(value, dict):
        return ValueType.OBJECT
    return ValueType.STRING


def _capabilities(
    key: str, group: SettingGroup, effects: tuple[EffectReference, ...], extra: tuple[Capability, ...]
) -> tuple[Capability, ...]:
    """What changing a setting requires: what its group and effects imply, then ``extra``.

    Raises:
        ValueError: If ``extra`` repeats an implied capability, so that every one passed means something.
    """
    implied = [Capability.CONFIG_WRITE]
    for effect in effects:
        implied.extend(EFFECT_CAPABILITIES[effect.kind])
    if group is SettingGroup.SCHEDULES:
        implied.append(Capability.SCHEDULES_WRITE)
    if redundant := [capability.value for capability in extra if capability in implied]:
        raise ValueError(f"{key}: capabilities already implied, leave them out: {redundant}")
    return tuple(dict.fromkeys((*implied, *extra)))


def _setting(
    key: str,
    label: str,
    description: str,
    group: SettingGroup,
    *,
    value_type: ValueType | None = None,
    options: tuple[SettingOption, ...] = (),
    range: NumericRange | None = None,
    nullable: bool = False,
    reset_behavior: ResetBehavior | None = None,
    prerequisites: tuple[SettingPrerequisite, ...] = (),
    assistant_writable: bool = True,
    effects: tuple[EffectReference, ...] = (LOCAL,),
    capabilities: tuple[Capability, ...] = (),
) -> SettingDefinition:
    has_default = key in DEFAULTS
    secret = key in SECRET_KEYS
    if reset_behavior is None:
        reset_behavior = ResetBehavior.RESTORE_DEFAULT if has_default else ResetBehavior.UNAVAILABLE
    return SettingDefinition(
        key=key,
        label=label,
        description=description,
        value_type=_value_type(key, value_type),
        group=group,
        has_default=has_default,
        default=DEFAULTS.get(key),
        options=options,
        range=range,
        nullable=nullable,
        reset_behavior=reset_behavior,
        prerequisites=prerequisites,
        secret=secret,
        assistant_writable=assistant_writable and not secret,
        effects=effects,
        required_capabilities=_capabilities(key, group, effects, capabilities),
    )


_EMAIL_COUNTS = _options(COUNTS, {0: "None", **{count: str(count) for count in COUNTS if count}})
_REWRITES_CARDS = _effect(
    Effect.LOCAL_CONFIG,
    EffectTiming.IMMEDIATE,
    "Rewrites the title, description and poster of the requests already listed.",
)
_RATING_SOURCE_OPTIONS = _options(
    ("tmdb", *(source for source in RATING_SOURCES if source != "tmdb")),
    {"tmdb": "TMDB", "imdb": "IMDb", "trakt": "Trakt", "tomatoes": "Rotten Tomatoes", "metacritic": "Metacritic"},
)
_CONNECTION_EFFECTS = (
    LOCAL,
    _effect(Effect.EXTERNAL_READ, EffectTiming.FUTURE_RUN, "Future checks and runs can contact this service."),
)
_CREDENTIAL_EFFECTS = (
    LOCAL,
    _effect(Effect.CREDENTIAL_CHANGE, EffectTiming.IMMEDIATE, "Changes a write-only saved credential."),
    _effect(Effect.EXTERNAL_READ, EffectTiming.FUTURE_RUN, "Future checks and runs can authenticate to this service."),
)
_PROVIDER_EFFECTS = (
    LOCAL,
    _effect(
        Effect.PROVIDER_SPEND,
        EffectTiming.FUTURE_RUN,
        "AI web search, AI-written rows and AI poster images can consume provider credits.",
    ),
    _effect(
        Effect.PERSONAL_DATA_DISCLOSURE,
        EffectTiming.FUTURE_RUN,
        "Authorized future runs can disclose approved history-derived data to this provider.",
    ),
)
_NOTIFY_EFFECTS = (
    LOCAL,
    _effect(Effect.NOTIFICATION_SEND, EffectTiming.FUTURE_RUN, "Matching future events can send an outbound webhook."),
)


_SETTINGS: tuple[SettingDefinition, ...] = (
    _setting(
        "plex.url",
        "Plex server address",
        "The HTTP or HTTPS address Shortlist uses for Plex Media Server.",
        SettingGroup.PLEX,
        assistant_writable=False,
        effects=_CONNECTION_EFFECTS,
    ),
    _setting(
        "plex.token",
        "Plex token",
        "The encrypted owner credential used to authenticate to Plex.",
        SettingGroup.PLEX,
        assistant_writable=False,
        effects=_CREDENTIAL_EFFECTS,
    ),
    _setting(
        "plex.orphan_confirm_delay_s",
        "Orphan confirmation delay",
        "Seconds between two independent missing-label reads before Shortlist may delete an owned orphan collection.",
        SettingGroup.SYSTEM,
        range=NumericRange(minimum=0, maximum=300, unit="seconds"),
        effects=(
            LOCAL,
            _effect(Effect.PLEX_WRITE, EffectTiming.FUTURE_RUN, "Changes deletion timing in future cleanup work."),
        ),
        capabilities=(Capability.MAINTENANCE_EXECUTE,),
    ),
    _setting(
        "plex.timeout_s",
        "Plex request timeout",
        "Seconds Shortlist waits for one Plex Media Server call before retrying or failing it.",
        SettingGroup.SYSTEM,
        range=NumericRange(minimum=5, maximum=300, unit="seconds"),
    ),
    _setting(
        "plextv.throttle_s",
        "plex.tv write spacing",
        "Minimum seconds between plex.tv writes; adaptive rate-limit backoff still applies.",
        SettingGroup.SYSTEM,
        range=NumericRange(minimum=0, maximum=60, unit="seconds"),
        effects=(
            LOCAL,
            _effect(
                Effect.PLEX_PRIVACY_WRITE, EffectTiming.FUTURE_RUN, "Changes pacing of future share-filter writes."
            ),
        ),
    ),
    _setting(
        "tautulli.url",
        "Tautulli address",
        "The Tautulli server address used for friendly account names.",
        SettingGroup.METADATA,
        assistant_writable=False,
        effects=_CONNECTION_EFFECTS,
    ),
    _setting(
        "tautulli.apikey",
        "Tautulli API key",
        "The encrypted API key used to read account names from Tautulli.",
        SettingGroup.METADATA,
        assistant_writable=False,
        effects=_CREDENTIAL_EFFECTS,
    ),
    _setting(
        "tmdb.apikey",
        "TMDB API key",
        "The encrypted credential Shortlist uses for title metadata and recommendation candidates.",
        SettingGroup.METADATA,
        assistant_writable=False,
        effects=_CREDENTIAL_EFFECTS,
    ),
    _setting(
        "trakt.client_id",
        "Trakt client ID",
        "The encrypted Trakt client ID used by the optional Related titles (Trakt) source.",
        SettingGroup.METADATA,
        assistant_writable=False,
        effects=_CREDENTIAL_EFFECTS,
    ),
    _setting(
        "curator.provider",
        "AI provider",
        "The provider behind AI web search, AI-written rows and AI poster images. None turns them off, except "
        "AI web search through Exa.",
        SettingGroup.RECOMMENDATIONS,
        options=_options(
            ("none", "anthropic", "openai", "google", "openai_compatible", "plan"),
            {
                "none": "None",
                "anthropic": "Anthropic",
                "openai": "OpenAI",
                "google": "Google Gemini",
                "openai_compatible": "OpenAI-compatible",
                "plan": "AI plan",
            },
        ),
        effects=_PROVIDER_EFFECTS,
    ),
    _setting(
        "curator.model",
        "AI model",
        "The model Shortlist asks the configured provider for in AI web search and AI-written rows.",
        SettingGroup.RECOMMENDATIONS,
        prerequisites=(
            _prerequisite(
                "curator.provider",
                ("anthropic", "openai", "google", "openai_compatible"),
                "Requires an AI provider.",
            ),
        ),
        effects=_PROVIDER_EFFECTS,
    ),
    _setting(
        "curator.agent_model",
        "Model for AI rows",
        "Used by AI rows that make a new list on a schedule, and by Ask Shortlist. Blank uses the AI model.",
        SettingGroup.RECOMMENDATIONS,
        prerequisites=(
            _prerequisite(
                "curator.provider",
                ("anthropic", "openai", "google", "openai_compatible"),
                "Requires an AI provider.",
            ),
        ),
        effects=_PROVIDER_EFFECTS,
    ),
    _setting(
        "curator.image_model",
        "AI poster model",
        "The model that draws AI posters. Blank uses the built-in one. Google takes Gemini image models only.",
        SettingGroup.RECOMMENDATIONS,
        prerequisites=(_prerequisite("curator.provider", ("openai", "google"), "Only these providers draw posters."),),
        effects=_PROVIDER_EFFECTS,
    ),
    _setting(
        "curator.api_key",
        "AI provider API key",
        "The encrypted credential used with the configured hosted AI provider.",
        SettingGroup.RECOMMENDATIONS,
        assistant_writable=False,
        effects=_CREDENTIAL_EFFECTS + _PROVIDER_EFFECTS[1:],
    ),
    _setting(
        "curator.openai_base_url",
        "OpenAI-compatible API address",
        "The API root, usually ending in /v1, for an OpenAI-compatible model server.",
        SettingGroup.RECOMMENDATIONS,
        prerequisites=(
            _prerequisite("curator.provider", ("openai_compatible",), "Used only by an OpenAI-compatible provider."),
        ),
        assistant_writable=False,
        effects=_CONNECTION_EFFECTS + _PROVIDER_EFFECTS[1:],
    ),
    _setting(
        "row.name_template",
        "Default row name",
        "The Plex title for the built-in per-person row; {library_name} is replaced by each library's name.",
        SettingGroup.ROW_DEFAULTS,
        effects=(
            LOCAL,
            _effect(Effect.PLEX_WRITE, EffectTiming.QUEUED, "Renames the built-in row's owned Plex collections."),
        ),
    ),
    _setting(
        "row.size",
        "Default row size",
        "How many titles the built-in row aims to deliver for each person and library.",
        SettingGroup.ROW_DEFAULTS,
        range=NumericRange(minimum=MIN_ROW_SIZE, maximum=MAX_ROW_SIZE, unit="titles"),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "row.language",
        "Language for row names",
        "The language rows are named in, whether ready-made or written by AI, and the one built-in and ready-made "
        "seasons are named in. Rows and seasons that still have a name Shortlist gave them are renamed. Names the "
        "owner typed stay.",
        SettingGroup.ROW_DEFAULTS,
        options=_options(tuple(ROW_LANGUAGES), ROW_LANGUAGES),
        effects=(
            LOCAL,
            FUTURE_ROW,
            _effect(Effect.PLEX_WRITE, EffectTiming.QUEUED, "Renames the owned Plex collections of those rows."),
        ),
    ),
    _setting(
        "row.user_name",
        "Name on rows and posters",
        "What {user} is in row names, descriptions and posters: their Plex username, or the name you see in "
        "Shortlist. A name typed under Name they see comes first.",
        SettingGroup.ROW_DEFAULTS,
        options=_options(("username", "shortlist"), {"username": "Plex username", "shortlist": "Name in Shortlist"}),
        effects=(
            LOCAL,
            FUTURE_ROW,
            _effect(Effect.PLEX_WRITE, EffectTiming.QUEUED, "Renames the owned Plex collections of those rows."),
        ),
    ),
    _setting(
        "rows.manage_shelf_order",
        "Manage Recommended shelf order",
        "Whether Shortlist re-applies its owned rows' positions on Plex's Recommended shelf after a run.",
        SettingGroup.ROW_DEFAULTS,
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "rows.suggest_enabled",
        "Weekly suggestions",
        "Check how the rows are used once a week and offer changes on the Rows page; nothing changes until accepted.",
        SettingGroup.ROW_DEFAULTS,
        effects=(
            LOCAL,
            _effect(
                Effect.PROVIDER_SPEND,
                EffectTiming.RECURRING,
                "One small AI call a week to suggest a new row, when a provider is set.",
            ),
        ),
    ),
    _setting(
        "candidates.sources",
        "Where picks come from",
        "The candidate sources gathered for ordinary recommendation rows; more sources give a wider pool.",
        SettingGroup.RECOMMENDATIONS,
        options=_options(tuple(sorted(KNOWN_SOURCES))),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "library.similarity",
        "Compare titles by what they are about",
        "Works out on this server which titles in your libraries are alike.",
        SettingGroup.RECOMMENDATIONS,
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "library.ai_search",
        "Let your AI help with Library searches",
        "Sends what the owner types in the Library search to their AI, which works out what to look for.",
        SettingGroup.RECOMMENDATIONS,
        effects=(
            LOCAL,
            _effect(
                Effect.PROVIDER_SPEND,
                EffectTiming.RECURRING,
                'One AI call for each Library search, except a title, filters, or "like" or "without" on their own.',
            ),
        ),
    ),
    _setting(
        "llm_web.search_provider",
        "Web-search provider",
        "The single search backend used by the AI web-search source.",
        SettingGroup.RECOMMENDATIONS,
        options=_options(
            SEARCH_PROVIDERS,
            {"native": "Your AI provider's own search", "exa": "Exa", "searxng": "SearXNG", "keenable": "Keenable"},
        ),
        prerequisites=(
            _prerequisite("candidates.sources", ("llm_web",), "Relevant when AI web search is an enabled source."),
        ),
        effects=_PROVIDER_EFFECTS,
    ),
    _setting(
        "llm_web.instructions",
        "Web-search guidance",
        "Owner guidance that replaces the built-in AI web-search instructions for rows without their own instructions.",
        SettingGroup.RECOMMENDATIONS,
        prerequisites=(
            _prerequisite("candidates.sources", ("llm_web",), "Relevant when AI web search is an enabled source."),
        ),
        effects=_PROVIDER_EFFECTS,
    ),
    _setting(
        "exa.apikey",
        "Exa API key",
        "The encrypted credential used by the Exa web-search source.",
        SettingGroup.RECOMMENDATIONS,
        assistant_writable=False,
        prerequisites=(
            _prerequisite("llm_web.search_provider", ("exa",), "Required when Exa is the web-search provider."),
        ),
        effects=(
            *_CREDENTIAL_EFFECTS,
            _effect(Effect.PROVIDER_SPEND, EffectTiming.FUTURE_RUN, "Future Exa searches can incur usage charges."),
        ),
    ),
    _setting(
        "exa.search_type",
        "Exa search depth",
        "How thoroughly Exa searches for each watched title, affecting recall, latency, and per-search cost.",
        SettingGroup.RECOMMENDATIONS,
        options=_options(tuple(EXA_SEARCH_TYPES)),
        prerequisites=(_prerequisite("llm_web.search_provider", ("exa",), "Used only by Exa web search."),),
        effects=_PROVIDER_EFFECTS,
    ),
    _setting(
        "searxng.url",
        "SearXNG address",
        "The self-hosted SearXNG address whose JSON search API Shortlist queries.",
        SettingGroup.RECOMMENDATIONS,
        assistant_writable=False,
        prerequisites=(
            _prerequisite("llm_web.search_provider", ("searxng",), "Required when SearXNG is the web-search provider."),
        ),
        effects=(
            *_CONNECTION_EFFECTS,
            _effect(
                Effect.PERSONAL_DATA_DISCLOSURE,
                EffectTiming.FUTURE_RUN,
                "History-derived search queries can be sent to SearXNG and its upstream engines.",
            ),
        ),
    ),
    _setting(
        "searxng.username",
        "SearXNG username",
        "Optional reverse-proxy username sent to the configured SearXNG service.",
        SettingGroup.RECOMMENDATIONS,
        assistant_writable=False,
        prerequisites=(_prerequisite("llm_web.search_provider", ("searxng",), "Used only by SearXNG web search."),),
        effects=_CONNECTION_EFFECTS,
    ),
    _setting(
        "searxng.password",
        "SearXNG password",
        "The encrypted reverse-proxy password sent to SearXNG.",
        SettingGroup.RECOMMENDATIONS,
        assistant_writable=False,
        prerequisites=(_prerequisite("llm_web.search_provider", ("searxng",), "Used only by SearXNG web search."),),
        effects=_CREDENTIAL_EFFECTS,
    ),
    _setting(
        "keenable.apikey",
        "Keenable API key",
        "Optional encrypted credential for Keenable web search; its value is never returned. "
        "Without one, Keenable's rate-limited keyless endpoint is used.",
        SettingGroup.RECOMMENDATIONS,
        assistant_writable=False,
        prerequisites=(_prerequisite("llm_web.search_provider", ("keenable",), "Used only by Keenable web search."),),
        effects=(
            *_CREDENTIAL_EFFECTS,
            _effect(
                Effect.PROVIDER_SPEND, EffectTiming.FUTURE_RUN, "Future keyed Keenable searches use account credits."
            ),
            _effect(
                Effect.PERSONAL_DATA_DISCLOSURE,
                EffectTiming.FUTURE_RUN,
                "History-derived search queries are sent to Keenable, which logs the query and IP address "
                "with or without a key.",
            ),
        ),
    ),
    _setting(
        "recommendations.watched_pct",
        "Already-watched allowance",
        "Maximum share of an ordinary row that may contain titles a person has already finished.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=0, maximum=1, unit="fraction"),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.refresh_days",
        "Refresh cadence",
        "Days between scheduled row rebuilds; zero keeps a row fixed apart from watched-title replacement.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=0, maximum=MAX_REFRESH_DAYS, unit="days"),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.idle_hold_days",
        "Idle refresh hold",
        "Maximum days a due row may wait for new watch activity before Shortlist rebuilds it anyway; "
        "zero disables the hold.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=0, maximum=MAX_REFRESH_DAYS, unit="days"),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.recency",
        "Recent-release preference",
        "Which release years ranking leans towards: positive favours newer releases (one is the full weight), "
        "negative favours older ones (minus one is the full boost, capped at +50%), zero ignores age. "
        "No title is removed for its age.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=-1, maximum=1, unit="weight"),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.genre_avoidance",
        "Avoid genres they skip",
        "How much ranking lowers titles in genres a person watches less often than your libraries offer them, "
        "from 0 (off) to 1.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=0, maximum=1, unit="weight"),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.franchise",
        "Franchise affinity",
        "How strongly shared franchises influence recommendation ranking; zero disables this signal.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=0, maximum=1, unit="weight"),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.cast",
        "Cast affinity",
        "How strongly shared cast members influence recommendation ranking; zero disables this signal.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=0, maximum=1, unit="weight"),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.recent_count",
        "Web-search watch count",
        "How many recent watches AI web search looks up for each row with Exa, SearXNG or Keenable. With the AI "
        "provider's own search it has no effect; which rows use AI web search, the model and the schedule set "
        "its cost.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=MIN_RECENT_COUNT, maximum=MAX_RECENT_COUNT, unit="watched titles"),
        effects=(*_PROVIDER_EFFECTS, FUTURE_ROW),
    ),
    _setting(
        "recommendations.favourite_count",
        "Web-search favourites count",
        "How many long-time favourites the AI web-search source searches for each row, on top of the recent "
        "watches; zero searches none.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=MIN_PAST_COUNT, maximum=MAX_PAST_COUNT, unit="watched titles"),
        effects=(*_PROVIDER_EFFECTS, FUTURE_ROW),
    ),
    _setting(
        "recommendations.older_count",
        "Web-search older watches count",
        "How many older watches, sampled across their history and rotating weekly, the AI web-search source "
        "searches for each row, on top of the recent watches; zero searches none.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=MIN_PAST_COUNT, maximum=MAX_PAST_COUNT, unit="watched titles"),
        effects=(*_PROVIDER_EFFECTS, FUTURE_ROW),
    ),
    _setting(
        "recommendations.older_lookback_years",
        "Older watches look-back",
        "Only watches from this many years back are sampled as older watches; zero means no limit.",
        SettingGroup.RECOMMENDATIONS,
        options=tuple(
            SettingOption(value=years, label=label)
            for years, label in ((0, "Any time"), (5, "Last 5 years"), (3, "Last 3 years"), (1, "Last year"))
        ),
        effects=(*_PROVIDER_EFFECTS, FUTURE_ROW),
    ),
    _setting(
        "recommendations.max_seeds",
        "Watched titles per row",
        "Most watched titles every candidate source starts from for a row.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=MIN_GLOBAL_MAX_SEEDS, maximum=MAX_MAX_SEEDS, unit="watched titles"),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.rating_source",
        "Recommendation rating source",
        "The service whose score is used when a row sorts by highest rated.",
        SettingGroup.RECOMMENDATIONS,
        options=_RATING_SOURCE_OPTIONS,
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.min_history",
        "Minimum watch history",
        "Watched-title count required before Shortlist uses personal taste instead of the cold-start behavior.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=MIN_MIN_HISTORY, maximum=MAX_MIN_HISTORY, unit="watched titles"),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.cold_start",
        "Cold-start behavior",
        "What a person below the history threshold receives: server-popular titles or no row.",
        SettingGroup.RECOMMENDATIONS,
        options=_options(COLD_STARTS, {"popular": "Popular titles", "skip": "No row"}),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.blocked_shared_seeds",
        "Blocked shared-row titles",
        "TMDB IDs of titles that are left out of every shared row, server-wide.",
        SettingGroup.RECOMMENDATIONS,
        value_type=ValueType.INTEGER_LIST,
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.use_plex_ratings",
        "Use Plex ratings",
        "Whether low Plex ratings stop a watched title from starting personal recommendations.",
        SettingGroup.RECOMMENDATIONS,
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "recommendations.dislike_threshold",
        "Plex dislike threshold",
        "A Plex rating at or below this value is treated as a dislike when rating-based filtering is enabled.",
        SettingGroup.RECOMMENDATIONS,
        range=NumericRange(minimum=0, maximum=6, unit="Plex rating"),
        prerequisites=(
            _prerequisite(
                "recommendations.use_plex_ratings", (True,), "Used only when Plex ratings filter watched titles."
            ),
        ),
        effects=(LOCAL, FUTURE_ROW),
    ),
    _setting(
        "privacy.hide_shared_from_disabled",
        "Disabled people see no rows at all",
        "Whether disabling a person also adds share filter excludes hiding every shared row from that account.",
        SettingGroup.ROW_DEFAULTS,
        effects=(
            LOCAL,
            _effect(
                Effect.PLEX_PRIVACY_WRITE,
                EffectTiming.QUEUED,
                "Queues share-filter reconciliation for affected accounts.",
            ),
        ),
    ),
    _setting(
        "users.auto_enable",
        "Turn new people on automatically",
        "Whether someone who joins the Plex server from now on is switched on. People already saved are not changed.",
        SettingGroup.ROW_DEFAULTS,
        # With Watchlist requests on, a newcomer's Watchlist is requested too.
        effects=(LOCAL, FUTURE_ROW, FUTURE_REQUEST),
    ),
    _setting(
        "privacy.group_labels",
        "Group labels",
        "Keeps share filters short on servers with many people.",
        SettingGroup.ROW_DEFAULTS,
        options=_options(("auto", "off"), {"auto": "Automatic", "off": "Off"}),
        effects=(
            LOCAL,
            _effect(
                Effect.PLEX_PRIVACY_WRITE,
                EffectTiming.QUEUED,
                "Queues share-filter reconciliation for every account.",
            ),
        ),
    ),
    _setting(
        "requests.enabled",
        "Find missing titles",
        "Whether recommendation runs may create candidates for titles not yet available in Plex.",
        SettingGroup.REQUESTS,
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.target",
        "Request destination",
        "Where Shortlist files acquisition requests: Radarr/Sonarr directly or Overseerr/Jellyseerr.",
        SettingGroup.REQUESTS,
        options=_options(tuple(REQUEST_TARGETS), {"arr": "Radarr and Sonarr", "overseerr": "Overseerr or Jellyseerr"}),
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used when missing-title requests are enabled."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.rating_source",
        "Request rating source",
        "The score source used by request thresholds; non-TMDB sources require MDBList.",
        SettingGroup.REQUESTS,
        options=_RATING_SOURCE_OPTIONS,
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used when missing-title requests are enabled."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.mdblist.apikey",
        "MDBList API key",
        "The encrypted credential used to fetch IMDb, Trakt, Rotten Tomatoes, or Metacritic scores.",
        SettingGroup.REQUESTS,
        assistant_writable=False,
        effects=(*_CREDENTIAL_EFFECTS, FUTURE_REQUEST),
    ),
    _setting(
        "requests.min_rating",
        "Minimum request rating",
        "Lowest score a missing title may have on the selected rating source.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=0, maximum=10, unit="rating"),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.language_mode",
        "Request language behavior",
        "Whether preferred original languages are ignored, preferred (others need a higher rating), or required.",
        SettingGroup.REQUESTS,
        options=_options(
            tuple(LANGUAGE_MODES),
            {"any": "Any language", "prefer": "Prefer selected languages", "only": "Only selected languages"},
        ),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.preferred_languages",
        "Preferred request languages",
        "ISO 639-1 original-language codes used by prefer and only language modes.",
        SettingGroup.REQUESTS,
        prerequisites=(
            _prerequisite(
                "requests.language_mode", ("prefer", "only"), "Used when request language filtering is active."
            ),
        ),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.min_rating_other",
        "Other-language rating floor",
        "Minimum rating for non-preferred-language titles; null follows the main floor plus 1.5.",
        SettingGroup.REQUESTS,
        value_type=ValueType.NUMBER,
        range=NumericRange(minimum=0, maximum=10, unit="rating"),
        nullable=True,
        reset_behavior=ResetBehavior.LITERAL_NULL,
        prerequisites=(_prerequisite("requests.language_mode", ("prefer",), "Used only by preferred-language mode."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.min_votes",
        "Minimum request votes",
        "Minimum vote count a title needs on the selected rating source before it can qualify.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=0, maximum=1_000_000, unit="votes"),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.min_demand",
        "Minimum request demand",
        "Distinct people who must want a title before it can enter the request queue.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=1, maximum=1000, unit="people"),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.min_year",
        "Earliest request year",
        "Oldest release or first-air year that may qualify; zero removes the lower bound.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=0, maximum=MAX_REQUEST_YEAR, unit="year"),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.max_year",
        "Latest request year",
        "Newest release or first-air year that may qualify; zero removes the upper bound.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=0, maximum=MAX_REQUEST_YEAR, unit="year"),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.watchlist_mode",
        "Watchlist requests",
        "What happens to a title on someone's Plex Watchlist that the server does not have.",
        SettingGroup.REQUESTS,
        options=_options(
            WATCHLIST_MODES,
            {
                "off": "Off",
                "wait": "Wait for your OK",
                "send_suggested": "Send it if Shortlist suggested it",
                "send_all": "Send anything they add",
            },
        ),
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used only when finding missing titles is on."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.watchlist_weekly",
        "Watchlist sends a week per person",
        "The most Watchlist titles sent for one person in seven days; the rest wait.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=1, maximum=MAX_WATCHLIST_WEEKLY, unit="titles"),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    *(
        _setting(key, label, description, SettingGroup.REQUESTS, assistant_writable=False)
        for key, label, description in (
            (
                "trailers.clip_heading",
                "Clip, first line",
                "The first line the clip shows. Blank is the standard one.",
            ),
            ("trailers.clip_line", "Clip, second line", "The line under it. Blank is the standard one."),
        )
    ),
    _setting(
        "email.enabled",
        "Send people the email",
        "Email people titles from their rows, titles your server does not have, or both.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.provider",
        "Email provider",
        "Who hosts the account the email is sent from. Connect it on the settings page.",
        SettingGroup.NOTIFICATIONS,
        options=_options(("", *PROVIDERS), {"": "Not chosen", **{p.id: p.name for p in PROVIDERS.values()}}),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.server",
        "Mail server",
        "The server that sends the email.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.port",
        "Mail server port",
        "The port of the mail server.",
        SettingGroup.NOTIFICATIONS,
        range=NumericRange(minimum=1, maximum=65535),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.security",
        "Mail encryption",
        "How the connection to the mail server is encrypted.",
        SettingGroup.NOTIFICATIONS,
        options=_options(("starttls", "tls", "none"), {"starttls": "STARTTLS", "tls": "TLS", "none": "None"}),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.username",
        "Mail user name",
        "The user name the mail server asks for. Blank sends without signing in.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.password",
        "Mail password",
        "The password the mail server asks for.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.from_name",
        "Email from",
        "The name the email comes from.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.from_address",
        "Email address it comes from",
        "Replies, and requests to stop, go here.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.subject",
        "Email subject",
        "The subject of the email, where {user} is what the email calls the person and {date} the day it is sent. "
        "Blank writes one from the titles.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.heading",
        "Headline",
        "The line at the top of the email, where {user} is what the email calls the person and {date} the day it "
        "is sent. Blank uses the standard one.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.inbox_line",
        "Inbox line",
        "What an inbox shows after the subject, with the same names in braces. Blank shows the start of the email.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.note",
        "Your message",
        "Your own words at the top of the email.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.standard_words",
        "Use standard words for empty boxes",
        "Off leaves out the opening line that counts the titles, and the lines for How to watch and How to ask "
        "when their boxes are empty.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.ready_text",
        "How to watch",
        "Your own words above the titles ready to watch. Blank uses the standard words.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.intro",
        "How to ask",
        "How to ask for a title, in your own words. Blank uses the standard words.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.closing",
        "Closing line",
        "Your own words under the titles.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.public_url",
        "Web address of Shortlist",
        "The web address that opens Shortlist away from home. With it, each email ends with a link that stops the "
        "emails.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.template_mode",
        "Email template",
        "Whether the picks email has the standard look or your own HTML template.",
        SettingGroup.NOTIFICATIONS,
        options=_options(("standard", "own"), {"standard": "Standard", "own": "Own template"}),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.template",
        "Own template",
        "Your own HTML template for the picks email.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.on_request",
        "Email people when we get their request",
        "When someone adds a title your server does not have to their Watchlist, an email says it was asked for.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    *(
        _setting(
            f"email.{kind}_{name}",
            label,
            f"{description} In the “{email}” email.",
            SettingGroup.NOTIFICATIONS,
            options=_options(("standard", "own"), {"standard": "Standard", "own": "Own template"})
            if name == "template_mode"
            else (),
            assistant_writable=False,
            effects=(
                LOCAL,
                _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how."),
            ),
        )
        for kind, email, what in (
            ("asked", EMAIL_TEMPLATES["asked"].name, "What happens next"),
            ("arrived", EMAIL_TEMPLATES["arrived"].name, "What it says"),
        )
        for name, label, description in (
            ("subject", "Subject", "Your own subject. Blank uses the standard one."),
            ("heading", "Headline", "Your own line at the top. Blank uses the standard one."),
            ("note", "Your message", "Your own message under the headline."),
            ("text", what, "Your own words in place of the standard ones."),
            ("button", "Button", "Your own words on the button. Blank uses the picks email's."),
            ("closing", "Closing line", "Your own words under the titles."),
            ("template_mode", "Email template", "Whether it has the standard look or your own HTML template."),
            ("template", "Own template", "Your own HTML template."),
        )
        if (kind, name) != ("asked", "button")
    ),
    _setting(
        "email.style",
        "Email style",
        "Light or dark colours for the email.",
        SettingGroup.NOTIFICATIONS,
        options=_options(tuple(STYLES), {"light": "Light", "dark": "Dark"}),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.button_color",
        "Email button colour",
        "The colour of the main button, such as #d92b40. Blank uses the standard one.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.request_button_color",
        "Email request button colour",
        "The colour of the button on a title to request, such as #4f46e5. Blank uses the standard one.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.imdb_links",
        "Email scores and links",
        "Each title in the email shows its IMDb and Rotten Tomatoes scores, and links to them.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.image_position",
        "Email image position",
        "Where the email's image sits: across the top as a banner, or as a logo on the left, in the centre or on "
        "the right.",
        SettingGroup.NOTIFICATIONS,
        options=_options(IMAGE_POSITIONS, {"full": "Full width", "left": "Left", "center": "Centre", "right": "Right"}),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.image_url",
        "Web address of the image",
        "Where the same image is online, https only. The email links to it, instead of carrying it. Blank carries it.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.on_ready",
        "Email them when it's ready to watch",
        "When a title on someone's Watchlist arrives in your libraries, they get an email with a button to watch it.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.when",
        "When to email",
        "Every week or every two weeks on one day, on the first of each month, or on a schedule of your own, once a "
        "week at most.",
        SettingGroup.NOTIFICATIONS,
        options=_options(
            ("weekly", "fortnightly", "monthly", "custom"),
            {"weekly": "Weekly", "fortnightly": "Every 2 weeks", "monthly": "First of the month", "custom": "Custom"},
        ),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.day",
        "Day of the week",
        "The day a weekly or two-weekly email goes, where Monday is 0.",
        SettingGroup.NOTIFICATIONS,
        range=NumericRange(minimum=0, maximum=6),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.audience",
        "Who gets the email",
        "Nobody, the people switched on for it, or everyone.",
        SettingGroup.NOTIFICATIONS,
        options=_options(
            ("nobody", "chosen", "everyone"),
            {"nobody": "Nobody yet", "chosen": "Choose people", "everyone": "Everyone"},
        ),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.user_name",
        "Name in emails",
        "Their Plex username, or the name you see in Shortlist. A name typed under Name they see comes first.",
        SettingGroup.NOTIFICATIONS,
        options=_options(("username", "shortlist"), {"username": "Plex username", "shortlist": "Name in Shortlist"}),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.count",
        "Titles to request",
        "The most titles your server does not have in one email. None leaves them out.",
        SettingGroup.NOTIFICATIONS,
        options=_EMAIL_COUNTS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.ready_count",
        "Titles ready to watch",
        "The most titles from the person's own rows in one email. None leaves them out.",
        SettingGroup.NOTIFICATIONS,
        options=_EMAIL_COUNTS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.media",
        "Movies or shows",
        "Whether the email holds movies, shows or both.",
        SettingGroup.NOTIFICATIONS,
        options=_options(mix.KINDS, {"both": "Both", "movie": "Movies", "show": "Shows"}),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.one_of_each",
        "At least one of each",
        "With both, a part of two or more titles holds a movie and a show when the person has one.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.reasons",
        "Why it was picked",
        "Each title in the email says why it was picked.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.genres",
        "Genres",
        "Each title in the email says its genres.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.ready_heading",
        "Heading over titles to watch",
        "Your own heading. Blank uses the standard words.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.ready_button",
        "Button to watch a title",
        "Your own words on the button. Blank uses the standard words.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.ask_heading",
        "Heading over titles to request",
        "Your own heading. Blank uses the standard words.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.ask_button",
        "Button to request a title",
        "Your own words on the button. Blank uses the standard words.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.skip_quiet",
        "Skip people who have gone quiet",
        "A scheduled email leaves out anyone who has watched nothing since their last one.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.kind_labels",
        "Label movies and shows",
        "Each title in the email says whether it is a movie or a show, when the email holds both.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.descriptions",
        "Say what each title is about",
        "Each title in the email has a sentence or two about it, from your library or from TMDB.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.request_in",
        "How they request one",
        "Where the button on a title your server does not have goes: its Plex page, to add it to their Watchlist, or "
        "its Overseerr page.",
        SettingGroup.NOTIFICATIONS,
        options=_options(("plex", "overseerr"), {"plex": "Plex Watchlist", "overseerr": "Overseerr"}),
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "email.overseerr_url",
        "Web address of Overseerr",
        "The web address that opens Overseerr, Jellyseerr or Seerr for the people you email.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Changes who is emailed, or how.")),
    ),
    _setting(
        "requests.max_per_run",
        "Maximum requests per run",
        "Hard cap on titles a real run may send across all rows and people; zero sends none.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=0, maximum=MAX_REQUESTS_PER_RUN, unit="titles"),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.auto_send",
        "Automatically send strong requests",
        "Whether candidates clearing the higher automatic thresholds are sent without manual approval.",
        SettingGroup.REQUESTS,
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.hold_genres",
        "Movie genres never requested automatically",
        "TMDB movie genre ids. A movie in any of them waits on the Requests page instead of being sent "
        "automatically, and is not shown to anyone in the row or the email. The owner can still send it.",
        SettingGroup.REQUESTS,
        value_type=ValueType.INTEGER_LIST,
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used only when finding missing titles is on."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.hold_tags",
        "TMDB tags whose movies are never requested automatically",
        'TMDB tag (keyword) ids mapped to their names, e.g. {"156205": "concert film"}. A movie carrying any '
        "of them waits on the Requests page instead of being sent automatically, and is not shown to anyone.",
        SettingGroup.REQUESTS,
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used only when finding missing titles is on."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.hold_except_companies",
        "Studios whose held movies still send automatically",
        'TMDB company ids mapped to their names, e.g. {"41077": "A24"}. A movie the hold genres or tags match '
        "is still sent automatically when one of these is among its TMDB production companies.",
        SettingGroup.REQUESTS,
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used only when finding missing titles is on."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.hold_except_min_rating",
        "Rating that sends a held movie anyway",
        "A movie the hold genres or tags match is still sent automatically when rated at least this on the "
        "request rating source. Above 0 and at most 10; null turns the exception off.",
        SettingGroup.REQUESTS,
        value_type=ValueType.NUMBER,
        range=NumericRange(minimum=0, maximum=10, unit="rating", exclusive_minimum=True),
        nullable=True,
        reset_behavior=ResetBehavior.LITERAL_NULL,
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used only when finding missing titles is on."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.hold_show_genres",
        "Show genres never requested automatically",
        "TMDB TV genre ids, for example 10764 for Reality. A show in any of them waits on the Requests "
        "page instead of being sent automatically, and is not shown to anyone. The owner can still send it.",
        SettingGroup.REQUESTS,
        value_type=ValueType.INTEGER_LIST,
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used only when finding missing titles is on."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.hold_show_tags",
        "TMDB tags whose shows are never requested automatically",
        'TMDB tag (keyword) ids mapped to their names, e.g. {"210024": "anime"}. A show carrying any of them '
        "waits on the Requests page instead of being sent automatically, and is not shown to anyone.",
        SettingGroup.REQUESTS,
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used only when finding missing titles is on."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.hold_show_except_companies",
        "Studios whose held shows still send automatically",
        "TMDB company ids mapped to their names. A show the hold genres or tags match is still sent "
        "automatically when one of these is among its TMDB production companies.",
        SettingGroup.REQUESTS,
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used only when finding missing titles is on."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.hold_show_except_min_rating",
        "Rating that sends a held show anyway",
        "A show the hold genres or tags match is still sent automatically when rated at least this on the "
        "request rating source. Above 0 and at most 10; null turns the exception off.",
        SettingGroup.REQUESTS,
        value_type=ValueType.NUMBER,
        range=NumericRange(minimum=0, maximum=10, unit="rating", exclusive_minimum=True),
        nullable=True,
        reset_behavior=ResetBehavior.LITERAL_NULL,
        prerequisites=(_prerequisite("requests.enabled", (True,), "Used only when finding missing titles is on."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.auto_min_demand",
        "Automatic request demand",
        "Distinct people who must want a title a run found before it is sent automatically. Plex Watchlist titles "
        "aren't held to this.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=1, maximum=1000, unit="people"),
        prerequisites=(_prerequisite("requests.auto_send", (True,), "Used only when automatic sending is enabled."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.auto_min_rating",
        "Automatic request rating",
        "Minimum selected-source score a title a run found needs before it is sent automatically. Plex Watchlist "
        "titles aren't held to this.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=0, maximum=10, unit="rating"),
        prerequisites=(_prerequisite("requests.auto_send", (True,), "Used only when automatic sending is enabled."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.tag",
        "Request tag",
        "Tag applied to every title Shortlist adds to Radarr or Sonarr; blank applies no common tag.",
        SettingGroup.REQUESTS,
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.auto_user_tag",
        "Tag requests by person",
        "Whether Radarr or Sonarr requests also receive the wanting person's Shortlist slug as a tag.",
        SettingGroup.REQUESTS,
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.display_language",
        "Request card language",
        "The language of each request card's title, description and poster, as a code such as de-DE; English "
        "where TMDB has no translation. Changes nothing about what is requested or matched.",
        SettingGroup.REQUESTS,
        effects=(LOCAL, _REWRITES_CARDS),
    ),
    _setting(
        "requests.overseerr.url",
        "Overseerr address",
        "The Overseerr or Jellyseerr address. Used to file requests when it is the request destination, and read "
        "for 'Your requests' and 'From your watchlist' rows.",
        SettingGroup.REQUESTS,
        assistant_writable=False,
        effects=(*_CONNECTION_EFFECTS, FUTURE_REQUEST),
    ),
    _setting(
        "requests.overseerr.apikey",
        "Overseerr API key",
        "The encrypted credential used to submit and inspect Overseerr or Jellyseerr requests, including for "
        "'Your requests' and 'From your watchlist' rows.",
        SettingGroup.REQUESTS,
        assistant_writable=False,
        effects=(*_CREDENTIAL_EFFECTS, FUTURE_REQUEST),
    ),
    _setting(
        "requests.overseerr.request_as_user_id",
        "Overseerr requesting account",
        "Overseerr user ID used to file requests; zero uses the API key's own account.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=0, maximum=1_000_000, unit="user ID"),
        prerequisites=(_prerequisite("requests.target", ("overseerr",), "Used by the Overseerr request destination."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.radarr.url",
        "Radarr address",
        "The Radarr server address. Used to file missing films when Radarr and Sonarr are the request destination, "
        "and read for 'Your requests' rows.",
        SettingGroup.REQUESTS,
        assistant_writable=False,
        effects=(*_CONNECTION_EFFECTS, FUTURE_REQUEST),
    ),
    _setting(
        "requests.radarr.apikey",
        "Radarr API key",
        "The encrypted credential used to submit and inspect Radarr requests, including for 'Your requests' rows.",
        SettingGroup.REQUESTS,
        assistant_writable=False,
        effects=(*_CREDENTIAL_EFFECTS, FUTURE_REQUEST),
    ),
    _setting(
        "requests.radarr.quality_profile_id",
        "Radarr quality profile",
        "Radarr quality-profile ID assigned to films submitted by Shortlist.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=0, maximum=1_000_000, unit="profile ID"),
        prerequisites=(_prerequisite("requests.target", ("arr",), "Used by direct Radarr requests."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.radarr.root_folder",
        "Radarr root folder",
        "Radarr root-folder path assigned to films submitted by Shortlist.",
        SettingGroup.REQUESTS,
        prerequisites=(_prerequisite("requests.target", ("arr",), "Used by direct Radarr requests."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.sonarr.url",
        "Sonarr address",
        "The Sonarr server address. Used to file missing series when Radarr and Sonarr are the request destination, "
        "and read for 'Your requests' rows.",
        SettingGroup.REQUESTS,
        assistant_writable=False,
        effects=(*_CONNECTION_EFFECTS, FUTURE_REQUEST),
    ),
    _setting(
        "requests.sonarr.apikey",
        "Sonarr API key",
        "The encrypted credential used to submit and inspect Sonarr requests, including for 'Your requests' rows.",
        SettingGroup.REQUESTS,
        assistant_writable=False,
        effects=(*_CREDENTIAL_EFFECTS, FUTURE_REQUEST),
    ),
    _setting(
        "requests.sonarr.quality_profile_id",
        "Sonarr quality profile",
        "Sonarr quality-profile ID assigned to series submitted by Shortlist.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=0, maximum=1_000_000, unit="profile ID"),
        prerequisites=(_prerequisite("requests.target", ("arr",), "Used by direct Sonarr requests."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.sonarr.root_folder",
        "Sonarr root folder",
        "Sonarr root-folder path assigned to series submitted by Shortlist.",
        SettingGroup.REQUESTS,
        prerequisites=(_prerequisite("requests.target", ("arr",), "Used by direct Sonarr requests."),),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.sonarr.monitor",
        "How much of a show to grab",
        "Which seasons of a newly requested show are asked for: first or last seasons, every season, "
        "and (direct Sonarr requests only) the pilot episode or unmonitored.",
        SettingGroup.REQUESTS,
        options=_options(tuple(SONARR_MONITOR_MODES)),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "requests.season_count",
        "Seasons to request",
        "How many seasons first or last seasons take (1 to 99); ignored by the other choices.",
        SettingGroup.REQUESTS,
        range=NumericRange(minimum=MIN_SEASON_COUNT, maximum=MAX_SEASON_COUNT, unit="seasons"),
        effects=(LOCAL, FUTURE_REQUEST),
    ),
    _setting(
        "notify.webhook.enabled",
        "Send webhook notifications",
        "Whether selected Shortlist alerts are also sent to the configured webhook.",
        SettingGroup.NOTIFICATIONS,
        effects=_NOTIFY_EFFECTS,
    ),
    _setting(
        "notify.webhook.url",
        "Webhook address",
        "The encrypted bearer URL that receives selected alerts.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        prerequisites=(
            _prerequisite("notify.webhook.enabled", (True,), "Required when webhook notifications are enabled."),
        ),
        effects=_CREDENTIAL_EFFECTS + _NOTIFY_EFFECTS[1:],
    ),
    _setting(
        "notify.webhook.events",
        "Webhook events",
        "The alert event types Shortlist sends to the webhook.",
        SettingGroup.NOTIFICATIONS,
        options=_options(tuple(NOTIFICATION_EVENTS)),
        prerequisites=(
            _prerequisite("notify.webhook.enabled", (True,), "Used when webhook notifications are enabled."),
        ),
        effects=_NOTIFY_EFFECTS,
    ),
    _setting(
        "notify.webhook.auth_header_name",
        "Webhook authentication header",
        "Optional HTTP header name sent with webhook requests; blank sends no authentication header.",
        SettingGroup.NOTIFICATIONS,
        prerequisites=(
            _prerequisite("notify.webhook.enabled", (True,), "Used when webhook notifications are enabled."),
        ),
        effects=_NOTIFY_EFFECTS,
    ),
    _setting(
        "notify.webhook.auth_header_value",
        "Webhook authentication value",
        "The encrypted header value sent with webhook requests.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        prerequisites=(
            _prerequisite("notify.webhook.enabled", (True,), "Used when webhook notifications are enabled."),
        ),
        effects=_CREDENTIAL_EFFECTS + _NOTIFY_EFFECTS[1:],
    ),
    _setting(
        "notifications.dismissed",
        "Dismissed alerts",
        "Internal IDs of alerts the owner dismissed; each ID is tied to the state that produced it.",
        SettingGroup.NOTIFICATIONS,
        assistant_writable=False,
        effects=(_effect(Effect.LOCAL_STATE, EffectTiming.IMMEDIATE, "Changes only the owner's local alert state."),),
    ),
    _setting(
        "dashboard.guide_hidden",
        "Hidden Dashboard suggestions",
        "Internal IDs of the Get more from Shortlist items the owner hid.",
        SettingGroup.SYSTEM,
        assistant_writable=False,
        effects=(_effect(Effect.LOCAL_STATE, EffectTiming.IMMEDIATE, "Changes only what the Dashboard lists."),),
    ),
    _setting(
        "runs.retention",
        "Run-history retention",
        "Months of detailed run and per-person trace history to retain; zero keeps it forever.",
        SettingGroup.SYSTEM,
        range=NumericRange(minimum=0, maximum=24, unit="months"),
    ),
    _setting(
        "events.retention",
        "Audit-event retention",
        "Months of audit events to retain; zero keeps the audit trail forever.",
        SettingGroup.SYSTEM,
        range=NumericRange(minimum=0, maximum=24, unit="months"),
    ),
    _setting(
        "sync.watch_full_days",
        "Removed-library cleanup interval",
        "Days between passes that drop Shortlist's cached watches of libraries removed from Plex.",
        SettingGroup.SYSTEM,
        range=NumericRange(minimum=1, maximum=90, unit="days"),
        effects=(
            LOCAL,
            _effect(Effect.LOCAL_STATE, EffectTiming.RECURRING, "Deletes cached watches of removed libraries."),
        ),
    ),
    _setting(
        "backup.max_keep",
        "Backups to keep",
        "Maximum number of automatic Shortlist database backups retained on disk. The copy made before the latest "
        "upgrade is kept for 7 days whatever this is.",
        SettingGroup.SYSTEM,
        range=NumericRange(minimum=1, maximum=100, unit="backups"),
    ),
    _setting(
        "jobs.max_parallel_readonly",
        "Parallel read-only jobs",
        "Maximum read-only jobs that may run together; Plex-writing jobs always remain exclusive.",
        SettingGroup.SYSTEM,
        range=NumericRange(minimum=1, maximum=8, unit="jobs"),
    ),
    _setting(
        "run.concurrency",
        "People at once",
        "Maximum people whose reads and AI work overlap in a run; all Plex and plex.tv writes remain serial.",
        SettingGroup.SYSTEM,
        range=NumericRange(minimum=1, maximum=16, unit="people"),
    ),
    _setting(
        "log.level",
        "Log detail",
        "Container log verbosity: TRACE includes full prompts, DEBUG includes run details, and INFO or above is "
        "quieter.",
        SettingGroup.SYSTEM,
        options=_options(LOG_LEVELS),
    ),
    _setting(
        "paused_all",
        "Pause all runs",
        "Stops scheduled and manual runs without disabling people or deleting rows.",
        SettingGroup.SYSTEM,
        effects=(
            LOCAL,
            _effect(
                Effect.SCHEDULER_CHANGE, EffectTiming.IMMEDIATE, "Prevents run execution while the pause is active."
            ),
        ),
    ),
    _setting(
        "setup.completed",
        "Setup complete",
        "Internal wizard state recording whether the installation completed initial setup.",
        SettingGroup.SETUP,
        assistant_writable=False,
        effects=(_effect(Effect.LOCAL_STATE, EffectTiming.IMMEDIATE, "Changes setup workflow state."),),
        capabilities=(Capability.CONNECTIONS_MANAGE,),
    ),
    _setting(
        "setup.step",
        "Setup step",
        "Internal wizard state recording the current initial-setup step.",
        SettingGroup.SETUP,
        assistant_writable=False,
        effects=(_effect(Effect.LOCAL_STATE, EffectTiming.IMMEDIATE, "Changes setup workflow state."),),
        capabilities=(Capability.CONNECTIONS_MANAGE,),
    ),
    _setting(
        "setup.state",
        "Setup form state",
        "Internal structured state retained while the owner completes initial setup.",
        SettingGroup.SETUP,
        assistant_writable=False,
        effects=(_effect(Effect.LOCAL_STATE, EffectTiming.IMMEDIATE, "Changes setup workflow state."),),
        capabilities=(Capability.CONNECTIONS_MANAGE,),
    ),
)


_CRON_DETAILS: dict[str, tuple[str, str, tuple[EffectReference, ...], tuple[Capability, ...]]] = {
    "sync.watch_cron": (
        "Watch-history sync schedule",
        "Cron schedule for refreshing Plex watch history used by recommendation rows.",
        (LOCAL, _effect(Effect.PLEX_READ, EffectTiming.RECURRING, "Reads watch history on the configured schedule.")),
        (),
    ),
    "sync.users_cron": (
        "People sync schedule",
        "Cron schedule for refreshing the Plex account roster and related person metadata.",
        (
            LOCAL,
            _effect(
                Effect.PLEX_READ, EffectTiming.RECURRING, "Reads the Plex account roster on the configured schedule."
            ),
        ),
        (),
    ),
    "backup.cron": (
        "Backup schedule",
        "Cron schedule for creating a local Shortlist database backup.",
        (
            LOCAL,
            _effect(
                Effect.SCHEDULER_CHANGE, EffectTiming.RECURRING, "Creates local backups on the configured schedule."
            ),
        ),
        (),
    ),
    "privacy.sync_cron": (
        "Privacy reconciliation schedule",
        "Cron schedule for merging required Shortlist exclusions into Plex share filters.",
        (
            LOCAL,
            _effect(Effect.PLEX_PRIVACY_WRITE, EffectTiming.RECURRING, "Can merge protective share-filter exclusions."),
        ),
        (),
    ),
    "rows.visibility_cron": (
        "Row visibility schedule",
        "Cron schedule for showing and hiding owned Plex rows for their chosen days and seasons.",
        (LOCAL, _effect(Effect.PLEX_WRITE, EffectTiming.RECURRING, "Can change visibility of owned rows.")),
        (),
    ),
    "sync.check_cron": (
        "Drift-check schedule",
        "Cron schedule for checking and correcting owned Plex state; a stored blank switches this job off.",
        (
            LOCAL,
            _effect(Effect.PLEX_WRITE, EffectTiming.RECURRING, "Can correct owned Plex state after complete reads."),
        ),
        (Capability.MAINTENANCE_EXECUTE,),
    ),
    "maintenance.prune_cron": (
        "History pruning schedule",
        "Cron schedule for deleting run and event records older than their retention settings.",
        (LOCAL, _effect(Effect.LOCAL_STATE, EffectTiming.RECURRING, "Deletes expired local history records.")),
        (),
    ),
    "themes.rotate_cron": (
        "Explore theme rotation schedule",
        "Cron schedule for rotating due Explore rows to their next saved or newly authored theme; "
        "a stored blank switches this job off.",
        (
            LOCAL,
            _effect(
                Effect.PROVIDER_SPEND,
                EffectTiming.RECURRING,
                "Can author due Explore themes through the configured AI provider.",
            ),
        ),
        (),
    ),
}

_CRON_DETAILS["email.send_cron"] = (
    "Picks email schedule",
    "Cron schedule for the picks email. With When to email set to Custom it alone decides when. Otherwise it "
    "checks whether the email is due, and sends only on the chosen day.",
    (LOCAL, _effect(Effect.NOTIFICATION_SEND, EffectTiming.RECURRING, "Sends the email when it is switched on.")),
    (),
)

_CRON_DETAILS["watchlists.read_cron"] = (
    "Watchlist read schedule",
    "Cron schedule for reading people's Plex Watchlists. It reads nothing unless a row or watchlist requests need it.",
    (LOCAL, _effect(Effect.PLEX_READ, EffectTiming.RECURRING, "Reads Plex Watchlists on the configured schedule.")),
    (),
)

_CRON_DETAILS["trailers.prepare_cron"] = (
    "Titles to ask for schedule",
    "Cron schedule for choosing titles and making their clips. While the Titles to ask for row is off, it only "
    "deletes clips Shortlist wrote.",
    (LOCAL, _effect(Effect.PLEX_WRITE, EffectTiming.RECURRING, "Adds and removes clips and labels them.")),
    (),
)

_CRON_DETAILS["rows.suggest_cron"] = (
    "Suggestions schedule",
    "Cron schedule for checking how the rows are used and offering changes. It does nothing while they are off.",
    (
        LOCAL,
        _effect(Effect.PROVIDER_SPEND, EffectTiming.RECURRING, "One small AI call a check when a provider is set."),
    ),
    (),
)

_CRON_DETAILS["library.index_cron"] = (
    "Library index schedule",
    "Cron schedule for reading the libraries into Shortlist's searchable copy of them.",
    (LOCAL, _effect(Effect.PLEX_READ, EffectTiming.RECURRING, "Reads the Plex libraries on the configured schedule.")),
    (),
)

_SETTINGS += tuple(
    _setting(
        key,
        label,
        description,
        SettingGroup.SCHEDULES,
        nullable=True,
        reset_behavior=ResetBehavior.RESTORE_DEFAULT,
        effects=effects,
        capabilities=capabilities,
    )
    for key, (label, description, effects, capabilities) in _CRON_DETAILS.items()
)


def _validate_registry() -> None:
    expected = KNOWN_KEYS
    actual = {definition.key for definition in _SETTINGS}
    duplicates = len(_SETTINGS) - len(actual)
    if actual != expected or duplicates:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise RuntimeError(
            f"settings catalog coverage mismatch: missing={missing}, extra={extra}, duplicates={duplicates}"
        )
    if set(_CRON_DETAILS) != set(DEFAULT_CRONS):
        raise RuntimeError(
            f"schedule catalog coverage mismatch: missing={sorted(set(DEFAULT_CRONS) - set(_CRON_DETAILS))}, "
            f"extra={sorted(set(_CRON_DETAILS) - set(DEFAULT_CRONS))}"
        )


_validate_registry()

_SETTINGS_BY_KEY = {definition.key: definition for definition in _SETTINGS}


def get_settings_catalog() -> tuple[SettingDefinition, ...]:
    """Return independent typed copies of every public settings definition.

    Returns:
        Settings in stable product order. Private server state is excluded, while write-only public
        credentials are included with ``secret=True`` and no credential value.
    """
    return tuple(definition.model_copy(deep=True) for definition in _SETTINGS)


def get_setting_definition(key: str) -> SettingDefinition:
    """Return a classified setting or fail closed for an unknown key.

    Args:
        key: Exact settings-store key.

    Returns:
        The setting definition.

    Raises:
        KeyError: If the setting lacks catalog and effect classification.
    """
    definition = _SETTINGS_BY_KEY.get(key)
    if definition is not None:
        return definition.model_copy(deep=True)
    raise KeyError(f"unknown setting {key!r}; deny the operation until it is classified")
