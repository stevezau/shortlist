"""Every relative link in `docs/` must land on a file that exists, at a heading that exists.

Jekyll publishes a link to a page that is gone, and a link into a heading that was renamed, without
complaining — so the failure only shows up when a reader clicks it. That risk is not theoretical
here: the docs are cross-linked between seven Plex how-to pages, eight guides and a reference, and a
page split or a retitled heading breaks inbound links silently.

Deliberately relative links only, and no YAML: `_config.yml`'s nav and the front-matter permalinks
would need a parser this suite does not otherwise depend on, and near enough every internal link the
site actually carries is written as a relative path to another source file.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.repo.docs_support import DOCS, _anchors

#: `[text](target)`, with an optional `"title"` after the target.
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
#: Liquid (`{{ ... }}`, `{% ... %}`) resolves at build time, so it is not ours to check.
SKIP_PREFIXES = ("http://", "https://", "mailto:", "tel:", "{{", "{%", "#{{")


def _pages() -> list[Path]:
    """Published sources only — `_layouts`, `_includes` and `_data` are Jekyll's, not the reader's."""
    return sorted(
        path for path in DOCS.rglob("*.md") if not any(part.startswith("_") for part in path.relative_to(DOCS).parts)
    )


@pytest.mark.parametrize("page", _pages(), ids=lambda p: str(p.relative_to(DOCS)))
def test_every_relative_link_resolves(page: Path) -> None:
    broken: list[str] = []
    for target in LINK.findall(page.read_text(encoding="utf-8", errors="replace")):
        if target.startswith(SKIP_PREFIXES):
            continue
        url, _, fragment = target.partition("#")
        if not url:  # a bare "#anchor": same page
            if fragment and fragment not in _anchors(page):
                broken.append(f"#{fragment} — this page has no such heading")
            continue
        if url.startswith("/"):
            continue  # a site-absolute path; Jekyll's permalinks decide it, not the file tree
        resolved = (page.parent / url).resolve()
        if not resolved.exists():
            broken.append(f"{url} — no such file")
        elif fragment and resolved.suffix == ".md" and fragment not in _anchors(resolved):
            broken.append(f"{url}#{fragment} — {resolved.name} has no such heading")
    assert not broken, f"{page.relative_to(DOCS)} links nowhere:\n  " + "\n  ".join(broken)
