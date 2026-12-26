"""`docs/_config.yml` names the stable release by hand, and the landing page and every docs page print it."""

from __future__ import annotations

import re
from pathlib import Path

from scripts.build_feed import releases

REPO = Path(__file__).resolve().parents[3]


def test_the_site_names_the_newest_release_that_was_not_withdrawn() -> None:
    dated = releases((REPO / "CHANGELOG.md").read_text(encoding="utf-8"))
    newest = next(release for release in dated if "withdrawn" not in release["note"])
    config = (REPO / "docs" / "_config.yml").read_text(encoding="utf-8")
    named = {key: re.search(rf"^{key}: (.+)$", config, re.M).group(1) for key in ("stable_version", "stable_released")}
    assert named == {"stable_version": newest["version"], "stable_released": newest["date"]}, (
        "set stable_version and stable_released in docs/_config.yml to the newest CHANGELOG release"
    )
