"""The placeholders a row's name, description and poster text can carry, and the questions asked about them.

Every module that renders, matches, validates or reports a row's name asks one of a few questions about its
template: does it name a seed, does it follow the season, can a title be predicted without a run, may this
field use it. The answers live here, so a new placeholder is added in one place; the callers decide what to
do with them.

``web/src/lib/placeholders.ts`` is the SPA's copy of the token list and must stay in step with it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from shortlist.engine.models import RowSeason

if TYPE_CHECKING:
    from shortlist.engine.themes.seasons import Catalogue, Season
    from shortlist.engine.themes.themes import ThemeSpec

USER = "{user}"
LIBRARY_NAME = "{library_name}"
TOP_SEED = "{top_seed}"
SEASON = "{season}"
SEASON_EMOJI = "{season_emoji}"

#: A seasonal row's placeholders (discussion #124). Filled from the row's season by
#: `rows.titles.resolve_row_template`; one still standing afterwards means there was no season to fill it with.
SEASON_PLACEHOLDERS = (SEASON, SEASON_EMOJI)

THEME = "{theme}"
THEME_EMOJI = "{theme_emoji}"

#: An AI row's placeholders (#138). Filled from the row's theme by `rows.titles.resolve_row_template`.
THEME_PLACEHOLDERS = (THEME, THEME_EMOJI)


def names_a_seed(text: str) -> bool:
    """Whether the text names a watch (``{top_seed}``), so it needs a pick with a seed to be filled."""
    return TOP_SEED in text


def names_a_person(text: str) -> bool:
    """Whether the text, once filled, says something about one person: their name, or a title they watched."""
    return USER in text or names_a_seed(text)


def uses_season(text: str) -> bool:
    """Whether a name, description or poster line depends on the row's season."""
    return any(placeholder in text for placeholder in SEASON_PLACEHOLDERS)


def uses_theme(text: str) -> bool:
    """Whether a name, description or poster line depends on the row's theme (#138)."""
    return any(placeholder in text for placeholder in THEME_PLACEHOLDERS)


def needs_a_run(text: str) -> bool:
    """Whether a title from this template can only be known by the run that built it.

    A ``{top_seed}`` title differs per person and per night, a seasonal collection wears whichever season
    it was last built for, and a ``{theme}`` title follows the theme's current name. None can be matched by
    rendering the template, so their collections are identified by the delivery ledger, and what the ledger
    recorded them as is claimed against other rows.
    """
    return names_a_seed(text) or uses_season(text) or uses_theme(text)


def fill_theme(text: str, theme: ThemeSpec | None) -> str:
    """``text`` with the theme placeholders filled, or untouched when the row has no theme."""
    if theme is None:
        return text
    return text.replace(THEME_EMOJI, theme.emoji or "").replace(THEME, theme.name)


def fill_season(text: str, season: RowSeason | None) -> str:
    """``text`` with the season placeholders filled, or untouched when there is no season to fill them."""
    if season is None:
        return text
    return text.replace(SEASON_EMOJI, season.emoji).replace(SEASON, season.name)


def naming_season(season: Season) -> RowSeason:
    """A season as a name-filling season (the anchor's year is irrelevant to a name)."""
    return RowSeason(slug=season.slug, name=season.name, emoji=season.emoji, anchor=season.rule.anchor(2000))


def catalogue_seasons(catalogue: Catalogue) -> list[RowSeason]:
    """Every season a row can follow, as a name-filling season."""
    return [naming_season(season) for season in catalogue.values()]


def season_renderings(template: str, catalogue: Catalogue) -> list[str]:
    """``template`` once per catalogue season, for the checks that must see every title a seasonal row
    can wear — out of season it keeps the last one, and no single night's spec can render that."""
    if not uses_season(template):
        return [template]
    return [fill_season(template, season) for season in catalogue_seasons(catalogue)]


#: Where a name is being written, for `refusal`.
NameField = Literal["row_name", "fallback", "global_name", "person_name"]


def refusal(text: str, field: NameField, *, row_has_seasons: bool = False, row_has_theme: bool = False) -> str | None:
    """Why ``text`` may not be saved in ``field``, in the words the API answers with; None when it may.

    Args:
        text: The name as the owner typed it.
        field: ``row_name`` — a row's own name; ``fallback`` — a row's name for people its own name cannot be
            filled for; ``global_name`` — the default row's name (Settings); ``person_name`` — one person's
            override of the default row's name.
        row_has_seasons: For ``row_name``: whether the row follows any season.
        row_has_theme: For ``row_name``: whether the row is an AI row, which follows a theme (#138).
    """
    if not text:
        return None
    if field == "fallback":
        if names_a_seed(text):
            return (
                "the fallback name is for people with nothing watched, so it can't use {top_seed} "
                "either. There'd still be nothing to put in it. Use a name that stands on its own."
            )
        if uses_season(text):
            return (
                "the fallback name stands in when the row's own name can't be filled in, so it can't use "
                "{season} or {season_emoji}. Use a name that stands on its own."
            )
        if uses_theme(text):
            return (
                "the fallback name stands in when the row's own name can't be filled in, so it can't use "
                "{theme} or {theme_emoji}. Use a name that stands on its own."
            )
    elif field == "person_name":
        if names_a_seed(text):
            return (
                "a per-person row name can't use {top_seed}. It needs a fallback name for people "
                "with nothing watched yet, and that is set on the row, not the person. Set it on the "
                "row instead."
            )
        if uses_season(text):
            return (
                "a per-person row name can't use {season} or {season_emoji}. It names the default row, which "
                "follows no season. Give a seasonal row its own name instead."
            )
        if uses_theme(text):
            return (
                "a per-person row name can't use {theme} or {theme_emoji}. Only an AI row has a theme. Give "
                "the AI row its own name instead."
            )
    elif field == "global_name":
        if uses_season(text):
            # The default row follows no season, so the placeholder could never be filled and the row would
            # stop being built for everyone (discussion #124).
            return "can't use {season} or {season_emoji}. Only a seasonal row's own name can."
        if uses_theme(text):
            return "can't use {theme} or {theme_emoji}. Only an AI row's own name can."
    elif uses_season(text) and not row_has_seasons:
        return (
            "{season} and {season_emoji} only work on a row that follows seasons. Pick its seasons, "
            "or take them out of the name."
        )
    elif uses_theme(text) and not row_has_theme:
        return "{theme} and {theme_emoji} only work on an AI row. Give the row a theme, or take them out of the name."
    return None
