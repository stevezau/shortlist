"""Theme sources survive MCP authoring and reach the shared engine within library scope."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from shortlist.engine.clients.plex_pms import LibraryTitle
from shortlist.engine.models import MediaType
from shortlist.engine.themes.themes import load_theme
from shortlist.server.assistant.adapters.theme import AssistantTheme
from shortlist.server.db.models import Theme
from shortlist.server.services.themes.theme_store import spec_from_row
from tests.integration.assistant.assistant_wire_support import (
    _apply,
    _call,
    _wire_app,
)

TAGS = [{"id": 111, "name": "Time travel"}]
COLLECTIONS = [{"section_key": "1", "section_title": "Movies", "title": "Source collection"}]


def test_sdk_theme_sources_create_read_runtime_preserve_and_clear(tmp_path, monkeypatch):
    with _wire_app(tmp_path, monkeypatch, configured_provider=False) as (wire, app, _state):
        draft = {"name": "Source theme", "media": ["movie"], "tags": TAGS, "collections": COLLECTIONS}
        plan = _call(wire, "shortlist_plan_theme", {"action": "create", "draft": draft})
        assert plan["authorization"]["can_apply"] is True
        assert plan["summary"]["draft"]["tags"] == TAGS
        assert plan["summary"]["draft"]["collections"] == COLLECTIONS
        saved = _apply(wire, plan["change_id"], "theme-sources-create")
        theme_id = saved["result"]["theme_id"]
        result = _call(wire, "shortlist_get_theme", {"id": theme_id})
        assert result["tags"] == TAGS and result["collections"] == COLLECTIONS
        with app.state.sessions() as session:
            spec = spec_from_row(session.get(Theme, theme_id))

        # Only vendor boundaries are substituted: the persisted spec uses the real membership engine.
        calls = []
        tagged = {"id": 101, "title": "Keyword match", "release_date": "2000-01-01"}
        collected = {"id": 202, "title": "Collection member", "release_date": "2001-01-01"}

        def discover(media, params):
            calls.append(("discover", media, params))
            return [tagged] if media == MediaType.MOVIE else []

        def members(section_key, title):
            calls.append(("collection", section_key, title))
            return [LibraryTitle(202, MediaType.MOVIE, "Collection member", 2001)]

        def item(tmdb_id, media):
            calls.append(("item", tmdb_id, media))
            return collected

        titles = load_theme(
            SimpleNamespace(discover_all=discover, list_item=item),
            SimpleNamespace(collection_members=members),
            spec,
            {MediaType.MOVIE: {101: 1001, 202: 1002}},
        )
        assert titles.titles.ids[MediaType.MOVIE] == frozenset({101, 202})
        assert ("discover", MediaType.MOVIE, {"with_keywords": "111"}) in calls
        assert ("discover", MediaType.SHOW, {"with_keywords": "111"}) in calls
        assert ("collection", "1", "Source collection") in calls
        assert ("item", 202, MediaType.MOVIE) in calls
        assert titles.own == frozenset({(202, MediaType.MOVIE)})

        # An older client omits these fields when editing the name; omission must not erase sources.
        update = {"action": "update", "theme_id": theme_id, "draft": {"name": "Renamed", "media": ["movie"]}}
        plan = _call(wire, "shortlist_plan_theme", update)
        _apply(wire, plan["change_id"], "theme-sources-preserve")
        preserved = _call(wire, "shortlist_get_theme", {"id": theme_id})
        assert preserved["name"] == "Renamed"
        assert preserved["tags"] == TAGS and preserved["collections"] == COLLECTIONS
        update["draft"].update(tags=[], collections=[], genres=["Drama"])
        plan = _call(wire, "shortlist_plan_theme", update)
        _apply(wire, plan["change_id"], "theme-sources-clear")
        cleared = _call(wire, "shortlist_get_theme", {"id": theme_id})
        assert cleared["tags"] == [] and cleared["collections"] == []
        assert cleared["revision"] != preserved["revision"]


def test_sdk_setup_bundle_preserves_theme_sources(tmp_path, monkeypatch):
    with _wire_app(tmp_path, monkeypatch, configured_provider=False) as (wire, _app, _state):
        plan = _call(
            wire,
            "shortlist_plan_setup",
            {
                "theme": {"name": "Bundled sources", "media": ["movie"], "tags": TAGS, "collections": COLLECTIONS},
                "row": {
                    "action": "create",
                    "template_id": "describe-a-row",
                    "values": {
                        "name": "Bundled sources row",
                        "enabled": False,
                        "schedule": "",
                        "library_keys": ["1"],
                        "theme_mode": "fixed",
                        "ai_paused": True,
                    },
                },
            },
        )
        result = _apply(wire, plan["change_id"], "theme-sources-bundle")
        theme_id = result["result"]["theme_id"]
        saved = _call(wire, "shortlist_get_theme", {"id": theme_id})
        assert saved["tags"] == TAGS and saved["collections"] == COLLECTIONS


def test_sdk_theme_update_rejects_changed_sources_before_apply(tmp_path, monkeypatch):
    with _wire_app(tmp_path, monkeypatch, configured_provider=False) as (wire, _app, _state):
        initial = {"name": "Reviewed sources", "media": ["movie"], "tags": TAGS, "collections": COLLECTIONS}
        plan = _call(wire, "shortlist_plan_theme", {"action": "update", "theme_id": 20, "draft": initial})
        _apply(wire, plan["change_id"], "theme-source-stale-initial")
        pending = _call(
            wire,
            "shortlist_plan_theme",
            {
                "action": "update",
                "theme_id": 20,
                "draft": {"name": "Pending rename", "media": ["movie"]},
            },
        )
        changed_tags = [{"id": 222, "name": "New source"}]
        changed = {**initial, "tags": changed_tags}
        concurrent = _call(wire, "shortlist_plan_theme", {"action": "update", "theme_id": 20, "draft": changed})
        _apply(wire, concurrent["change_id"], "theme-source-stale-concurrent")
        wire.expect_error(
            "shortlist_apply_change",
            {
                "change_id": pending["change_id"],
                "idempotency_key": "theme-source-stale-apply",
            },
            code="stale_plan",
        )
        saved = _call(wire, "shortlist_get_theme", {"id": 20})
        assert saved["name"] == "Reviewed sources"
        assert saved["tags"] == changed_tags and saved["collections"] == COLLECTIONS


@pytest.mark.parametrize(
    "fields",
    [
        {"tags": [{"id": "111", "name": "Tag"}]},
        {"tags": [{"id": 111, "name": "Tag", "api_key": "untrusted"}]},
        {"tags": TAGS * 21},
        {"collections": [{**COLLECTIONS[0], "section_key": 1}]},
        {"collections": [{**COLLECTIONS[0], "url": "https://unapproved.test"}]},
        {"collections": COLLECTIONS * 11},
    ],
)
def test_assistant_theme_sources_remain_strict_and_bounded(fields):
    with pytest.raises(ValidationError):
        AssistantTheme.model_validate({"name": "Invalid source", "media": ["movie"], **fields})
