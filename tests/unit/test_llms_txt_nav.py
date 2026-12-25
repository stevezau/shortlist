"""`docs/llms.txt` lists the pages by hand, so a new page in the site's nav can be left out of it."""

from __future__ import annotations

from pathlib import Path

from tests.unit.test_llms_full import _load_builder

LLMS_TXT = Path(__file__).resolve().parents[2] / "docs" / "llms.txt"


def test_every_nav_page_is_listed() -> None:
    builder = _load_builder()
    urls = builder._nav_urls(builder._load_config())
    assert urls, "no nav read from _config.yml"
    index = LLMS_TXT.read_text()

    # The list writes each page as Liquid, without the nav's trailing slash.
    missing = [url for url in urls if f"'{url.rstrip('/') or '/'}' | absolute_url" not in index]

    assert not missing, f"pages in the nav that llms.txt does not list: {missing}"
