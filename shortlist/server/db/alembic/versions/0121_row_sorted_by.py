"""Who sorts a row: Shortlist (the default, every existing row) or Plex.

`collections.sorted_by` is NOT NULL with a server default of "shortlist", so every existing row keeps
delivering exactly as it did. "plex" rows are delivered as a Plex smart collection built from a fixed id list.

Revision ID: 0121
Revises: 0120
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0121"
down_revision = "0120"
branch_labels = None
depends_on = None


def _columns(bind, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if "sorted_by" not in _columns(bind, "collections"):
        op.add_column(
            "collections",
            sa.Column("sorted_by", sa.String(16), nullable=False, server_default="shortlist"),
        )


def downgrade() -> None:
    if "sorted_by" in _columns(op.get_bind(), "collections"):
        op.drop_column("collections", "sorted_by")
