"""0139 gives the reports indexes that hold every column they read."""

from __future__ import annotations

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, indexes

pytestmark = pytest.mark.real_migrations

_DATES = ["user_id", "tmdb_id", "media_type", "created_at", "watched_at"]


def test_0139_swaps_the_indexes_and_can_be_undone_and_run_again(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0138")
    before = indexes(tmp_path, "picks"), indexes(tmp_path, "row_delivery_snapshots")

    command.upgrade(cfg, "0139")
    picks = indexes(tmp_path, "picks")
    assert picks["ix_picks_row_results"][:2] == ["collection_slug", "created_at"]
    assert picks["ix_picks_user_title_dates"] == [*_DATES, "finished_at", "sources"]
    assert picks["ix_picks_run_row"] == ["run_id", "collection_slug"]
    assert not {"ix_picks_collection_slug", "ix_picks_run_id"} & set(picks)
    assert "ix_row_delivery_shared" in indexes(tmp_path, "row_delivery_snapshots")

    command.downgrade(cfg, "0138")
    assert (indexes(tmp_path, "picks"), indexes(tmp_path, "row_delivery_snapshots")) == before

    command.upgrade(cfg, "0139")
    assert indexes(tmp_path, "picks") == picks
