"""Drop the server columns nothing reads, among them a second copy of the Plex token.

The token the app uses is the `plex.token` setting; `server.token_enc` went stale when that changed. Each column
is dropped in place, without rebuilding the table. An older image cannot read the server row afterwards.

Revision ID: 0125
Revises: 0124
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0125"
down_revision = "0124"
branch_labels = None
depends_on = None


def _added_back() -> tuple[sa.Column, ...]:
    """The columns as a downgrade restores them: empty, with a default so existing rows satisfy NOT NULL."""
    return (
        sa.Column("name", sa.String(255), nullable=False, server_default=""),
        sa.Column("token_enc", sa.Text, nullable=False, server_default=""),
        sa.Column("version", sa.String(64), nullable=False, server_default=""),
        sa.Column("plex_pass", sa.Boolean, nullable=False, server_default="0"),
        sa.Column("capabilities", sa.JSON, nullable=False, server_default="{}"),
    )


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("server")}


def upgrade() -> None:
    for column in _added_back():
        if column.name in _columns():
            op.drop_column("server", column.name)


def downgrade() -> None:
    for column in _added_back():
        if column.name not in _columns():
            op.add_column("server", column)
