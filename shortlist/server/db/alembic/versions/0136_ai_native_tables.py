"""Settings and tables for agent rows, watch-triggered refreshes, suggestions, offers, trailers, watchlists and missing
picks.

Every new column on `collections` and `users` defaults to off or empty (NULL where no value is a meaning of its
own), so an existing row and person behave as before.

Re-runnable because each step is guarded, per `tests/integration/test_migration_recovery.py`.

Revision ID: 0136
Revises: 0135
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0136"
down_revision = "0135"
branch_labels = None
depends_on = None

_TABLES = (
    "agent_runs",
    "ai_similar_lists",
    "suggestions",
    "pick_offers",
    "row_refreshes",
    "trailer_files",
    "trailer_picks",
    "watchlist_titles",
    "missing_picks",
)


def _collection_columns() -> list[sa.Column]:
    return [
        sa.Column("agent_prompt", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("agent_scope", sa.String(16), nullable=False, server_default="everyone"),
        sa.Column("agent_tools", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("agent_changes", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("agent_max_steps", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("agent_max_tokens", sa.Integer(), nullable=False, server_default="150000"),
        sa.Column("agent_max_searches", sa.Integer(), nullable=False, server_default="6"),
        sa.Column("agent_history", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("agent_ask_missing", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("popular_days", sa.Integer(), nullable=True),
        sa.Column("hide_watched", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("triggers", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column("trigger_gap_minutes", sa.Integer(), nullable=True),
        sa.Column("movie_night", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trailer_row", sa.Boolean(), nullable=False, server_default="0"),
    ]


def _user_columns() -> list[sa.Column]:
    return [sa.Column("email_picks", sa.Boolean(), nullable=True)]


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _cascade(column: str, target: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(column, sa.Integer(), sa.ForeignKey(target, ondelete="CASCADE"), nullable=nullable)


def _create_table(name: str, *items: sa.schema.SchemaItem) -> None:
    if not sa.inspect(op.get_bind()).has_table(name):
        op.create_table(name, sa.Column("id", sa.Integer(), primary_key=True), *items)


def _create_index(name: str, table: str, columns: list[str]) -> None:
    if name not in {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}:
        op.create_index(name, table, columns)


def _text(column: str, length: int) -> sa.Column:
    return sa.Column(column, sa.String(length), nullable=False, server_default=sa.text("''"))


def _count(column: str) -> sa.Column:
    return sa.Column(column, sa.Integer(), nullable=False, server_default="0")


def _time(column: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(column, sa.DateTime(timezone=True), nullable=nullable)


def _title() -> list[sa.Column]:
    return [sa.Column("tmdb_id", sa.Integer(), nullable=False), sa.Column("media", sa.String(16), nullable=False)]


def upgrade() -> None:
    for table, columns in (("collections", _collection_columns()), ("users", _user_columns())):
        existing = _columns(table)
        for column in columns:
            if column.name not in existing:
                op.add_column(table, column)

    _create_table(
        "agent_runs",
        _cascade("collection_id", "collections.id", nullable=True),
        _cascade("user_id", "users.id", nullable=True),
        sa.Column("theme_id", sa.Integer(), sa.ForeignKey("themes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("cause", sa.String(16), nullable=False),
        sa.Column("idea", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("steps", sa.JSON(), nullable=False, server_default="[]"),
        _count("tokens"),
        sa.Column("error", sa.String(255), nullable=True),
        _time("started_at"),
        _time("finished_at", nullable=True),
    )
    _create_table(
        "ai_similar_lists",
        *_title(),
        _text("model", 128),
        sa.Column("titles", sa.JSON(), nullable=False, server_default="[]"),
        _count("tokens"),
        _time("made_at"),
        sa.UniqueConstraint("tmdb_id", "media", name="uq_ai_similar_list_title"),
    )
    _create_table(
        "suggestions",
        sa.Column("kind", sa.String(32), nullable=False),
        _cascade("collection_id", "collections.id", nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
        _text("title", 255),
        _text("reason", 512),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        _time("made_at"),
        _time("decided_at", nullable=True),
    )
    _create_table(
        "pick_offers",
        _cascade("user_id", "users.id"),
        *_title(),
        _text("title", 512),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("channel", sa.String(16), nullable=False),
        _text("reason", 512),
        _time("offered_at"),
    )
    _create_index("ix_pick_offers_user_title", "pick_offers", ["user_id", "tmdb_id", "media"])
    _create_table(
        "row_refreshes",
        _cascade("collection_id", "collections.id"),
        _cascade("user_id", "users.id", nullable=True),
        sa.Column("cause", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(16), nullable=False),
        _count("added"),
        _count("removed"),
        _time("at"),
    )
    _create_index("ix_row_refreshes_target", "row_refreshes", ["collection_id", "user_id", "at"])
    _create_table(
        "trailer_files",
        *_title(),
        _text("title", 512),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("section_key", sa.String(64), nullable=False),
        _text("root", 1024),
        _text("plex_root", 1024),
        sa.Column("folder", sa.String(512), nullable=False),
        sa.Column("rating_key", sa.Integer(), nullable=True),
        sa.Column("state", sa.String(16), nullable=False, server_default="new"),
        _time("made_at"),
        _time("last_used_at"),
        sa.UniqueConstraint("tmdb_id", "media", name="uq_trailer_file_title"),
    )
    _create_table(
        "trailer_picks",
        _cascade("collection_id", "collections.id"),
        _cascade("user_id", "users.id"),
        *_title(),
        _text("title", 512),
        sa.Column("year", sa.Integer(), nullable=True),
        _text("reason", 255),
        _time("chosen_at"),
        sa.UniqueConstraint("collection_id", "user_id", "tmdb_id", "media", name="uq_trailer_pick"),
    )
    _create_table(
        "watchlist_titles",
        _cascade("user_id", "users.id"),
        *_title(),
        _text("title", 512),
        sa.Column("year", sa.Integer(), nullable=True),
        _time("first_seen_at"),
        _time("gone_at", nullable=True),
        sa.Column("before_switch", sa.Boolean(), nullable=False, server_default="0"),
        sa.UniqueConstraint("user_id", "tmdb_id", "media", name="uq_watchlist_title"),
    )
    _create_table(
        "missing_picks",
        _cascade("user_id", "users.id"),
        *_title(),
        _text("title", 512),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("rating", sa.Float(), nullable=False, server_default="0"),
        _count("votes"),
        _text("poster_path", 255),
        sa.Column("overview", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("genres", sa.JSON(), nullable=False, server_default="[]"),
        _text("seed_title", 512),
        sa.Column("score", sa.Float(), nullable=False, server_default="0"),
        _time("seen_at"),
        sa.UniqueConstraint("user_id", "tmdb_id", "media", name="uq_missing_pick"),
    )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in _TABLES:
        if inspector.has_table(table):
            op.drop_table(table)
    for table, columns in (("collections", _collection_columns()), ("users", _user_columns())):
        existing = _columns(table)
        for column in columns:
            if column.name in existing:
                op.drop_column(table, column.name)
