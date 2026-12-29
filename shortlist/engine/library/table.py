"""The library table: one SQLite file holding a rebuildable, searchable copy of the owner's libraries.

It is never the main database. Losing it costs one listing per library, so a file that cannot be read is thrown
away and built again. Every call opens its own connection, so any thread may search while another rebuilds: a
library is replaced in one WAL transaction, and a reader sees the old rows or the new ones, never a mix.

Each title also points at a vector (`meaning.py`) by the hash of the text it was made from, so a rebuild keeps
every vector whose title reads the same.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, fields, replace
from difflib import get_close_matches
from pathlib import Path
from typing import Any

from loguru import logger

from shortlist.engine.library import meaning
from shortlist.engine.models import MediaType, TitleScores

#: Raise it when the tables change: a file of another version is discarded and rebuilt.
_SCHEMA_VERSION = 2
_BUSY_TIMEOUT_S = 30.0
#: bm25 weights for the title, summary, genres and people columns.
_WEIGHTS = "5.0, 1.0, 2.0, 2.0"
_MAX_WORDS = 20
#: How alike two spellings must be, 0 to 1. "the matirx" and "The Matrix" are 0.9; at 0.7 short names match by chance.
_CLOSE_SPELLING = 0.8
#: What people leave off a title they type: "godfathr" for "The Godfather".
_ARTICLES = ("the ", "an ", "a ")
#: More close names than titles wanted, because the filters drop some of them.
_CLOSE_NAMES = 20
#: How long a vector no title uses is kept, for a title taken out and put back.
_UNUSED_VECTOR_S = 30 * 86_400
#: Most values in one `IN (...)`.
_IN_CHUNK = 500
#: What `search` can order by besides best match.
SORTS = {
    "newest added": "t.added_at DESC, t.title",
    "newest release": "t.year DESC, r.imdb DESC, t.rating DESC, t.title",
    "highest rated": "r.imdb DESC, t.rating DESC, t.title",
    "shortest": "t.minutes IS NULL, t.minutes, t.title",
}
#: Words that say nothing about a title. Any word may match, so these would match nearly everything.
_COMMON_WORDS = frozenset(
    [
        "a",
        "about",
        "an",
        "and",
        "are",
        "as",
        "at",
        "by",
        "film",
        "films",
        "for",
        "from",
        "in",
        "is",
        "it",
        "movie",
        "movies",
        "of",
        "on",
        "or",
        "series",
        "show",
        "shows",
        "that",
        "the",
        "to",
        "tv",
        "with",
    ]
)
#: SQLITE_CORRUPT and SQLITE_NOTADB. A locked or unwritable file is not one of them and is left alone.
_CORRUPT_CODES = (11, 26)

#: Columns added to `titles` since `_SCHEMA_VERSION` 2. A version 2 file gets them in place (`_upgrade`), so search
#: and the vectors survive; raising the version would throw the file away.
_ADDED_COLUMNS = ("content_rating", "countries", "country_keys")
#: Scores live apart from `titles`, so listing a library again does not wipe them.
_RATINGS_TABLE = """CREATE TABLE IF NOT EXISTS ratings (
    rating_key INTEGER PRIMARY KEY, tmdb_id INTEGER NOT NULL,
    imdb REAL, rt_critic REAL, rt_audience REAL, tmdb REAL, read_at INTEGER NOT NULL
)"""
#: Every genre and country of a title. A listing gives the first two of each (`pms_listing_first_tags.json`), so they
#: are kept from the read that brings the scores and put back each time a listing is stored (`_with_full_tags`). NULL
#: when Plex left the title out of that read. Not in `ratings`, which an older image must still be able to write.
_FULL_TAGS_TABLE = """CREATE TABLE IF NOT EXISTS full_tags (
    rating_key INTEGER PRIMARY KEY, tmdb_id INTEGER NOT NULL, genres TEXT, countries TEXT
)"""
_LISTED_TAGS = 2
#: `titles` with its scores. The TMDB id too, so a ratingKey Plex gave to another title does not keep them.
_SCORES_JOIN = "LEFT JOIN ratings r ON r.rating_key = t.rating_key AND r.tmdb_id = t.tmdb_id"
_FROM = f"titles t {_SCORES_JOIN}"
_WORDS_FROM = f"titles_fts JOIN titles t ON t.id = titles_fts.rowid {_SCORES_JOIN}"

_SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS sections (
    section_key TEXT PRIMARY KEY, signature TEXT NOT NULL, listed_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS vectors (text_key TEXT PRIMARY KEY, vector BLOB NOT NULL, used_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS titles (
    id INTEGER PRIMARY KEY,
    section_key TEXT NOT NULL,
    rating_key INTEGER NOT NULL,
    tmdb_id INTEGER NOT NULL,
    media TEXT NOT NULL,
    title TEXT NOT NULL,
    year INTEGER,
    minutes INTEGER,
    summary TEXT NOT NULL,
    genres TEXT NOT NULL,
    people TEXT NOT NULL,
    rating REAL,
    added_at INTEGER,
    slug TEXT NOT NULL,
    directors TEXT NOT NULL,
    "cast" TEXT NOT NULL,
    tagline TEXT NOT NULL,
    genre_keys TEXT NOT NULL,
    text_key TEXT NOT NULL,
    content_rating TEXT NOT NULL DEFAULT '',
    countries TEXT NOT NULL DEFAULT '',
    country_keys TEXT NOT NULL DEFAULT ''
);
{_RATINGS_TABLE};
{_FULL_TAGS_TABLE};
CREATE INDEX IF NOT EXISTS titles_section ON titles (section_key);
CREATE INDEX IF NOT EXISTS titles_rating_key ON titles (rating_key);
CREATE VIRTUAL TABLE IF NOT EXISTS titles_fts USING fts5(title, summary, genres, people, tokenize='porter unicode61');
PRAGMA user_version = {_SCHEMA_VERSION};
COMMIT;
"""


