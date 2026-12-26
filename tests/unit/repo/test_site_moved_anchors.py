"""The old-anchor redirects in `docs/`: where they point, and that a bad URL hash cannot break them.

The scripts run in node against a stub `window` and `document`, because the redirect table is JavaScript and
a browser is not available to the unit suite.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.repo.docs_support import DOCS, _anchors

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

SITE_JS = DOCS / "assets" / "js" / "site.js"

#: `%` with no two hex digits after it: `decodeURIComponent` throws on it.
BAD_HASH = "#100%"


def _moved_block() -> str:
    text = SITE_JS.read_text(encoding="utf-8")
    start = text.index("var MOVED")
    return text[start : text.index("/* ------------------------------------------------------- mobile sidebar", start)]


def _reference_script() -> str:
    text = (DOCS / "reference.md").read_text(encoding="utf-8")
    return re.search(r"<script>(.*?)</script>", text, re.DOTALL).group(1)


def _run(script: str, pathname: str = "/", url_hash: str = "") -> str:
    stubs = (
        f"const location = {{pathname: {json.dumps(pathname)}, hash: {json.dumps(url_hash)}, replace() {{}}}};"
        "const window = {location}; const document = {getElementById: () => null};"
    )
    done = subprocess.run(["node", "-e", stubs + script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _page(url_path: str) -> Path:
    return DOCS / f"{url_path.strip('/')}.md"


def test_every_moved_anchor_points_at_a_heading_that_exists() -> None:
    moved = json.loads(_run(_moved_block() + "console.log(JSON.stringify(MOVED));"))
    broken = []
    for targets in moved.values():
        for target in targets.values():
            url_path, _, fragment = target.partition("#")
            page = _page(url_path)
            if not page.is_file() or (fragment and fragment not in _anchors(page)):
                broken.append(target)
    assert not broken, f"site.js redirects to nowhere: {broken}"


def test_a_malformed_hash_does_not_stop_the_rest_of_site_js() -> None:
    out = _run(_moved_block() + "console.log('still running');", "/guides/rows/", BAD_HASH)
    assert out.strip() == "still running"


def test_a_malformed_hash_does_not_throw_on_the_reference_index() -> None:
    _run(_reference_script(), "/reference/", BAD_HASH)
