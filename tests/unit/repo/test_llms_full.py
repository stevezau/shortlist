"""`docs/llms-full.txt` is generated and committed, so something has to fail when it goes stale.

The file is the whole docs corpus in one fetch, for AI agents that would otherwise crawl 25 pages.
Nothing in the Jekyll build produces it — GitHub Pages runs only its allow-listed plugins — so it is
built by `scripts/build_llms_full.py` and committed. A committed derivative with no check rots the
first time someone edits a page and doesn't know the script exists, and it rots INVISIBLY: the site
keeps serving a file that confidently describes the docs as they were months ago.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts import build_llms_full

REPO = Path(__file__).resolve().parents[3]
DOCS = REPO / "docs"
GENERATED = DOCS / "llms-full.txt"


@pytest.fixture(scope="module")
def built() -> str:
    return build_llms_full.build()


def test_committed_file_matches_a_fresh_build(built: str) -> None:
    """The actual drift guard: edit a docs page without rerunning the script and this fails."""
    committed = GENERATED.read_text()
    assert committed == built, "docs/llms-full.txt is out of date with docs/. Run: python scripts/build_llms_full.py"


def test_it_publishes_at_its_own_url_not_over_llms_txt() -> None:
    """Pinning a bug this file actually had.

    The header is lifted from `llms.txt`, which is itself a Jekyll page carrying
    `permalink: /llms.txt`. Copied verbatim, that front matter came along, and Jekyll would have
    published llms-full.txt ON TOP of the real llms.txt — losing the index file and serving 450KB
    to every agent that asked for the short one. Nothing about the output looked wrong.
    """
    head = GENERATED.read_text()[:200]
    assert "permalink: /llms-full.txt" in head
    assert "permalink: /llms.txt" not in head


def test_no_unrendered_liquid_reaches_the_reader(built: str) -> None:
    """An agent reading `{{ site.stable_version }}` gets a worse answer than one reading nothing."""
    # Between these tags Jekyll prints braces as they are, for a page that writes about braces.
    rendered = re.sub(r"\{% raw %\}.*?\{% endraw %\}", "", built, flags=re.DOTALL)
    leaked = re.findall(r"\{\{.*?\}\}|\{%.*?%\}", rendered, re.DOTALL)
    assert not leaked, f"unrendered Liquid in llms-full.txt: {leaked[:3]}"


def test_braces_a_page_writes_about_stay_between_raw_tags() -> None:
    """This file goes through Liquid as well, which would empty them."""
    page = "Type:\n\n<!-- {% raw %} -->\n\n`{{ headline }}`\n\n<!-- {% endraw %} -->\n\nDone. <!-- gone -->"
    actual = build_llms_full._render(page, {}, {"url": "https://example.com"}, DOCS / "guides/requests.md")
    assert actual == "Type:\n\n{% raw %}\n\n`{{ headline }}`\n\n{% endraw %}\n\nDone."


@pytest.mark.parametrize(
    "expression",
    ["{{site.stable_version}}", "{{ site.stable_version }}", "{{ site.stable_version | escape }}"],
)
def test_site_version_is_rendered_with_optional_whitespace(expression: str) -> None:
    actual = build_llms_full._render(
        f"Install stable {expression}.", {}, {"stable_version": "1.9.3"}, DOCS / "getting-started.md"
    )
    assert actual == "Install stable 1.9.3."


def test_every_published_page_is_included(built: str) -> None:
    """A page missing from `_config.yml` nav would be silently dropped from the corpus.

    `build()` raises on that, so this asserts the positive: every page that ships has a section.
    """
    pages = {p for p in DOCS.rglob("*.md") if p.name != "README.md"}
    assert len(re.findall(r"^Source: ", built, re.MULTILINE)) == len(pages)


def test_the_faq_answers_survive_the_strip(built: str) -> None:
    """The FAQ page ends in a Liquid loop building JSON-LD, and the stripper removes it.

    Worth a test because the failure is one-sided: strip slightly too much and the FAQ prose — the
    single most useful page for an agent answering a question about Shortlist — vanishes while the
    file still looks complete and still has its 25 sections.
    """
    assert "How is this private? Plex doesn't have per-user collections." in built
    assert "Will it fight with Kometa?" in built
    assert '"@type": "FAQPage"' not in built


def test_the_privacy_write_order_is_carried_as_prose(built: str) -> None:
    """The three-step ordering reaches the FAQ through an HTML include, not as markdown.

    It is the load-bearing claim in these docs — get the order wrong and rows leak — so an agent
    summarising Shortlist's privacy model must be able to read it here, not just see a dropped tag.
    """
    steps = ("Create the row unpromoted", "Add the share filter to every other account", "Promote it onto Home")
    positions = [built.index(step) for step in steps]
    assert positions == sorted(positions), "the published docs state the write order wrongly"
