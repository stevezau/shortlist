"""The assistant catalogs: what they cover, how the public output keeps unknown fields, and the generated TypeScript."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from shortlist.server.catalogs import (
    Capability,
    Effect,
    ResetBehavior,
    SettingGroup,
    get_setting_definition,
    get_settings_catalog,
    get_template_catalog,
)
from shortlist.server.catalogs.generate_typescript import render_row_templates_typescript
from shortlist.server.catalogs.models import NumericRange, SettingDefinition
from shortlist.server.catalogs.responses import NumericRangeOut, SettingDefinitionOut
from shortlist.server.catalogs.settings import _setting
from shortlist.server.catalogs.templates import BROWSER_ROW_INPUT_DEFAULTS, ROW_INPUT_DEFAULTS
from shortlist.server.services.rows.models import CollectionIn
from shortlist.server.settings_store import DEFAULTS, KNOWN_KEYS, PRIVATE_KEYS, SECRET_KEYS


def test_settings_catalog_covers_every_public_writable_setting() -> None:
    catalog = get_settings_catalog()
    by_key = {definition.key: definition for definition in catalog}

    assert set(by_key) == KNOWN_KEYS
    assert not (set(by_key) & PRIVATE_KEYS)
    assert {key for key, definition in by_key.items() if definition.secret} == SECRET_KEYS - PRIVATE_KEYS

    for key, definition in by_key.items():
        assert definition.label.strip()
        assert definition.description.strip()
        assert definition.effects
        assert definition.required_capabilities
        if key in DEFAULTS:
            assert definition.has_default is True
            assert definition.default == DEFAULTS[key]
        else:
            assert definition.has_default is False


@pytest.mark.parametrize("key", ["exa.apikey", "keenable.apikey"])
def test_a_search_key_that_bills_per_search_declares_spend(key: str) -> None:
    assert Effect.PROVIDER_SPEND in {effect.kind for effect in get_setting_definition(key).effects}


@pytest.mark.parametrize("key", ["curator.provider", "curator.model", "llm_web.search_provider"])
def test_an_ai_provider_setting_says_ordinary_runs_can_spend(key: str) -> None:
    spend = [e for e in get_setting_definition(key).effects if e.kind is Effect.PROVIDER_SPEND]

    assert [e.description for e in spend] == [
        "AI web search, AI-written rows and AI poster images can consume provider credits."
    ]


@pytest.mark.parametrize("app", ["overseerr", "radarr", "sonarr"])
@pytest.mark.parametrize("field", ["url", "apikey"])
def test_a_request_app_connection_is_not_tied_to_the_request_destination(app: str, field: str) -> None:
    """A "Your requests" row reads every app with an address and a key, whatever `requests.target` says."""
    assert get_setting_definition(f"requests.{app}.{field}").prerequisites == ()


def test_catalog_distinguishes_null_value_from_reset() -> None:
    assert get_setting_definition("requests.min_rating_other").reset_behavior is ResetBehavior.LITERAL_NULL
    assert get_setting_definition("sync.watch_cron").reset_behavior is ResetBehavior.RESTORE_DEFAULT


def test_unknown_settings_fail_closed() -> None:
    with pytest.raises(KeyError, match="unknown setting"):
        get_setting_definition("new.unclassified.setting")


def test_row_templates_have_complete_effective_configuration() -> None:
    templates = get_template_catalog()

    assert templates
    assert len({template.id for template in templates}) == len(templates)
    assert {template.id for template in templates if template.kind == "ai"} == {"describe-a-row"}
    expected_fields = set(templates[0].effective_values)
    assert expected_fields

    for template in templates:
        assert set(template.effective_values) == expected_fields
        assert set(template.values) <= expected_fields
        assert tuple(template.values) == template.changed_fields
        assert template.effects == (Effect.LOCAL_CONFIG,)


def test_public_catalog_preserves_future_fields_at_every_nested_boundary() -> None:
    source = next(item for item in get_settings_catalog() if item.range is not None)
    payload = source.model_dump(mode="json")
    payload["future_setting_metadata"] = "kept"
    payload["range"]["future_unit_metadata"] = "kept"
    payload["options"] = [{"value": 1, "label": "One", "description": None, "future_option_metadata": "kept"}]
    payload["prerequisites"] = [
        {"key": "enabled", "values": [True], "description": "Enabled", "future_prerequisite_metadata": "kept"}
    ]
    payload["effects"][0]["future_effect_metadata"] = "kept"

    assert SettingDefinitionOut.model_validate(payload).model_dump(mode="json") == payload
    with pytest.raises(ValidationError):
        SettingDefinition.model_validate(payload)


def test_internal_range_remains_strict_and_public_range_preserves_extensions() -> None:
    payload = {"minimum": 1, "maximum": 10, "future": "kept"}
    assert NumericRangeOut.model_validate(payload).model_dump()["future"] == "kept"
    with pytest.raises(ValidationError):
        NumericRange.model_validate(payload)


def test_generated_frontend_row_templates_are_current() -> None:
    generated = Path(__file__).resolve().parents[4] / "web/src/lib/rows/row-templates.generated.ts"

    assert generated.read_text() == render_row_templates_typescript()


def test_browser_transient_defaults_are_not_advertised_to_assistants() -> None:
    """The browser needs its REST request default without making it a persistent MCP field."""
    assert BROWSER_ROW_INPUT_DEFAULTS["defer_rename"] is False
    assert "defer_rename" not in ROW_INPUT_DEFAULTS


def test_a_capability_the_effects_already_imply_is_refused() -> None:
    """A `capabilities=` argument must always add something, or a reader cannot tell the ones that do."""
    with pytest.raises(ValueError, match=r"new\.key: capabilities already implied.*config\.write"):
        _setting("new.key", "Label", "Description.", SettingGroup.SYSTEM, capabilities=(Capability.CONFIG_WRITE,))


def test_the_removed_library_cleanup_interval_is_a_local_setting_not_a_plex_write() -> None:
    [definition] = [d for d in get_settings_catalog() if d.key == "sync.watch_full_days"]

    assert definition.required_capabilities == (Capability.CONFIG_WRITE,)


def test_every_schedule_requires_the_schedules_capability() -> None:
    schedules = [d for d in get_settings_catalog() if d.group is SettingGroup.SCHEDULES]

    assert schedules
    assert all(Capability.SCHEDULES_WRITE in d.required_capabilities for d in schedules)


def test_every_stored_row_field_is_offered_to_assistants() -> None:
    """A field added to `CollectionIn` has to be listed too, or assistants and templates silently lack it."""
    request_controls = {"defer_rename", "dry_run"}

    assert set(ROW_INPUT_DEFAULTS) == set(CollectionIn.model_fields) - request_controls
