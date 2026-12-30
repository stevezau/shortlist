"""A search of the library that the owner's AI reads first.

The AI is sent what was typed, the filters already set, and the names of the library's genres and countries. It is
never sent a title or a person. It answers with filters, what the titles are about, and films or shows it would think
of. Every title shown comes from this server's own copy of the libraries.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Collection, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import date

from loguru import logger

from shortlist.engine.curator.base import Curator, advice_for
from shortlist.engine.library.table import Facets, LibraryTable, TitleRow
from shortlist.engine.models import MAX_RUNTIME_MINUTES, MediaType
from shortlist.engine.picking.title_match import title_words
from shortlist.server.services.agents.owner_ai import NoOwnerAI, owner_curator
from shortlist.server.services.agents.replies import json_object
from shortlist.server.services.library import find
from shortlist.server.services.library.asked import GENRE_ALIASES, leaving_out, titles_called

#: A model that thinks first spends most of these before the short answer.
_REPLY_TOKENS = 8000
_TITLES_ASKED = 12
#: Most names of each kind taken from an answer.
_NAMES_MAX = 20
_NAME_LENGTH = 120
#: Titles taken from each way of looking, before they are put in one order.
_POOL = 60
#: How much a place further down a list costs (reciprocal rank fusion, Cormack et al. 2009).
_RANK_K = 60
_REMEMBERED = 100
#: Most searches being read at once. A plan reads one at a time, so more would only wait and hold up the server.
_AT_ONCE = 3
#: What "highly rated" and "new" mean. The search box reads both with no AI, by `HIGHLY_RATED` and `NEW_YEARS` in
#: web/src/lib/library-query.ts; a test keeps them the same.
HIGHLY_RATED = 7
NEW_YEARS = 2

UNREADABLE = "Your AI's answer couldn't be read. Try again."
BUSY = "Your AI is still reading your earlier searches. Try again in a moment."

_SYSTEM = """You read one search typed into the owner's own film and TV library and answer with one JSON object, \
nothing else. Today is {today}.
Go through the search word by word: every word that asks for something must end up in a key.
Keys, each null when the search does not ask for it:
"genre": one of {genres}
"country": one of {countries}. Only when the search names a country or nationality.
"media": "movie" or "show", only when the search says so.
"from", "to": release years. New, recent or latest means {recent} or later.
"min_rating": lowest IMDb score. Highly rated, acclaimed or well reviewed means {rating}. Plain "good" or \
"best" means null.
"max_minutes": longest running time.
"like": titles it should be like, as a list.
"without": things to leave out, as a list of short names.
"words": what is left that says what the story, mood or style is, as a short description that a film's summary could \
match, with spelling fixed. null when the keys above say it all.
"titles": {titles} real films or shows, from different years, that fit the whole search best, as names with no year. \
null when the search is a title or the keys above say it all.
A search that is the title of a film or show goes in "words" unchanged, with every other key null."""


@dataclass(frozen=True)
class Reading:
    """A search as the AI read it, with only what the library can be searched by."""

    words: str = ""
    media: MediaType | None = None
    filters: find.Filters = field(default_factory=find.Filters)
    like: tuple[str, ...] = ()
    without: tuple[str, ...] = ()
    titles: tuple[str, ...] = ()


#: The AI and its model, and the two texts it is sent.
_Key = tuple[str, str, str, str]
_lock = threading.Lock()
_readings: OrderedDict[_Key, Reading] = OrderedDict()
#: Searches being read now. The same search in another order waits for the one answer.
_asking: dict[_Key, Future[Reading]] = {}


def search(
    state,
    words: str,
    media: MediaType | None,
    filters: find.Filters,
    sort: find.Sort,
    leave_out: Collection[str] = (),
) -> dict:
    """The titles that fit ``words`` as the owner's AI reads them, best first.

    Args:
        state: The app's state.
        words: What was typed.
        media: Only films or only shows, as the owner chose.
        filters: What the owner chose. These win over what the AI reads.
        sort: The order. ``best`` is by fit.
        leave_out: The keys of parts the owner took off.

    Returns:
        ``found``, and ``read``: each part that was read, as a ``key`` to take it off by and a ``name``.

    Raises:
        NoOwnerAI: no AI could be asked, or its answer could not be read. The message is for the owner.
    """
    table, similar = state.run_service.library_table, state.run_service.similar_titles()
    if table is None:
        return {"found": [], "read": []}
    reading = _without_parts(_read(state, table, words, media, filters), leave_out)
    asked, left_out = leaving_out(table, reading.without)
    parts = _parts(replace(reading, without=left_out), media, filters)
    media = media or reading.media
    chosen = _combined(filters, reading.filters)
    liked = _held(table, reading.like)
    asked.titles |= {(row.media, row.tmdb_id) for row in liked}

    # The AI knows a thriller that Plex files under Drama, so a genre it read does not hide what it thought of.
    theirs = [filters.genre] if filters.genre else []
    of_genre = find.keep(table, media, chosen, asked, genres=theirs or _same_genre(table, chosen.genre))
    of_any = find.keep(table, media, chosen, asked, genres=theirs)
    thought_of = _held(table, reading.titles)
    fitting = [row for row in thought_of if media in (None, row.media) and (of_any is None or of_any(row))]
    near = about = None
    if similar is not None:
        anchors = [*liked, *thought_of]
        near = similar.nearest(anchors, media=media, limit=_POOL, keep=of_genre) if anchors else None
        about = similar.matching(reading.words, media=media, limit=_POOL, keep=of_genre) if reading.words else None
    # With nothing to go by, the table's best titles would be listed as if they were an answer.
    if near is None and about is None and (reading.words or (chosen.active and not reading.like)):
        about = table.search(reading.words, media=media, limit=_POOL, keep=of_genre)
    rows = _one_order(fitting, near or [], about or [])
    return {"found": find.listed(rows, sort, find.FOUND_LIMIT), "read": parts}


def _same_genre(table: LibraryTable, genre: str | None) -> list[str]:
    """``genre`` and the library's other names for it: films have "War" and "Science Fiction" where shows have
    "War & Politics" and "Sci-Fi & Fantasy"."""
    if genre is None:
        return []
    alike = {name for _typed, listed in GENRE_ALIASES if genre in listed for name in listed}
    words = f" {title_words(genre)} "
    return [name for name in table.genre_names() if name in alike or words in f" {title_words(name)} "]


def _one_order(fitting: list[TitleRow], near: list[TitleRow], about: list[TitleRow]) -> list[TitleRow]:
    """What the AI thought of first, then the rest, where a title high in both lists comes before one in only one."""
    scores: dict[tuple[MediaType, int], float] = {}
    rows: dict[tuple[MediaType, int], TitleRow] = {}
    for listed in (near, about):
        for place, row in enumerate(listed):
            key = (row.media, row.tmdb_id)
            rows.setdefault(key, row)
            scores[key] = scores.get(key, 0) + 1 / (_RANK_K + place)
    ranked = sorted(rows, key=lambda key: -scores[key])
    return [*fitting, *(rows[key] for key in ranked)]


def _held(table: LibraryTable, names: Sequence[str]) -> list[TitleRow]:
    return [row for name in names for row in titles_called(table, name)]


def _combined(chosen: find.Filters, read: find.Filters) -> find.Filters:
    """What the owner chose, and what was read for the rest. One end of the years chosen means both are theirs."""
    if chosen.year_from is not None or chosen.year_to is not None:
        read = replace(read, year_from=None, year_to=None)
    given = {name: value for name, value in vars(chosen).items() if value is not None}
    return replace(read, **given)


def _read(state, table: LibraryTable, words: str, media: MediaType | None, filters: find.Filters) -> Reading:
    curator = owner_curator(state)
    facets, today = table.facets(None), date.today()
    system = _SYSTEM.format(
        today=today.isoformat(),
        recent=today.year - NEW_YEARS,
        rating=HIGHLY_RATED,
        genres=", ".join(facets.genres),
        countries=", ".join(facets.countries),
        titles=_TITLES_ASKED,
    )
    user = "\n".join([words, *_already(media, filters)])
    key = (curator.name, curator.model, system, user)
    with _lock:
        if (known := _readings.get(key)) is not None:
            _readings.move_to_end(key)
            return known
        if (being_read := _asking.get(key)) is None:
            if len(_asking) >= _AT_ONCE:
                raise NoOwnerAI(BUSY)
            mine = _asking[key] = Future()
    if being_read is not None:
        return being_read.result()
    try:
        reading = _ask(curator, system, user, facets)
    except BaseException as error:
        with _lock:
            del _asking[key]
        mine.set_exception(error)
        raise
    with _lock:
        del _asking[key]
        _readings[key] = reading
        while len(_readings) > _REMEMBERED:
            _readings.popitem(last=False)
    mine.set_result(reading)
    return reading


def _ask(curator: Curator, system: str, user: str, facets: Facets) -> Reading:
    try:
        reply = curator.complete(system, user, max_tokens=_REPLY_TOKENS)
    except Exception as error:
        logger.warning("library search: the AI could not read it ({})", type(error).__name__)
        raise NoOwnerAI(advice_for(error)) from None
    reading = _parsed(reply, facets)
    if reading is None:
        logger.warning("library search: the AI's answer held no JSON object ({} characters)", len(reply))
        raise NoOwnerAI(UNREADABLE)
    return reading


def _already(media: MediaType | None, filters: find.Filters) -> list[str]:
    """What the owner chose, for the titles the AI thinks of."""
    names = [name for _key, name in _filter_parts(media, filters)]
    return [f"Already chosen, so leave these keys null: {', '.join(names)}"] if names else []


def _parsed(reply: str, facets: Facets) -> Reading | None:
    """The answer, less anything the library can't be searched by. None when it is no JSON object."""
    said = json_object(reply)
    if said is None:
        return None
    year_from, year_to = _number(said, "from", 1850, 2200), _number(said, "to", 1850, 2200)
    if year_from and year_to and year_from > year_to:
        year_from = year_to = None
    rating = _number(said, "min_rating", 1, 10, whole=False)
    media = said.get("media")
    return Reading(
        words=" ".join(str(said.get("words") or "").split())[: find.WORDS_MAX],
        media=MediaType(media) if media in ("movie", "show") else None,
        filters=find.Filters(
            min_rating=rating,
            genre=_one_of(said, "genre", facets.genres),
            country=_one_of(said, "country", facets.countries),
            year_from=year_from,
            year_to=year_to,
            max_minutes=_number(said, "max_minutes", 1, MAX_RUNTIME_MINUTES),
        ),
        like=_names(said, "like"),
        without=_names(said, "without"),
        titles=_names(said, "titles"),
    )


