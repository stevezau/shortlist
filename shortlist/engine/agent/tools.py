"""The tools an agent row's model may call, and the IDs they hand out.

Only a title whose ID a tool returned in this run can be put in the row, so nothing the model remembers, and nothing
a web page says, can name a title of its own.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Literal

from loguru import logger

from shortlist.engine.clients.search import WebSearchProvider
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.curator.base import ToolSpec
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType, RowLimits
from shortlist.engine.picking.limits import outside_year, runs_over

LINES_MAX = 25
TEXT_MAX = 6000
NAMES_MAX = 40
SEARCHES_MAX = 6
WEB_RESULTS = 5
_PLOT_MAX = 160
_SNIPPET_MAX = 600
_ASKED_MAX = 80
#: How many matches a search reads when a limit will drop some of them.
_UNFILTERED_MAX = 1000
_KINDS = {"film": MediaType.MOVIE, "show": MediaType.SHOW}


@dataclass(frozen=True)
class Answer:
    """What a tool said. ``asked`` and ``found`` are the short record of the call that the owner can read."""

    text: str
    asked: str = ""
    found: int = 0
    is_error: bool = False


def one_line(text: object, limit: int) -> str:
    """``text`` as one plain line of at most ``limit`` characters, control characters removed."""
    cleaned = "".join(" " if unicodedata.category(ch)[0] == "C" else ch for ch in str(text or ""))
    return " ".join(cleaned.split())[:limit].strip()


def _key(title: str) -> str:
    return "".join(ch for ch in title.casefold() if ch.isalnum())


def _schema(properties: dict, required: Sequence[str] = ()) -> dict:
    return {"type": "object", "properties": properties, "required": list(required)}


_KIND = {"type": "string", "enum": ["film", "show"]}
_TEXT = {"type": "string"}
_NUMBER = {"type": "integer"}


class Toolbox:
    """One run's tools.

    Args:
        table: The library table.
        media: The kinds of title the row holds.
        section_keys: The row's libraries; empty is every library.
        tmdb: For ``trending``; None leaves that tool out.
        search: The owner's web search provider; None leaves ``web_search`` out.
        taste: What ``person_taste`` answers, a list of recent titles; None for a row made for everyone.
        limits: The row's limits. A title outside its years or running time gets no ID. The lowest rating is
            not applied: the table holds Plex's rating and the limit is on TMDB's.
        only: The only titles that may be listed or handed an ID, as (media, tmdb_id); None is no restriction.
    """

    def __init__(
        self,
        table: LibraryTable,
        *,
        media: Sequence[MediaType],
        section_keys: Collection[str] = (),
        tmdb: TmdbClient | None = None,
        search: WebSearchProvider | None = None,
        taste: str | None = None,
        limits: RowLimits | None = None,
        only: Collection[tuple[MediaType, int]] | None = None,
    ):
        self._table = table
        self.media = tuple(media)
        self._sections = tuple(str(key) for key in section_keys)
        self._tmdb = tmdb
        self._search = search
        self._taste = taste
        self._limits = limits or RowLimits()
        self._only = None if only is None else frozenset(only)
        self._searches = 0
        #: ID -> the title, for every ID a tool has returned in this run.
        self.handed: dict[str, TitleRow] = {}

    def specs(self) -> list[ToolSpec]:
        """The tools this run offers, ``build_row`` last."""
        specs = [
            ToolSpec(
                "search_library",
                "Find titles the library holds by words in the title, plot, genres or cast, and by filters.",
                _schema(
                    {
                        "words": _TEXT,
                        "kind": _KIND,
                        "genre": _TEXT,
                        "year_from": _NUMBER,
                        "year_to": _NUMBER,
                        "max_minutes": _NUMBER,
                    }
                ),
            )
        ]
        if self._tmdb is not None:
            specs.append(
                ToolSpec(
                    "trending",
                    "What is trending right now, marking what the library holds.",
                    _schema({"kind": _KIND, "when": {"type": "string", "enum": ["day", "week"]}}, ["kind"]),
                )
            )
        if self._search is not None:
            specs.append(
                ToolSpec("web_search", "Search the web. At most 6 searches.", _schema({"query": _TEXT}, ["query"]))
            )
        specs.append(
            ToolSpec(
                "check_titles",
                'Find which of up to 40 named titles the library holds, as "Heat (1995)".',
                _schema({"names": {"type": "array", "items": _TEXT}}, ["names"]),
            )
        )
        if self._taste is not None:
            specs.append(ToolSpec("person_taste", "What this person watched recently.", _schema({})))
        specs.append(
            ToolSpec(
                "build_row",
                "Finish: name the row and list its titles by ID, best first.",
                _schema(
                    {
                        "name": _TEXT,
                        "idea": _TEXT,
                        "titles": {
                            "type": "array",
                            "items": _schema({"id": _TEXT, "reason": _TEXT}, ["id", "reason"]),
                        },
                    },
                    ["name", "idea", "titles"],
                ),
            )
        )
        return specs

    def call(self, name: str, arguments: dict) -> Answer:
        """Run one look-up tool. An unknown name or unusable arguments are an error answer, never a raise.

        Raises:
            ProviderCallRefused: the caller's guard did not admit a web search.
        """
        offered = {spec.name for spec in self.specs()} - {"build_row"}
        if name not in offered:
            return Answer(f"There is no tool called {one_line(name, 40)}.", is_error=True)
        return getattr(self, f"_{name}")(arguments)

    def _allowed(self, row: TitleRow) -> bool:
        if self._only is not None and (row.media, row.tmdb_id) not in self._only:
            return False
        limit = self._limits.max_runtime
        too_long = limit is not None and runs_over(row.minutes, limit)
        return not too_long and not outside_year(row.year, self._limits)

    def _line(self, row: TitleRow) -> str:
        identifier = f"{'m' if row.media is MediaType.MOVIE else 's'}{row.tmdb_id}"
        self.handed[identifier] = row
        fields = [
            identifier,
            f"{one_line(row.title, 100)} ({row.year})" if row.year else one_line(row.title, 100),
            "film" if row.media is MediaType.MOVIE else "show",
            one_line(row.genres.replace("\n", ", "), 60),
            f"{row.minutes} min" if row.minutes else "",
            f"{row.rating:.1f}" if row.rating else "",
            one_line(row.summary, _PLOT_MAX),
        ]
        return " | ".join(field.replace("|", "/") if i else field for i, field in enumerate(fields))

    def _rows(self, rows: Sequence[TitleRow], extra: Sequence[str] = ()) -> str:
        """Lines for ``rows`` then ``extra``, within the limits; an ID cut off is not handed out."""
        lines: list[str] = []
        length = 0
        for entry in [*rows, *extra][:LINES_MAX]:
            before = set(self.handed)
            line = entry if isinstance(entry, str) else self._line(entry)
            length += len(line) + 1
            if length > TEXT_MAX:
                for identifier in set(self.handed) - before:
                    del self.handed[identifier]
                break
            lines.append(line)
        return "\n".join(lines)

    def _kind(self, arguments: dict) -> MediaType | None:
        return _KINDS.get(str(arguments.get("kind") or ""))

    def _search_library(self, arguments: dict) -> Answer:
        words = one_line(arguments.get("words"), 200)
        genre = one_line(arguments.get("genre"), 40)
        numbers = {k: v for k, v in arguments.items() if isinstance(v, int) and not isinstance(v, bool)}
        kind = self._kind(arguments)
        rows: list[TitleRow] = []
        for media in [kind] if kind else self.media:
            if media not in self.media:
                continue
            most = LINES_MAX if kind or len(self.media) == 1 else LINES_MAX // 2
            found = self._table.search(
                words,
                media=media,
                genres=[genre] if genre else (),
                year_from=numbers.get("year_from"),
                year_to=numbers.get("year_to"),
                max_minutes=numbers.get("max_minutes"),
                limit=_UNFILTERED_MAX if self._limits.active or self._only is not None else most,
                section_keys=self._sections,
            )
            rows += [row for row in found if self._allowed(row)][:most]
        asked = ", ".join(str(v) for v in (words, genre, *numbers.values()) if v != "")
        return Answer(self._rows(rows) or "Nothing in the library matches.", one_line(asked, _ASKED_MAX), len(rows))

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
        missing = [
            f"not in the library | {one_line(item.get('title') or item.get('name'), 100)}"
            for item in listed
            if item["id"] not in have
        ]
        allowed = [row for row in held if self._allowed(row)]
        asked = f"{arguments.get('kind')}s this {window}"
        return Answer(self._rows(allowed, missing) or "Nothing is trending.", asked, len(allowed))

    def _web_search(self, arguments: dict) -> Answer:
        if self._search is None:
            return Answer("Web search is not available.", is_error=True)
        query = one_line(arguments.get("query"), 200)
        asked = one_line(query, _ASKED_MAX)
        if not query:
            return Answer("Give a query.", is_error=True)
        if self._searches >= SEARCHES_MAX:
            return Answer("You have used all your web searches.", asked, is_error=True)
        self._searches += 1
        results = self._search.search(query, num_results=WEB_RESULTS)[:WEB_RESULTS]
        blocks = [f"{one_line(r.title, 120)}: {one_line(r.text, _SNIPPET_MAX)}" for r in results]
        body = "\n".join(blocks).replace("<", "(").replace(">", ")")[:TEXT_MAX]
        return Answer(f"<web_results>\n{body}\n</web_results>", asked, len(results))

    def _check_titles(self, arguments: dict) -> Answer:
        given = arguments.get("names")
        names = [one_line(n, 150) for n in given if isinstance(n, str)][:NAMES_MAX] if isinstance(given, list) else []
        if not names:
            return Answer("Give a list of names.", is_error=True)
        rows: list[TitleRow] = []
        absent: list[str] = []
        for name in names:
            match = re.fullmatch(r"(.*?)\s*\((\d{4})\)", name)
            title, year = (match[1], int(match[2])) if match else (name, None)
            row = self._named(title, year)
            if row is None:
                absent.append(f"not in the library | {name}")
            elif not self._allowed(row):
                absent.append(f"outside this row's limits | {name}")
            else:
                rows.append(row)
        return Answer(self._rows(rows, absent), f"{len(names)} titles", len(rows))

    def _named(self, title: str, year: int | None) -> TitleRow | None:
        """The library's title of that name: exact first, then ignoring case and punctuation."""
        found = self._table.by_title([title], self._sections)
        if not found:
            close = self._table.search(title, limit=50, section_keys=self._sections)
            found = [row for row in close if _key(row.title) == _key(title)]
        found = [row for row in found if row.media in self.media]
        if year is not None:
            # A year off by one is the same film released in another country.
            found = sorted(
                (row for row in found if row.year is None or abs(row.year - year) <= 1),
                key=lambda row: row.year != year,
            )
        return found[0] if found else None

    def _person_taste(self, arguments: dict) -> Answer:
        count = sum(1 for line in (self._taste or "").splitlines() if line.startswith("- "))
        if not count:
            logger.info("agent: person_taste had no watched titles to give")
        return Answer(self._taste or "Nothing watched yet.", "", count)
