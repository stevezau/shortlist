"""The season editor repeats the server's limits so it can say what is wrong before a save is refused."""

import re
from pathlib import Path

import pytest

from shortlist.engine.themes.seasons import MAX_AFTER_DAYS, MAX_EASTER_OFFSET, MAX_LEAD_DAYS
from shortlist.server.api.seasons import SeasonIn

SEASON_DRAFT_TS = Path(__file__).parents[5] / "web" / "src" / "lib" / "seasons" / "season-draft.ts"


def _web_limit(name: str) -> int:
    found = re.search(rf"\bconst {name} = (\d+);", SEASON_DRAFT_TS.read_text(encoding="utf-8"))
    assert found, f"{name} is missing from season-draft.ts"
    return int(found.group(1))


def _field_max_length(field: str) -> int:
    return next(item.max_length for item in SeasonIn.model_fields[field].metadata if hasattr(item, "max_length"))


@pytest.mark.parametrize(
    ("name", "server"),
    [
        ("MAX_LEAD_DAYS", MAX_LEAD_DAYS),
        ("MAX_AFTER_DAYS", MAX_AFTER_DAYS),
        ("MAX_EASTER_OFFSET", MAX_EASTER_OFFSET),
    ],
)
def test_the_editor_allows_the_days_the_engine_allows(name: str, server: int) -> None:
    assert _web_limit(name) == server


@pytest.mark.parametrize(
    ("name", "field"),
    [
        ("MAX_TAGS", "tags"),
        ("MAX_COLLECTIONS", "collections"),
        ("MAX_PICKS", "picks"),
        ("MAX_EXCLUDED_GENRES", "excluded_genres"),
        ("MAX_EMOJI_CHARS", "emoji"),
    ],
)
def test_the_editor_allows_the_lengths_a_save_accepts(name: str, field: str) -> None:
    assert _web_limit(name) == _field_max_length(field)
