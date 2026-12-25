"""Why a shared row was skipped, as a code beside the sentence.

`run_shared_rows.reason_code` is nullable: runs stored before it keep their sentence only.

Revision ID: 0123
Revises: 0122
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0123"
down_revision = "0122"
branch_labels = None
depends_on = None


def _columns(bind, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    if "reason_code" not in _columns(op.get_bind(), "run_shared_rows"):
        op.add_column("run_shared_rows", sa.Column("reason_code", sa.String(48), nullable=True))


def downgrade() -> None:
    if "reason_code" in _columns(op.get_bind(), "run_shared_rows"):
        op.drop_column("run_shared_rows", "reason_code")
