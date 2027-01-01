"""The ``search_missing`` tool: what it asks TMDB for, from what the model asked.

A model names the titles everybody knows, and a big library holds most of those. This shows it the ones left.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date

from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.models import MediaType, PoolTitle, RowLimits
from shortlist.engine.picking.limits import LookupGuard

#: Most pages of 20 read for one search: most of what TMDB lists first is in the library.
PAGES_MAX = 10
#: Most searches in one run.
MISSING_SEARCHES_MAX = 20
_THEMES_MAX = 6
_SORTS = {"popular": "popularity.desc", "best rated": "vote_average.desc"}

Refusals = Mapping[tuple[int, MediaType], str]


@dataclass(frozen=True)
class Absent:
    """What titles a run may name that is after ones no library holds.

    Attributes:
        min_votes: How many people must have rated a title on TMDB.
        languages: The only original languages it may have, as two-letter codes. Empty is any.
        refuse: Why this person may not be offered a title, for each one that is so.
        lookups: Stops asking TMDB once it no longer answers. Runs that follow each other share one.
    """

    min_votes: int
    languages: tuple[str, ...] = ()
    refuse: Callable[[list[PoolTitle]], Refusals] = lambda _titles: {}
    lookups: LookupGuard = field(default_factory=LookupGuard)


def search_schema(kind: dict) -> dict:
    """The tool's arguments. ``kind`` is the kinds of title the run may name."""
    names = {"type": "array", "items": {"type": "string"}}
    year = {"type": "integer", "description": "Leave out to find more."}
    return {
        "type": "object",
        "properties": {
            "kind": kind,
            "themes": names | {"description": 'What it is about, one or two words each, such as "heist" or "prison".'},
            "genres": names,
            "year_from": year,
            "year_to": year,
            "sort": {"type": "string", "enum": list(_SORTS)},
        },
        "required": ["kind"],
    }


def query_of(
    tmdb: TmdbClient, media: MediaType, arguments: dict, *, absent: Absent, limits: RowLimits
) -> tuple[dict, list[str]]:
    """TMDB's filters for a search, and the themes and genres asked for that it doesn't know."""
    themes, genres = _words(arguments.get("themes")), _words(arguments.get("genres"))
    unknown: list[str] = []
    tags: list[int] = []
    for theme in themes:
        found = tmdb.match_keywords(theme)
        same = [tag for tag in found if tag["name"].casefold() == theme.casefold()]
        tags += [tag["id"] for tag in same or found[:1]]
        unknown += [] if found else [theme]
    ids: list[int] = []
    for genre in genres:
        # A show's genre is often two in one, such as "Action & Adventure".
        same = [i for i, name in tmdb.genre_names(media).items() if genre.casefold() in name.casefold()]
        ids += same
        unknown += [] if same else [genre]
    released = "primary_release_date" if media is MediaType.MOVIE else "first_air_date"
    first = [year for year in (_year(arguments.get("year_from")), limits.min_year) if year]
    last = [year for year in (_year(arguments.get("year_to")), limits.max_year) if year]
    query = {
        "vote_count.gte": absent.min_votes,
        "sort_by": _SORTS.get(str(arguments.get("sort")), _SORTS["popular"]),
        f"{released}.gte": f"{max(first)}-01-01" if first else "",
        f"{released}.lte": min([date.today().isoformat(), *(f"{year}-12-31" for year in last)]),
        # `rated_enough` takes a 6.96 for a 7.0.
        "vote_average.gte": limits.min_rating - 0.05 if limits.min_rating else "",
        "with_keywords": "|".join(map(str, tags)),
        "with_genres": "|".join(map(str, ids)),
        "with_original_language": "|".join(absent.languages),
    }
    return {name: value for name, value in query.items() if value != ""}, unknown


def _words(value: object) -> list[str]:
    # A small model gives one word where a list is asked for.
    listed = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [word for word in (" ".join(w.split())[:40] for w in listed[:_THEMES_MAX] if isinstance(w, str)) if word]


def _year(value: object) -> int | None:
    """A year a model gave. Small ones fill in every field, so 0 is none."""
    return value if isinstance(value, int) and 1900 <= value <= 2100 else None
