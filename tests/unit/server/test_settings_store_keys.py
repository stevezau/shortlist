"""Which settings keys exist: what a client is shown, what an upgrade purges, and the redaction placeholder."""

from __future__ import annotations

from pathlib import Path

import pytest

from shortlist.server.db.models import Setting
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import (
    DEFAULTS,
    LEGACY_KEYS,
    PRIVATE_KEYS,
    REDACTED_PLACEHOLDER,
    SECRET_KEYS,
    SettingsStore,
)

#: Every key any release has shipped in DEFAULTS or SECRET_KEYS. Only ever grows.
_SHIPPED = {
    "agregarr.apikey",
    "agregarr.url",
    "api.token",
    "backup.cron",
    "backup.max_keep",
    "candidates.sources",
    "curator.api_key",
    "curator.agent_model",
    "curator.image_model",
    "curator.model",
    "curator.ollama_url",
    "curator.openai_base_url",
    "curator.provider",
    "events.retention",
    "exa.apikey",
    "exa.search_type",
    "jobs.max_parallel_readonly",
    "keenable.apikey",
    "llm_web.instructions",
    "llm_web.search_provider",
    "log.level",
    "maintenance.prune_cron",
    "notifications.dismissed",
    "dashboard.guide_hidden",
    "errors.cleared_through_id",
    "notify.webhook.auth_header_name",
    "notify.webhook.auth_header_value",
    "notify.webhook.enabled",
    "notify.webhook.events",
    "notify.webhook.url",
    "paused_all",
    "plex.orphan_confirm_delay_s",
    "plex.timeout_s",
    "plex.token",
    "plex.url",
    "plextv.throttle_s",
    "privacy.group_labels",
    "users.auto_enable",
    "privacy.hide_shared_from_disabled",
    "privacy.sync_cron",
    "recommendations.blocked_shared_seeds",
    "recommendations.cast",
    "recommendations.cold_start",
    "recommendations.dislike_threshold",
    "recommendations.favourite_count",
    "recommendations.franchise",
    "recommendations.freshness",
    "recommendations.genre_avoidance",
    "recommendations.idle_hold_days",
    "recommendations.max_seeds",
    "recommendations.min_history",
    "recommendations.older_count",
    "recommendations.older_lookback_years",
    "recommendations.rating_source",
    "recommendations.recency",
    "recommendations.recent_count",
    "recommendations.refresh_days",
    "recommendations.use_plex_ratings",
    "recommendations.watched_pct",
    "requests.auto_min_demand",
    "requests.auto_min_rating",
    "requests.auto_send",
    "requests.auto_user_tag",
    "requests.display_language",
    "requests.enabled",
    "requests.hold_except_companies",
    "requests.hold_except_min_rating",
    "requests.hold_genres",
    "requests.hold_show_except_companies",
    "requests.hold_show_except_min_rating",
    "requests.hold_show_genres",
    "requests.hold_show_tags",
    "requests.hold_tags",
    "requests.language_mode",
    "requests.max_per_run",
    "requests.max_year",
    "requests.mdblist.apikey",
    "requests.min_demand",
    "requests.min_rating",
    "requests.min_rating_other",
    "requests.min_votes",
    "requests.min_year",
    "requests.overseerr.apikey",
    "requests.overseerr.request_as_user_id",
    "requests.overseerr.url",
    "requests.preferred_languages",
    "requests.radarr.apikey",
    "requests.radarr.quality_profile_id",
    "requests.radarr.root_folder",
    "requests.radarr.url",
    "requests.rating_source",
    "requests.season_count",
    "requests.sonarr.apikey",
    "requests.sonarr.monitor",
    "requests.sonarr.quality_profile_id",
    "requests.sonarr.root_folder",
    "requests.sonarr.url",
    "requests.tag",
    "requests.target",
    "requests.watchlist_mode",
    "requests.watchlist_weekly",
    "email.enabled",
    "email.server",
    "email.port",
    "email.security",
    "email.username",
    "email.password",
    "email.provider",
    "email.microsoft",
    "email.from_name",
    "email.from_address",
    "email.when",
    "email.day",
    "email.audience",
    "email.user_name",
    "email.count",
    "email.ready_count",
    "email.media",
    "email.kind_labels",
    "email.descriptions",
    "email.one_of_each",
    "email.reasons",
    "email.genres",
    "email.ready_heading",
    "email.ready_button",
    "email.ask_heading",
    "email.ask_button",
    "email.skip_quiet",
    "email.on_request",
    "email.on_ready",
    "email.request_in",
    "email.overseerr_url",
    "email.subject",
    "email.note",
    "email.intro",
    "email.ready_text",
    "email.standard_words",
    "email.public_url",
    "email.style",
    "email.button_color",
    "email.request_button_color",
    "email.imdb_links",
    "email.image_position",
    "email.image_url",
    "email.heading",
    "email.inbox_line",
    "email.closing",
    "email.template_mode",
    "email.template",
    "email.asked_subject",
    "email.asked_heading",
    "email.asked_note",
    "email.asked_text",
    "email.asked_closing",
    "email.asked_template_mode",
    "email.asked_template",
    "email.arrived_subject",
    "email.arrived_heading",
    "email.arrived_note",
    "email.arrived_text",
    "email.arrived_button",
    "email.arrived_closing",
    "email.arrived_template_mode",
    "email.arrived_template",
    "email.send_cron",
    "row.language",
    "row.name_template",
    "row.size",
    "row.user_name",
    "rows.hub_anchor",
    "rows.manage_shelf_order",
    "rows.visibility_cron",
    "run.concurrency",
    "runs.retention",
    "searxng.password",
    "searxng.url",
    "searxng.username",
    "setup.completed",
    "setup.state",
    "setup.step",
    "sso.client_secret",
    "support.enabled_until",
    "sync.check_cron",
    "sync.users_cron",
    "sync.watch_cron",
    "sync.watch_full_days",
    "sync.watch_incremental",
    "tautulli.apikey",
    "tautulli.url",
    "themes.rotate_cron",
    "tmdb.apikey",
    "trakt.client_id",
    "watchlists.read_cron",
    "rows.suggest_enabled",
    "rows.suggest_cron",
    "trailers.movie_path",
    "trailers.movie_plex_path",
    "trailers.show_path",
    "trailers.show_plex_path",
    "trailers.max_titles",
    "trailers.clip_heading",
    "trailers.clip_line",
    "trailers.prepare_cron",
    "library.similarity",
    "library.ai_search",
    "library.index_cron",
    "chatgpt.connection",
}

