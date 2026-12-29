"""What an assistant plan pins: saved state of any size, and only settings an owner can change."""

import json

import pytest

from shortlist.server.assistant.adapters.row import RowAdapter
from shortlist.server.assistant.adapters.run import ConfiguredRunAdapter
from shortlist.server.assistant.snapshots import CONFIGURATION_KEYS, settings_revision
from shortlist.server.db.models import Theme
from shortlist.server.services.themes.season_catalogue import save_builtin_name
from shortlist.server.settings_store import PRIVATE_KEYS, SettingsStore

PICKS = [{"tmdb_id": n, "media": "movie", "title": f"A made-up film number {n}", "year": 2001} for n in range(100)]


def _save_many_themes(session) -> None:
    for number in range(60):
        session.add(Theme(slug=f"theme-{number}", name=f"Theme {number}", media=["movie"], picks=PICKS))
    session.commit()
    assert len(json.dumps(PICKS)) * 60 > 262_144


def test_a_row_plan_is_prepared_however_many_themes_are_saved(run_env):
    with run_env.sessions() as session:
        _save_many_themes(session)
        plan = RowAdapter(run_env).prepare(session, {"action": "update", "row_id": 1, "values": {"size": 12}})
    assert len(plan.dependencies["themes"]) == 64


def test_a_run_plan_is_prepared_however_many_themes_are_saved(run_env):
    with run_env.sessions() as session:
        _save_many_themes(session)
        plan = ConfiguredRunAdapter(run_env).prepare(session, {"row_ids": [1], "person_ids": [1], "dry_run": True})
    assert len(plan.dependencies["themes"]) == 64


@pytest.mark.parametrize(
    "key",
    [
        "watch.stream_connected_at",
        "watch.stream_down_since",
        "notify.webhook.requests_seen",
        "notify.webhook.people_joined",
        "notify.webhook.privacy_sent_at",
        "report.watch_synced_at",
        "sync.history_cursor",
        "notifications.dismissed",
        "dashboard.guide_hidden",
        "setup.step",
        "setup.state",
    ],
)
def test_the_servers_own_bookkeeping_does_not_make_a_plan_stale(run_env, key):
    intent = {"row_ids": [1], "person_ids": [1], "dry_run": True}
    with run_env.sessions() as session:
        before = ConfiguredRunAdapter(run_env).prepare(session, intent).dependencies
        SettingsStore(session, run_env.secrets).set_in_transaction(key, "2026-01-01T00:00:00+00:00")
        session.commit()
        assert ConfiguredRunAdapter(run_env).prepare(session, intent).dependencies == before


def test_changing_a_setting_an_owner_can_change_moves_the_revision(run_env):
    with run_env.sessions() as session:
        before = settings_revision(session)
        SettingsStore(session, run_env.secrets).set_in_transaction("row.size", 9)
        session.commit()
        assert settings_revision(session) != before


def test_renaming_a_built_in_season_makes_a_plan_stale(run_env):
    intent = {"row_ids": [1], "person_ids": [1], "dry_run": True}
    with run_env.sessions() as session:
        before = ConfiguredRunAdapter(run_env).prepare(session, intent).dependencies
        save_builtin_name(session, "christmas", "Jul", "🎄")
        session.commit()
        assert ConfiguredRunAdapter(run_env).prepare(session, intent).dependencies != before


def test_no_private_key_is_part_of_the_settings_revision():
    assert not CONFIGURATION_KEYS & PRIVATE_KEYS
