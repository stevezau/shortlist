"""A run id is never issued twice.

SQLite's ordinary INTEGER PRIMARY KEY reuses the highest deleted id, so "Clear run history" restarted run ids
while the paid-call ledger, the queued requests, the change log, jobs and assistant operations still named the
old ones: a new run could be charged an old run's calls. `runs` takes AUTOINCREMENT, with its sequence seeded
above every id still on record.

Revision ID: 0124
Revises: 0123
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0124"
down_revision = "0123"
branch_labels = None
depends_on = None

#: Every place that keeps a run id after the run is gone.
_REFERENCES = (
    "SELECT max(id) FROM runs",
    "SELECT max(run_id) FROM assistant_run_calls",
    "SELECT max(first_seen_run_id) FROM request_candidates",
    "SELECT max(json_extract(message, '$.run_id')) FROM events WHERE json_valid(message)",
    "SELECT max(json_extract(payload, '$.run_id')) FROM jobs WHERE json_valid(payload)",
    "SELECT max(json_extract(result, '$.run_id')) FROM assistant_operations WHERE json_valid(result)",
)


def upgrade() -> None:
    connection = op.get_bind()
    # Rebuilding a referenced table with foreign keys on would cascade-delete its children.
    if connection.scalar(sa.text("PRAGMA foreign_keys")):
        raise RuntimeError("Rebuilding runs requires the dedicated Alembic connection (foreign_keys=OFF)")
    floor = 0
    for statement in _REFERENCES:
        value = connection.scalar(sa.text(statement))
        floor = max(floor, value if isinstance(value, int) else 0)
    table_sql = connection.scalar(sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'runs'"))
    if "AUTOINCREMENT" not in table_sql.upper():
        with op.batch_alter_table("runs", recreate="always", table_kwargs={"sqlite_autoincrement": True}):
            pass
    raised = connection.execute(
        sa.text("UPDATE sqlite_sequence SET seq = max(seq, :floor) WHERE name = 'runs'"), {"floor": floor}
    )
    if raised.rowcount == 0:
        connection.execute(sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES ('runs', :floor)"), {"floor": floor})


def downgrade() -> None:
    # Older builds read this schema unchanged, and keeping it means their ids stay unique too.
    pass