#: Dropped keys an Alembic migration converts and deletes.
_REMOVED_BY_MIGRATION = {
    "recommendations.freshness",  # 0065
    "trailers.movie_path",  # 0145, with the four below
    "trailers.movie_plex_path",
    "trailers.show_path",
    "trailers.show_plex_path",
    "trailers.max_titles",
}


def test_every_key_ever_shipped_is_still_known_or_removed_on_upgrade():
    """A dropped key with no purge stays in the table: GET returns it while PUT refuses it."""
    assert _SHIPPED - set(DEFAULTS) - SECRET_KEYS - LEGACY_KEYS - _REMOVED_BY_MIGRATION == set()


def test_every_current_key_is_on_the_shipped_list():
    """Add a new setting to `_SHIPPED`, so that dropping it later is caught."""
    assert (set(DEFAULTS) | SECRET_KEYS) - _SHIPPED == set()


def test_the_retired_shelf_anchor_setting_is_purged_at_boot(threaded_sessions):
    with threaded_sessions() as session:
        session.add(Setting(key="rows.hub_anchor", value={"v": {"1": {"anchor": "New", "before": False}}}))
        session.commit()
        store = SettingsStore(session)

        store.purge_legacy()

        assert "rows.hub_anchor" not in store.all_public()


@pytest.mark.parametrize(
    "key",
    [
        "report.watch_synced_at",
        "report.watch_full_at",
        "setup.env_seeded",
        "sync.history_cursor",
        "errors.cleared_through_id",
    ],
)
def test_internal_bookkeeping_is_not_returned_to_clients(threaded_sessions, key):
    assert key in PRIVATE_KEYS
    with threaded_sessions() as session:
        store = SettingsStore(session)
        store.set(key, "stored")

        assert key not in store.all_public()


class TestASecretThatNoLongerDecrypts:
    @staticmethod
    def _stored_under_another_key(session, tmp_path: Path) -> SettingsStore:
        for name in ("old", "new"):
            (tmp_path / name).mkdir()
        SettingsStore(session, SecretBox(tmp_path / "old")).set("tmdb.apikey", "the-old-key")
        return SettingsStore(session, SecretBox(tmp_path / "new"))

    def test_reads_as_unreadable_yet_still_counts_as_stored(self, threaded_sessions, tmp_path: Path):
        with threaded_sessions() as session:
            store = self._stored_under_another_key(session, tmp_path)

            assert store.readable_secret("tmdb.apikey") is None
            assert store.has_secret("tmdb.apikey") is True
            assert store.all_public()["tmdb.apikey"] == REDACTED_PLACEHOLDER

    def test_none_stored_is_blank_and_a_replacement_reads_back(self, threaded_sessions, tmp_path: Path):
        with threaded_sessions() as session:
            store = self._stored_under_another_key(session, tmp_path)

            assert store.readable_secret("exa.apikey") == ""
            assert store.has_secret("exa.apikey") is False
            store.set("tmdb.apikey", "the-new-key")
            assert store.readable_secret("tmdb.apikey") == "the-new-key"


def test_a_key_declared_nowhere_is_refused(threaded_sessions):
    with threaded_sessions() as session:
        with pytest.raises(KeyError, match="not declared"):
            SettingsStore(session).set("report.something_new", 1)
        assert session.get(Setting, "report.something_new") is None
