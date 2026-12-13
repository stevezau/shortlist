"""Migration test helpers: build a database at a revision once per process, and copy it per test."""

from __future__ import annotations

import tempfile
from pathlib import Path

from alembic import command
from alembic.config import Config as AlembicConfig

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
