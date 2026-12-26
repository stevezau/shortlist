"""The sidebar and both navs must find a page's section from `site.nav`, never from its URL.

Some children of a section live at the top level of the site, so their URL does not contain the parent's.
"""

from __future__ import annotations

from pathlib import Path

DOCS = Path(__file__).resolve().parents[3] / "docs"


def test_no_template_decides_section_membership_by_url_substring() -> None:
    templates = [*DOCS.glob("_layouts/*.html"), *DOCS.glob("_includes/*.html")]
    assert templates
    offenders = [path.name for path in templates if "page.url contains" in path.read_text(encoding="utf-8")]
    assert offenders == []
