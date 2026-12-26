"""Give every assistant connection a role, View or Manage, and drop the older permission storage.

A connection whose stored constraints already name a role keeps it and keeps working. Any other connection (made
before the two roles existed, or with constraints that cannot be read) is disconnected the way the owner's
Disconnect button leaves one, so it can never do more than it could before. A role connection the server was
still holding for the owner's approval counts as one of those.

Also drops the lifetime provider budgets and two OAuth client columns nothing reads. Columns are dropped in place:
rebuilding `assistant_grants` would delete its credentials and tokens through their cascading foreign keys.

Revision ID: 0134
Revises: 0133
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op
from loguru import logger

revision = "0134"
down_revision = "0133"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns(table)} if inspector.has_table(table) else set()


def _stored_role(raw: object) -> str | None:
    """The role a stored constraints value grants today, or None when it grants no usable one."""
    try:
        constraints = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(constraints, dict) or constraints.get("include_future_people") is not True:
        return None
    role = constraints.get("basic_access_v1")
    return role if role in ("view", "manage") else None


def _assign_roles() -> None:
    bind = op.get_bind()
    now = datetime.now(UTC).replace(tzinfo=None)
    grants = sa.table(
        "assistant_grants",
        sa.column("id", sa.String),
        sa.column("access_role", sa.String),
        sa.column("revision", sa.Integer),
        sa.column("revoked_at", sa.DateTime),
        sa.column("updated_at", sa.DateTime),
    )
    credentials = sa.table(
        "assistant_local_credentials", sa.column("grant_id", sa.String), sa.column("revoked_at", sa.DateTime)
    )
    tokens = sa.table(
        "assistant_oauth_tokens",
        sa.column("grant_id", sa.String),
        sa.column("access_revoked_at", sa.DateTime),
        sa.column("refresh_revoked_at", sa.DateTime),
    )
    disconnected = 0
    for grant_id, raw in bind.execute(sa.text("SELECT id, CAST(constraints AS TEXT) FROM assistant_grants")).all():
        role = _stored_role(raw)
        bind.execute(grants.update().where(grants.c.id == grant_id).values(access_role=role or "view"))
        if role is not None:
            continue
        disconnected += bind.execute(
            grants.update()
            .where(grants.c.id == grant_id, grants.c.revoked_at.is_(None))
            .values(revoked_at=now, revision=grants.c.revision + 1, updated_at=now)
        ).rowcount
        bind.execute(
            credentials.update()
            .where(credentials.c.grant_id == grant_id, credentials.c.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        for column in (tokens.c.access_revoked_at, tokens.c.refresh_revoked_at):
            bind.execute(tokens.update().where(tokens.c.grant_id == grant_id, column.is_(None)).values({column: now}))
    if disconnected:
        logger.warning("Disconnected {} assistant connection(s) with no View or Manage role", disconnected)


def upgrade() -> None:
    if "access_role" not in _columns("assistant_grants"):
        op.add_column("assistant_grants", sa.Column("access_role", sa.String(8), nullable=False, server_default="view"))
    if "constraints" in _columns("assistant_grants"):
        _assign_roles()
    for table, column in (
        ("assistant_grants", "constraints"),
        ("assistant_grants", "preset"),
        ("assistant_oauth_clients", "client_secret_digest"),
        ("assistant_oauth_clients", "disabled_at"),
    ):
        if column in _columns(table):
            op.drop_column(table, column)
    if sa.inspect(op.get_bind()).has_table("assistant_budgets"):
        op.drop_table("assistant_budgets")


def downgrade() -> None:
    """Add the columns and the budget table back, empty. Connections disconnected on the way up stay so."""
    for table, column in (
        ("assistant_grants", sa.Column("preset", sa.String(32), nullable=False, server_default="inspect")),
        ("assistant_grants", sa.Column("constraints", sa.JSON, nullable=False, server_default=sa.text("'{}'"))),
        ("assistant_oauth_clients", sa.Column("client_secret_digest", sa.String(64), nullable=True)),
        ("assistant_oauth_clients", sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True)),
    ):
        if column.name not in _columns(table):
            op.add_column(table, column)
    if "access_role" in _columns("assistant_grants"):
        # The older code reads the role out of the constraints.
        op.execute(
            "UPDATE assistant_grants SET constraints = "
            "json_object('basic_access_v1', access_role, 'include_future_people', json('true'), "
            "'include_future_rows', json('true'), 'include_future_libraries', json('true'), "
            "'owner_managed', json('true'))"
        )
        op.drop_column("assistant_grants", "access_role")
    if not sa.inspect(op.get_bind()).has_table("assistant_budgets"):
        op.create_table(
            "assistant_budgets",
            sa.Column("grant_id", sa.String(40), primary_key=True),
            sa.Column("provider_calls_reserved", sa.Integer, nullable=False, server_default="0"),
        )
