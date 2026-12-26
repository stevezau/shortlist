"""Every migration must survive a container that stops partway through it.

`env.py` runs each revision in one transaction with its version stamp, so an interrupted one leaves
nothing behind and the next boot applies it whole. Databases written by versions that did not do that
can still hold a committed schema change with no stamp, so every revision must also survive being
applied to a database that already has its changes.

This is not a tidiness rule. A revision that cannot be re-run bricks the container permanently —
it fails on every boot, and there is no state to roll back to.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.script import ScriptDirectory

from shortlist.server.db import session as db_session
from tests.db_helpers import disposing_engine
from tests.migration_helpers import alembic_config, database_at


def _revisions() -> list[tuple[str, str | None]]:
    """Every (revision, parent) in the migration tree, oldest first — read from the scripts.

    Enumerated rather than hard-coded so a new migration is covered the moment it is added: the
    revision that bricks a container will otherwise be the one nobody remembered to list here.
    """
    script = ScriptDirectory.from_config(alembic_config(Path()))
    return [(rev.revision, rev.down_revision) for rev in reversed(list(script.walk_revisions()))]


REVISIONS = _revisions()


def _version(engine) -> str:
    with engine.connect() as conn:
        return conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()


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


def _rows(engine) -> dict[str, list[tuple]]:
    """Every row of every table, so a backfill a re-run skipped shows up."""
    with engine.connect() as conn:
        tables = sa.inspect(conn).get_table_names()
        return {t: sorted(map(tuple, conn.exec_driver_sql(f'SELECT * FROM "{t}"').all()), key=repr) for t in tables}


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
    cfg = alembic_config(tmp_path)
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


@contextmanager
def _crashing_at(wanted: Callable[[str], bool]) -> Iterator[None]:
    """Raise instead of running the first statement, on any engine, that `wanted` picks."""

    def _stop(conn, cursor, statement, parameters, context, executemany):
        if wanted(statement.lstrip()):
            raise _Crash(statement)

    sa.event.listen(sa.engine.Engine, "before_cursor_execute", _stop)
    try:
        yield
    finally:
        sa.event.remove(sa.engine.Engine, "before_cursor_execute", _stop)


def _is_stamp(statement: str) -> bool:
    """The version stamp is each revision's last write."""
    return statement.startswith(("INSERT INTO alembic_version", "UPDATE alembic_version"))


def _stamp(engine) -> str | None:
    with engine.connect() as conn:
        if not sa.inspect(conn).has_table("alembic_version"):
            return None
        return conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()


@pytest.mark.real_migrations
def test_an_interrupted_revision_leaves_nothing_behind(tmp_path: Path):
    """Stop each revision just before its stamp, when every schema and data write has run."""
    cfg = alembic_config(tmp_path)
    with disposing_engine(db_session.make_engine(tmp_path)) as engine:
        for revision, parent in REVISIONS:
            schema = _schema(engine)

            with _crashing_at(_is_stamp), pytest.raises(_Crash):
                command.upgrade(cfg, revision)

            assert _stamp(engine) == parent
            assert _schema(engine) == schema, f"an interrupted {revision} left part of itself behind"
            command.upgrade(cfg, revision)


@pytest.mark.real_migrations
@pytest.mark.parametrize(
    ("revision", "parent", "seed", "query", "expected"),
    [
        (
            "0042",
            "0041",
            # 0001 has since gained the column, so take it away to get the table 0042 was written for.
            ("ALTER TABLE collections DROP COLUMN placement_friends", "UPDATE collections SET placement = 'library'"),
            "SELECT placement_friends FROM collections",
            "library",
        ),
        (
            "0113",
            "0112",
            ("UPDATE collections SET req_sonarr_monitor = 'firstSeason'",),
            "SELECT req_season_count FROM collections",
            1,
        ),
    ],
)
def test_an_interrupted_backfill_still_runs_on_the_next_boot(
    tmp_path: Path, revision: str, parent: str, seed: tuple[str, ...], query: str, expected: object
):
    (tmp_path / "shortlist.db").write_bytes(database_at(parent))
    cfg = alembic_config(tmp_path)
    with disposing_engine(db_session.make_engine(tmp_path)) as engine:
        with engine.begin() as conn:
            for statement in seed:
                conn.execute(sa.text(statement))
        with _crashing_at(_is_stamp), pytest.raises(_Crash):
            command.upgrade(cfg, revision)

        command.upgrade(cfg, revision)

        with engine.connect() as conn:
            assert conn.execute(sa.text(query)).scalar() == expected


@pytest.mark.real_migrations
def test_a_crash_before_any_statement_of_the_newest_revision_recovers(tmp_path: Path):
    """Stops the newest revision before each of its writes in turn, boots again, and compares the schema and
    rows with a clean upgrade of the same database. Only the newest, to bound the cost: every revision is the
    newest when it is added.
    """
    head, parent = REVISIONS[-1]
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "shortlist.db").write_bytes(database_at(parent))
    db_session.run_migrations(clean)
    with disposing_engine(db_session.make_engine(clean)) as engine:
        expected, expected_rows = _schema(engine), _rows(engine)

    crash_at = 0
    while True:
        config_dir = tmp_path / f"crash-{crash_at}"
        config_dir.mkdir()
        (config_dir / "shortlist.db").write_bytes(database_at(parent))
        writes = 0

        def _is_nth_write(statement: str, stop_at=crash_at) -> bool:
            nonlocal writes
            if statement.upper().startswith(("SELECT", "PRAGMA")):
                return False
            writes += 1
            return writes > stop_at

        try:
            with _crashing_at(_is_nth_write):
                db_session.run_migrations(config_dir)
        except _Crash:
            pass
        else:
            break  # every write ran: there is no later point to crash at

        db_session.run_migrations(config_dir)  # the next boot, must not raise

        with disposing_engine(db_session.make_engine(config_dir)) as engine:
            assert _version(engine) == head
            assert _schema(engine) == expected, f"crash before write {crash_at} of {head} left the schema short"
            assert _rows(engine) == expected_rows, f"crash before write {crash_at} of {head} lost a backfill"
        crash_at += 1

    assert crash_at, "no write statement was intercepted"


@pytest.mark.real_migrations
def test_a_crash_before_the_default_seed_still_seeds_it(tmp_path: Path):
    """A crash mid-initial that created the tables but lost the default-row seed: the re-run must seed
    it (the initial migration's seed is guarded by 'collections is empty', not by the version stamp)."""
    head = REVISIONS[-1][0]
    command.upgrade(alembic_config(tmp_path), "0001")  # what a crash there leaves: that revision's own tables
    with disposing_engine(db_session.make_engine(tmp_path)) as engine:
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
    command.upgrade(alembic_config(tmp_path), parent)

    db_session.run_migrations(tmp_path)

    with disposing_engine(db_session.make_engine(tmp_path)) as engine:
        assert _version(engine) == head
