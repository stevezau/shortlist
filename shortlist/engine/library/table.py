"""The library table: one SQLite file holding a rebuildable, searchable copy of the owner's libraries.

It is never the main database. Losing it costs one listing per library, so a file that cannot be read is thrown
away and built again. Every call opens its own connection, so any thread may search while another rebuilds: a
library is replaced in one WAL transaction, and a reader sees the old rows or the new ones, never a mix.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import astuple, dataclass, fields
from pathlib import Path

from loguru import logger

from shortlist.engine.models import MediaType

#: Raise it when the tables change: a file of another version is discarded and rebuilt.
_SCHEMA_VERSION = 1
_BUSY_TIMEOUT_S = 30.0
#: bm25 weights for the title, summary, genres and people columns.
_WEIGHTS = "5.0, 1.0, 2.0, 2.0"
_MAX_WORDS = 20
#: What `search` can order by besides best match.
SORTS = {
    "newest added": "t.added_at DESC, t.title",
    "newest release": "t.year DESC, t.rating DESC, t.title",
    "highest rated": "t.rating DESC, t.title",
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

_SCHEMA = f"""
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS sections (section_key TEXT PRIMARY KEY, signature TEXT NOT NULL);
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
    genre_keys TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS titles_section ON titles (section_key);
CREATE INDEX IF NOT EXISTS titles_rating_key ON titles (rating_key);
CREATE VIRTUAL TABLE IF NOT EXISTS titles_fts USING fts5(title, summary, genres, people, tokenize='porter unicode61');
PRAGMA user_version = {_SCHEMA_VERSION};
COMMIT;
"""


@dataclass(frozen=True)
class TitleRow:
    """One title as one library holds it.

    ``genres`` and ``people`` are newline-separated. ``minutes`` is a film's length, or a show's usual episode
    length.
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


_COLUMNS = tuple(f.name for f in fields(TitleRow))
_SELECT = "SELECT " + ", ".join(f"t.{name}" for name in _COLUMNS)


