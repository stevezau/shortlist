"""The name a person sees for themselves, when the owner typed one.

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

_TABLE = "users"


def _held() -> bool:
    return "shown_name" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    if not _held():
        op.add_column(_TABLE, sa.Column("shown_name", sa.String(60), nullable=True))


def downgrade() -> None:
    if _held():
        op.drop_column(_TABLE, "shown_name")
