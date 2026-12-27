"""A request id is never issued twice.

SQLite's ordinary INTEGER PRIMARY KEY reuses the highest deleted id. The Watchlist read deletes a waiting title nobody
lists any more and files new ones in the same pass, so a Requests page left open could send or reject the wrong title.
`request_candidates` takes AUTOINCREMENT, with its sequence seeded above every id a send still names.

Revision ID: 0140
Revises: 0139
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0140"
down_revision = "0139"
branch_labels = None
depends_on = None

_REFERENCES = (
    "SELECT max(id) FROM request_candidates",
    "SELECT max(candidate_id) FROM assistant_request_dispatches",
)


def upgrade() -> None:
    connection = op.get_bind()
    # Rebuilding a referenced table with foreign keys on would cascade-delete its children.
    if connection.scalar(sa.text("PRAGMA foreign_keys")):
        raise RuntimeError("Rebuilding request_candidates requires the dedicated Alembic connection (foreign_keys=OFF)")
    floor = max(connection.scalar(sa.text(statement)) or 0 for statement in _REFERENCES)
    table_sql = connection.scalar(
        sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'request_candidates'")
    )
    if "AUTOINCREMENT" not in table_sql.upper():
        with op.batch_alter_table("request_candidates", recreate="always", table_kwargs={"sqlite_autoincrement": True}):
            pass
    raised = connection.execute(
        sa.text("UPDATE sqlite_sequence SET seq = max(seq, :floor) WHERE name = 'request_candidates'"), {"floor": floor}
    )
    if raised.rowcount == 0:
        connection.execute(
            sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES ('request_candidates', :floor)"), {"floor": floor}
        )


def downgrade() -> None:
    # Older builds read this schema unchanged, and keeping it means their ids stay unique too.
    pass
