"""The Requests page leaves out the routine "why it was not sent" notes by how they open, so those openings
must still be what the engine writes. A reworded one would put a warning on nearly every waiting title."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).parents[3]


def test_every_routine_opening_is_still_written_by_the_engine():
    page = (ROOT / "web/src/components/requests/request-parts.tsx").read_text()
    block = re.search(r"const ROUTINE_REASONS = \[(.*?)\];", page, re.S)
    assert block, "ROUTINE_REASONS moved: point this test at its new home"
    openings = re.findall(r'"([^"]+)"', block.group(1))
    engine = "".join((ROOT / "shortlist/engine/requests" / name).read_text() for name in ("missing.py", "holds.py"))

    assert openings
    assert [opening for opening in openings if f'"{opening}' not in engine] == []
