"""A restore queued through the API is applied by the next boot, to the database on disk."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from shortlist.server.auth import SESSION_COOKIE
from shortlist.server.db.models import Setting
from shortlist.server.main import create_app
from shortlist.server.settings_store import SettingsStore
from tests.integration.conftest import OWNER_ID, link_server


class TestARestoreIsAppliedByTheRestartItAsksFor:
    """The endpoint used to promise "Restart the container to pick up the restored database".

    It used to copy the backup over `shortlist.db` and unlink the WAL while the running app still held
    pooled connections to both. Those connections kept writing to the deleted WAL, and closing them on
    the way out checkpointed it straight back over the restored file: the restart the owner was told to
    do UNDID the restore (measured: every row written since the backup came back), and on a database that
    had changed more, left pages of one database spliced into another. The restore now waits for the
    boot, where nothing has the database open yet.
    """

    @staticmethod
    def _boot(config_dir):
        from contextlib import contextmanager

        from shortlist.server.auth import CSRF_HEADER, session_serializer
        from shortlist.server.db.models import Server

        @contextmanager
        def running():
            app = create_app(config_dir=config_dir)
            with TestClient(app) as test_client:
                with app.state.sessions() as session:
                    linked = session.query(Server).first() is not None
                if not linked:  # a second boot of the same config directory
                    link_server(app)
                cookie = session_serializer(app.state.session_secret).dumps(
                    {"account_id": OWNER_ID, "username": "owner"}
                )
                test_client.cookies.set(SESSION_COOKIE, cookie)
                test_client.headers[CSRF_HEADER] = "1"
                yield test_client

        return running()

    @staticmethod
    def _set(client: TestClient, key: str, value) -> None:
        """Written to the table, not through the store: the marker key is no setting, and the store refuses it."""
        with client.app.state.sessions() as session:
            session.query(Setting).filter(Setting.key == key).delete()
            if value is not None:
                session.add(Setting(key=key, value={"v": value}))
            session.commit()

    @staticmethod
    def _get(client: TestClient, key: str):
        with client.app.state.sessions() as session:
            return SettingsStore(session).get(key)

    @classmethod
    def _on_disk(cls, config_dir, key: str):
        return cls._on_disk_file(config_dir / "shortlist.db", key)

    @staticmethod
    def _on_disk_file(path, key: str):
        import json
        import sqlite3

        con = sqlite3.connect(path)
        try:
            assert con.execute("pragma integrity_check").fetchone() == ("ok",)
            row = con.execute("select value from settings where key = ?", (key,)).fetchone()
        finally:
            con.close()
        return None if row is None else json.loads(row[0])["v"]

    def _backup_then_diverge(self, config_dir, *, backed_up="in the backup", later="written after it"):
        from shortlist.server.db.models import Event
        from shortlist.server.services.backup import take_backup

        with self._boot(config_dir) as client:
            self._set(client, "app.probe", backed_up)
            backup = take_backup(config_dir, label="manual")
            self._set(client, "app.probe", later)
            with client.app.state.sessions() as session:
                session.add_all(Event(scope="probe", level="info", message={"pad": "x" * 500}) for _ in range(200))
                session.commit()
            response = client.post("/api/system/backups/restore", json={"name": backup.name})
            assert response.status_code == 200, response.text
            assert "Restart" in response.json()["message"]
            # Nothing changes until the restart: this app keeps the database it opened.
            assert self._get(client, "app.probe") == later
        return backup

    def test_the_restart_leaves_the_restored_database_in_place(self, tmp_path):
        self._backup_then_diverge(tmp_path)

        with self._boot(tmp_path) as client:
            assert self._get(client, "app.probe") == "in the backup"
        assert self._on_disk(tmp_path, "app.probe") == "in the backup", "the shutdown checkpoint undid the restore"

    def test_a_restore_is_applied_once_not_on_every_boot(self, tmp_path):
        self._backup_then_diverge(tmp_path)
        with self._boot(tmp_path) as client:
            self._set(client, "app.probe", "written after the restore")

        with self._boot(tmp_path) as client:
            assert self._get(client, "app.probe") == "written after the restore"

    def test_the_copy_taken_first_holds_everything_written_until_the_restart(self, tmp_path):
        from shortlist.server.services.backup import list_backups

        backup = self._backup_then_diverge(tmp_path, later="the last write before the restart")

        with self._boot(tmp_path):
            pass
        pre = [b["name"] for b in list_backups(tmp_path) if "pre-restore" in b["name"]]
        assert len(pre) == 1 and pre[0] != backup.name
        assert self._on_disk_file(tmp_path / "backups" / pre[0], "app.probe") == "the last write before the restart"

    def test_the_restore_is_recorded_in_the_database_it_restored(self, tmp_path):
        from shortlist.server.db.models import Event

        backup = self._backup_then_diverge(tmp_path)

        with self._boot(tmp_path) as client, client.app.state.sessions() as session:
            restores = session.query(Event).filter(Event.scope == "backup.restore").all()
            assert [e.message["backup"] for e in restores] == [backup.name]

    def test_a_backup_deleted_before_the_restart_leaves_the_database_alone(self, tmp_path):
        from shortlist.server.db.models import Event

        backup = self._backup_then_diverge(tmp_path)
        (tmp_path / "backups" / backup.name).unlink()

        with self._boot(tmp_path) as client:
            assert self._get(client, "app.probe") == "written after it"
            with client.app.state.sessions() as session:
                failed = session.query(Event).filter(Event.scope == "backup.restore_failed").all()
                assert [e.level for e in failed] == ["error"]

    def test_a_failed_restore_reaches_the_log_file(self, tmp_path):
        """It is applied before the log file is opened, so it has to be said again once it is."""
        backup = self._backup_then_diverge(tmp_path)
        (tmp_path / "backups" / backup.name).unlink()

        with self._boot(tmp_path):
            pass

        written = (tmp_path / "logs" / "shortlist.log").read_text()
        assert f"restoring the backup {backup.name} failed, so the previous database is still in use" in written

    def test_a_backup_from_a_newer_version_is_refused_up_front(self, tmp_path):
        from shortlist.server.services.backup import take_backup

        with self._boot(tmp_path) as client:
            backup = take_backup(tmp_path, label="manual")
            with closing(sqlite3.connect(backup)) as con, con:
                con.execute("UPDATE alembic_version SET version_num = '9999'")

            response = client.post("/api/system/backups/restore", json={"name": backup.name})

            assert response.status_code == 409
            assert "newer Shortlist" in response.json()["detail"]
            assert client.get("/api/system/backups/restore").json() == {"pending": None}

    def test_a_restore_that_names_no_backup_is_refused_up_front(self, tmp_path):
        with self._boot(tmp_path) as client:
            assert client.post("/api/system/backups/restore", json={"name": "shortlist_nope.db"}).status_code == 404
            assert client.post("/api/system/backups/restore", json={"name": "../shortlist.db"}).status_code == 404
        assert not (tmp_path / "restore-pending.json").exists()

    @pytest.mark.parametrize("in_backup", [None, "", "1.6.0"], ids=["before-the-dialog", "never-read", "older"])
    def test_release_notes_the_owner_closed_stay_closed(self, tmp_path, in_backup):
        """The closed notes live in the database, so a backup from before they were read, or before the
        dialog existed, opened the running version's notes again after a restore."""
        from shortlist.server.services.backup import take_backup

        with self._boot(tmp_path) as client:
            self._set(client, "app.release_notes_seen", in_backup)
            backup = take_backup(tmp_path, label="manual")
            self._set(client, "app.release_notes_seen", "1.8.0")
            client.post("/api/system/backups/restore", json={"name": backup.name})

        with self._boot(tmp_path) as client:
            assert self._get(client, "app.release_notes_seen") == "1.8.0"

    def test_release_notes_closed_are_never_moved_backwards_by_a_restore(self, tmp_path):
        from shortlist.server.services.backup import take_backup

        with self._boot(tmp_path) as client:
            self._set(client, "app.release_notes_seen", "1.8.0")
            backup = take_backup(tmp_path, label="manual")
            self._set(client, "app.release_notes_seen", "1.7.0")
            client.post("/api/system/backups/restore", json={"name": backup.name})

        with self._boot(tmp_path) as client:
            assert self._get(client, "app.release_notes_seen") == "1.8.0"

    @staticmethod
    def _fill_backups(config_dir, count: int) -> list[str]:
        """`count` backups, oldest first; all hold what the database held when the first was taken."""
        import os
        import shutil
        import time

        from shortlist.server.services.backup import take_backup

        oldest = take_backup(config_dir, label="manual")
        names = [oldest.name]
        base = time.time() - 10_000
        os.utime(oldest, (base, base))
        for i in range(1, count):
            copy = oldest.with_name(f"shortlist_20260101_0000{i:02d}_filler.db")
            shutil.copy2(oldest, copy)
            os.utime(copy, (base + i, base + i))
            names.append(copy.name)
        return names

    def test_restoring_the_oldest_backup_survives_the_copy_taken_first(self, tmp_path):
        """Architecture review 2026-09-14. The pre-restore copy rotates the backups, and the one it rotates
        out is the oldest: the very file being restored. The copy that followed raised, the boot failed,
        and the owner's restore point was gone."""
        with self._boot(tmp_path) as client:
            self._set(client, "app.probe", "the oldest backup")
            names = self._fill_backups(tmp_path, 10)
            self._set(client, "app.probe", "current")
            assert client.post("/api/system/backups/restore", json={"name": names[0]}).status_code == 200

        with self._boot(tmp_path) as client:
            assert self._get(client, "app.probe") == "the oldest backup"

    def test_a_restore_keeps_the_owners_backup_limit(self, tmp_path):
        from shortlist.server.services.backup import list_backups

        with self._boot(tmp_path) as client:
            self._set(client, "backup.max_keep", 20)
            self._set(client, "app.probe", "in the backup")
            names = self._fill_backups(tmp_path, 12)
            client.post("/api/system/backups/restore", json={"name": names[-1]})

        with self._boot(tmp_path):
            pass
        assert len(list_backups(tmp_path)) == 13, "a restore trimmed the backups to the default of 10"

    def test_a_restore_that_fails_at_boot_leaves_the_database_alone_and_says_so(self, tmp_path, monkeypatch):
        from shortlist.server.db.models import Event

        backup = self._backup_then_diverge(tmp_path)
        unreadable = tmp_path / "backups" / backup.name
        copyfile = shutil.copyfile

        def refuse_the_backup(source, target, *args, **kwargs):
            # Patched rather than chmod 0, which root reads straight through.
            if Path(source) == unreadable:
                raise PermissionError(source)
            return copyfile(source, target, *args, **kwargs)

        monkeypatch.setattr(shutil, "copyfile", refuse_the_backup)
        with self._boot(tmp_path) as client:
            assert self._get(client, "app.probe") == "written after it"
            with client.app.state.sessions() as session:
                assert [e.scope for e in session.query(Event).filter(Event.scope.like("backup.restore%"))] == [
                    "backup.restore_requested",
                    "backup.restore_failed",
                ]
        assert not (tmp_path / "shortlist.db.restoring").exists(), "a half-copied database was left behind"

    def test_asking_for_a_restore_is_audited_before_the_restart(self, tmp_path):
        from shortlist.server.db.models import Event
        from shortlist.server.services.backup import take_backup

        with self._boot(tmp_path) as client:
            backup = take_backup(tmp_path, label="manual")
            client.post("/api/system/backups/restore", json={"name": backup.name})
            with client.app.state.sessions() as session:
                requested = session.query(Event).filter(Event.scope == "backup.restore_requested").one()
                assert requested.message["backup"] == backup.name

    def test_a_waiting_restore_can_be_seen_and_cancelled(self, tmp_path):
        from shortlist.server.db.models import Event
        from shortlist.server.services.backup import take_backup

        with self._boot(tmp_path) as client:
            self._set(client, "app.probe", "in the backup")
            backup = take_backup(tmp_path, label="manual")
            self._set(client, "app.probe", "current")
            assert client.get("/api/system/backups/restore").json() == {"pending": None}
            client.post("/api/system/backups/restore", json={"name": backup.name})

            pending = client.get("/api/system/backups/restore").json()["pending"]
            assert pending["backup"] == backup.name and pending["requested_at"]

            assert client.delete("/api/system/backups/restore").status_code == 200
            assert client.get("/api/system/backups/restore").json() == {"pending": None}
            with client.app.state.sessions() as session:
                assert session.query(Event).filter(Event.scope == "backup.restore_cancelled").count() == 1

        with self._boot(tmp_path) as client:
            assert self._get(client, "app.probe") == "current"

    def test_a_restore_left_waiting_more_than_a_day_is_not_applied(self, tmp_path):
        import json
        from datetime import UTC, datetime, timedelta

        from shortlist.server.db.models import Event

        backup = self._backup_then_diverge(tmp_path)
        marker = tmp_path / "restore-pending.json"
        queued = json.loads(marker.read_text())
        queued["requested_at"] = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
        marker.write_text(json.dumps(queued))

        with self._boot(tmp_path) as client:
            assert self._get(client, "app.probe") == "written after it"
            with client.app.state.sessions() as session:
                expired = session.query(Event).filter(Event.scope == "backup.restore_expired").one()
                assert expired.message["backup"] == backup.name
        assert not marker.exists()
