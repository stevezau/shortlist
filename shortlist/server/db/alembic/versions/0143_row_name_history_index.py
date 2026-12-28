"""Let a new row's slug be checked against run history without reading every run's saved detail.

`run_users` keeps each person's long trace beside the few row slugs this check wants, so scanning the table reads all of
it, while the new row holds the write lock. The index holds `rows_considered` alone, and SQLite answers from it.

Revision ID: 0143
Revises: 0142
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0143"
down_revision = "0142"
branch_labels = None
depends_on = None

_NAME = "ix_run_users_rows_considered"


def _held() -> bool:
    return any(index["name"] == _NAME for index in sa.inspect(op.get_bind()).get_indexes("run_users"))


def upgrade() -> None:
    if not _held():
        op.create_index(_NAME, "run_users", ["rows_considered"])


def downgrade() -> None:
    if _held():
        op.drop_index(_NAME, table_name="run_users")
