"""Where a Titles to ask for row's titles come from, and when an AI last found one for somebody.

Revision ID: 0150
Revises: 0149
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0150"
down_revision = "0149"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if "titles_from" not in _columns("collections"):
        op.add_column("collections", sa.Column("titles_from", sa.String(8), nullable=False, server_default="rows"))
    held = _columns("missing_picks")
    if "ai_row_slug" not in held:
        op.add_column("missing_picks", sa.Column("ai_row_slug", sa.String(64), nullable=False, server_default=""))
    if "ai_found_at" not in held:
        op.add_column("missing_picks", sa.Column("ai_found_at", sa.DateTime(), nullable=True))
    if "language" not in held:
        op.add_column("missing_picks", sa.Column("language", sa.String(8), nullable=False, server_default=""))


def downgrade() -> None:
    for column in ("language", "ai_found_at", "ai_row_slug"):
        if column in _columns("missing_picks"):
            op.drop_column("missing_picks", column)
    if "titles_from" in _columns("collections"):
        op.drop_column("collections", "titles_from")
