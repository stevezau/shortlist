"""Hold `watched_at` in the index of `picks` by title.

The report asks for the last time each requested title was watched, grouped by title. With only the title in the
index, SQLite chose it for the grouping and then read every row of `picks` for the date.

Revision ID: 0135
Revises: 0134
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0135"
down_revision = "0134"
branch_labels = None
depends_on = None

_INDEX = "ix_picks_title"


def _rebuild(columns: list[str]) -> None:
    held = {index["name"]: index["column_names"] for index in sa.inspect(op.get_bind()).get_indexes("picks")}
    if held.get(_INDEX) == columns:
        return
    if _INDEX in held:
        op.drop_index(_INDEX, table_name="picks")
    op.create_index(_INDEX, "picks", columns)


def upgrade() -> None:
    _rebuild(["tmdb_id", "media_type", "watched_at"])


def downgrade() -> None:
    _rebuild(["tmdb_id", "media_type"])
