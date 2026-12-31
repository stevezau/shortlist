"""0146 adds what a Watchlist title's person has been told: titles already on file start as not looked up."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, columns, run_migrations, upgrade_to

pytestmark = pytest.mark.real_migrations

ADDED = {"arrival", "arrived_at", "arrived_told_at", "asked_told_at"}


def _titles(tmp_path: Path, picked: str) -> list[tuple]:
    with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
        return con.execute(f"SELECT {picked} FROM watchlist_titles").fetchall()


def test_titles_on_file_are_kept_and_start_as_not_looked_up(tmp_path: Path):
    upgrade_to(alembic_config(tmp_path), "0145")
    with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
        con.execute(
            "INSERT INTO watchlist_titles (user_id, tmdb_id, media, title, first_seen_at) "
            "VALUES (1, 949, 'movie', 'Heat', '2026-12-31 00:00:00')"
        )
        con.commit()
    before = _titles(tmp_path, "id, user_id, tmdb_id, title, first_seen_at")

    run_migrations(tmp_path)

    assert _titles(tmp_path, "id, user_id, tmdb_id, title, first_seen_at") == before
    assert _titles(tmp_path, "arrival, arrived_at, arrived_told_at, asked_told_at") == [("", None, None, None)]


def test_going_back_drops_them_and_forward_again_works(tmp_path: Path):
    run_migrations(tmp_path)
    assert columns(tmp_path, "watchlist_titles").keys() >= ADDED

    command.downgrade(alembic_config(tmp_path), "0145")
    assert not columns(tmp_path, "watchlist_titles").keys() & ADDED

    run_migrations(tmp_path)
    assert columns(tmp_path, "watchlist_titles").keys() >= ADDED
