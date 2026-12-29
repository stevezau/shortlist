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


# Written by hand for people deciding whether to install. The feed and llms-full.txt are generated.
PUBLIC_TEXT = ["README.md", ".github/dockerhub-overview.md", "docs/llms.txt", "docs/**/*.md", "docs/**/*.html"]
NOT_ON_THE_SITE = "docs/README.md"  # tells whoever makes the release to take these sentences out


def _still_promised(changelog: str, pages: dict[str, str]) -> list[str]:
    """Pages that call something unreleased when the CHANGELOG has nothing unreleased."""
    unreleased = re.search(r"^## \[Unreleased\]\n(.*?)(?=^## \[|\Z)", changelog, re.M | re.S)
    assert unreleased, "CHANGELOG.md has no [Unreleased] heading"
    if unreleased.group(1).strip():
        return []
    return [name for name, text in pages.items() if re.search(r"next[\s>]+release", text, re.I)]


def test_nothing_is_still_promised_for_a_release_that_is_out() -> None:
    pages = {
        name: path.read_text(encoding="utf-8")
        for pattern in PUBLIC_TEXT
        for path in sorted(REPO.glob(pattern))
        if (name := str(path.relative_to(REPO))) != NOT_ON_THE_SITE
    }
    assert "README.md" in pages and "docs/_layouts/home.html" in pages
    late = _still_promised((REPO / "CHANGELOG.md").read_text(encoding="utf-8"), pages)
    assert not late, f"these say a feature comes with the next release, and that release is out: {late}"


def test_the_promise_check_waits_for_the_release() -> None:
    pages = {"a.md": "It comes with the next\nrelease.", "b.md": "Install it.", "c.md": "> Next\n> release: x."}
    assert _still_promised("## [Unreleased]\n\n### Added\n\n- x\n\n## [1.0.0]\n", pages) == []
    assert _still_promised("## [Unreleased]\n\n## [1.0.0]\n\n- x\n", pages) == ["a.md", "c.md"]
