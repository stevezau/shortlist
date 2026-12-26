"""tests/fixtures/README.md is where a reader checks whether a response shape was ever recorded."""

from __future__ import annotations

import re
from pathlib import Path

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def test_every_fixture_has_a_row_and_every_row_a_fixture() -> None:
    listed = set(re.findall(r"^\| `([^`]+)`", (_FIXTURES / "README.md").read_text(), re.MULTILINE))

    assert listed == {path.name for path in _FIXTURES.iterdir()} - {"README.md"}
