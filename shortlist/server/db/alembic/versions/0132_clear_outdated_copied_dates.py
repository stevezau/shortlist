"""Clear a copied watch date on a title the account has watched again since the copy.

A watch copied from another account keeps its original date in `source_viewed_at`, which every reader prefers to
Plex's own `viewed_at`. Rows watched again before the sync learnt to clear it still hold the old date. Plex's date
is unchanged since, so no later sync would clear them.

"Watched again" means `viewed_at` is after `source_viewed_at` and more than a day after the last time Shortlist
is known to have written watches to that account: a copied play event, a watch state snapshot (taken or restored),
or the audit row of a real copy or undo. A row of an account with none of these cannot be told apart from the
copy's own write, so it keeps its copied date.

Revision ID: 0132
Revises: 0131
"""

from __future__ import annotations

from alembic import op

revision = "0132"
down_revision = "0131"
branch_labels = None
depends_on = None

#: The margin after the last known write: an interrupted copy goes on writing for hours after its snapshot.
_MARGIN_DAYS = 1


def upgrade() -> None:
    # MATERIALIZED: SQLite would otherwise work out the last write again for every title it checks.
    op.execute(
        f"""
        WITH writes(user_id, at) AS (
            SELECT users.id, watch_events.created_at
              FROM watch_events JOIN users ON users.plex_account_id = watch_events.plex_account_id
             WHERE watch_events.source = 'transfer'
            UNION ALL
            SELECT user_id, taken_at FROM watch_state_snapshots
            UNION ALL
            SELECT user_id, restored_at FROM watch_state_snapshots WHERE restored_at IS NOT NULL
            UNION ALL
            SELECT json_extract(message, '$.to_user_id'), ts FROM events
             WHERE scope IN ('watching_account.transfer', 'watching_account.undo')
               AND json_extract(message, '$.dry_run') IS NOT 1
        ),
        last_write(user_id, day) AS MATERIALIZED (SELECT user_id, MAX(julianday(at)) FROM writes GROUP BY user_id)
        UPDATE watched_titles SET source_viewed_at = NULL
         WHERE julianday(viewed_at) > julianday(source_viewed_at)
           AND julianday(viewed_at) > (
                   SELECT day + {_MARGIN_DAYS} FROM last_write WHERE last_write.user_id = watched_titles.user_id
               )
        """
    )


def downgrade() -> None:
    """No-op: the cleared dates were another account's, and `viewed_at` is this account's own."""
