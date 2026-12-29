"""The docs search behind Ask Shortlist, over the docs this version ships."""

import pytest

from shortlist.server.assistant import docs
from shortlist.server.assistant.docs import SITE
from tests.unit.repo.docs_support import DOCS, _anchors


def _source(url: str):
    name = url.partition("#")[0].removeprefix(SITE).strip("/") or "index"
    page = DOCS / f"{name}.md"
    return page if page.is_file() else DOCS / name / "index.md"


def test_every_link_goes_to_a_heading_that_exists():
    linked = {part.url for part in docs.parts() if "#" in part.url}

    assert len(linked) > 200
    assert not [url for url in linked if url.partition("#")[2] not in _anchors(_source(url))]


def test_every_page_is_searchable_but_those_for_people_choosing_a_tool():
    bundled = {line.split(SITE)[1] for line in docs.DOCS.read_text().splitlines() if line.startswith(f"Source: {SITE}")}

    assert bundled - {part.url.partition("#")[0].removeprefix(SITE) for part in docs.parts()} == {
        "",
        "improve-plex-recommendations/",
        "plex-ai-recommendations/",
        "plex-christmas-halloween-rows/",
        "plex-how-to/",
        "plex-movie-night/",
        "plex-per-user-collections/",
        "plex-recommendation-tools/",
        "plex-recommendations-watch-history/",
        "plex-watchlist-requests/",
    }


@pytest.mark.parametrize(
    ("words", "page"),
    [
        ("single sign-on", "guides/single-sign-on/"),
        ("ollama context window", "guides/ai/#ollama-raise-the-context-window"),
        ("uninstall", "faq/#what-if-i-uninstall"),
        ("row missing", "guides/troubleshooting/#a-row-is-missing-and-you-didnt-switch-it-off"),
        ("backup restore", "guides/troubleshooting/#backups"),
        ("row schedule time", "guides/schedules/#row-schedules"),
        ("radarr sonarr missing titles", "guides/requests/#requests-radarr--sonarr-or-overseerr"),
        ("reverse proxy subpath", "reference/environment/#serving-from-a-subpath"),
    ],
)
def test_a_search_finds_the_page_that_answers_it(words, page):
    assert SITE + page in [part.url for part in docs.search(words)]


def test_a_long_section_comes_in_pieces():
    assert max(len(part.text) for part in docs.parts()) <= docs._PART_CHARS


@pytest.mark.parametrize("words", ["", "?!", "zzzzqqqq"])
def test_words_that_match_nothing_find_nothing(words):
    assert docs.search(words) == []


def test_search_syntax_is_read_as_words():
    assert docs.search('uninstall" OR *') == docs.search("uninstall OR")


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("guides/ai/#ask-shortlist", "guides/ai/#ask-shortlist"),
        ("guides/ai/", "guides/ai/"),
        ("guides/ai/#sarah-watched-dune", "guides/ai/"),
        ("guides/ai/?who=sarah", ""),
        ("sarah-watched-dune/", ""),
    ],
)
def test_a_link_keeps_only_what_is_a_real_page(written, kept):
    assert docs.only_real_links(f"See [this]({SITE}{written}), or {SITE}{written}.") == (
        f"See [this]({SITE}{kept}), or {SITE}{kept}."
    )
