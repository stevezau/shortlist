"""shortlist/server/catalogs/row_names.py: every ready-made row's name in the languages rows can be named in (#335)."""

from __future__ import annotations

import re

import pytest

from shortlist.engine.rows.placeholders import THEME
from shortlist.engine.themes.season_names import DEFAULT_ROW_LANGUAGE, ROW_LANGUAGES
from shortlist.server.catalogs.row_names import (
    DEFAULT_ROW,
    MOVIE_NIGHT,
    ROW_NAMES,
    WATCHED_AT_HOME,
    WATCHED_AT_HOME_NAME,
    row_name,
)
from shortlist.server.catalogs.templates import get_template_catalog, get_template_definition, name_in_language
from shortlist.server.services.movie_night import NAME
from shortlist.server.settings_store import DEFAULTS

ENGLISH = {
    **{t.id: t.values["name"] for t in get_template_catalog() if THEME not in t.values["name"]},
    DEFAULT_ROW: DEFAULTS["row.name_template"],
    WATCHED_AT_HOME: WATCHED_AT_HOME_NAME,
    MOVIE_NIGHT: NAME,
}


def _placeholders(name: str) -> list[str]:
    return sorted(re.findall(r"\{[^}]*\}", name))


def _emoji(name: str) -> str:
    first = name.split(" ", 1)[0]
    return "" if first[0].isalnum() or first[0] == "{" else first


def test_every_language_offered_has_names_and_no_other_does() -> None:
    assert set(ROW_NAMES) == set(ROW_LANGUAGES) - {DEFAULT_ROW_LANGUAGE}


@pytest.mark.parametrize("language", ROW_NAMES)
def test_every_ready_made_row_is_named_with_the_same_emoji_and_placeholders(language: str) -> None:
    names = ROW_NAMES[language]

    assert set(names) == set(ENGLISH)
    for key, name in names.items():
        assert name != ENGLISH[key], key
        assert _placeholders(name) == _placeholders(ENGLISH[key]), key
        assert _emoji(name) == _emoji(ENGLISH[key]), key


@pytest.mark.parametrize("language", ROW_NAMES)
def test_no_two_rows_of_a_language_share_a_name(language: str) -> None:
    """Plex merges two rows with one title, and Shortlist refuses the second."""
    names = [DEFAULTS["row.name_template"], *ROW_NAMES[language].values()]

    assert len({name.casefold() for name in names}) == len(names)


def test_only_the_row_name_of_a_template_changes_with_the_language() -> None:
    english, danish = get_template_definition("popular-here"), get_template_definition("popular-here", "da")

    assert danish.values["name"] == danish.effective_values["name"] == "👥 Populært på denne server: {library_name}"
    assert english.values["name"] == "👥 Popular {library_name} on this server"
    assert danish.title == english.title
    assert {**danish.values, "name": ""} == {**english.values, "name": ""}


def test_a_name_with_no_translation_and_an_unknown_language_read_in_english() -> None:
    assert row_name("ai-agent", "✨ {theme}", "da") == "✨ {theme}"
    assert row_name("popular-here", "Popular", "xx") == "Popular"


@pytest.mark.parametrize("language", ROW_NAMES)
def test_a_name_shortlist_gave_goes_to_any_language_and_back(language: str) -> None:
    for key, english in ENGLISH.items():
        translated = ROW_NAMES[language][key]
        stays = key == MOVIE_NIGHT
        assert name_in_language(english, language) == (english if stays else translated), key
        assert name_in_language(translated, "en") == (translated if stays else english), key


@pytest.mark.parametrize("name", ["", "Sunday films", "✨ {theme}", "🎯 because you watched {top_seed}"])
def test_a_name_of_the_owners_own_is_the_same_in_every_language(name: str) -> None:
    assert name_in_language(name, "da") == name
