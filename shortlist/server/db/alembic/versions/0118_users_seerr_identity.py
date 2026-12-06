"""Remember what identified a chosen Overseerr account, so a reset that reuses its id is noticed.

Nullable on purpose: a choice made before this has no identity, behaves as before, and gets one the first
time a run reads Overseerr in full. The migration cannot read Overseerr, so it backfills nothing.

Revision ID: 0118
Revises: 0117
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0118"
down_revision = "0117"
branch_labels = None
depends_on = None


def _columns(bind, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    if "seerr_identity" not in _columns(op.get_bind(), "users"):
        op.add_column("users", sa.Column("seerr_identity", sa.JSON(), nullable=True))


def downgrade() -> None:
    if "seerr_identity" in _columns(op.get_bind(), "users"):
        op.drop_column("users", "seerr_identity")
