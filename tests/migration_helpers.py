"""Migration test helpers: build a database at a revision once per process, and copy it per test."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory

from shortlist.server.db.session import ALEMBIC_DIR, db_url
from shortlist.server.db.session import run_migrations as _migrate

_DB_AT: dict[str, bytes] = {}


def db_file(config_dir: Path) -> Path:
    return config_dir / "shortlist.db"


def database_at(revision: str) -> bytes:
    """The bytes of a database alembic built from nothing up to `revision`, built once per process."""
    if revision not in _DB_AT:
        with tempfile.TemporaryDirectory() as scratch:
            built = Path(scratch)
            if revision == "head":
                _migrate(built)
            else:
                command.upgrade(alembic_config(built), revision)
            _DB_AT[revision] = db_file(built).read_bytes()
    return _DB_AT[revision]


def upgrade_to(cfg: AlembicConfig, revision: str) -> None:
    """`command.upgrade`, but an empty config dir is handed the database alembic already built for
    `revision` instead of replaying the whole chain; an existing database is upgraded for real."""
    config_dir = db_file_dir(cfg)
    if db_file(config_dir).exists():
        # Alembic treats an ancestor of the current revision as already applied and does nothing, so a test
        # meaning to start from an old schema would silently run against the new one.
        current = _stamped_revision(config_dir)
        if current and current != revision:
            applied = {r.revision for r in ScriptDirectory.from_config(cfg).iterate_revisions(current, "base")}
            if revision in applied:
                raise AssertionError(f"the database is at {current}, already past {revision}")
        command.upgrade(cfg, revision)
    else:
        db_file(config_dir).write_bytes(database_at(revision))


def db_file_dir(cfg: AlembicConfig) -> Path:
    return Path(cfg.get_main_option("sqlalchemy.url").removeprefix("sqlite:///")).parent


def run_migrations(config_dir: Path) -> None:
    """`run_migrations` for setup: an empty config dir is handed a head database built once per process.
    Tests whose subject is the boot itself call `_migrate`."""
    if db_file(config_dir).exists():
        _migrate(config_dir)
    else:
        db_file(config_dir).write_bytes(database_at("head"))


def alembic_config(config_dir: Path) -> AlembicConfig:
    cfg = AlembicConfig()
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    cfg.set_main_option("sqlalchemy.url", db_url(config_dir))
    return cfg


def _stamped_revision(config_dir: Path) -> str | None:
    with closing(sqlite3.connect(db_file(config_dir))) as con:
        row = con.execute("SELECT version_num FROM alembic_version").fetchone()
    return row[0] if row else None


def head_revision() -> str:
    return ScriptDirectory.from_config(alembic_config(Path())).get_current_head()


def columns(config_dir: Path, table: str) -> dict[str, tuple[bool, str | None]]:
    """column -> (NOT NULL, default); empty for a table that does not exist."""
    with closing(sqlite3.connect(db_file(config_dir))) as con:
        return {row[1]: (bool(row[3]), row[4]) for row in con.execute(f"PRAGMA table_info({table})")}


def not_null(config_dir: Path, table: str) -> dict[str, bool]:
    return {name: required for name, (required, _default) in columns(config_dir, table).items()}


def indexes(config_dir: Path, table: str) -> dict[str, list[str]]:
    """index -> its columns, in order."""
    with closing(sqlite3.connect(db_file(config_dir))) as con:
        names = [row[1] for row in con.execute(f"PRAGMA index_list({table})")]
        return {name: [row[2] for row in con.execute(f"PRAGMA index_info({name})")] for name in names}


def write_setting(config_dir: Path, key: str, value) -> None:
    """Write a setting exactly as the app does — the `{"v": ...}` envelope `SettingsStore` reads
    back, and the NOT NULL `updated_at` its ORM default fills in. A bare value here would test a
    shape the product never writes — the "fake must be no easier than the real server" rule."""
    con = sqlite3.connect(db_file(config_dir))
    try:
        con.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            (key, json.dumps({"v": value}), datetime.now(UTC).isoformat(sep=" ")),
        )
        con.commit()
    finally:
        con.close()


def insert(con: sqlite3.Connection, table: str, **values) -> None:
    """INSERT satisfying every NOT NULL column the table has NOW, so a fixture doesn't pin today's schema.

    Columns not named are left NULL where allowed. A required one gets a blank of its type, and a required
    foreign key points at the parent's first row, inserting one if the parent is empty.
    """
    row = dict(values)
    parents = {fk[3]: (fk[2], fk[4]) for fk in con.execute(f"PRAGMA foreign_key_list({table})")}
    columns = con.execute(f"PRAGMA table_info({table})").fetchall()
    keys = [column for column in columns if column[5]]
    for _cid, name, type_, notnull, default, pk in columns:
        kind = type_.upper()
        # A lone INTEGER primary key is the rowid, which SQLite numbers itself.
        rowid = pk and len(keys) == 1 and kind == "INTEGER"
        if name in row or rowid or not notnull or default is not None:
            continue
        if name in parents:
            parent, key = parents[name]
            if not con.execute(f"SELECT 1 FROM {parent} LIMIT 1").fetchone():
                insert(con, parent)
            row[name] = con.execute(f"SELECT {key or 'rowid'} FROM {parent} LIMIT 1").fetchone()[0]
        elif kind.startswith(("INT", "BOOL", "FLOAT", "NUM")):
            row[name] = 0
        elif kind == "DATETIME":
            row[name] = "2026-01-02 03:04:05"
        elif kind == "JSON":
            row[name] = "{}"
        else:
            row[name] = ""
    if not row:
        con.execute(f"INSERT INTO {table} DEFAULT VALUES")
        return
    con.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


def insert_user(con: sqlite3.Connection, plex_id: int, **values) -> None:
    """A person in the `users` table as it stands. The ORM would also write columns a later migration adds."""
    insert(con, "users", plex_account_id=plex_id, username=f"u{plex_id}", slug=f"u{plex_id}", **values)