@dataclass(frozen=True)
class Facets:
    """What the library's titles can be filtered by. ``rated`` is how many titles have an IMDb score."""

    genres: list[str]
    age_ratings: list[str]
    countries: list[str]
    year_min: int | None
    year_max: int | None
    rated: int


@dataclass(frozen=True)
class TitleRow:
    """One title as one library holds it.

    ``genres``, ``people``, ``directors``, ``cast`` and ``countries`` are newline-separated; ``people`` is the
    directors and the cast together. A listing gives two genres, two countries and three of the cast; the table adds
    the other genres and countries. ``minutes`` is a film's length, or a show's usual episode length. The four
    scores are read from the ``ratings`` table and are not part of the stored row.
    """

    section_key: str
    rating_key: int
    tmdb_id: int
    media: MediaType
    title: str
    year: int | None = None
    minutes: int | None = None
    summary: str = ""
    genres: str = ""
    people: str = ""
    rating: float | None = None
    added_at: int | None = None
    slug: str = ""
    directors: str = ""
    cast: str = ""
    tagline: str = ""
    content_rating: str = ""
    countries: str = ""
    imdb: float | None = field(default=None, compare=False)
    rt_critic: float | None = field(default=None, compare=False)
    rt_audience: float | None = field(default=None, compare=False)
    tmdb_rating: float | None = field(default=None, compare=False)

    @property
    def main_genres(self) -> list[str]:
        """The first two genres, which say most. What titles are ranked and matched by: one can carry a dozen, and
        would match nearly anything.
        """
        return [name for name in self.genres.split("\n") if name][:_LISTED_TAGS]


@dataclass(frozen=True)
class TableCounts:
    """``titles`` held (distinct ratingKeys), and how many of them are ``ready``: they have a vector."""

    titles: int
    ready: int


#: `TitleRow`'s joined fields and the `ratings` column each is read from.
_JOINED = {"imdb": "imdb", "rt_critic": "rt_critic", "rt_audience": "rt_audience", "tmdb_rating": "tmdb"}
_COLUMNS = tuple(f.name for f in fields(TitleRow) if f.name not in _JOINED)
# Quoted: `cast` is an SQL keyword.
_NAMES = ", ".join(f'"{name}"' for name in _COLUMNS)
_SELECT = "SELECT " + ", ".join([f't."{name}"' for name in _COLUMNS] + [f"r.{column}" for column in _JOINED.values()])
_INSERT = (
    f"INSERT INTO titles ({_NAMES}, genre_keys, country_keys, text_key) VALUES ({', '.join('?' * (len(_COLUMNS) + 3))})"
)


def _clean(text: str) -> str:
    """Text SQLite can take: a lone surrogate would fail to encode."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _joined(names: Sequence[str] | None) -> str | None:
    return None if names is None else _clean("\n".join(names))


def _cleaned(row: TitleRow) -> TitleRow:
    return replace(row, **{name: _clean(value) for name in _COLUMNS if isinstance(value := getattr(row, name), str)})


def _conditions(
    *,
    media: MediaType | None = None,
    section_keys: Collection[str] = (),
    genres: Sequence[str] = (),
    without_genres: Sequence[str] = (),
    year_from: int | None = None,
    year_to: int | None = None,
    max_minutes: int | None = None,
    min_rating: float | None = None,
    critics: tuple[float | None, float | None] = (None, None),
    audience: tuple[float | None, float | None] = (None, None),
    added_since: int | None = None,
    age_ratings: Sequence[str] = (),
    countries: Sequence[str] = (),
) -> tuple[list[str], list[Any]]:
    """`LibraryTable.search`'s filters as SQL conditions on `_FROM`, and their values."""
    where: list[str] = []
    values: list[Any] = []
    if media is not None:
        where.append("t.media = ?")
        values.append(str(media))
    if section_keys:
        where.append(f"t.section_key IN ({_marks(section_keys)})")
        values += [str(key) for key in section_keys]
    if wanted := [_clean(genre).casefold() for genre in genres]:
        where.append("(" + " OR ".join(["instr(t.genre_keys, ?) > 0"] * len(wanted)) + ")")
        values += [f"\n{genre}\n" for genre in wanted]
    for genre in without_genres:
        where.append("instr(t.genre_keys, ?) = 0")
        values.append(f"\n{_clean(genre).casefold()}\n")
    if age_ratings:
        where.append(f"t.content_rating IN ({_marks(age_ratings)})")
        values += [_clean(rating) for rating in age_ratings]
    if countries:
        where.append("(" + " OR ".join(["instr(t.country_keys, ?) > 0"] * len(countries)) + ")")
        values += [f"\n{_clean(country).casefold()}\n" for country in countries]
    for clause, bound in (
        ("t.year >= ?", year_from),
        ("t.year <= ?", year_to),
        ("t.minutes <= ?", max_minutes),
        ("r.imdb >= ?", min_rating),
        ("r.rt_critic >= ?", critics[0]),
        ("r.rt_critic <= ?", critics[1]),
        ("r.rt_audience >= ?", audience[0]),
        ("r.rt_audience <= ?", audience[1]),
        ("t.added_at >= ?", added_since),
    ):
        if bound is not None:
            where.append(clause)
            values.append(bound)
    return where, values


