"""The ``just_finished`` source: what to watch after the newest thing someone finished.

In order: the rest of its film series, then library titles like it (`library.similar`, else those sharing its
story words, genres and people), then the AI matches when the row has that source, taken in turns. Titles popular
on the server come after all of those, so they only fill what is left of the row.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import zip_longest
from typing import TYPE_CHECKING

from loguru import logger

from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import BlockedSeed, MediaType, Seed, TitleKey, WatchedItem, is_blocked
from shortlist.engine.picking.ai_similar import SimilarLists, telling_words, title_facts

if TYPE_CHECKING:
    from shortlist.engine.library.similar import SimilarTitles

SOURCE = "just_finished"
#: Most library matches offered; far more than a row, since watched ones are dropped later.
_WORD_MATCHES = 40


@dataclass(frozen=True)
class Popular:
    """One title several people here watched lately."""

    tmdb_id: int
    media: MediaType
    title: str
    year: int | None = None


def newest_finish(
    history: Sequence[WatchedItem],
    media: str,
    resolve: Callable[[WatchedItem], int | None],
    *,
    blocked: Collection[BlockedSeed] = frozenset(),
    disliked: Collection[tuple[int, MediaType]] = frozenset(),
) -> Seed | None:
    """The film or whole show finished most recently, as a seed; None when nothing has been finished."""
    for item in sorted(history, key=lambda i: i.watched_at, reverse=True):
        if (media != "both" and item.media_type.value != media) or not item.is_finished:
            continue
        tmdb_id = item.tmdb_id or resolve(item)
        if tmdb_id is None or is_blocked(set(blocked), tmdb_id, item.media_type):
            continue
        if (tmdb_id, item.media_type) not in disliked:
            return Seed(tmdb_id=tmdb_id, title=item.title, media_type=item.media_type)
    return None


def _entry(tmdb_id: int, media: MediaType, title: str, year: int | None, reason: str) -> dict:
    return {"tmdb_id": tmdb_id, "media": media.value, "title": title, "year": year, "reason": reason}


def _joined(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _shared_genres(finished: TitleRow, match: TitleRow) -> list[str]:
    return [g for g in match.genres.split("\n") if g and g in finished.genres.split("\n")]


def _shared_reason(finished: TitleRow, match: TitleRow, *, by_words: bool) -> str:
    people = [p for p in match.people.split("\n") if p and p in finished.people.split("\n")]
    if people:
        return f"Shares {_joined(people[:2])} with {finished.title}"
    genres = _shared_genres(finished, match)
    if genres:
        return f"Shares {_joined([g.lower() for g in genres[:2]])} with {finished.title}"
    # A word search only returns titles with the same telling words. A comparison returns the closest there is,
    # however far that is, so it says no more than when the title was picked.
    return f"Shares story ideas with {finished.title}" if by_words else f"Picked after {finished.title}"


def _series(tmdb: TmdbClient, seed: Seed, today: date) -> list[dict]:
    if seed.media_type is not MediaType.MOVIE:
        return []
    belongs = tmdb.details(seed.tmdb_id, MediaType.MOVIE).get("belongs_to_collection") or {}
    if not belongs.get("id"):
        return []
    name = str(belongs.get("name") or "").removesuffix(" Collection").strip()
    series = f"the {name} series" if name else "the series"
    parts = sorted(
        (p for p in tmdb.collection_parts(belongs["id"]) if p.get("release_date")), key=lambda p: p["release_date"]
    )
    finished = next((p["release_date"] for p in parts if p.get("id") == seed.tmdb_id), "")
    released = [p for p in parts if p["release_date"] <= today.isoformat() and p.get("id") != seed.tmdb_id]
    later = [p for p in released if p["release_date"] > finished]
    earlier = [p for p in released if p["release_date"] <= finished]
    return [
        _entry(p["id"], MediaType.MOVIE, p.get("title") or "", int(p["release_date"][:4]), f"{words} {series}")
        for words, group in (("Next in", later), ("Also in", earlier))
        for p in group
    ]


def _library_matches(
    table: LibraryTable | None,
    finished: TitleRow,
    media: str,
    section_keys: Collection[str],
    similar_titles: SimilarTitles | None,
) -> list[dict]:
    words = telling_words(finished)
    if table is None or not words:  # nothing is known about it, so nothing can be said to be like it
        return []
    # Films and shows apart: a server with many more films would otherwise offer nothing for its TV libraries.
    kinds = list(MediaType) if media == "both" else [MediaType(media)]
    alike: list[list[TitleRow]] = []
    by_words: set[MediaType] = set()
    if similar_titles is not None:
        similar_titles.prepare([finished])  # one no library holds has no vector yet
    for kind in kinds:
        near = None
        if similar_titles is not None:
            near = similar_titles.nearest(finished, media=kind, section_keys=section_keys, limit=_WORD_MATCHES)
        if near is None:  # off, or too few of these are read yet
            by_words.add(kind)
            near = table.search(words, media=kind, limit=_WORD_MATCHES, section_keys=section_keys)
        alike.append(near)
    found = [row for turn in zip_longest(*alike) for row in turn if row is not None]
    if len(by_words) < len(kinds):
        # Alike stories of another kind of film are the ones people call wrong, so they wait at the end.
        found = sorted(found, key=lambda row: -len(_shared_genres(finished, row)))
    return [
        _entry(r.tmdb_id, r.media, r.title, r.year, _shared_reason(finished, r, by_words=r.media in by_words))
        for r in found
        if (r.tmdb_id, r.media) != (finished.tmdb_id, finished.media)
    ]


def gather(
    seed: Seed,
    *,
    media: str,
    tmdb: TmdbClient,
    table: LibraryTable | None,
    section_keys: Collection[str],
    similar: SimilarLists | None,
    popular: Callable[[], Sequence[Popular]] | None,
    today: date,
    similar_titles: SimilarTitles | None = None,
) -> list[dict]:
    """The row's titles in the order it shows them, each with its reason.

    Raises:
        Exception: the last part's error, when every part that could have offered something failed.
    """
    errors: list[Exception] = []

    def attempt(name: str, call: Callable[[], list[dict]]) -> list[dict]:
        try:
            return call()
        except Exception as e:
            errors.append(e)
            logger.warning("just_finished: {} could not be read ({})", name, type(e).__name__)
            return []

    try:
        finished = title_facts(table, tmdb, seed, section_keys)
    except Exception as e:
        logger.warning("just_finished: nothing is known about {!r} ({})", seed.title, type(e).__name__)
        finished = TitleRow("", 0, seed.tmdb_id, seed.media_type, seed.title)
    series = [e for e in attempt("its series", lambda: _series(tmdb, seed, today)) if media != "show"]
    words = attempt("the library", lambda: _library_matches(table, finished, media, section_keys, similar_titles))
    matches = []
    if similar is not None:
        matches = [
            {**e, "reason": e["reason"] or f"Similar to {finished.title}"}
            for e in attempt("AI names similar titles", lambda: similar.for_title(seed))
        ]
    fill = []
    if popular is not None:
        fill = attempt(
            "what is popular",
            lambda: [
                _entry(p.tmdb_id, p.media, p.title, p.year, "Popular here this month")
                for p in popular()
                if media == "both" or p.media.value == media
            ],
        )
    turns = [e for turn in zip_longest(series, words, matches) for e in turn if e is not None]
    out: dict[TitleKey, dict] = {}
    for entry in [*turns, *fill]:
        key = TitleKey(entry["tmdb_id"], MediaType(entry["media"]))
        if key != TitleKey(seed.tmdb_id, seed.media_type):
            out.setdefault(key, entry)
    if errors and not out:
        raise errors[-1]
    return list(out.values())
