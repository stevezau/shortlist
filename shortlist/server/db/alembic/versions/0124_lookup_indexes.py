"""Indexes for two lookups that read a whole table to find a few rows.

The current delivery snapshots are asked for by `ended_at IS NULL` (and one person), among rows that are
mostly ended. The dashboard looks titles up in `picks` by TMDB id, which no index started with.

Revision ID: 0124
Revises: 0123
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0124"
down_revision = "0123"
branch_labels = None
depends_on = None

_INDEXES = (
    ("ix_row_delivery_current", "row_delivery_snapshots", ["ended_at", "user_id"]),
    ("ix_picks_title", "picks", ["tmdb_id", "media_type"]),
)


def _indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    for name, table, columns in _INDEXES:
        if name not in _indexes(table):
            op.create_index(name, table, columns)


def downgrade() -> None:
    for name, table, _columns in _INDEXES:
        if name in _indexes(table):
            op.drop_index(name, table_name=table)
