"""One accepted and one refused value for every setting that has a validator, at the edges for a range."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import HTTPException

from shortlist.engine.models import MAX_REFRESH_DAYS, MAX_ROW_SIZE, MIN_ROW_SIZE
from shortlist.engine.picking.web_guidance import MAX_INSTRUCTIONS_CHARS
from shortlist.server.services.settings.validation import VALIDATORS, validate_values

_NOT_BOOL = ["false", 1, None]
_SHARE = ([0.0, 1.0], [-0.01, 1.01])
_RETENTION = ([0, 24], [-1, 25])
_RATING = ([0.0, 10.0], [-0.1, 10.1])
_DEMAND = ([1, 1000], [0, 1001])
_ARR_ID = ([0, 1_000_000], [-1, 1_000_001])
_RATING_SOURCE = (["tmdb", "imdb", "trakt", "tomatoes", "metacritic"], ["letterboxd", ""])
_NAMED = ([{}, {"41077": "A name"}], [["41077"], {"0": "A name"}, {"41077": " "}])
_TEXT = (["", "a value"], [7, ["a"], True])
_CRON = (["", None, "0 4 * * *"], ["0 4 * *", "nightly", 4])
_BOOL = ([True, False], _NOT_BOOL)
_HOLD_RATING = ([None, 0.1, 10], [0, 10.1])
_APP_URL = (["", "http://radarr:7878", "http://user:pw@radarr:7878"], ["http://radarr/?a=1", "http://radarr/#x"])

#: key -> (accepted, refused)
CASES: dict[str, tuple[list[Any], list[Any]]] = {
    "notify.webhook.events": ([[], ["run.failed"]], [["run.exploded"], "run.failed"]),
    "notify.webhook.auth_header_name": (["", "X-Api-Key"], ["X Api Key", 1]),
    "notify.webhook.auth_header_value": (["", "Bearer abc123"], [" Bearer", "a\nb"]),
    "row.size": ([MIN_ROW_SIZE, MAX_ROW_SIZE], [MIN_ROW_SIZE - 1, MAX_ROW_SIZE + 1]),
    "row.language": (["en", "da", "pt-BR"], ["", "xx", "da-DK"]),
    "runs.retention": _RETENTION,
    "events.retention": _RETENTION,
    "sync.watch_full_days": ([1, 90], [0, 91]),
    "plextv.throttle_s": ([0, 60], [-1, 61]),
    "plex.timeout_s": ([5, 300], [4, 301]),
    "run.concurrency": ([1, 16], [0, 17]),
    "paused_all": ([True, False], _NOT_BOOL),
    "requests.enabled": ([True, False], _NOT_BOOL),
    "requests.target": (["overseerr"], ["radarr"]),
    "requests.auto_send": ([True, False], _NOT_BOOL),
    "requests.hold_genres": ([[], [99]], [[99, 99], [10764], ["99"]]),
    "requests.hold_tags": _NAMED,
    "requests.hold_except_companies": _NAMED,
    "requests.hold_except_min_rating": _HOLD_RATING,
    "requests.hold_show_genres": ([[], [10764]], [[10764, 10764], [28]]),
    "requests.hold_show_tags": _NAMED,
    "requests.hold_show_except_companies": _NAMED,
    "requests.hold_show_except_min_rating": _HOLD_RATING,
    "candidates.sources": ([["tmdb_similar", "trakt"]], [["bogus"], "trakt"]),
    "llm_web.search_provider": (["native", "exa", "searxng", "keenable"], ["auto", "bogus"]),
    "llm_web.instructions": (["", "x" * MAX_INSTRUCTIONS_CHARS], ["x" * (MAX_INSTRUCTIONS_CHARS + 1), 7]),
    "exa.search_type": (["deep-lite"], ["bogus"]),
    "searxng.url": (["", "http://searx:8080"], ["http://user:pw@searx:8080"]),
    "recommendations.watched_pct": _SHARE,
    "recommendations.genre_avoidance": _SHARE,
    "recommendations.franchise": _SHARE,
    "recommendations.cast": _SHARE,
    "plex.orphan_confirm_delay_s": ([0, 300], [-1, 301, "30s"]),
    "recommendations.refresh_days": ([0, MAX_REFRESH_DAYS], [-1, MAX_REFRESH_DAYS + 1]),
    "recommendations.idle_hold_days": ([0, MAX_REFRESH_DAYS], [-1, MAX_REFRESH_DAYS + 1]),
    "recommendations.recency": ([-1, 1], [-1.01, 1.01]),
    "recommendations.recent_count": ([1, 25], [0, 26]),
    "recommendations.favourite_count": ([0, 10], [-1, 11]),
    "recommendations.older_count": ([0, 10], [-1, 11]),
    "recommendations.older_lookback_years": ([0, 1, 3, 5], [2, True]),
    "recommendations.max_seeds": ([5, 100], [4, 101]),
    "recommendations.rating_source": _RATING_SOURCE,
    "recommendations.min_history": ([1, 100], [0, 101]),
    "recommendations.cold_start": (["popular", "skip"], ["none"]),
    "recommendations.blocked_shared_seeds": (
        [[], [9001], [{"tmdb_id": 9001, "media_type": "movie"}]],
        [["9001"], 9001, [{"tmdb_id": "9001"}], [{"tmdb_id": 9001, "media_type": "film"}]],
    ),
    "recommendations.use_plex_ratings": ([True, False], _NOT_BOOL),
    "recommendations.dislike_threshold": ([0, 6], [-0.1, 6.1]),
    "jobs.max_parallel_readonly": ([1, 8], [0, 9]),
    "privacy.group_labels": (["auto", "off"], ["on"]),
    "log.level": (["TRACE", "ERROR"], ["LOUD"]),
    "curator.provider": (["none", "anthropic", "openai_compatible"], ["bogus", "", "ollama"]),
    "requests.rating_source": _RATING_SOURCE,
    "requests.min_rating": _RATING,
    "requests.auto_min_rating": _RATING,
    "requests.language_mode": (["any", "prefer", "only"], ["ANY", ""]),
    "requests.preferred_languages": ([[], ["en", "ja"]], [["english"], "en"]),
    "requests.min_rating_other": ([None, 0.0, 10.0], [-1, 11]),
    "requests.min_votes": ([0, 1_000_000], [-1, 1_000_001]),
    "requests.min_demand": _DEMAND,
    "requests.auto_min_demand": _DEMAND,
    "requests.min_year": ([0, 2999], [-1, 3000]),
    "requests.max_year": ([0, 2999], [-1, 3000]),
    "requests.overseerr.url": _APP_URL,
    "requests.radarr.url": _APP_URL,
    "requests.sonarr.url": _APP_URL,
    "requests.max_per_run": ([0, 100], [-1, 101]),
    "requests.watchlist_mode": (["off", "wait", "send_suggested", "send_all"], ["on", ""]),
    "requests.watchlist_weekly": ([1, 50], [0, 51]),
    "email.enabled": ([True, False], ["yes"]),
    "email.on_request": ([True, False], ["yes"]),
    "email.on_ready": ([True, False], ["yes"]),
    "email.server": (["", "smtp.example.com", "192.168.1.5"], ["http://smtp.example.com", "smtp.example.com:25"]),
    "email.port": ([25, 65535], [0, 65536]),
    "email.security": (["starttls", "tls", "none"], ["ssl"]),
    "email.username": (["", "mailer"], ["a\nb"]),
    "email.password": (["", "secret"], [1]),
    "email.provider": (["", "gmail", "other"], ["hotmail", None]),
    "email.microsoft": _TEXT,
    "email.from_name": (["", "Films"], ["a\r\nb"]),
    "email.from_address": (["", "a@example.com"], ["a", "a@example.com,b@example.com"]),
    "email.when": (["weekly", "fortnightly", "monthly", "custom"], ["daily"]),
    "email.subject": (["", "Films for you"], ["a\nb", "x" * 151, 1]),
    "email.note": (["", "Hello\nthere", "x" * 1500], ["x" * 1501, 1]),
    "email.standard_words": ([True, False], ["no", 0]),
    "email.ready_text": (["", "Enjoy\nthese"], ["x" * 601, 1]),
    "email.one_of_each": ([True, False], ["yes", 1]),
    "email.reasons": ([True, False], ["yes", 1]),
    "email.genres": ([True, False], ["yes", 1]),
    "email.skip_quiet": ([True, False], ["yes", 1]),
    "email.ready_heading": (["", "Now showing", "x" * 60], ["a\nb", "x" * 61, 1]),
    "email.ready_button": (["", "Now showing", "x" * 60], ["a\nb", "x" * 61, 1]),
    "email.ask_heading": (["", "Now showing", "x" * 60], ["a\nb", "x" * 61, 1]),
    "email.ask_button": (["", "Now showing", "x" * 60], ["a\nb", "x" * 61, 1]),
    "email.intro": (["", "Hello\nthere"], ["x" * 601, 1]),
    "trailers.clip_heading": (["", "Not here"], ["x" * 61, "a\nb", 1]),
    "trailers.clip_line": (["", "Ask for it"], ["x" * 121, "a\nb", 1]),
    "email.public_url": (
        ["", "https://shortlist.example.com", "http://192.168.1.5:5959/base"],
        ["shortlist.example.com", "https://a@b.example.com", "https://b.example.com/?q=1"],
    ),
    "email.style": (["light", "dark"], ["neon", ""]),
    "email.button_color": (["", "#d92b40", "#D92B40"], ["red", "#fff", "#d92b40 ", 1]),
    "email.request_button_color": (["", "#4f46e5"], ["indigo", "#4f46e", 1]),
    "email.imdb_links": ([True, False], ["yes", 1]),
    "email.image_url": (["", "https://example.com/b.jpg"], ["http://example.com/b.jpg", "banner.jpg", 1]),
    "email.image_position": (["full", "left", "center", "right"], ["centre", ""]),
    "email.heading": (["", "{user}, new films"], ["a\nb", "x" * 151, 1]),
    "email.inbox_line": (["", "{titles}"], ["a\nb", "x" * 151, 1]),
    "email.closing": (["", "See you\nsoon", "x" * 1500], ["x" * 1501, 1]),
    "email.template_mode": (["standard", "own"], ["mine", ""]),
    "email.template": (["", "<p>{{ headline }}</p>"], ["<p>{{ nothing }}</p>", 1]),
    **{
        f"email.{kind}_{name}": cases
        for kind in ("asked", "arrived")
        for name, cases in {
            "subject": (["", "{title} is in"], ["a\nb", "x" * 151, 1]),
            "heading": (["", "{user}, it is in"], ["a\nb", "x" * 151, 1]),
            "note": (["", "Hello\nthere", "x" * 1500], ["x" * 1501, 1]),
            "text": (["", "Hello\nthere", "x" * 600], ["x" * 601, 1]),
            "closing": (["", "See you\nsoon", "x" * 1500], ["x" * 1501, 1]),
            "template_mode": (["standard", "own"], ["mine", ""]),
            "template": (["", "<p>{{ headline }}</p>"], ["<p>{{ nothing }}</p>", 1]),
        }.items()
    },
    "email.arrived_button": (["", "Watch now", "x" * 60], ["a\nb", "x" * 61, 1]),
    "email.descriptions": ([True, False], ["yes", 1]),
    "email.kind_labels": ([True, False], ["yes", 1]),
    "email.media": (["both", "movie", "show"], ["film", ""]),
    "email.day": ([0, 6], [7]),
    "email.audience": (["nobody", "chosen", "everyone"], ["all"]),
    "row.user_name": (["username", "shortlist"], ["nickname", ""]),
    "email.user_name": (["username", "shortlist"], ["nickname", ""]),
    "email.count": ([0, 1, 2, 3, 5, 8], [4, -1, "3"]),
    "email.ready_count": ([0, 1, 2, 3, 5, 8], [4, -1, "3"]),
    "email.request_in": (["plex", "overseerr"], ["seerr", ""]),
    "email.overseerr_url": (
        ["", "https://requests.example.com", "http://192.168.1.5:5055/base"],
        ["requests.example.com", "https://a@b.example.com", "https://b.example.com/?q=1"],
    ),
    "email.send_cron": (["", "0 6 * * *"], ["daily"]),
    "requests.overseerr.request_as_user_id": _ARR_ID,
    "requests.radarr.quality_profile_id": _ARR_ID,
    "requests.sonarr.quality_profile_id": _ARR_ID,
    "requests.sonarr.monitor": (["all", "none"], ["missing"]),
    "requests.season_count": ([1, 99], [0, 100, 2.5, True]),
    "requests.display_language": (["de-DE", "en-US"], ["de", "german", "de-DE\n", "DE-de", None]),
    "row.name_template": (["Picks for {library_name}"], ["", "   "]),
    **dict.fromkeys(
        (
            "api.token",
            "chatgpt.connection",
            "curator.api_key",
            "curator.agent_model",
            "curator.image_model",
            "curator.model",
            "curator.openai_base_url",
            "exa.apikey",
            "keenable.apikey",
            "notify.webhook.url",
            "plex.token",
            "plex.url",
            "requests.mdblist.apikey",
            "requests.overseerr.apikey",
            "requests.overseerr.url",
            "requests.radarr.apikey",
            "requests.radarr.root_folder",
            "requests.radarr.url",
            "requests.sonarr.apikey",
            "requests.sonarr.root_folder",
            "requests.sonarr.url",
            "requests.tag",
            "searxng.password",
            "searxng.username",
            "sso.client_secret",
            "tautulli.apikey",
            "tautulli.url",
            "tmdb.apikey",
            "trakt.client_id",
        ),
        _TEXT,
    ),
    **dict.fromkeys(
        (
            "backup.cron",
            "maintenance.prune_cron",
            "privacy.sync_cron",
            "rows.visibility_cron",
            "sync.check_cron",
            "sync.users_cron",
            "sync.watch_cron",
            "themes.rotate_cron",
            "watchlists.read_cron",
            "rows.suggest_cron",
            "trailers.prepare_cron",
            "library.index_cron",
        ),
        _CRON,
    ),
    **dict.fromkeys(
        (
            "notify.webhook.enabled",
            "privacy.hide_shared_from_disabled",
            "users.auto_enable",
            "requests.auto_user_tag",
            "rows.manage_shelf_order",
            "rows.suggest_enabled",
            "library.similarity",
            "library.ai_search",
            "setup.completed",
        ),
        _BOOL,
    ),
    "backup.max_keep": ([1, 100], [0, 101, "10"]),
    "notifications.dismissed": ([[], ["a"]], ["a", [1]]),
    "dashboard.guide_hidden": ([[], ["a"], ["a" * 40] * 20], ["a", [1], ["a" * 41], ["a"] * 21]),
    "setup.state": ([{}, {"a": 1}], [[], "a"]),
    "setup.step": ([0, 100], [-1, 101]),
}


def test_every_validator_has_a_case():
    assert set(CASES) == set(VALIDATORS)


@pytest.mark.parametrize("key", sorted(CASES))
def test_accepted_values_pass_and_refused_values_are_a_422_naming_the_key(key: str):
    accepted, refused = CASES[key]
    assert accepted and refused
    for value in accepted:
        validate_values({key: value})
    for value in refused:
        with pytest.raises(HTTPException) as err:
            validate_values({key: value})
        assert err.value.status_code == 422 and key in err.value.detail, value
