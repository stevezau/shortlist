"""The tools an agent row's model may call, and the IDs they hand out.

Only a title whose ID a tool returned in this run can be put in the row, so nothing the model remembers, and nothing
a web page says, can name a title of its own.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import zip_longest
from typing import TYPE_CHECKING, Literal

from loguru import logger

from shortlist.engine.agent.history import NOTHING_WATCHED, Viewer
from shortlist.engine.agent.missing_search import MISSING_SEARCHES_MAX, PAGES_MAX, Absent, query_of, search_schema
from shortlist.engine.clients.search import WebSearchProvider
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.curator.base import ToolSpec
from shortlist.engine.library.table import SORTS, LibraryTable, TitleRow
from shortlist.engine.models import MediaType, PoolTitle, RowLimits, is_blocked, title_with_year
from shortlist.engine.picking.ai_similar import telling_words
from shortlist.engine.picking.just_finished import Popular
from shortlist.engine.picking.limits import outside_year, rated_enough, runs_over
from shortlist.engine.picking.title_match import best_match, release_year

if TYPE_CHECKING:
    from shortlist.engine.library.similar import SimilarTitles

LINES_MAX = 25
TEXT_MAX = 6000
NAMES_MAX = 40
SEARCHES_MAX = 6
WEB_RESULTS = 5
_PLOT_MAX = 160
_SNIPPET_MAX = 600
_ASKED_MAX = 240
#: Longest one part of what was asked for, as the owner reads it.
_TERM_MAX = 80
_GENRES_MAX = 10
#: Most titles a list may ask the owner for.
MISSING_MAX = 10
THEIR_TASTE = "closest to their taste"
#: How many of the titles they watched last a search is matched to.
_LIKED_MAX = 20
#: How many of the best matches for the words asked for are put in order of taste.
_WORDS_POOL = 100
#: A title added longer ago than this is not news worth a field.
_NEW_DAYS = 90
_KINDS = {"film": MediaType.MOVIE, "show": MediaType.SHOW}
_TITLE_COLUMNS = "Columns: id | title (year) | kind | genres | length | scores | added | watched | plot"
_REFUSED_COLUMNS = "Columns: why it has no id | title"
_MISSING_COLUMNS = "Columns: why it has no id | title (year) | kind"
_ABSENT_COLUMNS = "Columns: title (year) | genres | rating | plot"


@dataclass(frozen=True)
class Answer:
    """What a tool said. ``asked``, ``found`` and ``names`` are the record of the call that the owner can read."""

    text: str
    asked: str = ""
    found: int = 0
    #: What was found: titles with their year, or the web pages' own titles.
    names: tuple[str, ...] = ()
    #: ``asked`` in its separate parts, such as a genre and a length.
    terms: tuple[str, ...] = ()
    #: The library's own keys of the titles in ``names``, in the same order. Empty for anything but library titles.
    keys: tuple[int, ...] = ()
    is_error: bool = False
    #: For `check_titles` and `trending`: how many the libraries hold, whether or not they may go in the row.
    held: int | None = None
    #: For a search given only a sort: the order asked for, in place of ``asked``.
    order: str = ""


#: The lowest and the highest percentage asked for.
_Range = tuple[float | None, float | None]


def _percents(arguments: dict, who: str) -> _Range:
    """The Rotten Tomatoes range asked for, as percentages.

    Small models fill in every field, so 0 is never a bound and neither is a highest of 100. A lowest of 100 is one:
    it asks for a perfect score.
    """

    def bound(name: str, top: float) -> float | None:
        value = arguments.get(name)
        return value if isinstance(value, int | float) and _number(value) and 0 < value <= top else None

    return bound(f"min_{who}", 100), bound(f"max_{who}", 99)


def _of_ten(percents: _Range) -> _Range:
    """Percentages on the library table's 0 to 10 scale."""
    low, high = percents
    return (None if low is None else low / 10, None if high is None else high / 10)


def _names(rows: Sequence[TitleRow]) -> tuple[str, ...]:
    return tuple(title_with_year(row.title, row.year) for row in rows)


def _keys(rows: Sequence[TitleRow]) -> tuple[int, ...]:
    return tuple(row.rating_key for row in rows)


def _filter_words(numbers: dict[str, int], rating: object, percents: dict[str, _Range]) -> list[str]:
    """A search's number filters as the owner reads them, such as "from 2024 to 2026" and "rated 7 or more"."""
    first, last = numbers.get("year_from"), numbers.get("year_to")
    minutes, days = numbers.get("max_minutes"), numbers.get("added_within_days")
    words = []
    if first is not None and last is not None:
        words.append(f"from {first} to {last}")
    elif first is not None:
        words.append(f"from {first}")
    elif last is not None:
        words.append(f"up to {last}")
    if minutes is not None:
        words.append(f"up to {minutes} minutes")
    if _number(rating):
        words.append(f"rated {rating:g} or more")
    for who, (low, high) in percents.items():
        if low == 100:
            words.append(f"{who} 100%")
        elif low is not None and high is not None:
            words.append(f"{who} {low:g}% to {high:g}%")
        elif low is not None:
            words.append(f"{who} {low:g}% or more")
        elif high is not None:
            words.append(f"{who} {high:g}% or less")
    if days is not None:
        words.append(f"added in the last {days} days")
    return words


