"""Drop `collections.pin_top`, which nothing reads.

A row with no entry in `hub_anchor` already sits at the top of the shelf, so there is no value to carry over. The
column is dropped in place, without rebuilding the table.

Revision ID: 0133
Revises: 0132
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0133"
down_revision = "0132"
branch_labels = None
depends_on = None


def _has_column() -> bool:
    return "pin_top" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("collections")}


def upgrade() -> None:
    if _has_column():
        op.drop_column("collections", "pin_top")


def downgrade() -> None:
    """Add the column back, with every row unpinned."""
    if not _has_column():
        op.add_column("collections", sa.Column("pin_top", sa.Boolean, nullable=False, server_default="0"))