def _number(said: dict, key: str, low: int, high: int, *, whole: bool = True):
    value = said.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        logger.debug("library search: dropped {} from the AI's answer, out of range or no number", key)
        return None
    return int(value) if whole else float(value)


def _one_of(said: dict, key: str, held: Sequence[str]) -> str | None:
    value = said.get(key)
    if not isinstance(value, str) or not value.strip():
        return None
    found = next((name for name in held if name.casefold() == value.strip().casefold()), None)
    if found is None:
        logger.debug("library search: dropped a {} the library does not have from the AI's answer", key)
    return found


def _names(said: dict, key: str) -> tuple[str, ...]:
    value = said.get(key)
    listed = value if isinstance(value, list) else [value]
    names = [" ".join(name.split()) for name in listed if isinstance(name, str)]
    return tuple(dict.fromkeys(name for name in names if 0 < len(name) <= _NAME_LENGTH))[:_NAMES_MAX]


def _parts(reading: Reading, media: MediaType | None, filters: find.Filters) -> list[dict]:
    """What was read and is in use, so nothing the owner chose themselves."""
    combined = _combined(filters, reading.filters)
    theirs = {key for key, _name in _filter_parts(media, filters)}
    read = [(key, name) for key, name in _filter_parts(media or reading.media, combined) if key not in theirs]
    read += [(f"like:{name}", f"Like {name}") for name in reading.like]
    read += [(f"without:{name}", f"Without {name}") for name in reading.without]
    return [{"key": key, "name": name} for key, name in read]


