"""An Explore row's minimum number of titles (#333).

``collections.min_titles``: a row is not shown in a library where fewer titles fit. NULL is off, which every
existing row keeps.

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


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("collections")}


def upgrade() -> None:
    if "min_titles" not in _columns():
        op.add_column("collections", sa.Column("min_titles", sa.Integer(), nullable=True))


def downgrade() -> None:
    if "min_titles" in _columns():
        with op.batch_alter_table("collections") as batch:
            batch.drop_column("min_titles")
