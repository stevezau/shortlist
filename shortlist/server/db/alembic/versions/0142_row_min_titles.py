"""An Explore row's minimum number of titles (#333).

``collections.min_titles``: a row is not shown in a library where fewer titles fit. NULL is off, which every
existing row keeps.

The downgrade drops the column in place. `batch_alter_table` would copy the table, and the copy loses the
AUTOINCREMENT that 0109 added to stop a deleted row's id being reused.

Revision ID: 0142
Revises: 0141
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0142"
down_revision = "0141"
branch_labels = None
depends_on = None


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("collections")}


def upgrade() -> None:
    if "min_titles" not in _columns():
        op.add_column("collections", sa.Column("min_titles", sa.Integer(), nullable=True))


def downgrade() -> None:
    if "min_titles" in _columns():
        op.drop_column("collections", "min_titles")
