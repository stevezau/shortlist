"""Group codes: the 7-bit code a person's private rows carry as group labels, and what the server verified.

`users.group_code` is the person's code (0..127), unique across the table so no two people share one. It is
NULL until the person is about to own a private row. `users.group_verified_code` is the code the server last
saw hidden from that account's own collections listing; it is NULL until a run verifies it, and is cleared
when the code changes or the account's sharing is left alone.

Nothing is backfilled: codes are claimed by the first full run after the upgrade.

Re-runnable because every add is guarded, per `tests/integration/test_migration_recovery.py`.

Revision ID: 0120
Revises: 0119
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0120"
down_revision = "0119"
branch_labels = None
depends_on = None

_INDEX = "ix_users_group_code"


def _columns(bind, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def _indexes(bind, table: str) -> set[str]:
    return {i["name"] for i in sa.inspect(bind).get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    columns = _columns(bind, "users")
    if "group_code" not in columns:
        op.add_column("users", sa.Column("group_code", sa.Integer(), nullable=True))
    if "group_verified_code" not in columns:
        op.add_column("users", sa.Column("group_verified_code", sa.Integer(), nullable=True))
    if _INDEX not in _indexes(bind, "users"):
        op.create_index(_INDEX, "users", ["group_code"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    if _INDEX in _indexes(bind, "users"):
        op.drop_index(_INDEX, table_name="users")
    columns = _columns(bind, "users")
    for name in ("group_verified_code", "group_code"):
        if name in columns:
            op.drop_column("users", name)
