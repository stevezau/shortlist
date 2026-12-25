"""The row editor's seeds for before settings load must equal the server's defaults."""

from __future__ import annotations

import pytest

from shortlist.server.settings_store import DEFAULTS
from tests.unit.test_web_constant_parity import CONSTANTS_TS, _exported_number


@pytest.mark.parametrize(
    ("ts_name", "key"),
    [
        ("RECENT_COUNT_DEFAULT", "recommendations.recent_count"),
        ("MAX_SEEDS_DEFAULT", "recommendations.max_seeds"),
    ],
)
def test_the_spa_seed_matches_the_server_default(ts_name: str, key: str) -> None:
    assert _exported_number(CONSTANTS_TS.read_text(encoding="utf-8"), ts_name) == DEFAULTS[key]
