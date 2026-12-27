"""Engine/session factory and migration bootstrap for the SQLite DB at /config/shortlist.db."""

from __future__ import annotations

import functools
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config as AlembicConfig
from loguru import logger
from sqlalchemy import ColumnElement, create_engine, event, func
from sqlalchemy.orm import Session, sessionmaker

ALEMBIC_DIR = Path(__file__).parent / "alembic"

PRE_MIGRATION_LABEL = "pre-migration"
#: `take_backup`'s `max_keep` for the pre-migration copy: nothing is rotated out until the upgrade has
#: succeeded, or a boot that fails for ever would replace every earlier backup with copies of itself.
_KEEP_ALL = sys.maxsize


class MigrationBackupError(RuntimeError):
    """A migration is pending and the backup that must come before it could not be written."""


class UnknownRevisionError(RuntimeError):
    """The database is stamped at a revision this image does not have, so nothing here can upgrade it."""


def db_url(config_dir: Path) -> str:
    return f"sqlite:///{config_dir / 'shortlist.db'}"


def _fold(value: str | None) -> str | None:
    """Python's lowercase, for SQL: SQLite's own `lower()` folds ASCII only, so "Élite" would not match "élite"."""
    return None if value is None else str(value).lower()


def title_contains(column: Any, needle: str) -> ColumnElement[bool]:
    """Case-insensitive "column contains needle", with a typed `%` or `_` matching only itself."""
    return func.py_lower(column).contains(needle.lower(), autoescape=True)


def install_connection_pragmas(dbapi_conn) -> None:
    """Set up one new SQLite connection the way the app wants it: `py_lower`, WAL, foreign keys, a busy timeout."""
    dbapi_conn.create_function("py_lower", 1, _fold, deterministic=True)
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    # A run's parallel candidate fetches write cache rows concurrently; WAL allows one writer at
    # a time, so without a busy timeout a second writer would fail with "database is locked".
    # 5s lets it wait out the brief write lock instead.
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def make_engine(config_dir: Path):
    # As many as there are threads to serve requests (40) and to do the app's own work. With SQLAlchemy's 15, a page of
    # slow reads took them all, and the next route to open a session on the event loop stopped every request.
    # hide_parameters: a failed write would otherwise log its values, which are people's names and titles.
    engine = create_engine(
        db_url(config_dir), connect_args={"check_same_thread": False}, max_overflow=60, hide_parameters=True
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _record):
        install_connection_pragmas(dbapi_conn)

    return engine


