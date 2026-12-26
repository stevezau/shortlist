"""The settings catalogue and `VALIDATORS` describe the same values: what one advertises, the other enforces."""

from __future__ import annotations

import pytest

from shortlist.server.catalogs.models import SettingDefinition, ValueType
from shortlist.server.catalogs.settings import get_settings_catalog
from shortlist.server.services.settings.validation import VALIDATORS

_CATALOG = [definition for definition in get_settings_catalog() if definition.key in VALIDATORS]


def _edges(definition: SettingDefinition) -> list[tuple[object, bool]]:
    """(value, whether the catalogue says it is allowed) at each advertised edge."""
    bounds = definition.range
    step = 1 if definition.value_type is ValueType.INTEGER else 0.01
    above_minimum = bounds.minimum + step
    return [
        (bounds.minimum - step, False),
        (bounds.minimum, not bounds.exclusive_minimum),
        (above_minimum, True),
        (bounds.maximum, True),
        (bounds.maximum + step, False),
    ]


@pytest.mark.parametrize("definition", [d for d in _CATALOG if d.range is not None], ids=lambda d: d.key)
def test_every_advertised_range_is_the_enforced_one(definition: SettingDefinition) -> None:
    for value, allowed in _edges(definition):
        assert (VALIDATORS[definition.key](value) is None) is allowed, f"{definition.key}={value!r}"
        assert definition.range.contains(value) is allowed, f"catalogue says otherwise for {value!r}"


@pytest.mark.parametrize(
    "definition",
    [d for d in _CATALOG if d.options and d.value_type not in (ValueType.STRING_LIST, ValueType.INTEGER_LIST)],
    ids=lambda d: d.key,
)
def test_every_advertised_option_is_accepted_and_nothing_else(definition: SettingDefinition) -> None:
    for option in definition.options:
        assert VALIDATORS[definition.key](option.value) is None, f"{definition.key} refuses {option.value!r}"
    assert VALIDATORS[definition.key]("not-an-option")


@pytest.mark.parametrize("definition", [d for d in _CATALOG if d.value_type is ValueType.BOOLEAN], ids=lambda d: d.key)
def test_every_boolean_refuses_the_word_false(definition: SettingDefinition) -> None:
    assert VALIDATORS[definition.key]("false")
