"""An email address the owner may type for a person, and when a person stopped the emails themselves.

Revision ID: 0138
Revises: 0137
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0138"
down_revision = "0137"
branch_labels = None
depends_on = None

_TABLE = "users"


def _held(column: str) -> bool:
    return column in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    if not _held("email_address"):
        op.add_column(_TABLE, sa.Column("email_address", sa.String(254), nullable=True))
    if not _held("email_stopped_at"):
        op.add_column(_TABLE, sa.Column("email_stopped_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for column in ("email_stopped_at", "email_address"):
        if _held(column):
            op.drop_column(_TABLE, column)
