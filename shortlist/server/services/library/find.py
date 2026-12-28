"""The owner's own search of the library table. No Plex call, no AI."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import astuple, dataclass
from typing import Any, Literal

from shortlist.engine.library.table import Facets, LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.engine.picking.title_match import title_words

FOUND_LIMIT = 24
#: With filters and no words there is nothing else to show, so more of them.
FILTERED_LIMIT = 48

#: How the titles below the named ones were found.
How = Literal["description", "words", "alike", "filters"]
Sort = Literal["best", "imdb", "newest", "added", "shortest"]
#: The table's name for each sort when there are no words to rank by. ``best`` is its own order there: IMDb.
_TABLE_SORTS = {"imdb": "highest rated", "newest": "newest release", "added": "newest added", "shortest": "shortest"}
#: What each sort orders a best-match set by. A title with no value goes last.
_SORT_KEYS: dict[str, Callable[[TitleRow], float | None]] = {
    "imdb": lambda row: None if row.imdb is None else -row.imdb,
    "newest": lambda row: None if row.year is None else -row.year,
    "added": lambda row: None if row.added_at is None else -row.added_at,
    "shortest": lambda row: row.minutes,
}


@dataclass(frozen=True)
class Filters:
    """What the owner narrowed the library to. ``min_rating`` is on IMDb's score; ``max_minutes`` is a film's length
    or a show's usual episode length."""

    min_rating: float | None = None
    genre: str | None = None
    age_rating: str | None = None
    country: str | None = None
    year_from: int | None = None
    year_to: int | None = None
    max_minutes: int | None = None

    @property
    def active(self) -> bool:
        return any(value is not None for value in astuple(self))

    def table_filters(self) -> dict[str, Any]:
        """These as `LibraryTable.search`'s arguments."""
        return {
            "min_rating": self.min_rating,
            "genres": [self.genre] if self.genre else [],
            "age_ratings": [self.age_rating] if self.age_rating else [],
            "countries": [self.country] if self.country else [],
            "year_from": self.year_from,
            "year_to": self.year_to,
            "max_minutes": self.max_minutes,
        }


def _view(row: TitleRow) -> dict:
    return {
        "tmdb_id": row.tmdb_id,
        "media": str(row.media),
        "title": row.title,
        "year": row.year,
        "genres": [genre for genre in row.genres.split("\n") if genre],
        "summary": row.summary,
        "rating_key": row.rating_key,
        "imdb": row.imdb,
        "rt_critic": row.rt_critic,
        "rt_audience": row.rt_audience,
        "content_rating": row.content_rating,
        "minutes": row.minutes,
    }


def _distinct(rows: list[TitleRow], taken: set[tuple[int, MediaType]]) -> list[dict]:
    """The rows not taken yet, one per title. Adds them to ``taken``."""
    kept = []
    for row in rows:
        key = (row.tmdb_id, row.media)
        if key not in taken:
            taken.add(key)
            kept.append(_view(row))
    return kept


def _sorted(rows: list[TitleRow], sort: Sort) -> list[TitleRow]:
    """``rows`` in ``sort`` order; ``best`` keeps them as they are."""
    key = _SORT_KEYS.get(sort)
    if key is None:
        return rows
    return sorted(rows, key=lambda row: (True, 0) if (value := key(row)) is None else (False, value))


def _keep(table: LibraryTable, media: MediaType | None, filters: Filters) -> Callable[[TitleRow], bool] | None:
    """Passes the titles that fit the filters, so a search by meaning applies them before it cuts to its limit."""
    if not filters.active:
        return None
    passing = table.passing(media=media, **filters.table_filters())
    return lambda row: row.rating_key in passing


def search(state, words: str, media: MediaType | None, filters: Filters, sort: Sort) -> dict:
    """Titles with these words in their name, then the ones whose story fits them best.

    With no words, the first titles that fit the filters, and how many do in ``total``.
    """
    table, similar = state.run_service.library_table, state.run_service.similar_titles()
    how: How = "description" if words else "filters"
    if table is None:
        empty = {"named": [], "close": [], "found": []}
        return {**empty, "how": "words"} if words else {**empty, "how": how, "total": 0}
    narrowed = filters.table_filters()
    if not words:
        rows = table.search(media=media, limit=FILTERED_LIMIT, sort=_TABLE_SORTS.get(sort, ""), **narrowed)
        total = table.count(media=media, **narrowed)
        return {"named": [], "close": [], "found": _distinct(rows, set()), "how": how, "total": total}
    asked = title_words(words)
    by_name = table.by_name(words, media, FOUND_LIMIT, **narrowed)
    # "Heat" before "In the Heat of the Night": the whole name, then names that start with it, then the rest.
    by_name.sort(key=lambda row: (title_words(row.title) != asked, not title_words(row.title).startswith(asked)))
    taken: set[tuple[int, MediaType]] = set()
    named = _distinct(_sorted(by_name, sort), taken)
    close = [] if named else _distinct(_sorted(table.by_close_name(words, media, **narrowed), sort), taken)
    keep = _keep(table, media, filters)
    found = similar.matching(words, media=media, limit=FOUND_LIMIT, keep=keep) if similar else None
    if found is None:
        how, found = "words", table.search(words, media=media, limit=FOUND_LIMIT, **narrowed)
    return {"named": named, "close": close, "found": _distinct(_sorted(found, sort), taken), "how": how}


def alike(state, media: MediaType, tmdb_id: int, only: MediaType | None, filters: Filters, sort: Sort) -> dict | None:
    """The titles most like one the library holds, or None when it does not hold it or cannot compare."""
    table, similar = state.run_service.library_table, state.run_service.similar_titles()
    held = table.by_tmdb(media, [tmdb_id]) if table else []
    found = None
    if held and similar:
        found = similar.nearest(held[0], media=only, limit=FOUND_LIMIT, keep=_keep(table, only, filters))
    if found is None:
        return None
    return {"named": [], "close": [], "found": _distinct(_sorted(found, sort), set()), "how": "alike"}


def filter_options(state, media: MediaType | None) -> Facets:
    """What the library's titles can be filtered by. No Plex call."""
    table = state.run_service.library_table
    return table.facets(media) if table else Facets([], [], [], None, None, 0)


def why_not_alike(state, media: MediaType, tmdb_id: int) -> str:
    """Why ``alike`` had no answer, as a sentence for the page."""
    table, embedder = state.run_service.library_table, state.run_service.embedder
    if table and table.section_keys() and not table.by_tmdb(media, [tmdb_id]):
        return "This title is not in your libraries any more."
    return (embedder and embedder.why_not()) or (
        "Shortlist can't compare this title yet. Try again once your libraries have been read."
    )
