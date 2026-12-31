"""Remember which Watchlist titles have arrived, and who was told.

Rows already on file start as not looked up, so the first check after the upgrade tells nobody about a title that was
in a library all along.

Revision ID: 0146
Revises: 0145
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0146"
down_revision = "0145"
branch_labels = None
depends_on = None

_TABLE = "watchlist_titles"
_TIMES = ("arrived_at", "arrived_told_at", "asked_told_at")


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    held = _columns()
    if "arrival" not in held:
        op.add_column(_TABLE, sa.Column("arrival", sa.String(8), nullable=False, server_default=sa.text("''")))
    for name in _TIMES:
        if name not in held:
            op.add_column(_TABLE, sa.Column(name, sa.DateTime(), nullable=True))


def downgrade() -> None:
    held = _columns()
    for name in (*_TIMES, "arrival"):
        if name in held:
            op.drop_column(_TABLE, name)
