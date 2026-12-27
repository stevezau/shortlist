"""Let the Rows page, a row's results and the dashboard read `picks` from an index alone.

`picks` is never pruned, so reading the rows behind an index gets slower every night. Three reads did:

- a row's results, its runs and its first and last delivery, through indexes on the slug and the run alone;
- the dashboard's "days to watch" and what each person finished, whose index lacked `sources` and `finished_at`;
- when a shared row last delivered, which read every delivery snapshot and its titles.

Revision ID: 0139
Revises: 0138
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0139"
down_revision = "0138"
branch_labels = None
depends_on = None

_SLUG = ("ix_picks_collection_slug", "picks", ["collection_slug"])
_ROW = (
    "ix_picks_row_results",
    "picks",
    [
        "collection_slug",
        "created_at",
        "user_id",
        "tmdb_id",
        "media_type",
        "watched_at",
        "finished_at",
        "library",
        "sources",
    ],
)
_RUN = ("ix_picks_run_id", "picks", ["run_id"])
_RUN_ROW = ("ix_picks_run_row", "picks", ["run_id", "collection_slug"])
_DATES = ["user_id", "tmdb_id", "media_type", "created_at", "watched_at"]
_TITLE_DATES = ("ix_picks_user_title_dates", "picks", _DATES)
_TITLE_DATES_FINISHED = ("ix_picks_user_title_dates", "picks", [*_DATES, "finished_at", "sources"])
_SHARED = (
    "ix_row_delivery_shared",
    "row_delivery_snapshots",
    ["shared", "collection_slug", "source_key", "delivered_at"],
)


def _held(table: str) -> dict[str, list]:
    return {index["name"]: index["column_names"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def _drop(name: str, table: str) -> None:
    if name in _held(table):
        op.drop_index(name, table_name=table)


def _build(name: str, table: str, columns: list[str]) -> None:
    if _held(table).get(name) == columns:
        return
    _drop(name, table)
    op.create_index(name, table, columns)


def upgrade() -> None:
    for index in (_ROW, _RUN_ROW, _TITLE_DATES_FINISHED, _SHARED):
        _build(*index)
    # `_ROW` starts with the slug and `_RUN_ROW` with the run, so they answer everything these two did.
    for index in (_SLUG, _RUN):
        _drop(*index[:2])


def downgrade() -> None:
    for index in (_SLUG, _RUN, _TITLE_DATES):
        _build(*index)
    for index in (_ROW, _RUN_ROW, _SHARED):
        _drop(*index[:2])
