"""Tell a title that was on a Watchlist the first time it was read from one added since.

`before_switch` said this too, but it is also set on every title whenever the owner changes what happens to
Watchlist titles, so a title with a real date looked like one without.

Revision ID: 0137
Revises: 0136
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0137"
down_revision = "0136"
branch_labels = None
depends_on = None

_TABLE, _COLUMN = "watchlist_titles", "already_listed"


def _held() -> bool:
    return _COLUMN in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    if not _held():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Boolean(), nullable=False, server_default="0"))
    # Which held titles had a real date is no longer known, so none is given one. A list first read while requests
    # were off holds nothing back, so there the first read is each person's earliest date.
    op.execute(
        f"UPDATE {_TABLE} SET {_COLUMN} = 1 WHERE {_COLUMN} = 0 AND (before_switch = 1 OR first_seen_at = "
        f"(SELECT MIN(w.first_seen_at) FROM {_TABLE} w WHERE w.user_id = {_TABLE}.user_id))"
    )


def downgrade() -> None:
    if _held():
        op.drop_column(_TABLE, _COLUMN)
