"""The backup limit every door obeys, a failed copy told apart from "no database", and what a restore refuses."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command

from shortlist.server import sso_store
from shortlist.server.db.models import Event, Job
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services import backup as backup_mod
from shortlist.server.services import job_catalog, jobs
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore
from tests.log_support import captured_messages
from tests.migration_helpers import alembic_config, upgrade_to

OLD_FILES = 14


def _install(config_dir: Path, *, keep: int | None) -> None:
    run_migrations(config_dir)
    if keep is not None:
        _set_keep(config_dir, keep)
    backups = config_dir / backup_mod.BACKUP_SUBDIR
    backups.mkdir(exist_ok=True)
    for i in range(OLD_FILES):
        old = backups / f"shortlist_202609{i + 1:02d}_000000.db"
        old.write_bytes(b"x")
        os.utime(old, (1_000_000 + i, 1_000_000 + i))


def _set_keep(config_dir: Path, keep: int) -> None:
    engine = make_engine(config_dir)
    with make_session_factory(engine)() as session:
        SettingsStore(session).set("backup.max_keep", keep)
    engine.dispose()


def _count(config_dir: Path) -> int:
    return len(list((config_dir / backup_mod.BACKUP_SUBDIR).glob("shortlist_*.db")))


def _manual(config_dir: Path) -> None:
    backup_mod.take_backup(config_dir, label="manual")


def _job_with_an_empty_payload(config_dir: Path) -> None:
    jobs._HANDLERS["backup.take"](SimpleNamespace(config_dir=config_dir), {})


def _pre_migration(config_dir: Path) -> None:
    # A stamp behind head is what makes a migration pending.
    with closing(sqlite3.connect(config_dir / "shortlist.db")) as con:
        previous = con.execute("SELECT version_num FROM alembic_version").fetchone()[0]
    command.downgrade(alembic_config(config_dir), "-1")
    run_migrations(config_dir)
    with closing(sqlite3.connect(config_dir / "shortlist.db")) as con:
        assert con.execute("SELECT version_num FROM alembic_version").fetchone()[0] == previous


def _pre_restore(config_dir: Path) -> None:
    chosen = config_dir / backup_mod.BACKUP_SUBDIR / f"shortlist_202609{OLD_FILES:02d}_000000.db"
    chosen.write_bytes((config_dir / "shortlist.db").read_bytes())
    assert backup_mod.restore_backup(config_dir, chosen.name) is True


DOORS = [_manual, _job_with_an_empty_payload, _pre_migration, _pre_restore]


def _stamped_copy(config_dir: Path, name: str, revision: str, *, days_old: float) -> Path:
    """A pre-upgrade copy of a database at `revision`, taken `days_old` days ago."""
    path = config_dir / backup_mod.BACKUP_SUBDIR / f"shortlist_{name}_pre-migration.db"
    with closing(sqlite3.connect(path)) as con:
        con.execute("CREATE TABLE alembic_version (version_num VARCHAR(32))")
        con.execute("INSERT INTO alembic_version VALUES (?)", (revision,))
        con.commit()
    taken = time.time() - days_old * 86_400
    os.utime(path, (taken, taken))
    return path


class TestTheCopyFromBeforeTheLatestUpgradeIsKept:
    @pytest.mark.parametrize("keep", [1, 2])
    def test_a_later_backup_leaves_it_whatever_the_limit(self, tmp_path: Path, keep: int):
        _install(tmp_path, keep=keep)
        before = _stamped_copy(tmp_path, "20261201_000000", "0130", days_old=6)

        _manual(tmp_path)
        newest = backup_mod.take_backup(tmp_path, label="scheduled")

        assert before.exists() and newest is not None and newest.exists()

    def test_a_retried_upgrade_keeps_only_the_first_of_its_copies_beyond_the_limit(self, tmp_path: Path):
        _install(tmp_path, keep=1)
        first = _stamped_copy(tmp_path, "20261201_000000", "0130", days_old=3)
        retry = _stamped_copy(tmp_path, "20261202_000000", "0130", days_old=2)

        _manual(tmp_path)

        assert first.exists()
        assert not retry.exists()

    def test_only_the_latest_upgrade_is_protected(self, tmp_path: Path):
        _install(tmp_path, keep=1)
        earlier = _stamped_copy(tmp_path, "20261201_000000", "0129", days_old=3)
        latest = _stamped_copy(tmp_path, "20261202_000000", "0130", days_old=2)

        _manual(tmp_path)

        assert latest.exists()
        assert not earlier.exists()

    def test_after_seven_days_it_rotates_like_any_other(self, tmp_path: Path):
        _install(tmp_path, keep=1)
        before = _stamped_copy(tmp_path, "20261201_000000", "0130", days_old=8)

        _manual(tmp_path)

        assert not before.exists()

    def test_an_upgrade_with_a_limit_of_one_keeps_it(self, tmp_path: Path):
        config_dir = tmp_path / "older"  # `tmp_path` itself may already hold a database at head
        config_dir.mkdir()
        upgrade_to(alembic_config(config_dir), "0130")
        _set_keep(config_dir, 1)

        run_migrations(config_dir)
        _manual(config_dir)

        assert len(list((config_dir / backup_mod.BACKUP_SUBDIR).glob("*_pre-migration.db"))) == 1


class TestEveryBackupKeepsTheOwnersNumber:
    @pytest.mark.parametrize("door", DOORS)
    def test_a_limit_above_ten_deletes_nothing_below_it(self, tmp_path: Path, door):
        _install(tmp_path, keep=30)

        door(tmp_path)

        assert _count(tmp_path) == OLD_FILES + 1

    @pytest.mark.parametrize("door", DOORS)
    def test_a_limit_below_ten_is_applied(self, tmp_path: Path, door):
        _install(tmp_path, keep=5)

        door(tmp_path)

        assert _count(tmp_path) == 5

    def test_with_nothing_saved_ten_are_kept(self, tmp_path: Path):
        _install(tmp_path, keep=None)

        _manual(tmp_path)

        assert _count(tmp_path) == backup_mod.DEFAULT_MAX_BACKUPS

    @pytest.mark.parametrize("stored", [500, 0, True, "30"])
    def test_a_stored_limit_that_is_ignored_is_logged(self, tmp_path: Path, stored):
        _install(tmp_path, keep=stored)
        with captured_messages() as warnings:
            _manual(tmp_path)

        assert _count(tmp_path) == backup_mod.DEFAULT_MAX_BACKUPS
        assert [line for line in warnings if "backup.max_keep" in line and repr(stored) in line]

    def test_a_limit_that_cannot_be_read_deletes_nothing(self, tmp_path: Path):
        _install(tmp_path, keep=5)
        with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con, con:
            con.execute("UPDATE settings SET value = 'not json' WHERE key = 'backup.max_keep'")

        _manual(tmp_path)

        assert _count(tmp_path) == OLD_FILES + 1


class TestALabelCannotLeaveTheBackupsFolder:
    @pytest.mark.parametrize("label", ["../../../x", "/etc/x", "x" * 400, "", "   ", "..\\..\\x"])
    def test_the_copy_stays_inside_it(self, tmp_path: Path, label: str):
        config_dir = tmp_path / "outer" / "config"
        config_dir.mkdir(parents=True)
        with closing(sqlite3.connect(config_dir / "shortlist.db")) as con, con:
            con.execute("CREATE TABLE t (v TEXT)")
        before = set(tmp_path.rglob("*"))

        made = backup_mod.take_backup(config_dir, label=label)

        backups = config_dir / backup_mod.BACKUP_SUBDIR
        assert made is not None
        assert made.parent == backups
        assert set(tmp_path.rglob("*")) - before == {backups, made}


def _broken_database(config_dir: Path) -> None:
    (config_dir / "shortlist.db").write_bytes(b"this is not sqlite" * 100)


class TestAFailedCopyIsNotAnEmptyInstall:
    def test_write_backup_raises_with_the_cause(self, tmp_path: Path):
        _broken_database(tmp_path)

        with pytest.raises(backup_mod.BackupFailed) as failed:
            backup_mod.write_backup(tmp_path)

        assert isinstance(failed.value.__cause__, sqlite3.DatabaseError)
        assert backup_mod.take_backup(tmp_path) is None

    def test_no_database_is_not_a_failure(self, tmp_path: Path):
        assert backup_mod.write_backup(tmp_path / "never_booted") is None

    def test_the_job_is_retried_and_then_fails(self, tmp_path: Path, app_sessions):
        _broken_database(tmp_path)
        state = SimpleNamespace(sessions=app_sessions, run_service=None, config_dir=tmp_path)
        retried = jobs.enqueue(app_sessions, "backup.take", max_attempts=2)
        asyncio.run(jobs.run_pending(state))
        with app_sessions() as session:
            assert session.get(Job, retried).status == "queued"

        doomed = jobs.enqueue(app_sessions, "backup.take", max_attempts=1)
        asyncio.run(jobs.run_pending(state))

        with app_sessions() as session:
            assert session.get(Job, doomed).status == "failed"
            assert "could not write the backup" in session.get(Job, doomed).error
            assert session.query(Event).filter_by(scope="job.failed").count() == 1

    def test_a_later_good_backup_clears_the_failure(self):
        assert next(k for k in job_catalog.CATALOG if k.kind == "backup.take").later_success_clears_failure


class TestListingSurvivesAVanishingFile:
    def test_a_file_rotated_away_mid_listing_is_left_out(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        backups = tmp_path / backup_mod.BACKUP_SUBDIR
        backups.mkdir()
        for name in ("shortlist_20260901_000000.db", "shortlist_20260902_000000.db"):
            (backups / name).write_bytes(b"x")
        real_stat = Path.stat

        def stat(self: Path, **kwargs):
            if self.name == "shortlist_20260901_000000.db":
                raise FileNotFoundError(self)
            return real_stat(self, **kwargs)

        monkeypatch.setattr(Path, "stat", stat)

        assert [b["name"] for b in backup_mod.list_backups(tmp_path)] == ["shortlist_20260902_000000.db"]


class TestARestoreOfABackupFromANewerVersion:
    @pytest.mark.parametrize("revision", ["9999", "0012"], ids=["a_newer_one", "a_never_released_one"])
    def test_it_is_refused_and_the_database_is_left_alone(self, tmp_path: Path, revision: str):
        """No migration here starts from either stamp, so the next boot would refuse the restored database."""
        run_migrations(tmp_path)
        newer = backup_mod.take_backup(tmp_path, label="newer")
        with closing(sqlite3.connect(newer)) as con, con:
            con.execute("UPDATE alembic_version SET version_num = ?", (revision,))
        live = (tmp_path / "shortlist.db").read_bytes()
        # Queued by the newer version before the owner went back to this one, so nothing refused it then.
        queued = {"backup": newer.name, "requested_at": datetime.now(UTC).isoformat()}
        (tmp_path / backup_mod.RESTORE_PENDING).write_text(json.dumps(queued))

        outcome = backup_mod.apply_pending_restore(tmp_path)

        assert outcome == {"backup": newer.name, "status": "failed"}
        assert (tmp_path / "shortlist.db").read_bytes() == live
        assert not (tmp_path / backup_mod.RESTORE_STAGING).exists()

    def test_asking_for_it_is_refused_and_nothing_is_queued(self, tmp_path: Path):
        run_migrations(tmp_path)
        newer = backup_mod.take_backup(tmp_path, label="newer")
        with closing(sqlite3.connect(newer)) as con, con:
            con.execute("UPDATE alembic_version SET version_num = '9999'")
        files = sorted(os.listdir(tmp_path / "backups"))

        with pytest.raises(backup_mod.BackupFromNewerVersion):
            backup_mod.request_restore(tmp_path, newer.name)

        assert backup_mod.pending_restore(tmp_path) is None
        assert sorted(os.listdir(tmp_path / "backups")) == files

    @pytest.mark.real_migrations
    def test_an_older_backup_still_restores(self, tmp_path: Path):
        upgrade_to(alembic_config(tmp_path), "0001")
        older = backup_mod.take_backup(tmp_path, label="older")

        assert backup_mod.restore_backup(tmp_path, older.name) is True


class TestARestoreDropsTheSingleSignOnConnection:
    def test_the_connection_the_app_saved_is_gone(self, tmp_path: Path):
        """Written through `sso_store`, so a renamed key cannot leave the restore deleting nothing."""
        run_migrations(tmp_path)
        engine = make_engine(tmp_path)
        sessions = make_session_factory(engine)
        with sessions() as session:
            store = SettingsStore(session, SecretBox(tmp_path))
            sso_store.connect(store, owner=1, issuer="https://sso.example", subject="s", name="Sam")
            session.commit()
        engine.dispose()
        chosen = backup_mod.take_backup(tmp_path, label="chosen")

        assert backup_mod.restore_backup(tmp_path, chosen.name) is True

        with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
            assert con.execute("SELECT count(*) FROM settings WHERE key LIKE 'sso.conn%'").fetchone()[0] == 0
