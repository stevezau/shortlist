"""Add `run.partial` to a saved webhook alert list that has `run.failed`.

A run where only some people failed is sent as `run.partial`, so without this an owner who saved their own list
with `run.failed` stops hearing about those runs.

Revision ID: 0131
Revises: 0130
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0131"
down_revision = "0130"
branch_labels = None
depends_on = None

_KEY = "notify.webhook.events"


def upgrade() -> None:
    conn = op.get_bind()
    row = conn.execute(sa.text("SELECT value FROM settings WHERE key = :k"), {"k": _KEY}).scalar()
    try:
        events = json.loads(row)["v"]
    except (ValueError, TypeError, KeyError):
        return
    if not isinstance(events, list) or "run.failed" not in events or "run.partial" in events:
        return
    events.insert(events.index("run.failed"), "run.partial")
    conn.execute(
        sa.text("UPDATE settings SET value = :v, updated_at = :now WHERE key = :k"),
        {"k": _KEY, "v": json.dumps({"v": events}), "now": datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")},
    )


def downgrade() -> None:
    """No-op: the older version accepts `run.partial`, and an owner may have ticked it themselves."""
