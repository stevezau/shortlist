"""Drop the server columns nothing reads, the second copy of the Plex token among them.

`token_enc` held a copy of the owner's Plex token, which every reader takes from the `plex.token`
setting. Replacing the token in Settings left the old one, encrypted, in the row and in every backup.
`name`, `version`, `plex_pass` and `capabilities` were written at link time and never read, so they went
stale after a Plex upgrade.

An image older than this one cannot read the `server` table afterwards: going back needs the
pre-migration backup.

Revision ID: 0123
Revises: 0122
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0123"
down_revision = "0122"
branch_labels = None
depends_on = None


def _dropped() -> tuple[sa.Column, ...]:
    """Each dropped column as a downgrade puts it back: empty, since the values are gone."""
    return (
        sa.Column("name", sa.String(255), nullable=False, server_default=""),
        sa.Column("token_enc", sa.Text(), nullable=False, server_default=""),
        sa.Column("version", sa.String(64), nullable=False, server_default=""),
        sa.Column("plex_pass", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("capabilities", sa.JSON(), nullable=False, server_default="{}"),
    )


def _columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("server")}


def upgrade() -> None:
    present = _columns()
    for column in _dropped():
        if column.name in present:
            op.drop_column("server", column.name)


def downgrade() -> None:
    present = _columns()
    for column in _dropped():
        if column.name not in present:
            op.add_column("server", column)
