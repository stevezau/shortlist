"""What the screenshot captures share: where they write, and that they only run when asked to."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

SHOTS_DIR = os.environ.get("SHOTS_DIR")
skip_unless_capturing = pytest.mark.skipif(not SHOTS_DIR, reason="set SHOTS_DIR to capture screenshots")


def shot_path(name: str) -> Path:
    """Where the capture called `name` is written, with the folder made."""
    out = Path(SHOTS_DIR) / name
    out.parent.mkdir(parents=True, exist_ok=True)
    return out
