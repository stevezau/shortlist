"""Going back a version keeps deleted rows' ids from being reused (#333).

0141's downgrade copies ``collections`` to drop its column, and the copy loses the AUTOINCREMENT that 0109 added.
This downgrade drops the column first, in place, so 0141's has nothing left to copy.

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
    # Missing only on a database that came back to 0141 through the downgrade below.
    if "min_titles" not in _columns():
        op.add_column("collections", sa.Column("min_titles", sa.Integer(), nullable=True))


def downgrade() -> None:
    if "min_titles" in _columns():
        op.drop_column("collections", "min_titles")
