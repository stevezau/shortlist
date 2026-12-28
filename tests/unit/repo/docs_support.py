"""Finds the docs pages and the anchors each one renders."""

from __future__ import annotations

import re
from pathlib import Path

from shortlist.server.assistant.docs import anchor

DOCS = Path(__file__).resolve().parents[3] / "docs"


HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.M)


#: kramdown's `{#explicit-id}` suffix, and any hand-written HTML anchor.
EXPLICIT_ID = re.compile(r"\{#([A-Za-z0-9_-]+)\}\s*$")


HTML_ID = re.compile(r"""\sid=["']([A-Za-z0-9_-]+)["']""")


def _anchors(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    found = set(HTML_ID.findall(text))
    for raw in HEADING.findall(text):
        if explicit := EXPLICIT_ID.search(raw):
            found.add(explicit.group(1))
            raw = EXPLICIT_ID.sub("", raw)
        found.add(anchor(raw))
    return found
