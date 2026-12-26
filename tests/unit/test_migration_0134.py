"""0134 keeps a connection that already had a View or Manage role and disconnects every other one."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from tests.migration_helpers import alembic_config, columns, db_file, run_migrations, upgrade_to

_THEN = "2026-01-01 00:00:00.000000"
_REVOKED = "2026-02-02 00:00:00.000000"
_LATER = "2027-01-01 00:00:00.000000"


def _role(role: str, **extra: object) -> str:
    return json.dumps({"basic_access_v1": role, "include_future_people": True, **extra})


#: grant id -> the constraints it was stored with, and the role it must come out with (None: disconnected).
_GRANTS = {
    "view": (_role("view"), "view"),
    "manage": (_role("manage", owner_managed=True), "manage"),
    "roleless": (json.dumps({"row_ids": [1], "include_future_people": True, "max_provider_calls": 9}), None),
    "awaiting_approval": (json.dumps({"basic_access_v1": "manage"}), None),
    "unknown_role": (_role("admin"), None),
    "broken": ("not json {", None),
    "not_an_object": ('["manage"]', None),
}


def _insert(con: sqlite3.Connection, table: str, **values: object) -> None:
    names = ", ".join(values)
    con.execute(f"INSERT INTO {table} ({names}) VALUES ({', '.join('?' * len(values))})", list(values.values()))


def _seed(config_dir: Path) -> None:
    with closing(sqlite3.connect(db_file(config_dir))) as con, con:
        _insert(
            con,
            "assistant_oauth_clients",
            client_id="client",
            client_name="Client",
            client_secret_digest="unused",
            created_at=_THEN,
            updated_at=_THEN,
        )
        grants = {**{key: (raw, None) for key, (raw, _role_) in _GRANTS.items()}, "gone": ("{}", _REVOKED)}
        for number, (grant_id, (raw, revoked_at)) in enumerate(grants.items()):
            _insert(
                con,
                "assistant_grants",
                id=grant_id,
                owner_account_id=42,
                client_id="client",
                name=grant_id,
                preset="inspect",
                capabilities='["instance.read"]',
                constraints=raw,
                revision=3,
                created_at=_THEN,
                updated_at=_THEN,
                revoked_at=revoked_at,
            )
            _insert(
                con,
                "assistant_local_credentials",
                id=f"cred-{grant_id}",
                grant_id=grant_id,
                token_digest=f"digest-{grant_id}",
                token_prefix="prefix",
                created_at=_THEN,
                revoked_at=revoked_at,
            )
            _insert(
                con,
                "assistant_oauth_tokens",
                grant_id=grant_id,
                client_id="client",
                issuer="issuer",
                resource="resource",
                scope="scope",
                access_digest=f"access-{grant_id}",
                access_prefix="a",
                access_expires_at=_LATER,
                access_revoked_at=revoked_at,
                refresh_digest=f"refresh-{grant_id}",
                refresh_prefix="r",
                refresh_expires_at=_LATER,
                refresh_revoked_at=revoked_at,
                refresh_family_id=f"family-{number}",
                issued_at=_THEN,
            )


def _state(config_dir: Path) -> dict[str, tuple]:
    """grant id -> role, revision, and whether the grant, its credential and both its tokens are revoked."""
    query = (
        "SELECT g.id, g.access_role, g.revision, g.revoked_at IS NOT NULL, c.revoked_at IS NOT NULL, "
        "t.access_revoked_at IS NOT NULL, t.refresh_revoked_at IS NOT NULL FROM assistant_grants g "
        "JOIN assistant_local_credentials c ON c.grant_id = g.id "
        "JOIN assistant_oauth_tokens t ON t.grant_id = g.id"
    )
    with closing(sqlite3.connect(db_file(config_dir))) as con:
        return {row[0]: row[1:] for row in con.execute(query)}


@pytest.fixture
def upgraded(tmp_path: Path) -> Path:
    upgrade_to(alembic_config(tmp_path), "0133")
    _seed(tmp_path)
    run_migrations(tmp_path)
    return tmp_path


def test_a_role_connection_keeps_working_and_every_other_one_is_disconnected(upgraded):
    expected = {
        grant_id: (role, 3, 0, 0, 0, 0) if role else ("view", 4, 1, 1, 1, 1)
        for grant_id, (_raw, role) in _GRANTS.items()
    }
    expected["gone"] = ("view", 3, 1, 1, 1, 1)

    assert _state(upgraded) == expected


def test_an_already_revoked_connection_keeps_its_own_times(upgraded):
    with closing(sqlite3.connect(db_file(upgraded))) as con:
        assert con.execute("SELECT revoked_at, updated_at FROM assistant_grants WHERE id = 'gone'").fetchone() == (
            _REVOKED,
            _THEN,
        )


def test_the_unused_storage_is_gone(upgraded):
    assert {"preset", "constraints"}.isdisjoint(columns(upgraded, "assistant_grants"))
    assert {"client_secret_digest", "disabled_at"}.isdisjoint(columns(upgraded, "assistant_oauth_clients"))
    assert columns(upgraded, "assistant_budgets") == {}
