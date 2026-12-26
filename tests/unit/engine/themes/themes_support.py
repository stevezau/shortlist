"""Builds a themed row and its spec."""

from __future__ import annotations

from shortlist.engine.models import MediaType, RowLimits, RowSpec
from shortlist.engine.themes.themes import ThemeSpec

TAG = 555


def theme_spec(**overrides) -> ThemeSpec:
    fields = {
        "slug": "twists",
        "name": "Twist endings",
        "emoji": "🌀",
        "media": (MediaType.MOVIE,),
        "tags": (TAG,),
        "genres": (),
        "excluded_genres": (),
        "collections": (),
        "picks": (),
        "rules": RowLimits(),
        "min_votes": None,
    }
    return ThemeSpec(**{**fields, **overrides})


def theme_row(theme: ThemeSpec | None = None, **overrides) -> RowSpec:
    values = {
        "slug": "ai-twists",
        "name_template": "{theme_emoji} {theme}",
        "size": 5,
        "media": "movie",
        "theme": theme or theme_spec(),
    }
    return RowSpec(**{**values, **overrides})
