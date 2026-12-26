"""Create the indexes an interrupted upgrade left out.

Migrations were not atomic before this revision: a container stopped between a revision's CREATE TABLE and its
CREATE INDEX kept the table, and the next boot saw it and skipped the index for good, unique indexes
included. `env.py` now rolls such a revision back, which cannot help a database it already happened to.

Every index of the schema at 0121 is listed rather than only those of the revisions that can lose one:
an index that is there costs one lookup. Rows an earlier upgrade failed to backfill are left as they
are, because nothing tells them apart from a value the owner chose later.

Revision ID: 0122
Revises: 0121
"""

from __future__ import annotations

from typing import NamedTuple

import sqlalchemy as sa
from alembic import op
from loguru import logger

revision = "0122"
down_revision = "0121"
branch_labels = None
depends_on = None


class _Index(NamedTuple):
    name: str
    table: str
    columns: tuple[str, ...]
    unique: bool = False
    where: str | None = None


_INDEXES = (
    _Index("ix_assistant_changes_expires_at", "assistant_changes", ("expires_at",)),
    _Index("ix_assistant_changes_grant_id", "assistant_changes", ("grant_id",)),
    _Index("ix_assistant_consent_flows_owner_account_id", "assistant_consent_flows", ("owner_account_id",)),
    _Index("ix_assistant_grants_client_id", "assistant_grants", ("client_id",)),
    _Index("ix_assistant_grants_owner_account_id", "assistant_grants", ("owner_account_id",)),
    _Index("ix_assistant_local_credentials_grant_id", "assistant_local_credentials", ("grant_id",)),
    _Index("ix_assistant_oauth_codes_client_id", "assistant_oauth_codes", ("client_id",)),
    _Index("ix_assistant_oauth_codes_grant_id", "assistant_oauth_codes", ("grant_id",)),
    _Index("ix_assistant_oauth_token_family", "assistant_oauth_tokens", ("refresh_family_id", "issued_at")),
    _Index("ix_assistant_oauth_tokens_client_id", "assistant_oauth_tokens", ("client_id",)),
    _Index("ix_assistant_oauth_tokens_grant_id", "assistant_oauth_tokens", ("grant_id",)),
    _Index("ix_assistant_oauth_tokens_refresh_family_id", "assistant_oauth_tokens", ("refresh_family_id",)),
    _Index("ix_assistant_operation_keys_operation_id", "assistant_operation_keys", ("operation_id",)),
    _Index("ix_assistant_operations_grant_created", "assistant_operations", ("grant_id", "created_at")),
    _Index("ix_assistant_request_dispatch_operation", "assistant_request_dispatches", ("operation_id", "status")),
    _Index("ix_assistant_request_dispatches_status", "assistant_request_dispatches", ("status",)),
    _Index("ix_assistant_run_calls_run_status", "assistant_run_calls", ("run_id", "status")),
    _Index("ix_collections_slug", "collections", ("slug",), unique=True),
    _Index("ix_deliveries_rating_key", "deliveries", ("rating_key",)),
    _Index("ix_events_scope", "events", ("scope",)),
    _Index("ix_events_ts", "events", ("ts",)),
    _Index("ix_jobs_created_at", "jobs", ("created_at",)),
    _Index("ix_jobs_kind", "jobs", ("kind",)),
    _Index("ix_jobs_status", "jobs", ("status",)),
    _Index("uq_jobs_operation_effect", "jobs", ("operation_id", "effect_key"), unique=True),
    _Index("ix_picks_collection_slug", "picks", ("collection_slug",)),
    _Index("ix_picks_created_at", "picks", ("created_at",)),
    _Index("ix_picks_finished_at", "picks", ("finished_at",)),
    _Index("ix_picks_run_id", "picks", ("run_id",)),
    _Index("ix_picks_user_created", "picks", ("user_id", "created_at")),
    _Index("ix_picks_user_id", "picks", ("user_id",)),
    _Index("ix_picks_user_title_dates", "picks", ("user_id", "tmdb_id", "media_type", "created_at", "watched_at")),
    _Index("ix_picks_watched_at", "picks", ("watched_at",)),
    _Index("ix_request_candidates_status", "request_candidates", ("status",)),
    _Index("ix_request_candidates_tmdb_id", "request_candidates", ("tmdb_id",)),
    _Index("ix_restriction_snapshots_user_id", "restriction_snapshots", ("user_id",)),
    _Index(
        "ix_row_delivery_identity_time",
        "row_delivery_snapshots",
        ("user_slug", "collection_slug", "library_key", "delivered_at"),
    ),
    _Index("ix_run_log_lines_run_id", "run_log_lines", ("run_id",)),
    _Index("ix_theme_history_target", "theme_history", ("collection_id", "user_id", "state")),
    _Index("ix_themes_slug", "themes", ("slug",), unique=True),
    _Index("ix_users_group_code", "users", ("group_code",), unique=True),
    _Index("ix_users_plex_account_id", "users", ("plex_account_id",), unique=True),
    _Index("ix_users_slug", "users", ("slug",), unique=True),
    _Index("ux_users_seerr_user_id", "users", ("seerr_user_id",), unique=True, where="seerr_user_id != 0"),
    _Index("ix_watch_events_plex_account_id", "watch_events", ("plex_account_id",)),
    _Index("ix_watch_events_rating_key", "watch_events", ("rating_key",)),
    _Index("ix_watch_events_show_rating_key", "watch_events", ("show_rating_key",)),
    _Index("ix_watch_events_viewed_at", "watch_events", ("viewed_at",)),
    _Index("ix_watch_sessions_plex_account_id", "watch_sessions", ("plex_account_id",)),
    _Index("ix_watch_sessions_rating_key", "watch_sessions", ("rating_key",)),
    _Index("ix_watch_sessions_session_key", "watch_sessions", ("session_key",)),
    _Index("ix_watch_sessions_show_rating_key", "watch_sessions", ("show_rating_key",)),
    _Index("ix_watch_sessions_started_at", "watch_sessions", ("started_at",)),
    _Index("ix_watch_state_snapshots_job_id", "watch_state_snapshots", ("job_id",)),
    _Index("ix_watch_state_snapshots_user_id", "watch_state_snapshots", ("user_id",)),
    _Index("ix_watch_sync_state_user_id", "watch_sync_state", ("user_id",)),
    _Index("ix_watched_titles_tmdb_id", "watched_titles", ("tmdb_id",)),
    _Index("ix_watched_titles_user_id", "watched_titles", ("user_id",)),
    _Index("ix_watched_titles_user_viewed", "watched_titles", ("user_id", "viewed_at")),
)


