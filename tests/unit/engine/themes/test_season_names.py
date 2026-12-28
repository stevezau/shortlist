"""shortlist/engine/themes/season_names.py: every season's name in the languages rows can be named in (#335)."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest

from shortlist.engine.themes.season_names import DEFAULT_ROW_LANGUAGE, ROW_LANGUAGES, SEASON_NAMES, season_name
from shortlist.engine.themes.seasons import BUILTIN_SEASONS, PRESETS

ENGLISH = {
    **{slug: season.name for slug, season in BUILTIN_SEASONS.items()},
    **{preset.key: preset.season.name for preset in PRESETS},
}
ROW_LANGUAGE_TS = Path(__file__).resolve().parents[4] / "web" / "src" / "lib" / "rows" / "row-language.ts"


def test_every_language_offered_has_names_and_no_other_does() -> None:
    assert set(SEASON_NAMES) == set(ROW_LANGUAGES) - {DEFAULT_ROW_LANGUAGE}


@pytest.mark.parametrize("language", SEASON_NAMES)
def test_every_name_is_for_a_real_season_and_can_be_saved(language: str) -> None:
    names = SEASON_NAMES[language]

    assert set(names) <= set(ENGLISH), "a key no season has is never read"
    assert {"christmas", "valentines", "easter", "mothers_day"} <= set(names)
    assert all(name == name.strip() and 0 < len(name) <= 40 for name in names.values())
    assert not [slug for slug, name in names.items() if name == ENGLISH[slug]], "leave out a name that is the same"


@pytest.mark.parametrize("language", SEASON_NAMES)
def test_two_seasons_share_a_name_only_where_they_do_in_english(language: str) -> None:
    """Two seasons with one name can't both be added, so a translation must not merge two that English keeps apart."""
    spoken = {slug: season_name(slug, english, language).casefold() for slug, english in ENGLISH.items()}
    shared = {name for name, count in Counter(spoken.values()).items() if count > 1}

    for name in shared:
        assert len({ENGLISH[slug] for slug, given in spoken.items() if given == name}) == 1, name


def test_a_season_with_no_translation_and_an_unknown_language_read_in_english() -> None:
    assert season_name("anzac_day", "Anzac Day", "da") == "Anzac Day"
    assert season_name("christmas", "Christmas", "xx") == "Christmas"


def test_settings_offers_the_same_languages() -> None:
    offered = re.findall(r'\{ code: "([^"]+)", label: "[^"]+" \}', ROW_LANGUAGE_TS.read_text(encoding="utf-8"))

    assert sorted(offered) == sorted(ROW_LANGUAGES)