def _chunks(values: list) -> Iterator[list]:
    for start in range(0, len(values), _IN_CHUNK):
        yield values[start : start + _IN_CHUNK]


def _marks(values: Collection) -> str:
    return ", ".join("?" * len(values))


def _same_start(names: str, others: str) -> bool:
    return names.split("\n")[:_LISTED_TAGS] == others.split("\n")[:_LISTED_TAGS]


def _row(values: Sequence) -> TitleRow:
    record = dict(zip((*_COLUMNS, *_JOINED), values, strict=True))
    record["media"] = MediaType(record["media"])
    return TitleRow(**record)


def match_expression(words: str) -> str | None:
    """User words as an FTS5 query for any of them: each word quoted, so none is read as query syntax.

    Common words are left out unless there is nothing else ("It").

    Returns:
        "" for no words at all, None when there are words but none holds a letter or digit.
    """
    tokens = _clean(words or "").replace("\x00", " ").split()
    if not tokens:
        return ""
    usable = [token for token in tokens if any(ch.isalnum() for ch in token)]
    if not usable:
        return None
    telling = [token for token in usable if token.casefold() not in _COMMON_WORDS] or usable
    return " OR ".join('"' + token.replace('"', '""') + '"' for token in telling[:_MAX_WORDS])


def _is_corrupt(error: sqlite3.Error) -> bool:
    return (getattr(error, "sqlite_errorcode", 0) or 0) & 0xFF in _CORRUPT_CODES


