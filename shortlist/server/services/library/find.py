"""The owner's own search of the library table. No Plex call, no AI."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import astuple, dataclass
from typing import Any, Literal

from shortlist.engine.library.similar import SimilarTitles
from shortlist.engine.library.table import Facets, LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.engine.picking.ai_similar import telling_words
from shortlist.engine.picking.title_match import title_words
from shortlist.server.services.library.asked import Asked, read

#: The most letters in a search.
WORDS_MAX = 300
FOUND_LIMIT = 24
#: With filters and no words there is nothing else to show, so more of them.
FILTERED_LIMIT = 48
#: Titles like the one the words name, beside the other results.
ALIKE_LIMIT = 12
#: How many of the best matches for the other words are put in order of likeness to a title.
_WORDS_POOL = 150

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


def listed(rows: list[TitleRow], sort: Sort, limit: int) -> list[dict]:
    """The first ``limit`` of ``rows``, one per title, in ``sort`` order."""
    first: dict[tuple[MediaType, int], TitleRow] = {}
    for row in rows:
        first.setdefault((row.media, row.tmdb_id), row)
    return _distinct(_sorted(list(first.values())[:limit], sort), set())


def _sorted(rows: list[TitleRow], sort: Sort) -> list[TitleRow]:
    """``rows`` in ``sort`` order; ``best`` keeps them as they are."""
    key = _SORT_KEYS.get(sort)
    if key is None:
        return rows
    return sorted(rows, key=lambda row: (True, 0) if (value := key(row)) is None else (False, value))


def keep(
    table: LibraryTable,
    media: MediaType | None,
    filters: Filters,
    asked: Asked | None = None,
    *,
    genres: list[str] | None = None,
) -> Callable[[TitleRow], bool] | None:
    """Passes the titles that fit the filters and were not left out, so a search by meaning applies both before it
    cuts to its limit. ``genres`` takes the place of the filters' own genre."""
    narrowed = filters.table_filters()
    if genres is not None:
        narrowed["genres"] = genres
    leaves_out = asked is not None and bool(asked.titles or asked.rating_keys)
    if not any(narrowed.values()) and not leaves_out:
        return None
    passing = table.passing(media=media, **narrowed) if any(narrowed.values()) else None
    return lambda row: (passing is None or row.rating_key in passing) and (asked is None or asked.passes(row))


def search(state, words: str, media: MediaType | None, filters: Filters, sort: Sort) -> dict:
    """Titles with these words in their name, then the ones whose story fits them best.

    A title typed by its exact name also brings the titles like it, in ``alike``.

    "like The Matrix" and "without Inception" are read out of the words first (`asked.read`), and ``understood``
    says so. With no words left, the first titles that fit the filters, and how many do in ``total``.
    """
    table, similar = state.run_service.library_table, state.run_service.similar_titles()
    if table is None:
        empty = {"named": [], "close": [], "found": []}
        return {**empty, "how": "words"} if words else {**empty, "how": "filters", "total": 0}
    asked = read(table, words)
    if media is None:
        media = asked.media
    else:  # What the owner picked, whatever the words say, so the words' own kind is not shown as read.
        asked.parts = [part for part in asked.parts if part.kind != "media"]
    if asked.like:
        listed = _distinct(_sorted(_most_like(table, similar, asked, media, filters), sort), set())
        return {"named": [], "close": [], "found": listed, "how": "alike", "understood": asked.view()}
    answer = _by_words(table, similar, asked, media, filters, sort)
    return {**answer, "understood": asked.view()} if asked.parts else answer


def _most_like(
    table: LibraryTable, similar: SimilarTitles | None, asked: Asked, media: MediaType | None, filters: Filters
) -> list[TitleRow]:
    """The titles most like the ones named, among those that fit the other words: by what they are about, or by the
    words they share while that can't be compared."""
    if similar is not None:
        fits = keep(table, media, filters, asked)
        pool = similar.matching(asked.words, media=media, limit=_WORDS_POOL, keep=fits) if asked.words else None
        if pool is None and asked.words:  # Descriptions can't be read just now, so go by the words themselves.
            pool = table.search(asked.words, media=media, limit=_WORDS_POOL, keep=fits)
        among = None if pool is None else {row.rating_key for row in pool}
        found = similar.nearest(asked.like, media=media, limit=FOUND_LIMIT, among=among, keep=fits)
        if found is not None:
            return found
    words = " ".join([asked.words, *map(telling_words, asked.like)]).strip()
    if not words:
        return []
    return table.search(words, media=media, limit=FOUND_LIMIT, keep=asked.passes, **filters.table_filters())


