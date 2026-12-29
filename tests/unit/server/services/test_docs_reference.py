"""The reference pages name everything a script can send: a new job kind, row field or setting needs its line there."""

from __future__ import annotations

import re
from pathlib import Path

from shortlist.server.services.job_catalog import KINDS
from shortlist.server.services.rows.models import CollectionIn
from shortlist.server.settings_store import DEFAULTS, PRIVATE_KEYS, SECRET_KEYS

REFERENCE = Path(__file__).resolve().parents[4] / "docs" / "reference"

# State Shortlist keeps about itself (wizard progress, dismissed alerts). No owner sets these.
INTERNAL_SETTINGS = {
    "dashboard.guide_hidden",
    "notifications.dismissed",
    "setup.completed",
    "setup.state",
    "setup.step",
}


def _unnamed(names, text: str) -> list[str]:
    return sorted(name for name in names if f"`{name}`" not in text and not re.search(rf"\b{name}\b[?:,}}]", text))


def test_every_job_kind_you_can_start_by_hand_is_named() -> None:
    api = (REFERENCE / "api.md").read_text()

    assert not _unnamed(KINDS, api)


def test_every_row_field_is_named() -> None:
    reference = "".join(page.read_text() for page in sorted(REFERENCE.glob("*.md")))
    reference += (REFERENCE.parent / "guides" / "requests.md").read_text()

    assert not _unnamed(CollectionIn.model_fields, reference)


def test_every_setting_has_its_own_anchor() -> None:
    settings = (REFERENCE / "settings.md").read_text()
    documented = (set(DEFAULTS) | SECRET_KEYS) - PRIVATE_KEYS - INTERNAL_SETTINGS

    # The anchor, not the printed name: a shared row shortens its second key to `.apikey`.
    missing = [key for key in documented if f'id="key-{re.sub(r"[._]", "-", key)}"' not in settings]

    assert not sorted(missing)
