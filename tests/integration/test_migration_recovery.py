"""Every migration must be re-runnable after a crash.

SQLite auto-commits DDL. A migration interrupted after its statements ran but before Alembic bumped
`alembic_version` (the container is killed, two deployers race — as happened live on a large production server) leaves
the schema change committed and the version stamp behind it. Alembic re-runs that revision on the
next boot, so every revision has to survive being applied to a database that already has its
changes: a re-run must FINISH the job, not fail on "table already exists" / "duplicate column".

This is not a tidiness rule. A revision that cannot be re-run bricks the container permanently —
it fails on every boot, and there is no state to roll back to.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config as AlembicConfig
from alembic.script import ScriptDirectory

from shortlist.server.db import session as db_session
from tests.db_helpers import disposing_engine
from tests.migration_helpers import database_at

pytestmark = pytest.mark.integration


def _revisions() -> list[tuple[str, str | None]]:
    """Every (revision, parent) in the migration tree, oldest first — read from the scripts.

    Enumerated rather than hard-coded so a new migration is covered the moment it is added: the
    revision that bricks a container will otherwise be the one nobody remembered to list here.
    """
    cfg = AlembicConfig()
    cfg.set_main_option("script_location", str(db_session.ALEMBIC_DIR))
    script = ScriptDirectory.from_config(cfg)
    return [(rev.revision, rev.down_revision) for rev in reversed(list(script.walk_revisions()))]


REVISIONS = _revisions()


def _version(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()


def _config(config_dir: Path) -> AlembicConfig:
    cfg = AlembicConfig()
    cfg.set_main_option("script_location", str(db_session.ALEMBIC_DIR))
    cfg.set_main_option("sqlalchemy.url", db_session.db_url(config_dir))
    return cfg


def _schema(engine) -> set[tuple[str, str, str]]:
    """Every table, index and column: (kind, name, column)."""
    with engine.connect() as conn:
        objects = conn.execute(sa.text("SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")).all()
        schema = {(kind, name, "") for kind, name in objects}
        for kind, name in objects:
            if kind == "table":
                rows = conn.exec_driver_sql(f'PRAGMA table_info("{name}")').all()
                schema |= {("column", name, row[1]) for row in rows}
    return schema


def _rewind(engine, parent: str | None) -> None:
    with engine.begin() as conn:
        if parent is None:
            # A crash inside the FIRST migration: the version table exists but was never stamped.
            conn.execute(sa.text("DELETE FROM alembic_version"))
        else:
            conn.execute(sa.text("UPDATE alembic_version SET version_num = :v"), {"v": parent})


def _seeded_rows(engine) -> list[str]:
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(sa.text("SELECT slug FROM collections")).fetchall()]


@pytest.mark.real_migrations
def test_every_revision_is_re_runnable_after_a_crash(tmp_path: Path):
    """Walk the revisions in order; at each, rewind the stamp to the parent and apply it again.

    That is the state a crash after a revision's last statement leaves behind, on that revision's own
    schema: its DDL committed, its version stamp never written.
    """
    cfg = _config(tmp_path)
    with disposing_engine(db_session.make_engine(tmp_path)) as engine:
        for revision, parent in REVISIONS:
            command.upgrade(cfg, revision)
            schema = _schema(engine)
            _rewind(engine, parent)

            command.upgrade(cfg, revision)  # must not raise

            assert _version(engine) == revision
            assert _schema(engine) == schema, f"re-running {revision} changed the schema"
            # A re-run finishes the job, it does not redo it: re-seeding would give the owner two
            # "Picked for You" rows.
            assert _seeded_rows(engine) == ["picked"], f"re-running {revision} changed the default row"


class _Crash(Exception):
    pass


@pytest.mark.real_migrations
def test_a_crash_before_any_statement_of_the_newest_revision_recovers(tmp_path: Path):
    """SQLite commits DDL statement by statement, so a crash can land between any two of them.

    Stops the newest revision before each of its writes in turn, boots again, and compares the schema
    with a clean upgrade: an index created only inside an `if the table is missing` branch is lost for
    good otherwise. Only the newest revision, because every revision is the newest when it is added and
    is frozen afterwards.
    """
    head, parent = REVISIONS[-1]
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "shortlist.db").write_bytes(database_at("head"))
    with disposing_engine(db_session.make_engine(clean)) as engine:
        expected = _schema(engine)

    crash_at = 0
    while True:
        config_dir = tmp_path / f"crash-{crash_at}"
        config_dir.mkdir()
        (config_dir / "shortlist.db").write_bytes(database_at(parent))
        writes = 0

        def _stop(conn, cursor, statement, parameters, context, executemany, stop_at=crash_at):
            nonlocal writes
            if statement.lstrip().upper().startswith(("SELECT", "PRAGMA")):
                return
            if writes == stop_at:
                raise _Crash(statement)
            writes += 1

        sa.event.listen(sa.engine.Engine, "before_cursor_execute", _stop)
        try:
            db_session.run_migrations(config_dir)
        except _Crash:
            pass
        else:
            break  # every write ran: there is no later point to crash at
        finally:
            sa.event.remove(sa.engine.Engine, "before_cursor_execute", _stop)

        db_session.run_migrations(config_dir)  # the next boot, must not raise

        with disposing_engine(db_session.make_engine(config_dir)) as engine:
            assert _version(engine) == head
            assert _schema(engine) == expected, f"crash before write {crash_at} of {head} left the schema short"
        crash_at += 1

    assert crash_at, "no write statement was intercepted"


def test_a_crash_before_the_default_seed_still_seeds_it(tmp_path: Path):
    """A crash mid-initial that created the tables but lost the default-row seed: the re-run must seed
    it (the initial migration's seed is guarded by 'collections is empty', not by the version stamp)."""
    db_session.run_migrations(tmp_path)
    with disposing_engine(db_session.make_engine(tmp_path)) as engine:
        head = _version(engine)
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM collections"))  # seed lost
            conn.execute(sa.text("DELETE FROM alembic_version"))  # stamp never written (crash before it)

        db_session.run_migrations(tmp_path)

        with engine.connect() as conn:
            assert _version(engine) == head  # the real head, not a literal a new migration invalidates
            assert [r[0] for r in conn.execute(sa.text("SELECT slug FROM collections")).fetchall()] == ["picked"]


def test_a_boot_at_head_does_not_run_the_upgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`alembic upgrade` re-reads every revision file even when there is nothing to apply — 58 ms a
    boot, paid by every test that boots the app. A DB already at head skips it."""
    db_session.run_migrations(tmp_path)
    with disposing_engine(db_session.make_engine(tmp_path)) as engine:
        head = _version(engine)
        upgrades: list[str] = []
        monkeypatch.setattr(db_session.command, "upgrade", lambda cfg, rev: upgrades.append(rev))

        db_session.run_migrations(tmp_path)

        assert upgrades == []
        assert _version(engine) == head


@pytest.mark.real_migrations
def test_a_boot_behind_head_still_upgrades(tmp_path: Path):
    """The skip must not swallow a real upgrade: a DB one revision behind reaches head."""
    head, parent = REVISIONS[-1]
    command.upgrade(_config(tmp_path), parent)

    db_session.run_migrations(tmp_path)

    with disposing_engine(db_session.make_engine(tmp_path)) as engine:
        assert _version(engine) == head
