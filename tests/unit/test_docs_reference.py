"""The reference pages name everything a script can send: a new job kind or row field needs its line there."""

from __future__ import annotations

import re
from pathlib import Path

from shortlist.server.services.jobs import KINDS
from shortlist.server.services.row_editing import CollectionIn

REFERENCE = Path(__file__).resolve().parents[2] / "docs" / "reference"


def _unnamed(names, text: str) -> list[str]:
    return sorted(name for name in names if f"`{name}`" not in text and not re.search(rf"\b{name}\b[?:,}}]", text))


def test_every_job_kind_you_can_start_by_hand_is_named() -> None:
    api = (REFERENCE / "api.md").read_text()

    assert not _unnamed(KINDS, api)


def test_every_row_field_is_named() -> None:
    reference = "".join(page.read_text() for page in sorted(REFERENCE.glob("*.md")))
    reference += (REFERENCE.parent / "guides" / "requests.md").read_text()

    assert not _unnamed(CollectionIn.model_fields, reference)
