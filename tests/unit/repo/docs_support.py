"""Finds the docs pages and the anchors each one renders."""

from __future__ import annotations

import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[3] / "docs"


HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.M)


#: kramdown's `{#explicit-id}` suffix, and any hand-written HTML anchor.
EXPLICIT_ID = re.compile(r"\{#([A-Za-z0-9_-]+)\}\s*$")


HTML_ID = re.compile(r"""\sid=["']([A-Za-z0-9_-]+)["']""")


def _slugify(text: str) -> str:
    """The heading id GitHub Pages actually produces, checked against the deployed HTML.

    Derived by fetching all 24 published pages and diffing their real `<h*, id=...>` values against
    this function, because the obvious sources are both wrong here. The stock `kramdown` gem DELETES
    underscores (`source_viewed_at` -> `sourceviewedat`), and trusting it cost a live regression:
    two correct anchors in the split reference were "fixed" into two broken ones. GitHub Pages runs
    kramdown with the GFM parser, which KEEPS them.

    The other detail worth keeping, and the one a tidier regex gets wrong: runs are not collapsed.
    Deleting a character that sat between two spaces leaves two spaces, and each becomes its own
    hyphen — "Requests (Radarr / Sonarr, or Overseerr)" is `requests-radarr--sonarr-or-overseerr`.

    Re-derive it the same way if it ever drifts: compare against the deployed site, never against a
    local markdown library.
    """
    # The slug comes from the RENDERED text, so inline code and link markup go first.
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^[^a-zA-Z]+", "", text)
    text = re.sub(r"[^a-zA-Z0-9 _-]", "", text)
    return text.replace(" ", "-").lower()


def _anchors(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    found = set(HTML_ID.findall(text))
    for raw in HEADING.findall(text):
        if explicit := EXPLICIT_ID.search(raw):
            found.add(explicit.group(1))
            raw = EXPLICIT_ID.sub("", raw)
        found.add(_slugify(raw))
    return found
