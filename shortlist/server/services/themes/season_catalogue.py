"""The season catalogue a request, job or run sees: the built-ins, then the owner's own (issue #137)."""

from __future__ import annotations

import dataclasses
import re
import unicodedata

from loguru import logger
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.models import MediaType, dedupe_slug
from shortlist.engine.themes.season_names import DEFAULT_ROW_LANGUAGE, ROW_LANGUAGES, season_name
from shortlist.engine.themes.seasons import BUILTIN_SEASONS, CollectionRef, DateRule, Season, season_content_hash
from shortlist.server.db.models import SeasonDef
from shortlist.server.settings_store import SEASON_NAMES_KEY, SettingsStore

#: `seasons.slug` is String(64); this leaves room for a "-N" suffix of up to seven digits.
_MAX_SLUG_BASE = 56


def row_language(session: Session) -> str:
    """The language rows are named in, one of `season_names.ROW_LANGUAGES`."""
    return str(SettingsStore(session).get("row.language"))


def ai_name_language(session: Session) -> str:
    """What to tell an AI to name a row in. Blank for English, which leaves its instructions as they were."""
    language = row_language(session)
    return "" if language == DEFAULT_ROW_LANGUAGE else ROW_LANGUAGES.get(language, "")


def unrenamed_builtins(session: Session) -> dict[str, Season]:
    """The built-in seasons as they are called in the rows' language, before any name the owner gave one."""
    language = row_language(session)
    return {
        slug: dataclasses.replace(season, name=season_name(slug, season.name, language))
        for slug, season in BUILTIN_SEASONS.items()
    }


def builtin_seasons(session: Session) -> dict[str, Season]:
    """The built-in seasons under the names the owner gave them (#335). Nothing else about one can change."""
    seasons = unrenamed_builtins(session)
    for slug, given in _given_names(session).items():
        try:
            name, emoji = given["name"], given["emoji"]
            if not (isinstance(name, str | None) and isinstance(emoji, str)):
                raise TypeError("a name and an emoji are text")
            seasons[slug] = dataclasses.replace(seasons[slug], name=name or seasons[slug].name, emoji=emoji)
        except (KeyError, TypeError) as e:
            logger.warning("the name saved for built-in season {!r} can't be read, so it keeps its own ({!r})", slug, e)
    return seasons


def save_builtin_name(session: Session, slug: str, name: str, emoji: str) -> Season:
    """Give a built-in season a name and emoji, in the caller's transaction. Its original ones clear what was saved.

    Returns:
        The season as rows now see it.
    """
    original = unrenamed_builtins(session)[slug]
    names = {key: given for key, given in _given_names(session).items() if key != slug}
    if (name, emoji) != (original.name, original.emoji):
        # No name when only the emoji is new, so the season's own name still follows the language.
        names[slug] = {"name": name if name != original.name else None, "emoji": emoji}
    SettingsStore(session).set_in_transaction(SEASON_NAMES_KEY, names)
    return builtin_seasons(session)[slug]


def _given_names(session: Session) -> dict:
    given = SettingsStore(session).stored(SEASON_NAMES_KEY)
    return given if isinstance(given, dict) else {}


def load_catalogue(session: Session) -> dict[str, Season]:
    """Every season a row may follow. Built once per request, job or run and passed down explicitly.

    The built-ins come first, then the owner's seasons in the order they were added. A stored season
    that no longer makes sense is left out with a warning rather than failing every run; rows that follow
    it go dormant, as for any slug the catalogue does not know.
    """
    catalogue = builtin_seasons(session)
    for row in session.scalars(select(SeasonDef).order_by(SeasonDef.id)):
        if row.slug in BUILTIN_SEASONS:
            # A built-in's dates and films are fixed (D2); a stored row under a built-in's slug was written by hand.
            logger.warning("season {!r} is left out of the catalogue: a built-in season has that slug", row.slug)
            continue
        try:
            catalogue[row.slug] = season_from_row(row)
        except (ValueError, KeyError, TypeError) as e:
            logger.warning(
                "season {!r} is left out of the catalogue: its stored definition is invalid ({})", row.slug, e
            )
    return catalogue


def rule_from_row(row: SeasonDef) -> DateRule:
    """A stored season's date rule, neither validated nor normalised."""
    return DateRule(
        kind=row.rule_kind,
        month=row.month,
        day=row.day,
        nth=row.nth,
        weekday=row.weekday,
        offset=row.easter_offset,
    )


def rule_from_body(rule: BaseModel) -> DateRule:
    """A date rule as sent (a `DateRuleIO`), neither validated nor normalised."""
    return DateRule(
        kind=rule.kind, month=rule.month, day=rule.day, nth=rule.nth, weekday=rule.weekday, offset=rule.offset
    )


def season_from_row(row: SeasonDef) -> Season:
    """The engine's view of an owner-defined season.

    Args:
        row: A stored season.

    Returns:
        The season, with its own timing and a content hash over its sources.

    Raises:
        ValueError: The date rule cannot name a day every year, or a pick's media type is unknown.
        KeyError: A JSON source entry is missing a field.
        TypeError: A JSON source entry is not the shape it should be.
    """
    rule = rule_from_row(row)
    rule.validate()
    season = Season(
        slug=row.slug,
        name=row.name,
        emoji=row.emoji,
        rule=rule,
        description="",
        keywords=tuple(int(tag["id"]) for tag in row.tags),
        movie_genres=(row.genre,) if row.genre is not None else (),
        keyword_excluded_genres=tuple(int(genre) for genre in row.excluded_genres),
        collections=tuple(CollectionRef(section_key=str(c["section_key"]), title=c["title"]) for c in row.collections),
        picks=tuple((int(p["tmdb_id"]), MediaType(p["media_type"])) for p in row.picks),
        lead_days=row.lead_days,
        after_days=row.after_days,
        builtin=False,
    )
    return dataclasses.replace(season, content_hash=season_content_hash(season))


def make_slug(name: str, taken: set[str]) -> str:
    """A season's permanent slug, made from its name: "St Patrick's Day" -> "st-patricks-day".

    Args:
        name: The season's name as the owner typed it.
        taken: Every slug already stored. The built-ins' are reserved here whatever the caller passes: a
            custom "Hallowe'en" stored as `halloween` would be read as the built-in by every row.

    Returns:
        The slug, with "-2", "-3"... appended while it is taken; "season" when the name has no letters
        or digits at all (an emoji alone). At most 64 characters, the column's width: one character can
        decompose into several letters ("℡" is "tel"), so a 40-character name can make a longer slug.
    """
    taken = taken | BUILTIN_SEASONS.keys()
    text = name.replace("'", "").replace("\N{RIGHT SINGLE QUOTATION MARK}", "")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:_MAX_SLUG_BASE].rstrip("-") or "season"
    return dedupe_slug(base, taken.__contains__, "-")
