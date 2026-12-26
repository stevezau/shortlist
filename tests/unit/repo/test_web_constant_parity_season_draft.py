"""The season form's limits, copied into `season-draft.ts`, pinned to the server.

A limit that moves on one side makes the form block valid input or let through input the API refuses.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from shortlist.engine.themes.seasons import MAX_AFTER_DAYS, MAX_EASTER_OFFSET, MAX_LEAD_DAYS
from shortlist.server.api.seasons import SeasonIn

SEASON_DRAFT_TS = Path(__file__).resolve().parents[3] / "web" / "src" / "lib" / "seasons" / "season-draft.ts"


@pytest.fixture(scope="module")
def ts_source() -> str:
    return SEASON_DRAFT_TS.read_text(encoding="utf-8")


def _ts_constant(source: str, pattern: str, name: str) -> str:
    match = re.search(rf"^(?:export )?const {re.escape(name)} = {pattern};", source, re.MULTILINE)
    assert match, f"{name} is not a constant in season-draft.ts: was it renamed?"
    return match.group(1)


def _season_field(name: str) -> dict:
    return SeasonIn.model_json_schema()["properties"][name]


@pytest.mark.parametrize(
    ("ts_name", "python_value"),
    [
        ("MAX_LEAD_DAYS", MAX_LEAD_DAYS),
        ("MAX_AFTER_DAYS", MAX_AFTER_DAYS),
        ("MAX_EASTER_OFFSET", MAX_EASTER_OFFSET),
        ("MAX_TAGS", _season_field("tags")["maxItems"]),
        ("MAX_COLLECTIONS", _season_field("collections")["maxItems"]),
        ("MAX_PICKS", _season_field("picks")["maxItems"]),
        ("MAX_EXCLUDED_GENRES", _season_field("excluded_genres")["maxItems"]),
        ("MAX_EMOJI_CHARS", _season_field("emoji")["maxLength"]),
    ],
)
def test_the_season_form_limit_is_the_servers(ts_source: str, ts_name: str, python_value: int) -> None:
    assert int(_ts_constant(ts_source, r"(\d+)", ts_name)) == python_value
