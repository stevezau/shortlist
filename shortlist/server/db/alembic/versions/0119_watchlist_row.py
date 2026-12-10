"""A "From your watchlist" row: one per-row switch.

`collections.watchlist_row` marks a row as built from each person's own Plex watchlist (read through
Overseerr): the titles on it that are in the library and unwatched. The default is off, so every existing row
comes out of this migration unchanged.

Re-runnable because the add is guarded, per `tests/integration/test_migration_recovery.py`.

Revision ID: 0119
Revises: 0118
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0119"
down_revision = "0118"
branch_labels = None
depends_on = None


def _columns(bind, table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    if "watchlist_row" not in _columns(op.get_bind(), "collections"):
        op.add_column("collections", sa.Column("watchlist_row", sa.Boolean(), nullable=False, server_default="0"))


def downgrade() -> None:
    if "watchlist_row" in _columns(op.get_bind(), "collections"):
        op.drop_column("collections", "watchlist_row")