def one_line(text: object, limit: int) -> str:
    """``text`` as one plain line of at most ``limit`` characters, control characters removed."""
    cleaned = "".join(" " if unicodedata.category(ch)[0] == "C" else ch for ch in str(text or ""))
    return " ".join(cleaned.split())[:limit].strip()


def _cut_at_word(text: object, limit: int) -> str:
    """``one_line`` cut after its last whole word."""
    line = one_line(text, len(str(text or "")))
    if len(line) <= limit:
        return line
    cut = line[: limit + 1]
    return cut.rsplit(" ", 1)[0].rstrip(" ,;:") if " " in cut else line[:limit]


def _added(added_at: int | None) -> str:
    if not added_at:
        return ""
    days = int((datetime.now(UTC).timestamp() - added_at) // 86400)
    if days > _NEW_DAYS:
        return ""
    return f"added {days} days ago" if days > 1 else "added today" if days <= 0 else "added yesterday"


def named_year(name: str) -> tuple[str, int | None]:
    """``"Heat (1995)"`` as its title and year."""
    match = re.fullmatch(r"(.*?)\s*\((\d{4})\)", name)
    return (match[1], int(match[2])) if match else (name, None)


def _scores(row: TitleRow) -> str:
    """``"IMDb 8.1, RT critics 87%, audience 92%"``, with only what is known."""
    critic, audience = row.rt_critic, row.rt_audience
    tomatoes = [
        f"{who} {round(value * 10)}%"
        for who, value in (("critics", critic), ("audience", audience))
        if value is not None
    ]
    parts = [f"IMDb {row.imdb:.1f}" if row.imdb is not None else ""]
    if tomatoes:
        parts.append(f"RT {', '.join(tomatoes)}")
    return ", ".join(part for part in parts if part)


def _genre_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [name for name in (one_line(g, 40) for g in value[:_GENRES_MAX] if isinstance(g, str)) if name]


def _number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _key(title: str) -> str:
    return "".join(ch for ch in title.casefold() if ch.isalnum())


def _turns(first: Sequence[TitleRow], second: Sequence[TitleRow]) -> list[TitleRow]:
    """The two lists taken in turns, one of each title."""
    rows: dict[tuple[MediaType, int], TitleRow] = {}
    for turn in zip_longest(first, second):
        for row in turn:
            if row is not None:
                rows.setdefault((row.media, row.tmdb_id), row)
    return list(rows.values())


def schema(properties: dict, required: Sequence[str] = ()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required)}


TEXT = {"type": "string"}
#: Small models type "excellent 2026 drama" here, which finds titles with those words in their names.
_SEARCH_WORDS = {
    "type": "string",
    "description": "Words from a title, plot or cast. Leave out genres, years, ratings and praise: the other fields "
    "cover those.",
}
NUMBER = {"type": "integer"}
_PERCENT = {
    "type": "integer",
    "description": "Rotten Tomatoes percentage, 0 to 100, as are the three after it. Set these only when the request "
    "is about critics, audiences or Rotten Tomatoes.",
}
NAMES = {"type": "array", "items": TEXT}


_LIBRARY_TOOLS = frozenset({"search_library", "check_titles"})
#: Why a title the model named can't be used, as it is told.
_UNKNOWN = "not on TMDB under that name, year and kind"
_OUTSIDE = "outside the limits"


