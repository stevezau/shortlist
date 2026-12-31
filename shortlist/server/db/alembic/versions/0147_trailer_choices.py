"""Keep what the AI picked for each person's Titles to ask for row, so it is asked before the clips are made.

Revision ID: 0147
Revises: 0146
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0147"
down_revision = "0146"
branch_labels = None
depends_on = None

_TABLE = "trailer_choices"


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table(_TABLE):
        op.create_table(
            _TABLE,
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "collection_id", sa.Integer(), sa.ForeignKey("collections.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("recency", sa.Float(), nullable=False),
            sa.Column("titles", sa.JSON(), nullable=False),
            sa.Column("whole_row", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("chosen_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("collection_id", "user_id", name="uq_trailer_choice"),
        )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        op.drop_table(_TABLE)
