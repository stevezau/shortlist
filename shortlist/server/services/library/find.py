"""The owner's own search of the library table. No Plex call, no AI."""

from __future__ import annotations

from typing import Literal

from shortlist.engine.library.table import TitleRow
from shortlist.engine.models import MediaType
from shortlist.engine.picking.title_match import title_words

FOUND_LIMIT = 24

#: How the titles below the named ones were found.
How = Literal["description", "words", "alike"]


def _view(row: TitleRow) -> dict:
    return {
        "tmdb_id": row.tmdb_id,
        "media": str(row.media),
        "title": row.title,
        "year": row.year,
        "genres": [genre for genre in row.genres.split("\n") if genre],
        "summary": row.summary,
        "rating_key": row.rating_key,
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


def search(state, words: str, media: MediaType | None) -> dict:
    """Titles with these words in their name, then the ones whose story fits them best."""
    table, similar = state.run_service.library_table, state.run_service.similar_titles()
    if table is None:
        return {"named": [], "close": [], "found": [], "how": "words"}
    asked = title_words(words)
    by_name = table.by_name(words, media, FOUND_LIMIT)
    # "Heat" before "In the Heat of the Night": the whole name, then names that start with it, then the rest.
    by_name.sort(key=lambda row: (title_words(row.title) != asked, not title_words(row.title).startswith(asked)))
    taken: set[tuple[int, MediaType]] = set()
    named = _distinct(by_name, taken)
    close = [] if named else _distinct(table.by_close_name(words, media), taken)
    how: How = "description"
    found = similar.matching(words, media=media, limit=FOUND_LIMIT) if similar else None
    if found is None:
        how, found = "words", table.search(words, media=media, limit=FOUND_LIMIT)
    return {"named": named, "close": close, "found": _distinct(found, taken), "how": how}


def alike(state, media: MediaType, tmdb_id: int, only: MediaType | None) -> dict | None:
    """The titles most like one the library holds, or None when it does not hold it or cannot compare."""
    table, similar = state.run_service.library_table, state.run_service.similar_titles()
    held = table.by_tmdb(media, [tmdb_id]) if table else []
    found = similar.nearest(held[0], media=only, limit=FOUND_LIMIT) if held and similar else None
    if found is None:
        return None
    return {"named": [], "close": [], "found": _distinct(found, set()), "how": "alike"}


def why_not_alike(state, media: MediaType, tmdb_id: int) -> str:
    """Why ``alike`` had no answer, as a sentence for the page."""
    table, embedder = state.run_service.library_table, state.run_service.embedder
    if table and table.section_keys() and not table.by_tmdb(media, [tmdb_id]):
        return "This title is not in your libraries any more."
    return (embedder and embedder.why_not()) or (
        "Shortlist can't compare this title yet. Try again once your libraries have been read."
    )
