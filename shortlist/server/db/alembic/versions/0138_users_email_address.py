"""An email address the owner may type for a person, used instead of the one on their Plex account.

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

_TABLE, _COLUMN = "users", "email_address"


def _held() -> bool:
    return _COLUMN in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    if not _held():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(254), nullable=True))


def downgrade() -> None:
    if _held():
        op.drop_column(_TABLE, _COLUMN)
