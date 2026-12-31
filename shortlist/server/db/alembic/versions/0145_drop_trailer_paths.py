"""Drop the four folder paths and the clip limit of "Row in Plex".

Its clips go into the owner's own film and TV libraries now, in a folder Shortlist finds itself, so nothing reads
these. An install that had it set up is off until the owner turns it on again. Until then the next pass removes the
clips it made, from the places `trailer_files` has on record.

Revision ID: 0145
Revises: 0144
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0145"
down_revision = "0144"
branch_labels = None
depends_on = None

_KEYS = (
    "trailers.movie_path",
    "trailers.movie_plex_path",
    "trailers.show_path",
    "trailers.show_plex_path",
    "trailers.max_titles",
)


def upgrade() -> None:
    delete = sa.text("DELETE FROM settings WHERE key IN :keys").bindparams(sa.bindparam("keys", expanding=True))
    op.get_bind().execute(delete, {"keys": list(_KEYS)})


def downgrade() -> None:
    """Nothing to put back: without the paths the older version reads "Row in Plex" as not set up."""