def _has_duplicates(index: _Index) -> bool:
    """Whether the rows already break this unique index. NULLs never collide in SQLite."""
    filled = [f"{column} IS NOT NULL" for column in index.columns]
    if index.where:
        filled.append(index.where)
    columns = ", ".join(index.columns)
    query = f"SELECT 1 FROM {index.table} WHERE {' AND '.join(filled)} GROUP BY {columns} HAVING COUNT(*) > 1 LIMIT 1"
    return op.get_bind().execute(sa.text(query)).first() is not None


def upgrade() -> None:
    present = set(op.get_bind().scalars(sa.text("SELECT name FROM sqlite_master WHERE type = 'index'")))
    for index in _INDEXES:
        if index.name in present:
            continue
        # A missing unique index may have let duplicates in. Failing here would stop every boot.
        if index.unique and _has_duplicates(index):
            logger.error(
                "could not create the unique index {}: {} holds duplicate values of {}",
                index.name,
                index.table,
                ", ".join(index.columns),
            )
            continue
        logger.warning("creating index {}, which an earlier upgrade left out", index.name)
        op.create_index(
            index.name,
            index.table,
            list(index.columns),
            unique=index.unique,
            sqlite_where=sa.text(index.where) if index.where else None,
        )


def downgrade() -> None:
    # Every index belongs to an earlier revision, whose downgrade drops it.
    pass