def _by_words(
    table: LibraryTable,
    similar: SimilarTitles | None,
    asked: Asked,
    media: MediaType | None,
    filters: Filters,
    sort: Sort,
) -> dict:
    words, narrowed = asked.words, filters.table_filters()
    if not words:
        rows = table.search(
            media=media, limit=FILTERED_LIMIT, sort=_TABLE_SORTS.get(sort, ""), keep=asked.passes, **narrowed
        )
        total = _count(table, asked, media, narrowed)
        return {"named": [], "close": [], "found": _distinct(rows, set()), "how": "filters", "total": total}
    typed = title_words(words)
    held = table.by_name(words, media, FOUND_LIMIT, **narrowed)
    by_name = [row for row in held if asked.passes(row)]
    # "Heat" before "In the Heat of the Night": the whole name, then names that start with it, then the rest.
    by_name.sort(key=lambda row: (title_words(row.title) != typed, not title_words(row.title).startswith(typed)))
    taken: set[tuple[int, MediaType]] = set()
    named = _distinct(_sorted(by_name, sort), taken)
    spelled = [] if named else [row for row in table.by_close_name(words, media, **narrowed) if asked.passes(row)]
    close = _distinct(_sorted(spelled, sort), taken)
    fits = keep(table, media, filters, asked)
    # `by_name` not in the chosen order, so sorting never changes which title `alike` is about.
    partial = media is not None or filters.active or len(by_name) < len(held)
    anchor = _called(table, typed, words, by_name=by_name, partial=partial)
    # Before `found`, so a title in both is listed here.
    alike, alike_to = [], None
    if anchor is not None and similar is not None:
        nearest = similar.nearest(
            anchor,
            media=media,
            limit=ALIKE_LIMIT,
            keep=lambda row: (row.tmdb_id, row.media) not in taken and (fits is None or fits(row)),
        )
        if nearest:
            alike = _distinct(_sorted(nearest, sort), taken)
            alike_to = {"title": anchor.title, "year": anchor.year}
    how: How = "description"
    found = similar.matching(words, media=media, limit=FOUND_LIMIT, keep=fits) if similar else None
    if found is None:
        how = "words"
        found = table.search(words, media=media, limit=FOUND_LIMIT, keep=asked.passes, **narrowed)
    listed = _distinct(_sorted(found, sort), taken)
    return {"named": named, "close": close, "alike": alike, "alike_to": alike_to, "found": listed, "how": how}


def _called(table: LibraryTable, typed: str, words: str, *, by_name: list[TitleRow], partial: bool) -> TitleRow | None:
    """The title held under exactly these words: the first one listed by name, else one the filters or the choice of
    films or shows leave out, which can still have titles like it that they keep.

    ``partial`` says ``by_name`` may be missing titles held under the words.
    """
    listed = next((row for row in by_name if title_words(row.title) == typed), None)
    if listed is not None or not partial:
        return listed
    return next((row for row in table.by_name(words, None, FOUND_LIMIT) if title_words(row.title) == typed), None)


def _count(table: LibraryTable, asked: Asked, media: MediaType | None, narrowed: dict[str, Any]) -> int:
    """How many titles fit the filters and were not left out."""
    if not asked.titles and not asked.rating_keys:
        return table.count(media=media, **narrowed)
    fitting = table.get(sorted(table.passing(media=media, **narrowed)))
    return len({(row.media, row.tmdb_id) for row in fitting if asked.passes(row)})


def alike(state, media: MediaType, tmdb_id: int, only: MediaType | None, filters: Filters, sort: Sort) -> dict | None:
    """The titles most like one the library holds, or None when it does not hold it or cannot compare."""
    table, similar = state.run_service.library_table, state.run_service.similar_titles()
    held = table.by_tmdb(media, [tmdb_id]) if table else []
    found = None
    if held and similar:
        found = similar.nearest(held[0], media=only, limit=FOUND_LIMIT, keep=keep(table, only, filters))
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