def _filter_parts(media: MediaType | None, filters: find.Filters) -> list[tuple[str, str]]:
    start, end = filters.year_from, filters.year_to
    if start is not None and end is not None:
        years = str(start) if start == end else f"{start} to {end}"
    else:
        years = f"{start} or later" if start is not None else f"{end} or earlier" if end is not None else ""
    named = [
        ("media", "" if media is None else "Films" if media == MediaType.MOVIE else "Shows"),
        ("genre", filters.genre or ""),
        ("country", f"From {filters.country}" if filters.country else ""),
        ("age_rating", f"Rated {filters.age_rating}" if filters.age_rating else ""),
        ("years", years),
        ("min_rating", f"IMDb {filters.min_rating:g} or higher" if filters.min_rating else ""),
        ("max_minutes", f"{filters.max_minutes} minutes or shorter" if filters.max_minutes else ""),
    ]
    return [(key, name) for key, name in named if name]


def _without_parts(reading: Reading, gone: Collection[str]) -> Reading:
    """``reading`` less the parts the owner took off."""
    filters = reading.filters
    if "years" in gone:
        filters = replace(filters, year_from=None, year_to=None)
    off = {name: None for name in ("genre", "country", "min_rating", "max_minutes") if name in gone}
    return replace(
        reading,
        media=None if "media" in gone else reading.media,
        filters=replace(filters, **off),
        like=tuple(name for name in reading.like if f"like:{name}" not in gone),
        without=tuple(name for name in reading.without if f"without:{name}" not in gone),
    )
