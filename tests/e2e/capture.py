"""What the screenshot captures share: where they write, and that they only run when asked to."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image

SHOTS_DIR = os.environ.get("SHOTS_DIR")
skip_unless_capturing = pytest.mark.skipif(not SHOTS_DIR, reason="set SHOTS_DIR to capture screenshots")


def shot_path(name: str) -> Path:
    """Where the capture called `name` is written, with the folder made."""
    out = Path(SHOTS_DIR) / name
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def stack(
    pieces: list[Image.Image],
    size: tuple[int, int] | None = None,
    *,
    gap: int = 24,
    background: str | tuple = "#0e0e10",
) -> Image.Image:
    """Crops of one screen, one above the other, to drop the parts between them.

    With no `size` the picture is as big as the pieces and a margin of `gap` around them.
    """
    height = sum(piece.height for piece in pieces) + gap * (len(pieces) - 1)
    width = max(piece.width for piece in pieces)
    if size is None:
        size = (width + 2 * gap, height + 2 * gap)
    assert width <= size[0] and height <= size[1], f"{width}x{height} does not fit {size}"
    canvas = Image.new("RGB", size, background)
    top = (size[1] - height) // 2
    for piece in pieces:
        canvas.paste(piece, ((size[0] - piece.width) // 2, top))
        top += piece.height + gap
    return canvas
