"""Setup completion reads Plex before it takes SQLite's only write lock."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from shortlist.server.assistant.changes import ChangeService
from shortlist.server.assistant.maintenance_adapter import MaintenanceAdapter
from shortlist.server.assistant_auth import Capability, GrantConstraints, GrantPreset
from shortlist.server.assistant_auth.credentials import CredentialHasher
from shortlist.server.assistant_auth.repository import AssistantAuthRepository
from shortlist.server.db.models import Server, User
from shortlist.server.services.secrets import SecretBox
from shortlist.server.services.setup_workflow import read_setup_libraries, setup_readiness_in_session
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import create_schema, disposing_engine


def _linked(sessions, secrets) -> None:
    with sessions() as session:
        session.add(Server(machine_id="lock", url="http://unused.invalid", token_enc="x", owner_account_id=42))
        session.add(User(slug="one", username="one", plex_account_id=10))
        store = SettingsStore(session, secrets)
        store.set_in_transaction("plex.url", "http://plex.test")
        store.set_in_transaction("plex.token", "made-up-token")
        store.set_in_transaction("tmdb.apikey", "made-up-key")
        session.commit()


def test_setup_completion_reads_plex_without_holding_the_write_lock(tmp_path, monkeypatch):
    database = tmp_path / "setup-lock.db"
    with disposing_engine(create_engine(f"sqlite:///{database}")) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        secrets = SecretBox(tmp_path)
        _linked(sessions, secrets)
        reads = []

        class Plex:
            def __init__(self, *args, **kwargs):
                pass

            def sections(self):
                with closing(sqlite3.connect(database, timeout=0)) as other_writer:
                    other_writer.execute("BEGIN IMMEDIATE")
                    other_writer.rollback()
                reads.append(True)
                return [SimpleNamespace(key="1", type="movie")]

        monkeypatch.setattr("shortlist.server.services.setup_workflow.PlexClient", Plex)
        principal = AssistantAuthRepository(
            sessions, CredentialHasher(b"setup-lock-key-00000000000000000")
        ).create_grant(
            owner_account_id=42,
            client_id="setup-lock",
            name="Setup lock",
            preset=GrantPreset.OWNER_AUTOMATION,
            capabilities={Capability.CHANGES_PREPARE, Capability.MAINTENANCE_EXECUTE, Capability.CONFIG_WRITE},
            constraints=GrantConstraints(owner_managed=True),
        )
        service = ChangeService(sessions, {"maintenance": MaintenanceAdapter(SimpleNamespace(secrets=secrets))})

        change = service.prepare(principal, "maintenance", {"task": "setup.complete"})
        service.approve(change["change_id"], owner_account_id=42)
        service.apply(principal, change["change_id"], "finish")

        assert len(reads) == 2
        with sessions() as session:
            assert SettingsStore(session, secrets).get("setup.completed") is True


def test_a_server_changed_since_the_libraries_were_read_is_not_vouched_for(tmp_path, monkeypatch):
    with disposing_engine(create_engine(f"sqlite:///{tmp_path / 'moved.db'}")) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        secrets = SecretBox(tmp_path)
        _linked(sessions, secrets)
        monkeypatch.setattr(
            "shortlist.server.services.setup_workflow.PlexClient",
            lambda *_: SimpleNamespace(sections=lambda: ["movies"]),
        )
        with sessions() as session:
            libraries = read_setup_libraries(session, secrets)
        with sessions() as session:
            SettingsStore(session, secrets).set("plex.url", "http://other.test")

        with sessions() as session:
            readiness = setup_readiness_in_session(session, secrets, libraries)

        assert (readiness.libraries, readiness.plex_read_failed) == (False, True)
