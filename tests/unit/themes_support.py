"""The theme builder the theme tests share."""

from __future__ import annotations

from shortlist.engine.models import MediaType, RowLimits
from shortlist.engine.themes import ThemeSpec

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