def _clean(text: str) -> str:
    """Text SQLite can take: a lone surrogate would fail to encode."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _row(values: Sequence) -> TitleRow:
    record = dict(zip(_COLUMNS, values, strict=True))
    record["media"] = MediaType(record["media"])
    return TitleRow(**record)


def _match_expression(words: str) -> str | None:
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
        logger.info("library table: removed {} libraries the server no longer has", len(gone))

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
        added_since: int | None = None,
        sort: str = "",
        keep: Callable[[TitleRow], bool] | None = None,
    ) -> list[TitleRow]:
        """Titles matching any of the words and every filter, one per TMDB title even when two libraries hold it.

        Args:
            words: Words to find in the title, summary, genres or people; the more and rarer the words a title
                matches, the higher it ranks. Empty lists by rating instead.
            media: Only films or only shows.
            genres: Titles carrying any of these, whatever the case.
            year_from: Earliest year. A title with no year is left out when either year bound is given.
            year_to: Latest year.
            max_minutes: Longest length. A title with no length is left out when given.
            limit: Most titles returned.
            section_keys: Only these libraries; empty is every library.
            without_genres: Leave out titles carrying any of these.
            min_rating: Lowest Plex rating. A title with no rating is left out when given.
            added_since: Only titles added at or after this Unix time.
            sort: A key of `SORTS`; anything else is best match.
            keep: Titles it answers False for are passed over and do not count towards ``limit``.

        Returns:
            Best match first, or in ``sort`` order. Empty when nothing matches or the table cannot be read; never
            raises.
        """
        match = _match_expression(words)
        if match is None or limit <= 0:
            return []
        where: list[str] = []
        values: list[object] = []
        if match:
            source = "titles_fts JOIN titles t ON t.id = titles_fts.rowid"
            where.append("titles_fts MATCH ?")
            values.append(match)
            order = f"bm25(titles_fts, {_WEIGHTS}), t.rating DESC"
        else:
            source = "titles t"
            order = "t.rating DESC, t.title"
        if media is not None:
            where.append("t.media = ?")
            values.append(str(media))
        if section_keys:
            where.append(f"t.section_key IN ({', '.join('?' * len(section_keys))})")
            values += [str(key) for key in section_keys]
        if wanted := [_clean(genre).casefold() for genre in genres]:
            where.append("(" + " OR ".join(["instr(t.genre_keys, ?) > 0"] * len(wanted)) + ")")
            values += [f"\n{genre}\n" for genre in wanted]
        for genre in without_genres:
            where.append("instr(t.genre_keys, ?) = 0")
            values.append(f"\n{_clean(genre).casefold()}\n")
        order = SORTS.get(sort, order)
        for clause, bound in (
            ("t.year >= ?", year_from),
            ("t.year <= ?", year_to),
            ("t.minutes <= ?", max_minutes),
            ("t.rating >= ?", min_rating),
            ("t.added_at >= ?", added_since),
        ):
            if bound is not None:
                where.append(clause)
                values.append(bound)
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

    def get(self, keys: Sequence[int]) -> list[TitleRow]:
        """The titles with these ratingKeys, in the order asked; unknown keys are left out. Never raises."""
        wanted = [int(key) for key in keys]
        if not wanted:
            return []
        marks = ", ".join("?" * len(wanted))
        found = {
            row.rating_key: row
            for row in map(_row, self._read(f"{_SELECT} FROM titles t WHERE t.rating_key IN ({marks})", wanted))
        }
        return [found[key] for key in wanted if key in found]

    def by_tmdb(self, media: MediaType, tmdb_ids: Sequence[int], section_keys: Collection[str] = ()) -> list[TitleRow]:
        """The titles with these TMDB ids, in the order asked, one each; ids the libraries lack are left out."""
        return self._lookup("t.tmdb_id", [int(i) for i in tmdb_ids], media, section_keys, lambda row: row.tmdb_id)

    def by_title(self, titles: Sequence[str], section_keys: Collection[str] = ()) -> list[TitleRow]:
        """The titles named exactly like any of ``titles``, whatever their media type. Never raises."""
        wanted = [_clean(title) for title in titles]
        return self._lookup("t.title", wanted, None, section_keys, lambda row: row.title)

    def _lookup(self, column: str, wanted: list, media: MediaType | None, section_keys, key) -> list[TitleRow]:
        if not wanted:
            return []
        where = [f"{column} IN ({', '.join('?' * len(wanted))})"]
        values: list[object] = list(wanted)
        if media is not None:
            where.append("t.media = ?")
            values.append(str(media))
        if section_keys:
            where.append(f"t.section_key IN ({', '.join('?' * len(section_keys))})")
            values += [str(k) for k in section_keys]
        found: dict[tuple, TitleRow] = {}
        for row in map(_row, self._read(f"{_SELECT} FROM titles t WHERE {' AND '.join(where)}", values)):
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

    def _replace(self, section_key: str, signature: str, rows: list[TitleRow]) -> int:
        insert = (
            f"INSERT INTO titles ({', '.join(_COLUMNS)}, genre_keys) VALUES ({', '.join('?' * (len(_COLUMNS) + 1))})"
        )
        with self._writing() as conn:
            self._delete(conn, section_key)
            for row in rows:
                values = [_clean(value) if isinstance(value, str) else value for value in astuple(row)]
                genre_keys = f"\n{_clean(row.genres).casefold()}\n"
                rowid = conn.execute(insert, [*values, genre_keys]).lastrowid
                conn.execute(
                    "INSERT INTO titles_fts (rowid, title, summary, genres, people) VALUES (?, ?, ?, ?, ?)",
                    (rowid, *(_clean(t) for t in (row.title, row.summary, row.genres, row.people))),
                )
            conn.execute("INSERT OR REPLACE INTO sections VALUES (?, ?)", (section_key, signature))
        return len(rows)

    @staticmethod
    def _delete(conn: sqlite3.Connection, section_key: str) -> None:
        conn.execute(
            "DELETE FROM titles_fts WHERE rowid IN (SELECT id FROM titles WHERE section_key = ?)", (section_key,)
        )
        conn.execute("DELETE FROM titles WHERE section_key = ?", (section_key,))

    def _discard(self, why: str) -> None:
        logger.warning("library table: discarding {} so it can be rebuilt ({})", self.path.name, why)
        for suffix in ("", "-wal", "-shm"):
            self.path.with_name(self.path.name + suffix).unlink(missing_ok=True)
