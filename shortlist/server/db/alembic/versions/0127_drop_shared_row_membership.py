"""Drop `run_shared_rows.audience` and `.muted`, which nothing reads.

Who could see a shared row when it was delivered is read from `row_delivery_snapshots`, which 0102 filled
from these two columns for the runs stored before it. Both are dropped in place, without rebuilding the table.

Revision ID: 0127
Revises: 0126
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0127"
down_revision = "0126"
branch_labels = None
depends_on = None

_COLUMNS = ("audience", "muted")


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("run_shared_rows")}


def upgrade() -> None:
    for name in _COLUMNS:
        if name in _columns():
            op.drop_column("run_shared_rows", name)


def downgrade() -> None:
    """Add the columns back, empty."""
    for name in _COLUMNS:
        if name not in _columns():
            op.add_column("run_shared_rows", sa.Column(name, sa.JSON, nullable=True))
