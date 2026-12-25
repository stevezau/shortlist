"""Index `picks.rating_key`, which the credit pass looks picks up by.

Revision ID: 0126
Revises: 0125
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0126"
down_revision = "0125"
branch_labels = None
depends_on = None

_INDEX = "ix_picks_rating_key"


def _indexes(bind) -> set[str]:
    return {index["name"] for index in sa.inspect(bind).get_indexes("picks")}


def upgrade() -> None:
    if _INDEX not in _indexes(op.get_bind()):
        op.create_index(_INDEX, "picks", ["rating_key"])


def downgrade() -> None:
    if _INDEX in _indexes(op.get_bind()):
        op.drop_index(_INDEX, "picks")
