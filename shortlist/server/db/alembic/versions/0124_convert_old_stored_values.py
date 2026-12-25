"""Rewrite stored values that older versions saved, so nothing has to recognise them any more.

- A row's poster mode `generate` is `ai`, its name before the built-in text renderer.
- The AI provider `ollama` is `openai_compatible` (0034 rewrote it once, but the API went on accepting
  it), and a blank provider is `none`.
- An OpenAI-compatible provider with no `curator.openai_base_url` was using `curator.ollama_url`, or its
  default. That address is stored under the current key and the old key is deleted.
- The retention settings counted records before 1.0. A stored count above the 24 months now allowed
  kept everything, so it becomes 0, which says so.
- A pick made before rows had slugs has a blank `collection_slug`; it belongs to the default row.

Revision ID: 0124
Revises: 0123
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0124"
down_revision = "0123"
branch_labels = None
depends_on = None

_PROVIDERS = {"ollama": "openai_compatible", "": "none"}
#: The built-in value `curator.ollama_url` had, which an install that never saved one was calling.
_OLLAMA_DEFAULT_URL = "http://localhost:11434"
_MAX_RETENTION_MONTHS = 24


def _setting(conn, key: str) -> object:
    """A settings value, or None when unset. Values are stored as `{"v": ...}`."""
    row = conn.execute(sa.text("SELECT value FROM settings WHERE key = :k"), {"k": key}).scalar()
    if not row:
        return None
    try:
        return json.loads(row).get("v")
    except (ValueError, AttributeError):
        return None


def _save(conn, key: str, value: object) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO settings (key, value, updated_at) VALUES (:k, :v, :now) "
            "ON CONFLICT (key) DO UPDATE SET value = :v, updated_at = :now"
        ),
        {"k": key, "v": json.dumps({"v": value}), "now": datetime.now(UTC).replace(tzinfo=None).isoformat(sep=" ")},
    )


def _convert_provider(conn) -> None:
    provider = _setting(conn, "curator.provider")
    if isinstance(provider, str) and provider in _PROVIDERS:
        provider = _PROVIDERS[provider]
        _save(conn, "curator.provider", provider)
    if provider == "openai_compatible" and not str(_setting(conn, "curator.openai_base_url") or "").strip():
        old = str(_setting(conn, "curator.ollama_url") or "").strip()
        _save(conn, "curator.openai_base_url", old or _OLLAMA_DEFAULT_URL)
    conn.execute(sa.text("DELETE FROM settings WHERE key = 'curator.ollama_url'"))


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE collections SET poster = json_set(poster, '$.mode', 'ai') "
            "WHERE json_valid(poster) AND json_extract(poster, '$.mode') = 'generate'"
        )
    )
    _convert_provider(conn)
    for key in ("runs.retention", "events.retention"):
        retention = _setting(conn, key)
        if isinstance(retention, int) and retention > _MAX_RETENTION_MONTHS:
            _save(conn, key, 0)
    conn.execute(sa.text("UPDATE picks SET collection_slug = 'picked' WHERE collection_slug = ''"))


def downgrade() -> None:
    """No-op: every value written here is one the older version reads the same way."""
