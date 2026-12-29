"""A restore must not bring back a sign-in credential the owner has since revoked."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from shortlist.server.assistant_auth import models as auth_models
from shortlist.server.db.models import Base, Setting
from shortlist.server.services import backup as backup_mod

NOW = datetime(2026, 9, 1, tzinfo=UTC)
LATER = datetime(2027, 9, 1, tzinfo=UTC)
CREDENTIAL_TABLES = (
    "assistant_oauth_tokens",
    "assistant_oauth_codes",
    "assistant_consent_flows",
    "assistant_local_credentials",
    "assistant_grants",
)

CREDENTIAL_KEYS = (
    "api.token",
    "api.token_created_at",
    "sso.connection",
    "chatgpt.connection",
    "chatgpt.consent",
    "plans.program",
)


def _database(path: Path) -> None:
    engine = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(Setting(key=key, value={"v": "x"}) for key in (*CREDENTIAL_KEYS, "plex.url"))
        session.add(
            auth_models.AssistantGrant(id="g1", owner_account_id=1, client_id="c1", name="Helper", access_role="view")
        )
        session.add(auth_models.AssistantOAuthClient(client_id="c1", client_name="Helper"))
        session.add(auth_models.AssistantLocalCredential(id="l1", grant_id="g1", token_digest="d", token_prefix="p"))
        session.add(
            auth_models.AssistantOAuthCode(
                code_digest="c",
                grant_id="g1",
                owner_account_id=1,
                client_id="c1",
                redirect_uri="https://example.test/cb",
                resource="r",
                scope="s",
                code_challenge="x",
                code_challenge_method="S256",
                expires_at=LATER,
            )
        )
        session.add(
            auth_models.AssistantOAuthToken(
                grant_id="g1",
                client_id="c1",
                issuer="i",
                resource="r",
                scope="s",
                access_digest="a",
                access_prefix="a",
                access_expires_at=LATER,
                refresh_digest="f",
                refresh_prefix="f",
                refresh_expires_at=LATER,
                refresh_family_id="fam",
            )
        )
        session.add(
            auth_models.AssistantConsentFlow(
                id="flow",
                owner_account_id=1,
                client_id="c1",
                grant_id="g1",
                redirect_uri="https://example.test/cb",
                resource="r",
                scope="s",
                client_state="st",
                code_challenge="x",
                code_challenge_method="S256",
                csrf_digest="y",
                expires_at=LATER,
            )
        )
        session.add(auth_models.AssistantOAuthRevokedFamily(family_id="old", revoked_at=NOW))
        session.commit()
    engine.dispose()
    with closing(sqlite3.connect(path)) as con, con:
        con.execute("CREATE TABLE IF NOT EXISTS alembic_version (version_num TEXT)")


def _restore(tmp_path: Path, fill) -> sqlite3.Connection:
    config_dir = tmp_path / "config"
    backups = config_dir / backup_mod.BACKUP_SUBDIR
    backups.mkdir(parents=True)
    chosen = backups / "shortlist_20260901_000000.db"
    fill(chosen)
    fill(config_dir / "shortlist.db")
    assert backup_mod.restore_backup(config_dir, chosen.name) is True
    return sqlite3.connect(config_dir / "shortlist.db")


def test_a_restore_brings_back_no_token_or_assistant_connection(tmp_path: Path):
    with closing(_restore(tmp_path, _database)) as con:
        for table in CREDENTIAL_TABLES:
            assert con.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table
        assert con.execute("SELECT key FROM settings").fetchall() == [("plex.url",)]
        # A revocation is kept, and the registered client is not a credential.
        assert con.execute("SELECT family_id FROM assistant_oauth_revoked_families").fetchall() == [("old",)]
        assert con.execute("SELECT client_id FROM assistant_oauth_clients").fetchall() == [("c1",)]


def test_a_backup_from_before_the_assistant_tables_still_restores(tmp_path: Path):
    def old_database(path: Path) -> None:
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("CREATE TABLE IF NOT EXISTS alembic_version (version_num TEXT)")
            con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
            con.execute("INSERT INTO settings VALUES ('api.token', '{}')")

    with closing(_restore(tmp_path, old_database)) as con:
        assert con.execute("SELECT key FROM settings").fetchall() == []
