"""An AI plan is one of the AI providers: ``curator.provider`` gains "plan".

A plan used to sit beside the provider and do only some jobs. Now exactly one AI is in use.

- A plan signed in and no provider set: the plan is the AI. One a dev build saved while still waiting for the owner's
  answer (``undecided``) is left out.
- A provider set: it stays, and the plan stays signed in.
- The consent to use a plan on a schedule is read by nothing now, so it is dropped.
- A Google AI or Grok sign-in counts as no plan: those are no longer offered, so its record is dropped.

Revision ID: 0144
Revises: 0143
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0144"
down_revision = "0143"
branch_labels = None
depends_on = None

_PROGRAMS = ("codex", "claude", "copilot")
_REMOVED = ("google", "grok")
_CONSENT_FIELDS = ("background", "background_at", "undecided")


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


def upgrade() -> None:
    conn = op.get_bind()
    program = _setting(conn, "plans.program")
    if isinstance(program, dict) and program.get("id") in _REMOVED:
        conn.execute(sa.text("DELETE FROM settings WHERE key = 'plans.program'"))
    program = program if isinstance(program, dict) and program.get("id") in _PROGRAMS else None
    consent = _setting(conn, "chatgpt.consent")
    consent = consent if isinstance(consent, dict) else {}
    if _setting(conn, "chatgpt.connection"):
        signed_in = not consent.get("undecided")
    else:
        signed_in = program is not None and not program.get("undecided")
    if signed_in and str(_setting(conn, "curator.provider") or "").strip().lower() in ("", "none", "null"):
        _save(conn, "curator.provider", "plan")
    # An undecided one keeps its mark, so that going back and upgrading again reads it the same way.
    if program is not None and not program.get("undecided") and any(field in program for field in _CONSENT_FIELDS):
        _save(conn, "plans.program", {k: v for k, v in program.items() if k not in _CONSENT_FIELDS})
    if not consent.get("undecided"):
        conn.execute(sa.text("DELETE FROM settings WHERE key = 'chatgpt.consent'"))


def downgrade() -> None:
    conn = op.get_bind()
    if _setting(conn, "curator.provider") == "plan":
        _save(conn, "curator.provider", "none")
