"""0145 drops the folder paths and the clip limit of "Row in Plex"."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, run_migrations, upgrade_to, write_setting

pytestmark = pytest.mark.real_migrations

DROPPED = {
    "trailers.movie_path": "/clips/films",
    "trailers.movie_plex_path": "/data/clips/films",
    "trailers.show_path": "/clips/tv",
    "trailers.show_plex_path": "/data/clips/tv",
    "trailers.max_titles": 50,
}
KEPT = {"trailers.clip_heading": "Not here yet", "trailers.clip_line": "Ask for it"}


def _before(tmp_path: Path) -> None:
    upgrade_to(alembic_config(tmp_path), "0144")
    for key, value in (DROPPED | KEPT).items():
        write_setting(tmp_path, key, value)


def _trailer_settings(tmp_path: Path) -> dict:
    with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
        rows = con.execute("SELECT key, value FROM settings WHERE key LIKE 'trailers.%'")
        return {key: json.loads(value)["v"] for key, value in rows}


def test_the_paths_and_the_limit_go_and_the_clip_wording_stays(tmp_path):
    _before(tmp_path)

    run_migrations(tmp_path)

    assert _trailer_settings(tmp_path) == KEPT


def test_running_it_again_changes_nothing(tmp_path):
    _before(tmp_path)
    run_migrations(tmp_path)

    command.downgrade(alembic_config(tmp_path), "0144")
    run_migrations(tmp_path)

    assert _trailer_settings(tmp_path) == KEPT