def make_session_factory(engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def read_stamp(database_uri: str) -> str | None:
    """The revision a database says it is at, or None when it has no stamp. Raw SQL: alembic's own
    current-revision read resolves the stamp against the scripts and raises on one it does not have."""
    with closing(sqlite3.connect(database_uri, uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alembic_version'").fetchone():
            return None
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    return row[0] if row else None


@functools.cache
def script_revisions(script_location: str) -> tuple[str | None, frozenset[str]]:
    """(head, every revision) of the migration scripts. Cached: reading them costs ~50 ms, and they never
    change while the process runs (a test suite boots the app ~1,400 times)."""
    from alembic.script import ScriptDirectory

    cfg = AlembicConfig()
    cfg.set_main_option("script_location", script_location)
    scripts = ScriptDirectory.from_config(cfg)
    return scripts.get_current_head(), frozenset(script.revision for script in scripts.walk_revisions())


def _sweep_batch_leftovers(config_dir: Path) -> None:
    """Drop any `_alembic_tmp_*` table a previous crashed migration left behind.

    SQLite cannot ALTER a constraint, so Alembic's `batch_alter_table` rebuilds: CREATE
    `_alembic_tmp_X`, copy, DROP, RENAME. A version of Shortlist whose migrations were not atomic
    committed the CREATE on its own, so a crash there left the temp table behind and every later boot
    died on "table _alembic_tmp_X already exists" until someone ran SQL by hand. `env.py` now rolls
    the whole revision back, but such a database still has its leftover.

    Swept before `upgrade` rather than inside any one migration so it also covers 0040, which used
    batch mode long before this. A leftover is by definition an artifact of a rebuild that did NOT
    complete — the real table is untouched — so dropping it is always safe.
    """
    db_path = config_dir / "shortlist.db"
    if not db_path.exists():
        return
    with closing(sqlite3.connect(db_path)) as conn, conn:
        leftovers = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE '_alembic_tmp_%'"
            )
        ]
        for table in leftovers:
            logger.warning("dropping {} left by an interrupted migration — retrying the rebuild", table)
            conn.execute(f'DROP TABLE "{table}"')


def _refuse_without_backup(config_dir: Path) -> MigrationBackupError:
    """Log, and return for raising, the startup error for a pending migration whose backup failed."""
    from shortlist.server.services.backup import BACKUP_SUBDIR

    message = (
        f"refusing to upgrade the database: could not write the pre-upgrade backup to "
        f"{config_dir / BACKUP_SUBDIR}, so the upgrade would run with no copy to go back to. The "
        "database was not changed. The 'backup failed' line above has the exact error; it is "
        "usually a full disk, or a config folder the user Shortlist runs as (PUID/PGID) cannot "
        "write to. Free some space or fix that folder's permissions, then restart Shortlist."
    )
    logger.error("{}", message)
    return MigrationBackupError(message)


def _refuse_unknown_revision(config_dir: Path, revision: str) -> UnknownRevisionError:
    """Log, and return for raising, the startup error for a database this image cannot upgrade."""
    from shortlist.server.services.backup import BACKUP_SUBDIR

    message = (
        f"the database is at revision {revision}, which this version of Shortlist does not have: a newer "
        "version made it. The database was not changed. Start the newer version again. To stay on this "
        f"version instead, stop the container, copy a pre-migration backup from {config_dir / BACKUP_SUBDIR} "
        "over shortlist.db, delete shortlist.db-wal and shortlist.db-shm, then start it."
    )
    logger.error("{}", message)
    return UnknownRevisionError(message)


def _thin_pre_migration_copies(config_dir: Path, revision: str | None) -> None:
    """Keep only the first and the newest pre-migration copy taken from `revision`.

    A second copy from the same revision means an earlier upgrade from it did not stick, and a failing
    one repeats at every restart. The first copy is the database from before any attempt, the newest is
    the one just taken; the copies between them only fill the disk. No other backup is touched.
    """
    from shortlist.server.services.backup import BACKUP_SUBDIR

    copies = []
    # The names start with the time the copy was taken, so name order is age order.
    for path in sorted((config_dir / BACKUP_SUBDIR).glob(f"shortlist_*_{PRE_MIGRATION_LABEL}.db")):
        try:
            # `immutable` so reading a finished backup cannot leave -wal/-shm files beside it.
            if read_stamp(f"{path.resolve().as_uri()}?mode=ro&immutable=1") == revision:
                copies.append(path)
        except sqlite3.Error as exc:
            logger.warning("could not read backup {} ({}); keeping it", path.name, exc)
    for path in copies[1:-1]:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("could not remove backup {} ({})", path.name, exc)
        else:
            logger.info("removed {}: an older and a newer copy of the same database are kept", path.name)


def run_migrations(config_dir: Path) -> None:
    """Apply Alembic migrations to head (every schema change ships one — project rule).

    Takes a pre-migration backup first, but ONLY when a migration is actually pending. Taking one on
    every boot meant ten restarts — a crash loop, or a week of `docker restart` — evicted all ten
    retained backups (`backup.py` rotation) and replaced them with ten copies of the already-broken
    state, destroying the scheduled backups exactly when they were needed. For the same reason the old
    backups rotate only after the upgrade has succeeded.

    Raises:
        UnknownRevisionError: the database is stamped at a revision these scripts do not have. Nothing
            was backed up or changed.
        MigrationBackupError: a migration is pending and its backup could not be written. Nothing
            has been migrated; the database is exactly as it was.
    """
    from shortlist.server.services.backup import rotate_backups, take_backup

    cfg = AlembicConfig()
    cfg.set_main_option("script_location", str(ALEMBIC_DIR))
    cfg.set_main_option("sqlalchemy.url", db_url(config_dir))

    db_path = config_dir / "shortlist.db"
    has_data = db_path.exists() and db_path.stat().st_size > 0
    stamp = read_stamp(db_path.resolve().as_uri()) if has_data else None
    head, known = script_revisions(cfg.get_main_option("script_location"))
    if stamp is not None and stamp not in known:
        raise _refuse_unknown_revision(config_dir, stamp)
    # An unstamped database counts as pending: `upgrade` runs the whole chain.
    pending = stamp != head
    # The backup is the only way back from a migration that goes wrong. Same rule as a restore that
    # cannot take its pre-restore copy: refuse, rather than change the schema with no way back.
    if has_data and pending:
        try:
            backup = take_backup(config_dir, label=PRE_MIGRATION_LABEL, max_keep=_KEEP_ALL)
        except OSError as exc:
            # `take_backup` answers None for a failed copy, but creating `backups/` sits outside its
            # handler, so a first upgrade into a config folder that cannot be written raises instead.
            logger.error("backup failed: {}", exc)
            raise _refuse_without_backup(config_dir) from exc
        if backup is None:
            raise _refuse_without_backup(config_dir)
        _thin_pre_migration_copies(config_dir, stamp)

    _sweep_batch_leftovers(config_dir)
    # At head, `upgrade` would apply nothing but still re-read every revision file (~50 ms).
    if pending:
        command.upgrade(cfg, "head")
    if has_data and pending:
        rotate_backups(config_dir)
    logger.info("database migrated to head at {}", config_dir / "shortlist.db")
