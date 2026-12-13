"""The assistant catalogs: what they cover, how the public output keeps unknown fields, and the generated TypeScript."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from shortlist.server.catalogs import (
    Effect,
    ResetBehavior,
    get_setting_definition,
    get_settings_catalog,
    get_template_catalog,
    require_known_effects,
)
from shortlist.server.catalogs.generate_typescript import render_row_templates_typescript
from shortlist.server.catalogs.models import NumericRange, SettingDefinition
from shortlist.server.catalogs.responses import NumericRangeOut, SettingDefinitionOut
from shortlist.server.catalogs.templates import BROWSER_ROW_INPUT_DEFAULTS, ROW_INPUT_DEFAULTS
from shortlist.server.services.settings_validation import KNOWN_KEYS
from shortlist.server.settings_store import DEFAULTS, PRIVATE_KEYS, SECRET_KEYS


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


def test_catalog_distinguishes_null_value_from_reset() -> None:
    assert get_setting_definition("requests.min_rating_other").reset_behavior is ResetBehavior.LITERAL_NULL
    assert get_setting_definition("sync.watch_cron").reset_behavior is ResetBehavior.RESTORE_DEFAULT


def test_unknown_settings_and_effects_fail_closed() -> None:
    with pytest.raises(KeyError, match="unknown setting"):
        get_setting_definition("new.unclassified.setting")

    with pytest.raises(ValueError, match="unknown effect"):
        require_known_effects(["local_config", "unclassified_admin_shortcut"])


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
    generated = Path("web/src/lib/row-templates.generated.ts")

    assert generated.read_text() == render_row_templates_typescript()


def test_browser_transient_defaults_are_not_advertised_to_assistants() -> None:
    """The browser needs its REST request default without making it a persistent MCP field."""
    assert BROWSER_ROW_INPUT_DEFAULTS["defer_rename"] is False
    assert "defer_rename" not in ROW_INPUT_DEFAULTS