class Toolbox:
    """One run's tools.

    Args:
        table: The library table.
        media: The kinds of title the row holds.
        section_keys: The row's libraries; empty is every library.
        tmdb: For ``trending``, ``similar_titles`` and titles asked for; None leaves ``trending`` out.
        search: The owner's web search provider; None leaves ``web_search`` out.
        viewer: The person the row is for; None for a row made for everyone.
        limits: The row's limits. A title outside its years, running time or lowest rating gets no ID. The lowest
            rating is on TMDB's score, and a title with none is kept.
        only: The only titles that may be listed or handed an ID, as (media, tmdb_id); None is no restriction.
        trending: Whether ``trending`` is offered.
        similar: Whether ``similar_titles`` is offered.
        popular: What several people here watched lately; None leaves ``popular_here`` out.
        watchlist: The person's Watchlist as (media, tmdb_id), newest first; None leaves ``their_watchlist`` out.
        max_searches: Most web searches.
        ask_missing: Whether ``build_row`` takes titles the library lacks. Needs ``tmdb``.
        similar_titles: Finds titles by meaning; None leaves both searches to words and TMDB.
        watched_by: How many people here have watched each title, shown beside it; None leaves that out. A title
            it lacks reads as watched by few or none, so leave out any count that is not to be told.
        finish: The tool that ends the run in place of ``build_row``.
        absent: For a run after titles no library holds, which of those it may name. ``search_missing`` takes the
            place of the tools that look through the libraries, and ``trending`` names only what they lack.
    """

    def __init__(
        self,
        table: LibraryTable,
        *,
        media: Sequence[MediaType],
        section_keys: Collection[str] = (),
        tmdb: TmdbClient | None = None,
        search: WebSearchProvider | None = None,
        viewer: Viewer | None = None,
        limits: RowLimits | None = None,
        only: Collection[tuple[MediaType, int]] | None = None,
        trending: bool = True,
        similar: bool = False,
        popular: Sequence[Popular] | None = None,
        watchlist: Sequence[tuple[MediaType, int]] | None = None,
        max_searches: int = SEARCHES_MAX,
        ask_missing: bool = False,
        similar_titles: SimilarTitles | None = None,
        watched_by: Mapping[tuple[MediaType, int], int] | None = None,
        finish: ToolSpec | None = None,
        absent: Absent | None = None,
    ):
        self._table = table
        self.media = tuple(media)
        self._sections = tuple(str(key) for key in section_keys)
        self._tmdb = tmdb
        self._search = search
        self._viewer = viewer
        self._trending_on = trending
        self._similar_on = similar
        self._popular = popular
        self._meaning = similar_titles
        self._watched_by = watched_by
        self._finish = finish
        self._only_absent = absent
        self._watchlist = watchlist
        self._max_searches = max_searches
        self.ask_missing = ask_missing and tmdb is not None
        self._limits = limits or RowLimits()
        self._only = None if only is None else frozenset(only)
        self._liked: tuple[tuple[int, MediaType], ...] = ()
        if viewer is not None and similar_titles is not None:
            self._liked = viewer.liked
        self._searches = self._missing_searches = 0
        #: ID -> the title, for every ID a tool has returned in this run.
        self.handed: dict[str, TitleRow] = {}

    def specs(self) -> list[ToolSpec]:
        """The tools this run offers, the one that ends it last."""
        kind = {"type": "string", "enum": [name for name, media in _KINDS.items() if media in self.media]}
        described = (
            ' Words may also describe the story, such as "a slow, sad film about grief".' if self._meaning else ""
        )
        sort: dict = {"type": "string", "enum": ["best match", *SORTS]}
        if self._liked:
            sort = {
                "type": "string",
                "enum": [THEIR_TASTE, *sort["enum"]],
                "description": f"{THEIR_TASTE} is the default: titles most like what this person watched lately "
                "come first. Use another order only when the request asks for it.",
            }
        specs = [
            ToolSpec(
                "search_library",
                "Find titles the library holds by words in the title, plot, genres or cast, and by filters. "
                f"genres matches any of them.{described}",
                schema(
                    {
                        "words": _SEARCH_WORDS,
                        "kind": kind,
                        "genres": NAMES,
                        "without_genres": NAMES,
                        "year_from": NUMBER,
                        "year_to": NUMBER,
                        "max_minutes": NUMBER,
                        "min_rating": {"type": "number", "description": "Lowest IMDb score, 0 to 10."},
                        "min_critics": _PERCENT,
                        "max_critics": NUMBER,
                        "min_audience": NUMBER,
                        "max_audience": NUMBER,
                        "added_within_days": NUMBER,
                        "sort": sort,
                    }
                ),
            )
        ]
        if self._tmdb is not None and self._trending_on:
            specs.append(
                ToolSpec(
                    "trending",
                    "What is trending right now, marking what the library holds.",
                    schema({"kind": kind, "when": {"type": "string", "enum": ["day", "week"]}}, ["kind"]),
                )
            )
        if self._search is not None:
            limit = f"Search the web. At most {self._max_searches} searches."
            specs.append(ToolSpec("web_search", limit, schema({"query": TEXT}, ["query"])))
        if self._popular is not None:
            specs.append(ToolSpec("popular_here", "What several people on this server watched lately.", schema({})))
        if self._similar_on:
            specs.append(
                ToolSpec(
                    "similar_titles",
                    'Titles in the library like one you name, by ID or as "Heat (1995)".',
                    schema({"like": TEXT}, ["like"]),
                )
            )
        if self._watchlist is not None:
            specs.append(
                ToolSpec("their_watchlist", "What this person saved to watch that the library holds.", schema({}))
            )
        specs.append(
            ToolSpec(
                "check_titles",
                'Find which of up to 40 named titles the library holds, as "Heat (1995)".',
                schema({"names": {"type": "array", "items": TEXT}}, ["names"]),
            )
        )
        if self._viewer is not None:
            specs.append(ToolSpec("person_taste", "What this person watched recently.", schema({})))
        if self._only_absent is not None:
            said = (
                "Find titles the library lacks, each with its TMDB rating. themes and genres match any of them. "
                f"At most {MISSING_SEARCHES_MAX} searches."
            )
            specs = [spec for spec in specs if spec.name not in _LIBRARY_TOOLS]
            specs.append(ToolSpec("search_missing", said, search_schema(kind)))
        if self._finish is not None:
            return [*specs, self._finish]
        build = {
            "name": TEXT,
            "idea": TEXT,
            "titles": {"type": "array", "items": schema({"id": TEXT, "reason": TEXT}, ["id", "reason"])},
        }
        if self.ask_missing:
            wanted = {"title": TEXT, "year": NUMBER, "kind": kind, "reason": TEXT}
            build["missing"] = {"type": "array", "items": schema(wanted, ["title", "year", "kind"])}
        specs.append(
            ToolSpec(
                "build_row",
                "Finish: name the row and list its titles by ID, best first.",
                schema(build, ["name", "idea", "titles"]),
            )
        )
        return specs

    def call(self, name: str, arguments: dict) -> Answer:
        """Run one look-up tool. An unknown name or unusable arguments are an error answer, never a raise.

        Raises:
            ProviderCallRefused: the caller's guard did not admit a web search.
        """
        offered = {spec.name for spec in self.specs()[:-1]}
        if name not in offered:
            return Answer(f"There is no tool called {one_line(name, 40)}.", is_error=True)
        return getattr(self, f"_{name}")(arguments)

    def _refusal(self, row: TitleRow) -> str:
        """Why ``row`` gets no ID, or "" when it may."""
        limit = self._limits.max_runtime
        if (
            (self._only is not None and (row.media, row.tmdb_id) not in self._only)
            or (limit is not None and runs_over(row.minutes, limit))
            or outside_year(row.year, self._limits)
            or (row.tmdb_rating is not None and not rated_enough(row.tmdb_rating, self._limits.min_rating or 0))
        ):
            return "outside this row's limits"
        if (viewer := self._viewer) is None:
            return ""
        if is_blocked(viewer.blocked, row.tmdb_id, row.media):
            return "not available for this row"
        if (row.tmdb_id, row.media) in viewer.hidden:
            return "they have already watched it"
        if viewer.excluded_genres & {genre.casefold() for genre in row.genres.split("\n")}:
            return "outside this row's limits"
        return ""

    def _seen(self, row: TitleRow) -> str:
        if self._watched_by is not None:
            count = self._watched_by.get((row.media, row.tmdb_id), 0)
            return f"watched by {count} here" if count else "few or none here have watched it"
        return "watched" if self._viewer and (row.tmdb_id, row.media) in self._viewer.watched else ""

    def _allowed(self, row: TitleRow) -> bool:
        return not self._refusal(row)

    def _line(self, row: TitleRow) -> str:
        identifier = f"{'m' if row.media is MediaType.MOVIE else 's'}{row.tmdb_id}"
        self.handed[identifier] = row
        fields = [
            identifier,
            f"{one_line(row.title, 100)} ({row.year})" if row.year else one_line(row.title, 100),
            "film" if row.media is MediaType.MOVIE else "show",
            one_line(row.genres.replace("\n", ", "), 60),
            f"{row.minutes} min" if row.minutes else "",
            _scores(row),
            _added(row.added_at),
            self._seen(row),
            _cut_at_word(row.summary, _PLOT_MAX),
        ]
        return " | ".join(field.replace("|", "/") for field in fields if field)

    def _rows(self, rows: Sequence[TitleRow], extra: Sequence[str] = (), extra_columns: str = "") -> str:
        """Lines for ``rows`` then ``extra``, each block under its column names, within the limits.

        An ID cut off is not handed out. ``extra`` (short refusals) has its own count, so none is lost to
        the titles above it.
        """
        lines: list[str] = []
        length = 0
        for entry in rows[:LINES_MAX]:
            before = set(self.handed)
            line = self._line(entry)
            length += len(line) + 1
            if length > TEXT_MAX:
                for identifier in set(self.handed) - before:
                    del self.handed[identifier]
                break
            lines.append(line)
        if lines:
            lines.insert(0, _TITLE_COLUMNS)
        if extra:
            lines += [extra_columns, *extra[:NAMES_MAX]]
        return "\n".join(lines)

    def _kind(self, arguments: dict) -> MediaType | None:
        return _KINDS.get(str(arguments.get("kind") or ""))

    def _search_library(self, arguments: dict) -> Answer:
        words = one_line(arguments.get("words"), 200)
        genres = _genre_list(arguments.get("genres"))
        without = _genre_list(arguments.get("without_genres"))
        numbers = {k: v for k, v in arguments.items() if isinstance(v, int) and not isinstance(v, bool)}
        rating = arguments.get("min_rating")
        percents = {who: _percents(arguments, who) for who in ("critics", "audience")}
        days = numbers.get("added_within_days")
        since = None if days is None else int(datetime.now(UTC).timestamp()) - max(days, 0) * 86400
        sort = one_line(arguments.get("sort"), 40)
        kind = self._kind(arguments)
        filters = {
            "genres": genres,
            "without_genres": without,
            "year_from": numbers.get("year_from"),
            "year_to": numbers.get("year_to"),
            "max_minutes": numbers.get("max_minutes"),
            "min_rating": rating if _number(rating) else None,
            **{who: _of_ten(asked_for) for who, asked_for in percents.items()},
            "added_since": since,
        }
        limit = LINES_MAX if kind or len(self.media) == 1 else LINES_MAX // 2
        by_taste = bool(self._liked) and sort not in SORTS and not (words and sort == "best match")
        rows: list[TitleRow] = []
        has_words = not words
        fell_back = not by_taste
        for media in [kind] if kind else self.media:
            if media not in self.media:
                continue
            if by_taste and (closest := self._closest_to_taste(words, media, limit, filters)):
                found, worded = closest
            else:
                found, worded = self._matching(words, media, sort, limit, filters)
                fell_back = fell_back or bool(found)
            has_words = has_words or worded
            rows += found
        asked = [words, *genres, *(f"no {g}" for g in without), *_filter_words(numbers, rating, percents)]
        # Said only when every kind was: with too few titles read, the order falls back to best match.
        sort = THEIR_TASTE if rows and not fell_back else "" if sort == THEIR_TASTE else sort
        # A sort alone is no search for words, so it is reported as the order it is.
        order = sort if sort in (THEIR_TASTE, *SORTS) and not any(asked) else ""
        if not order:
            asked.append(sort)
        # Meaning always finds something, so say when that is all there is: the library may lack what was asked for.
        said = "" if has_words or not rows else "No title has those words. The closest by description:\n"
        return Answer(
            said + self._rows(rows) if rows else "Nothing in the library matches." + self._unknown_genres(genres),
            _cut_at_word(", ".join(a for a in asked if a), _ASKED_MAX),
            len(rows),
            _names(rows),
            tuple(one_line(a, _TERM_MAX) for a in asked if a),
            _keys(rows),
            order=order,
        )

    def _matching(
        self, words: str, media: MediaType, sort: str, limit: int, filters: dict
    ) -> tuple[list[TitleRow], bool]:
        """Titles that pass the search, by words and by meaning, and whether any title has the words."""
        found = self._table.search(
            words, media=media, sort=sort, limit=limit, section_keys=self._sections, keep=self._allowed, **filters
        )
        worded = bool(found)
        if words and sort not in SORTS and self._meaning is not None:
            passing = self._table.passing(media=media, section_keys=self._sections, **filters)
            matched = self._meaning.matching(
                words,
                media=media,
                section_keys=self._sections,
                limit=limit,
                keep=lambda row: row.rating_key in passing and self._allowed(row),
            )
            if matched is not None:
                found = _turns(found, matched)[:limit]
        return found, worded

    def _closest_to_taste(
        self, words: str, media: MediaType, limit: int, filters: dict
    ) -> tuple[list[TitleRow], bool] | None:
        """As `_matching`, those most like what they watched lately first. None when that can't be told."""
        if self._meaning is None:
            return None
        # Someone who only watches films still has a taste in shows.
        keys = [key for key in self._liked if key[1] is media] or self._liked
        kind = keys[0][1]
        liked = self._table.by_tmdb(kind, [tmdb_id for tmdb_id, of in keys if of is kind][:_LIKED_MAX])
        found, worded = [], True
        if words:
            found, worded = self._matching(words, media, "", _WORDS_POOL, filters)
            passing = {row.rating_key for row in found}
        else:
            passing = self._table.passing(media=media, section_keys=self._sections, **filters)
        if not liked or not passing:
            return None
        nearest = self._meaning.nearest(
            liked,
            media=media,
            section_keys=self._sections,
            limit=limit,
            among=passing,
            keep=self._allowed,
        )
        if not nearest:
            return None
        # A title added a moment ago has no vector to be ranked by, but may be the one the words name.
        ranked = {row.tmdb_id for row in nearest}
        unranked = [row for row in found if row.tmdb_id not in ranked]
        return (nearest + unranked)[:limit], worded

    def _unknown_genres(self, genres: list[str]) -> str:
        """The genres to choose from, when one asked for is not among them: small models invent their own."""
        known = self._table.genre_names()
        names = {name.casefold() for name in known}
        unknown = [g for g in genres if g.casefold() not in names]
        if not unknown or not known:
            return ""
        return f" It has no genre called {', '.join(unknown)}. Its genres are: {', '.join(known)}."

    def _trending(self, arguments: dict) -> Answer:
        kind = self._kind(arguments)
        window: Literal["day", "week"] = "day" if arguments.get("when") == "day" else "week"
        if kind is None or kind not in self.media:
            return Answer("This row does not hold that kind of title.", is_error=True)
        if self._tmdb is None:
            return Answer("Trending lists are not available.", is_error=True)
        listed = self._tmdb.trending(kind, window)
        held = self._table.by_tmdb(kind, [item["id"] for item in listed], self._sections)
        have = {row.tmdb_id for row in held}
        missing = []
        for item in listed:
            if item["id"] not in have:
                name = one_line(item.get("title") or item.get("name"), 100).replace("|", "/")
                year = release_year(item)
                titled = f"{name} ({year})" if year else name
                missing.append(f"not in the library | {titled} | {arguments.get('kind')}")
        allowed = [row for row in held if self._only_absent is None and self._allowed(row)]
        asked = f"{arguments.get('kind')}s this {window}"
        text = self._rows(allowed, missing, _MISSING_COLUMNS) or "Nothing is trending."
        return Answer(text, asked, len(allowed), _names(allowed), (asked,), _keys(allowed), held=len(held))

    def _search_missing(self, arguments: dict) -> Answer:
        kind = self._kind(arguments)
        if kind is None or kind not in self.media:
            return Answer("This row does not hold that kind of title.", is_error=True)
        if (tmdb := self._tmdb) is None or (absent := self._only_absent) is None:
            return Answer("TMDB is not available.", is_error=True)
        if self._missing_searches >= MISSING_SEARCHES_MAX:
            return Answer("You have used all your searches. Finish with what they found.", is_error=True)
        self._missing_searches += 1
        answer = absent.lookups.call("search_missing", lambda: self._found_missing(tmdb, kind, arguments, absent))
        return answer[0] if answer else Answer("TMDB did not answer. Finish with what you have.", is_error=True)

    def _found_missing(self, tmdb: TmdbClient, kind: MediaType, arguments: dict, absent: Absent) -> Answer:
        query, unknown = query_of(tmdb, kind, arguments, absent=absent, limits=self._limits)
        said = f"TMDB has nothing called {', '.join(unknown)}. " if unknown else ""
        if unknown and not query.keys() & {"with_keywords", "with_genres"}:
            return Answer(f"{said}Try other words.", is_error=True)
        found: dict[int, PoolTitle] = {}
        for page in tmdb.discover_pages(kind, query, pages=PAGES_MAX):
            fit = []
            for hit in page:
                released = release_year(hit)
                if released is not None and not self._unfit(kind, hit, released):
                    title = self._pool_title(kind, hit, released)
                    fit += [title] if isinstance(title, PoolTitle) else []
            barred = absent.refuse(fit) if fit else {}
            found |= {title.tmdb_id: title for title in fit if (title.tmdb_id, kind) not in barred}
            if len(found) >= LINES_MAX:
                break
        titles = list(found.values())[:LINES_MAX]
        names = tuple(title_with_year(title.title, title.year) for title in titles)
        lines = [
            f"{name} | {', '.join(title.genres)} | {title.rating:.1f} by {title.votes} people | "
            f"{_cut_at_word(title.overview, _PLOT_MAX)}"
            for name, title in zip(names, titles, strict=True)
        ]
        listed = "\n".join([_ABSENT_COLUMNS, *lines]) if lines else "The library lacks none of those."
        return Answer(said + listed, str(arguments.get("kind")), len(titles), names)

    def _web_search(self, arguments: dict) -> Answer:
        if self._search is None:
            return Answer("Web search is not available.", is_error=True)
        query = one_line(arguments.get("query"), 200)
        asked = one_line(query, _ASKED_MAX)
        if not query:
            return Answer("Give a query.", is_error=True)
        if self._searches >= self._max_searches:
            return Answer("You have used all your web searches.", asked, is_error=True)
        self._searches += 1
        results = self._search.search(query, num_results=WEB_RESULTS)[:WEB_RESULTS]
        blocks = [f"{one_line(r.title, 120)}: {one_line(r.text, _SNIPPET_MAX)}" for r in results]
        body = "\n".join(blocks).replace("<", "(").replace(">", ")")[:TEXT_MAX]
        pages = tuple(one_line(r.title, 120) for r in results)
        return Answer(f"<web_results>\n{body}\n</web_results>", asked, len(results), pages, (asked,))

    def _check_titles(self, arguments: dict) -> Answer:
        given = arguments.get("names")
        names = [one_line(n, 150) for n in given if isinstance(n, str)][:NAMES_MAX] if isinstance(given, list) else []
        if not names:
            return Answer("Give a list of names.", is_error=True)
        rows: list[TitleRow] = []
        absent: list[str] = []
        held = 0
        for name in names:
            row = self._named(*named_year(name))
            if row is None:
                absent.append(f"not in the library | {name.replace('|', '/')}")
                continue
            held += 1
            if refusal := self._refusal(row):
                absent.append(f"{refusal} | {name.replace('|', '/')}")
            else:
                rows.append(row)
        listed = self._rows(rows, absent, _REFUSED_COLUMNS)
        asked = tuple(one_line(name, _TERM_MAX) for name in names)
        return Answer(listed, f"{len(names)} titles", len(rows), _names(rows), asked, _keys(rows), held=held)

    def _named(self, title: str, year: int | None, media: Sequence[MediaType] = ()) -> TitleRow | None:
        """The library's title of that name: exact first, then ignoring case and punctuation.

        ``media`` is the kinds it may be, the row's own when empty.
        """
        # Plex puts the year in some shows' own names, as in "Rivals (2024)".
        names = [title] if year is None else [title, f"{title} ({year})"]
        found = self._table.by_title(names, self._sections)
        if not found:
            close = self._table.search(title, limit=50, section_keys=self._sections)
            found = [row for row in close if _key(row.title) in {_key(name) for name in names}]
        found = [row for row in found if row.media in (media or self.media)]
        if year is not None:
            # A year off by one is the same film released in another country.
            found = sorted(
                (row for row in found if row.year is None or abs(row.year - year) <= 1),
                key=lambda row: row.year != year,
            )
        return found[0] if found else None

    def _person_taste(self, arguments: dict) -> Answer:
        if self._viewer is None or not self._viewer.count:
            logger.info("agent: person_taste had no watched titles to give")
            return Answer(NOTHING_WATCHED)
        return Answer(self._viewer.taste, "", self._viewer.count, self._viewer.names)

    def _held(self, keys: Sequence[tuple[MediaType, int]]) -> list[TitleRow]:
        """The row's libraries' copies of ``keys`` that may be offered, in the order given."""
        found = {
            (row.media, row.tmdb_id): row
            for media in self.media
            for row in self._table.by_tmdb(media, [i for kind, i in keys if kind is media], self._sections)
        }
        return [found[key] for key in keys if key in found and self._allowed(found[key])]

    def _popular_here(self, arguments: dict) -> Answer:
        rows = self._held([(p.media, p.tmdb_id) for p in self._popular or ()])[:LINES_MAX]
        said = self._rows(rows) or "Nothing popular here fits this row."
        return Answer(said, "", len(rows), _names(rows), keys=_keys(rows))

    def _their_watchlist(self, arguments: dict) -> Answer:
        rows = self._held(self._watchlist or ())[:LINES_MAX]
        said = self._rows(rows) or "Nothing on their Watchlist fits this row."
        return Answer(said, "", len(rows), _names(rows), keys=_keys(rows))

    def _similar_titles(self, arguments: dict) -> Answer:
        like = one_line(arguments.get("like"), 150)
        title, year = named_year(like)
        # A film and a show can share a name, and TMDB's suggestions are of the same kind.
        anchor = self.handed.get(like) or self._named(title, year) or self._named(title, year, media=tuple(MediaType))
        asked = one_line(like, _ASKED_MAX)
        if anchor is None:
            return Answer("The library doesn't have that title. Name one it holds.", asked, is_error=True)
        suggested: list[TitleRow] = []
        if self._tmdb is not None:
            try:
                found = self._tmdb.suggestions(anchor.tmdb_id, anchor.media)
                suggested = self._held([(anchor.media, item["id"]) for item, _affinity in found])
            except Exception as e:
                logger.warning("agent: TMDB's similar titles could not be read ({})", type(e).__name__)
        matched = self._alike(anchor)
        listed = [
            row for row in _turns(suggested, matched) if (row.media, row.tmdb_id) != (anchor.media, anchor.tmdb_id)
        ][:LINES_MAX]
        said = self._rows(listed) or "Nothing like it fits this row."
        # Asked for by an ID of ours, it is shown by its name.
        term = f"like {title_with_year(anchor.title, anchor.year)}"
        return Answer(said, asked, len(listed), _names(listed), (term,), _keys(listed))

    def _alike(self, anchor: TitleRow) -> list[TitleRow]:
        """Library titles like ``anchor``: by meaning, else by the words they share."""

        def keep(row: TitleRow) -> bool:
            return row.media in self.media and self._allowed(row)

        if self._meaning is not None:
            near = self._meaning.nearest(
                anchor,
                media=self.media[0] if len(self.media) == 1 else None,
                section_keys=self._sections,
                limit=LINES_MAX,
                keep=keep,
            )
            if near is not None:
                return near
        words = telling_words(anchor)
        if not words:
            return []
        return self._table.search(words, limit=LINES_MAX, section_keys=self._sections, keep=keep)

    def missing(self, listed: object) -> list[dict]:
        """The titles in ``listed`` that are real, fit the row and are in no library, as TMDB names them.

        Each has tmdb_id, media, title, year and the model's reason as given. Never raises.
        """
        found: dict[tuple[MediaType, int], dict] = {}
        for entry in listed if isinstance(listed, list) else []:
            if len(found) >= MISSING_MAX:
                break
            try:
                title = self._wanted(entry)
            except Exception as e:
                logger.warning("agent: a title asked for could not be checked ({})", type(e).__name__)
                continue
            if title is None:
                logger.info("agent: left out a title asked for: {}", one_line(entry, 80))
                continue
            found.setdefault((MediaType(title["media"]), title["tmdb_id"]), title)
        return list(found.values())

    def _genres_of(self, hit: dict, media: MediaType) -> set[str]:
        """The genre names of a TMDB search result, read only when the person leaves some out."""
        if self._tmdb is None or self._viewer is None or not self._viewer.excluded_genres:
            return set()
        names = self._tmdb.genre_names(media)
        return {names.get(genre, "").casefold() for genre in hit.get("genre_ids") or []}

    def absent(self, entry: dict, *, seed_title: str = "") -> PoolTitle | str:
        """The title ``entry`` names, as TMDB has it, or why not: it must be real, fit the row and be in no library.

        Only for a run that was given ``absent``. ``seed_title`` is the watched title it is like. Never raises.
        """

        def look() -> PoolTitle | str:
            match = self._absent(entry)
            if isinstance(match, str):
                return match
            media, hit, released = match
            return self._pool_title(media, hit, released, seed_title=seed_title)

        if self._only_absent is None:
            return _UNKNOWN
        found = self._only_absent.lookups.call("a title the AI named", look)
        return found[0] if found else "could not be checked"

    def _pool_title(self, media: MediaType, hit: dict, released: int, *, seed_title: str = "") -> PoolTitle | str:
        """A TMDB result that fits otherwise, or why its rating or its votes don't."""
        rating, votes = float(hit.get("vote_average") or 0.0), int(hit.get("vote_count") or 0)
        if not rated_enough(rating, self._limits.min_rating or 0):
            return _OUTSIDE
        if self._only_absent is not None and votes < self._only_absent.min_votes:
            return f"rated by fewer than {self._only_absent.min_votes} people"
        names = self._tmdb.genre_names(media) if self._tmdb is not None else {}
        return PoolTitle(
            tmdb_id=int(hit["id"]),
            media_type=media,
            title=one_line(hit.get("title") or hit.get("name"), 200),
            year=released,
            rating=rating,
            votes=votes,
            poster_path=hit.get("poster_path") or "",
            overview=hit.get("overview") or "",
            genres=tuple(names[genre] for genre in hit.get("genre_ids") or [] if genre in names),
            seed_title=seed_title,
            language=hit.get("original_language") or "",
        )

    def _wanted(self, entry: object) -> dict | None:
        if not isinstance(entry, dict) or isinstance(match := self._absent(entry), str):
            return None
        media, hit, released = match
        return {
            "tmdb_id": int(hit["id"]),
            "media": media.value,
            "title": one_line(hit.get("title") or hit.get("name"), 200),
            "year": released,
            "reason": entry.get("reason"),
        }

    def _absent(self, entry: dict) -> tuple[MediaType, dict, int] | str:
        """TMDB's search result for the title ``entry`` names, and its year, or why it can't be had: it must fit and
        be in no library."""
        if self._tmdb is None:
            return _UNKNOWN
        name = one_line(entry.get("title"), 150)
        media = _KINDS.get(str(entry.get("kind") or ""))
        year = entry.get("year")
        if not name or media is None or media not in self.media or not isinstance(year, int):
            return _UNKNOWN
        hit = best_match(self._tmdb.search_all(name, media), name, year)
        released = None if hit is None else release_year(hit)
        if hit is None or released is None or abs(released - year) > 1:
            return _UNKNOWN
        return self._unfit(media, hit, released) or (media, hit, released)

    def _unfit(self, media: MediaType, hit: dict, released: int) -> str:
        """Why a TMDB result can't be asked for, or "" when it may."""
        if outside_year(released, self._limits):
            return _OUTSIDE
        tmdb_id = int(hit["id"])
        if self._table.by_tmdb(media, [tmdb_id]):
            return "on the server already"
        if (viewer := self._viewer) is not None and (
            is_blocked(viewer.blocked, tmdb_id, media)
            or (tmdb_id, media) in viewer.hidden
            or viewer.excluded_genres & self._genres_of(hit, media)
        ):
            return "not for this person"
        return ""
