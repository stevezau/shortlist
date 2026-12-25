"""Add `request_candidates.send_failed`: whether a stored `detail` is a send that was tried and failed.

Until now this was guessed from the message's opening words. Stored rows are classified once, with the openings
in use when this was written, so a failure already in the inbox keeps its protection against being replaced by a
note about why nothing was sent. A sent row's `detail` is the app's answer to a send that worked, so those are left
False.

Revision ID: 0130
Revises: 0129
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0130"
down_revision = "0129"
branch_labels = None
depends_on = None

#: How every note about why nothing was sent opened, including wordings since replaced.
_NOTE_OPENINGS = (
    "auto-send is off",
    "this row's own limit",
    "on an Arr exclusion list",
    "on the blocklist",
    "held by your request filter",
    "Radarr isn't fully set up",
    "Sonarr isn't fully set up",
    "Overseerr isn't connected",
    "no TheTVDB id",
    "not possible through Overseerr",
    "refused when last sent",
    "couldn't reach TMDB to look up",
    "Couldn't read this show's season list",
    "Overseerr can't take",
    "TMDB lists no seasons",
    "Nothing was sent",
    "the run was stopped",
    "wanted by fewer than",
    "rated below",
    "rating below",
    "over your per-run limit",
    "demand below",
    "max_per_run",
)


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("request_candidates")}


def upgrade() -> None:
    if "send_failed" not in _columns():
        op.add_column(
            "request_candidates", sa.Column("send_failed", sa.Boolean, nullable=False, server_default=sa.text("0"))
        )
    rows = sa.table(
        "request_candidates",
        sa.column("status", sa.String),
        sa.column("detail", sa.String),
        sa.column("send_failed", sa.Boolean),
    )
    # `substr`, not LIKE: LIKE ignores case in SQLite and reads `_` in "max_per_run" as any character.
    note = sa.or_(*(sa.func.substr(rows.c.detail, 1, len(opening)) == opening for opening in _NOTE_OPENINGS))
    op.execute(
        rows.update().where(rows.c.status != "sent", rows.c.detail != "", sa.not_(note)).values(send_failed=True)
    )


def downgrade() -> None:
    if "send_failed" in _columns():
        op.drop_column("request_candidates", "send_failed")
