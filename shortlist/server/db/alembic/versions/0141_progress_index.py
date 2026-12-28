"""Let the dashboard find the picks somebody started without reading every pick.

`picks` is never pruned and few of its rows hold a percentage, so the index covers only those.

Revision ID: 0141
Revises: 0140
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0141"
down_revision = "0140"
branch_labels = None
depends_on = None

_NAME = "ix_picks_max_percent"


def _held() -> bool:
    return any(index["name"] == _NAME for index in sa.inspect(op.get_bind()).get_indexes("picks"))


def upgrade() -> None:
    if not _held():
        op.create_index(_NAME, "picks", ["max_percent"], sqlite_where=sa.text("max_percent IS NOT NULL"))


def downgrade() -> None:
    if _held():
        op.drop_index(_NAME, table_name="picks")
