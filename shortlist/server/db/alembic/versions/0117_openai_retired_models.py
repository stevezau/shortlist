"""Move installs off the OpenAI models that shut down, onto gpt-6-luna.

gpt-4o-mini and gpt-4.1-mini shut down on 14 Jan 2027 and gpt-5-mini on 11 Dec 2026. OpenAI names
gpt-6-luna as the replacement for the first two and gpt-6.1-terra for gpt-5-mini, but terra costs
2.5-4x what gpt-5-mini did, so gpt-5-mini also moves to gpt-6-luna (owner decision, 2026-12-02): an
owner who wants terra picks it in Settings. The setup wizard saved `curator.model` explicitly, so
changing the engine default does nothing for an install that already has one of these.

Only `curator.provider = openai` is touched: an OpenAI-compatible, Ollama or LM Studio server may serve
a model that happens to share one of these names, and it is not ours to rename. Any other model value
is the owner's choice and stays as it is.

Revision ID: 0117
Revises: 0116
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0117"
down_revision = "0116"
branch_labels = None
depends_on = None

_REPLACEMENTS = {
    "gpt-4o-mini": "gpt-6-luna",
    "gpt-4o-mini-2024-07-18": "gpt-6-luna",
    "gpt-4.1-mini": "gpt-6-luna",
    "gpt-4.1-mini-2025-04-14": "gpt-6-luna",
    "gpt-5-mini": "gpt-6-luna",
    "gpt-5-mini-2025-08-07": "gpt-6-luna",
}


def _setting(conn, key: str) -> str:
    """A settings value as text, or "" when unset or not a string. Values are stored as `{"v": ...}`."""
    row = conn.execute(sa.text("SELECT value FROM settings WHERE key = :k"), {"k": key}).scalar()
    if not row:
        return ""
    try:
        value = json.loads(row).get("v")
    except (ValueError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def upgrade() -> None:
    conn = op.get_bind()
    if _setting(conn, "curator.provider") != "openai":
        return
    replacement = _REPLACEMENTS.get(_setting(conn, "curator.model"))
    if replacement is None:
        return
    conn.execute(
        sa.text("UPDATE settings SET value = :v, updated_at = :now WHERE key = 'curator.model'"),
        {"v": json.dumps({"v": replacement}), "now": datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")},
    )


def downgrade() -> None:
    """No-op: the old model id is not recoverable, and those models are shut down or about to be."""