class LibraryTable:
    """Read and write the library table at ``path``."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._open_lock = threading.Lock()
        self._upgraded = False

    def signature(self, section_key: str | int) -> str | None:
        """The signature a library's rows were built at, or None when they need building. Never raises."""
        found = self._read("SELECT signature FROM sections WHERE section_key = ?", (str(section_key),))
        return found[0][0] if found else None

    def section_keys(self) -> set[str]:
        """The libraries the table holds. Never raises."""
        return {key for (key,) in self._read("SELECT section_key FROM sections", ())}

    def replace_section(self, section_key: str | int, signature: str, rows: Iterable[TitleRow]) -> int:
        """Swap one library's rows for ``rows`` in a single transaction.

        Args:
            section_key: The library.
            signature: What `signature` will answer for it afterwards.
            rows: Its titles.

        Returns:
            How many rows were written.

        Raises:
            sqlite3.Error: The file could not be written. The old rows stay.
            OSError: The file could not be opened or discarded.
        """
        rows = list(rows)
        try:
            return self._replace(str(section_key), signature, rows)
        except sqlite3.DatabaseError as e:
            if not _is_corrupt(e):
                raise
            self._discard(str(e))
            return self._replace(str(section_key), signature, rows)

    def drop_sections(self, keep: Collection[str | int]) -> None:
        """Remove every library not in ``keep``.

        Raises:
            sqlite3.Error: The file could not be written.
        """
        gone = self.section_keys() - {str(key) for key in keep}
        if not gone:
            return
        with self._writing() as conn:
            for key in gone:
                self._delete(conn, key)
                conn.execute("DELETE FROM sections WHERE section_key = ?", (key,))
            self._drop_old_ratings(conn)
            self._bump(conn)
        logger.info("library table: removed {} libraries the server no longer has", len(gone))

    def set_signature(self, section_key: str | int, signature: str) -> None:
        """Change what `signature` answers for a library, leaving its rows alone.

        Raises:
            sqlite3.Error: The file could not be written.
        """
        with self._writing() as conn:
            conn.execute("UPDATE sections SET signature = ? WHERE section_key = ?", (signature, str(section_key)))

    def update_titles(self, section_key: str | int, rows: Iterable[TitleRow], gone: Collection[int]) -> int:
        """Replace the rows with these ratingKeys in one library and delete the ``gone`` ones, in one transaction.

        Their scores, genres and countries become due, so they are read again even when the read that follows fails.

        Args:
            section_key: The library. Nothing happens when the table does not hold it: a few titles are not a
                listing of it.
            rows: The titles as they are now.
            gone: ratingKeys the library no longer has.

        Returns:
            How many rows changed; a title that reads as before is not one.

        Raises:
            sqlite3.Error: The file could not be written. The old rows stay.
            OSError: The file could not be opened or discarded.
        """
        key = str(section_key)
        wanted = {row.rating_key: _cleaned(replace(row, section_key=key)) for row in rows}
        gone = {int(k) for k in gone}
        if key not in self.section_keys():
            return 0
        changed = 0
        try:
            with self._writing() as conn:
                if not conn.execute("SELECT 1 FROM sections WHERE section_key = ?", (key,)).fetchone():
                    return 0
                conn.executemany("UPDATE ratings SET read_at = 0 WHERE rating_key = ?", [(key,) for key in wanted])
                for rating_key in gone | wanted.keys():
                    row = None if rating_key in gone else self._with_full_tags(conn, wanted[rating_key])
                    found = conn.execute(
                        f"{_SELECT}, t.id FROM {_FROM} WHERE t.rating_key = ? AND t.section_key = ?",
                        (rating_key, key),
                    ).fetchall()
                    if row is not None and len(found) == 1 and _row(found[0][:-1]) == row:
                        continue
                    for *_, rowid in found:
                        self._delete_row(conn, rowid)
                    if row is not None:
                        self._insert(conn, row)
                    changed += 1 if row is not None or found else 0
                if changed:
                    self._bump(conn)
        except sqlite3.DatabaseError as e:
            if not _is_corrupt(e):
                raise
            self._discard(str(e))
            return 0
        return changed

    def listed_at(self, section_key: str | int) -> int | None:
        """Unix time of the last full listing of a library, or None. Never raises."""
        found = self._read("SELECT listed_at FROM sections WHERE section_key = ?", (str(section_key),))
        return found[0][0] if found else None

    def revision(self) -> int:
        """A number that goes up with every write; 0 when there is no table. Never raises."""
        found = self._read("SELECT value FROM meta WHERE key = 'revision'", ())
        return found[0][0] if found else 0

    def counts(self) -> TableCounts:
        """How many titles are held and how many have a vector. Never raises."""
        found = self._read(
            "SELECT COUNT(DISTINCT t.rating_key), "
            "COUNT(DISTINCT CASE WHEN v.text_key IS NOT NULL THEN t.rating_key END) "
            "FROM titles t LEFT JOIN vectors v ON v.text_key = t.text_key",
            (),
        )
        return TableCounts(*found[0]) if found else TableCounts(0, 0)

    def count_media(self, media: MediaType) -> int:
        """How many films, or how many shows, are held. Never raises."""
        found = self._read("SELECT COUNT(DISTINCT rating_key) FROM titles WHERE media = ?", (str(media),))
        return found[0][0] if found else 0

    def titles(self) -> list[TitleRow]:
        """Every title, one each however many libraries hold it. Never raises."""
        found: dict[tuple[MediaType, int], TitleRow] = {}
        for row in map(_row, self._read(f"{_SELECT} FROM {_FROM}", [])):
            found.setdefault((row.media, row.tmdb_id), row)
        return list(found.values())

    def genre_names(self) -> list[str]:
        """Every genre a title here has, by name. Never raises."""
        listed = self._read("SELECT DISTINCT genres FROM titles", ())
        return sorted({name for (genres,) in listed for name in (genres or "").split("\n") if name})

    def missing_texts(self, limit: int) -> list[tuple[str, str]]:
        """``(text_key, text)`` for titles with no vector, once per text, shortest first. Never raises.

        ``limit`` under 0 is no limit.
        """
        found = self._read(
            f"{_SELECT}, t.text_key FROM {_FROM} WHERE t.text_key NOT IN (SELECT text_key FROM vectors) "
            "GROUP BY t.text_key ORDER BY length(t.summary), t.text_key LIMIT ?",
            (limit,),
        )
        return [(values[-1], meaning.title_text(_row(values[:-1]))) for values in found]

    def save_vectors(self, vectors: Sequence[tuple[str, bytes]]) -> None:
        """Keep these ``(text_key, vector)`` pairs.

        Raises:
            sqlite3.Error: The file could not be written.
        """
        if not vectors:
            return
        now = int(time.time())
        with self._writing() as conn:
            conn.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?, ?)", [(k, v, now) for k, v in vectors])
            # A watched title no library holds has a vector too, and changes no search.
            keys = [key for key, _ in vectors]
            if any(
                conn.execute(f"SELECT 1 FROM titles WHERE text_key IN ({_marks(chunk)}) LIMIT 1", chunk).fetchone()
                for chunk in _chunks(keys)
            ):
                self._bump(conn)

    def vectors_for(self, keys: Sequence[str]) -> dict[str, bytes]:
        """The vectors held for these text keys. Never raises."""
        found: dict[str, bytes] = {}
        for chunk in _chunks(list(keys)):
            query = f"SELECT text_key, vector FROM vectors WHERE text_key IN ({_marks(chunk)})"
            found.update(self._read(query, chunk))
        return found

    def vector_rows(self) -> list[tuple[str, str, int, int, bytes | None]]:
        """Every title row as ``(section_key, media, tmdb_id, rating_key, vector or None)``. Never raises."""
        return self._read(
            "SELECT t.section_key, t.media, t.tmdb_id, t.rating_key, v.vector "
            "FROM titles t LEFT JOIN vectors v ON v.text_key = t.text_key ORDER BY t.id",
            (),
        )

    def tidy_vectors(self, now: float) -> None:
        """Note which vectors a title uses, and delete the ones none has used for 30 days.

        Raises:
            sqlite3.Error: The file could not be written.
        """
        if not self.path.exists():
            return
        with self._writing() as conn:
            conn.execute("UPDATE vectors SET used_at = ? WHERE text_key IN (SELECT text_key FROM titles)", (int(now),))
            deleted = conn.execute(
                "DELETE FROM vectors WHERE used_at < ? AND text_key NOT IN (SELECT text_key FROM titles)",
                (int(now) - _UNUSED_VECTOR_S,),
            ).rowcount
            if deleted:
                self._bump(conn)

    def search(
        self,
        words: str = "",
        *,
        media: MediaType | None = None,
        genres: Sequence[str] = (),
        year_from: int | None = None,
        year_to: int | None = None,
        max_minutes: int | None = None,
        limit: int = 20,
        section_keys: Collection[str] = (),
        without_genres: Sequence[str] = (),
        min_rating: float | None = None,
        critics: tuple[float | None, float | None] = (None, None),
        audience: tuple[float | None, float | None] = (None, None),
        added_since: int | None = None,
        sort: str = "",
        keep: Callable[[TitleRow], bool] | None = None,
        age_ratings: Sequence[str] = (),
        countries: Sequence[str] = (),
    ) -> list[TitleRow]:
        """Titles matching any of the words and every filter, one per TMDB title even when two libraries hold it.

        Args:
            words: Words to find in the title, summary, genres or people; the more and rarer the words a title
                matches, the higher it ranks. Empty lists by IMDb score instead.
            media: Only films or only shows.
            genres: Titles carrying any of these, whatever the case.
            year_from: Earliest year. A title with no year is left out when either year bound is given.
            year_to: Latest year.
            max_minutes: Longest length. A title with no length is left out when given.
            limit: Most titles returned.
            section_keys: Only these libraries; empty is every library.
            without_genres: Leave out titles carrying any of these.
            min_rating: Lowest IMDb score. A title with no IMDb score is left out when given.
            critics: Lowest and highest Rotten Tomatoes critics' score, 0 to 10. A title with none is left out when
                either is given.
            audience: The same for its audience score.
            age_ratings: Titles with any of these age ratings.
            countries: Titles from any of these countries, whatever the case.
            added_since: Only titles added at or after this Unix time.
            sort: A key of `SORTS`; anything else is best match.
            keep: Titles it answers False for are passed over and do not count towards ``limit``.

        Returns:
            Best match first, or in ``sort`` order. Empty when nothing matches or the table cannot be read; never
            raises.
        """
        match = match_expression(words)
        if match is None or limit <= 0:
            return []
        where, values = _conditions(
            media=media,
            section_keys=section_keys,
            genres=genres,
            without_genres=without_genres,
            year_from=year_from,
            year_to=year_to,
            max_minutes=max_minutes,
            min_rating=min_rating,
            critics=critics,
            audience=audience,
            added_since=added_since,
            age_ratings=age_ratings,
            countries=countries,
        )
        if match:
            source = _WORDS_FROM
            where.append("titles_fts MATCH ?")
            values.append(match)
            order = f"bm25(titles_fts, {_WEIGHTS}), r.imdb DESC, t.rating DESC"
        else:
            source = _FROM
            order = SORTS["highest rated"]
        order = SORTS.get(sort, order)
        query = f"{_SELECT} FROM {source} {'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY {order}"
        found: dict[tuple[MediaType, int], TitleRow] = {}
        try:
            with self._reading() as conn:
                if conn is None:
                    return []
                for values_read in conn.execute(query, values):
                    row = _row(values_read)
                    if keep is not None and not keep(row):
                        continue
                    found.setdefault((row.media, row.tmdb_id), row)
                    if len(found) >= limit:
                        break
        except (sqlite3.Error, OverflowError) as e:
            self._failed(e)
            return []
        return list(found.values())

    def passing(self, **filters: Any) -> set[int]:
        """The ratingKeys of every title that passes `search`'s filters (`_conditions`). Never raises."""
        where, values = _conditions(**filters)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        return {key for (key,) in self._read(f"SELECT t.rating_key FROM {_FROM}{clause}", values)}

    def count(self, **filters: Any) -> int:
        """How many titles pass `search`'s filters (`_conditions`), one per TMDB title. Never raises."""
        where, values = _conditions(**filters)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        found = self._read(f"SELECT COUNT(*) FROM (SELECT DISTINCT t.media, t.tmdb_id FROM {_FROM}{clause})", values)
        return found[0][0] if found else 0

    def unrated(self, older_than: float, only: Collection[int] | None = None) -> list[tuple[int, int]]:
        """``(rating_key, tmdb_id)`` of titles whose scores, or genres and countries in full, are due, never read
        first. Never raises.

        Args:
            older_than: Scores read before this Unix time are due again.
            only: Only these ratingKeys.
        """
        found = self._read(
            f"SELECT t.rating_key, t.tmdb_id FROM {_FROM} "
            "LEFT JOIN full_tags f ON f.rating_key = t.rating_key AND f.tmdb_id = t.tmdb_id "
            "WHERE r.rating_key IS NULL OR r.read_at < ? OR f.rating_key IS NULL "
            "GROUP BY t.rating_key ORDER BY r.read_at IS NOT NULL, r.read_at, t.rating_key",
            (older_than,),
        )
        if only is not None:
            wanted = {int(key) for key in only}
            found = [pair for pair in found if pair[0] in wanted]
        return found

    def save_ratings(self, rows: Sequence[tuple[int, int, TitleScores]]) -> None:
        """Keep these ``(rating_key, tmdb_id, scores)``, with the genres and countries read beside them. Search reads
        them at once, and `revision` does not move.

        Raises:
            sqlite3.Error: The file could not be written.
        """
        if not rows:
            return
        now = int(time.time())
        with self._writing() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO ratings VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(key, tmdb_id, s.imdb, s.rt_critic, s.rt_audience, s.tmdb, now) for key, tmdb_id, s in rows],
            )
            conn.executemany(
                # A read that left the title out must not wipe what an earlier one found.
                "INSERT INTO full_tags VALUES (?, ?, ?, ?) ON CONFLICT (rating_key) DO UPDATE SET "
                "tmdb_id = excluded.tmdb_id, genres = excluded.genres, countries = excluded.countries "
                "WHERE excluded.genres IS NOT NULL OR full_tags.tmdb_id != excluded.tmdb_id",
                [(key, tmdb_id, _joined(s.genres), _joined(s.countries)) for key, tmdb_id, s in rows],
            )
            for key, tmdb_id, scores in rows:
                self._store_full_tags(conn, key, tmdb_id, scores)

    def genre_counts(self, section_key: str | int) -> Counter[str]:
        """How many of one library's titles carry each genre. Never raises."""
        found = self._read("SELECT genres FROM titles WHERE section_key = ?", (str(section_key),))
        return Counter(name for (genres,) in found for name in genres.split("\n") if name)

    def facets(self, media: MediaType | None) -> Facets:
        """The values the titles can be filtered by. Never raises."""
        where, values = _conditions(media=media)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        genres: dict[str, str] = {}
        countries: dict[str, str] = {}
        ages: set[str] = set()
        years: list[int] = []
        rated: set[int] = set()
        query = f"SELECT t.genres, t.countries, t.content_rating, t.year, r.imdb, t.rating_key FROM {_FROM}{clause}"
        for row_genres, row_countries, age, year, imdb, rating_key in self._read(query, values):
            for names, held in ((row_genres, genres), (row_countries, countries)):
                for name in names.split("\n"):
                    if name:
                        held.setdefault(name.casefold(), name)
            if age:
                ages.add(age)
            if year:
                years.append(year)
            if imdb is not None:
                rated.add(rating_key)
        return Facets(
            genres=[genres[key] for key in sorted(genres)],
            age_ratings=sorted(ages),
            countries=[countries[key] for key in sorted(countries)],
            year_min=min(years, default=None),
            year_max=max(years, default=None),
            rated=len(rated),
        )

    def get(self, keys: Sequence[int]) -> list[TitleRow]:
        """The titles with these ratingKeys, in the order asked; unknown keys are left out. Never raises."""
        wanted = [int(key) for key in keys]
        if not wanted:
            return []
        found = {
            row.rating_key: row
            for some in _chunks(wanted)
            for row in map(_row, self._read(f"{_SELECT} FROM {_FROM} WHERE t.rating_key IN ({_marks(some)})", some))
        }
        return [found[key] for key in wanted if key in found]

    def by_tmdb(self, media: MediaType, tmdb_ids: Sequence[int], section_keys: Collection[str] = ()) -> list[TitleRow]:
        """The titles with these TMDB ids, in the order asked, one each; ids the libraries lack are left out."""
        return self._lookup("t.tmdb_id", [int(i) for i in tmdb_ids], media, section_keys, lambda row: row.tmdb_id)

    def by_title(self, titles: Sequence[str], section_keys: Collection[str] = ()) -> list[TitleRow]:
        """The titles named exactly like any of ``titles``, whatever their media type. Never raises."""
        wanted = [_clean(title) for title in titles]
        return self._lookup("t.title", wanted, None, section_keys, lambda row: row.title)

    def by_name(self, words: str, media: MediaType | None = None, limit: int = 20, **filters: Any) -> list[TitleRow]:
        """The titles with every one of ``words`` in their name, shortest name first. Never raises.

        ``filters`` are `search`'s, applied before ``limit``.
        """
        tokens = [token for token in _clean(words).replace("\x00", " ").split() if any(ch.isalnum() for ch in token)]
        if not tokens or limit <= 0:
            return []
        every = " AND ".join('"' + token.replace('"', '""') + '"' for token in tokens[:_MAX_WORDS])
        where, filtered = _conditions(media=media, **filters)
        clause = " AND ".join(["titles_fts MATCH ?", *where])
        query = f"{_SELECT} FROM {_WORDS_FROM} WHERE {clause} ORDER BY length(t.title), r.imdb DESC, t.rating DESC"
        found: dict[tuple[MediaType, int], TitleRow] = {}
        for row in map(_row, self._read(query, [f"title : ({every})", *filtered])):
            found.setdefault((row.media, row.tmdb_id), row)
        return list(found.values())[:limit]

    def with_phrase(self, phrase: str, *, people: bool = False) -> set[int]:
        """The ratingKeys of the titles with these words together in their name, plot, genres or people. Never raises.

        ``people`` looks only at who is in them or made them.
        """
        quoted = '"' + _clean(phrase).replace("\x00", " ").replace('"', " ") + '"'
        if not any(ch.isalnum() for ch in quoted):
            return set()
        query = f"SELECT t.rating_key FROM {_WORDS_FROM} WHERE titles_fts MATCH ?"
        return {key for (key,) in self._read(query, [f"people : {quoted}" if people else quoted])}

    def by_close_name(
        self, words: str, media: MediaType | None = None, limit: int = 3, **filters: Any
    ) -> list[TitleRow]:
        """The titles spelled almost like ``words``, closest first. Never raises. ``filters`` are `search`'s."""
        only = "" if media is None else " WHERE media = ?"
        names: dict[str, list[str]] = {}
        for (title,) in self._read(f"SELECT DISTINCT title FROM titles{only}", [] if media is None else [str(media)]):
            name = title.casefold()
            names.setdefault(name, []).append(title)
            for article in _ARTICLES:
                if name.startswith(article):
                    names.setdefault(name.removeprefix(article), []).append(title)
        close = get_close_matches(" ".join(words.casefold().split()), names, _CLOSE_NAMES, _CLOSE_SPELLING)
        spelled = [title for name in close for title in names[name]]
        return self._lookup("t.title", spelled, media, (), lambda row: row.title, **filters)[:limit]

    def _lookup(
        self, column: str, wanted: list, media: MediaType | None, section_keys, key, **filters: Any
    ) -> list[TitleRow]:
        if not wanted:
            return []
        conditions, filtered = _conditions(media=media, section_keys=section_keys, **filters)
        where = [f"{column} IN ({_marks(wanted)})", *conditions]
        found: dict[tuple, TitleRow] = {}
        query = f"{_SELECT} FROM {_FROM} WHERE {' AND '.join(where)}"
        for row in map(_row, self._read(query, [*wanted, *filtered])):
            found.setdefault((row.media, row.tmdb_id), row)
        return sorted(found.values(), key=lambda row: wanted.index(key(row)))

    def _read(self, query: str, values: Sequence) -> list[tuple]:
        try:
            with self._reading() as conn:
                return [] if conn is None else conn.execute(query, values).fetchall()
        except (sqlite3.Error, OverflowError) as e:
            self._failed(e)
            return []

    def _failed(self, error: Exception) -> None:
        logger.warning("library table: could not read {} ({})", self.path.name, error)
        if isinstance(error, sqlite3.DatabaseError) and _is_corrupt(error):
            self._discard(str(error))

    @contextmanager
    def _reading(self) -> Iterator[sqlite3.Connection | None]:
        """A connection to a table that is there and current, else None."""
        if not self.path.exists():
            yield None
            return
        with closing(sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT_S)) as conn:
            current = conn.execute("PRAGMA user_version").fetchone()[0] == _SCHEMA_VERSION
            if current and not self._upgraded:
                with self._open_lock:
                    self._upgrade(conn)
            yield conn if current else None

    @contextmanager
    def _writing(self) -> Iterator[sqlite3.Connection]:
        """One write transaction, creating the file first. Rolled back if the block raises."""
        with self._open_lock:
            conn = self._create()
        with closing(conn):
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def _create(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT_S, isolation_level=None)
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version == _SCHEMA_VERSION:
                if not self._upgraded:
                    self._upgrade(conn)
                return conn
            if version:
                conn.close()
                self._discard(f"schema version {version}")
                conn = sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT_S, isolation_level=None)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
        except BaseException:
            conn.close()
            raise
        return conn

    def _upgrade(self, conn: sqlite3.Connection) -> None:
        """Add what a version 2 file made by an earlier release lacks. The caller holds `_open_lock`.

        Its rows stay searchable. When columns are new, every library's signature is cleared so the next index lists
        it again and fills them. An older image can still read and write the upgraded file; what it lists has two
        genres a title until the next listing.
        """
        # Nearly always there is nothing to add, and a read must not wait for the write lock.
        if not self._missing_columns(conn) and conn.execute("PRAGMA table_info(full_tags)").fetchone():
            self._upgraded = True
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            missing = self._missing_columns(conn)
            for name in missing:
                conn.execute(f"ALTER TABLE titles ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
            conn.execute(_RATINGS_TABLE)
            conn.execute(_FULL_TAGS_TABLE)
            if missing:
                conn.execute("UPDATE sections SET signature = ''")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        logger.info("library table: upgraded {}; the next index fills in what is new", self.path.name)
        self._upgraded = True

    @staticmethod
    def _missing_columns(conn: sqlite3.Connection) -> list[str]:
        held = {column[1] for column in conn.execute("PRAGMA table_info(titles)")}
        return [name for name in _ADDED_COLUMNS if name not in held]

    def _replace(self, section_key: str, signature: str, rows: list[TitleRow]) -> int:
        with self._writing() as conn:
            self._delete(conn, section_key)
            for row in rows:
                self._insert(conn, self._with_full_tags(conn, _cleaned(row)))
            self._drop_old_ratings(conn)
            conn.execute("INSERT OR REPLACE INTO sections VALUES (?, ?, ?)", (section_key, signature, int(time.time())))
            self._bump(conn)
        return len(rows)

    @staticmethod
    def _insert(conn: sqlite3.Connection, row: TitleRow) -> None:
        """Add one already cleaned row and its search entry."""
        genre_keys = f"\n{row.genres.casefold()}\n"
        country_keys = f"\n{row.countries.casefold()}\n"
        text_key = meaning.text_key(meaning.title_text(row))
        stored = [getattr(row, name) for name in _COLUMNS]
        rowid = conn.execute(_INSERT, [*stored, genre_keys, country_keys, text_key]).lastrowid
        conn.execute(
            "INSERT INTO titles_fts (rowid, title, summary, genres, people) VALUES (?, ?, ?, ?, ?)",
            (rowid, row.title, row.summary, row.genres, row.people),
        )

    @staticmethod
    def _with_full_tags(conn: sqlite3.Connection, row: TitleRow) -> TitleRow:
        """A listed row with every genre and country kept for it (`_FULL_TAGS_TABLE`).

        A listing that no longer starts with the kept ones means they were edited in Plex: the listing's stand, and
        the kept ones are dropped so that they are read again.
        """
        held = conn.execute(
            "SELECT genres, countries FROM full_tags WHERE rating_key = ? AND tmdb_id = ? AND genres IS NOT NULL",
            (row.rating_key, row.tmdb_id),
        ).fetchone()
        if held is None:
            return row
        genres, countries = held
        if _same_start(genres, row.genres) and _same_start(countries, row.countries):
            return replace(row, genres=genres, countries=countries)
        conn.execute("DELETE FROM full_tags WHERE rating_key = ?", (row.rating_key,))
        return row

    def _store_full_tags(self, conn: sqlite3.Connection, rating_key: int, tmdb_id: int, read: TitleScores) -> None:
        """Give a title the genres and countries just read, whatever its older listing said. Its search entry too."""
        genres, countries = _joined(read.genres), _joined(read.countries)
        if genres is None or countries is None:
            return
        for *values, rowid in conn.execute(
            f"{_SELECT}, t.id FROM {_FROM} WHERE t.rating_key = ? AND t.tmdb_id = ?", (rating_key, tmdb_id)
        ).fetchall():
            row = _row(values)
            if (row.genres, row.countries) != (genres, countries):
                self._delete_row(conn, rowid)
                self._insert(conn, replace(row, genres=genres, countries=countries))

    @staticmethod
    def _delete_row(conn: sqlite3.Connection, rowid: int) -> None:
        conn.execute("DELETE FROM titles_fts WHERE rowid = ?", (rowid,))
        conn.execute("DELETE FROM titles WHERE id = ?", (rowid,))

    @staticmethod
    def _bump(conn: sqlite3.Connection) -> None:
        # Starts at the clock, so a file built again never repeats a number a reader has already seen.
        conn.execute(
            "INSERT INTO meta VALUES ('revision', ?) ON CONFLICT (key) DO UPDATE SET value = value + 1",
            (time.time_ns(),),
        )

    @staticmethod
    def _delete(conn: sqlite3.Connection, section_key: str) -> None:
        conn.execute(
            "DELETE FROM titles_fts WHERE rowid IN (SELECT id FROM titles WHERE section_key = ?)", (section_key,)
        )
        conn.execute("DELETE FROM titles WHERE section_key = ?", (section_key,))

    @staticmethod
    def _drop_old_ratings(conn: sqlite3.Connection) -> None:
        """Remove the scores and full tags of titles no library holds. Not in `_delete`, which a relist fills again."""
        for table in ("ratings", "full_tags"):
            conn.execute(f"DELETE FROM {table} WHERE rating_key NOT IN (SELECT rating_key FROM titles)")

    def _discard(self, why: str) -> None:
        logger.warning("library table: discarding {} so it can be rebuilt ({})", self.path.name, why)
        for suffix in ("", "-wal", "-shm"):
            self.path.with_name(self.path.name + suffix).unlink(missing_ok=True)
