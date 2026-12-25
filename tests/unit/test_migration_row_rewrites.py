"""Seeded before/after tests for the data migrations that predate the habit of writing one.

Each builds the database at the migration's parent, writes rows in the shape the product wrote at the
time, runs the one migration and reads them back.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, db_file, upgrade_to
from tests.unit.test_migrations import _write_setting

STAMP = "2026-08-01 00:00:00"


@contextmanager
def _database(config_dir: Path) -> Iterator[sqlite3.Connection]:
    """A committed, closed-on-exit connection to the migrated database."""
    with closing(sqlite3.connect(db_file(config_dir))) as conn, conn:
        yield conn


def _settings(config_dir: Path) -> dict:
    with _database(config_dir) as conn:
        return {key: json.loads(value)["v"] for key, value in conn.execute("SELECT key, value FROM settings")}


def test_0034_moves_an_ollama_install_onto_the_openai_compatible_provider(tmp_path: Path):
    cfg = alembic_config(tmp_path)
    upgrade_to(cfg, "0033")
    _write_setting(tmp_path, "curator.provider", "ollama")
    _write_setting(tmp_path, "curator.ollama_url", "http://ollama.invalid:11434/")

    command.upgrade(cfg, "0034")

    settings = _settings(tmp_path)
    assert settings["curator.provider"] == "openai_compatible"
    assert settings["curator.openai_base_url"] == "http://ollama.invalid:11434/v1"


def test_0042_gives_friends_the_placement_each_row_already_had(tmp_path: Path):
    cfg = alembic_config(tmp_path)
    upgrade_to(cfg, "0041")
    with _database(tmp_path) as conn:
        # The 0001 baseline creates the column from today's models, so the migration would return early. An
        # install of the time did not have it.
        conn.execute("ALTER TABLE collections DROP COLUMN placement_friends")
        conn.execute("UPDATE collections SET placement = 'library'")

    command.upgrade(cfg, "0042")

    with _database(tmp_path) as conn:
        placements = set(conn.execute("SELECT placement, placement_friends FROM collections"))
    assert placements == {("library", "library")}


def test_0054_spells_warning_events_in_full(tmp_path: Path):
    cfg = alembic_config(tmp_path)
    upgrade_to(cfg, "0053")
    with _database(tmp_path) as conn:
        conn.executemany(
            "INSERT INTO events (ts, level, scope, message) VALUES (?, ?, 'run', '{}')",
            [(STAMP, level) for level in ("warn", "warning", "info", "error")],
        )

    command.upgrade(cfg, "0054")

    with _database(tmp_path) as conn:
        levels = [level for (level,) in conn.execute("SELECT level FROM events ORDER BY id")]
    assert levels == ["warning", "warning", "info", "error"]


def test_0067_deletes_the_agregarr_credentials_and_nothing_else(tmp_path: Path):
    cfg = alembic_config(tmp_path)
    upgrade_to(cfg, "0066")
    _write_setting(tmp_path, "agregarr.url", "http://agregarr.invalid")
    _write_setting(tmp_path, "agregarr.apikey", "not-a-real-key")
    _write_setting(tmp_path, "curator.provider", "anthropic")

    command.upgrade(cfg, "0067")

    settings = _settings(tmp_path)
    assert not {"agregarr.url", "agregarr.apikey"} & set(settings)
    assert settings["curator.provider"] == "anthropic"


def test_0077_clears_a_series_percentage_and_keeps_a_films(tmp_path: Path):
    cfg = alembic_config(tmp_path)
    upgrade_to(cfg, "0076")
    with _database(tmp_path) as conn:
        conn.executemany(
            "INSERT INTO picks (run_id, user_id, tmdb_id, media_type, rating_key, rank, collection_slug,"
            " section_key, library, title, reason, created_at, max_percent)"
            " VALUES (NULL, 1, ?, ?, ?, 1, 'picked', '1', 'Library', 'A title', 'a reason', ?, ?)",
            [(1, "show", 101, STAMP, 100), (2, "movie", 102, STAMP, 40)],
        )

    command.upgrade(cfg, "0077")

    with _database(tmp_path) as conn:
        percents = dict(conn.execute("SELECT media_type, max_percent FROM picks"))
    assert percents == {"show": None, "movie": 40}


def test_0123_drops_the_second_copy_of_the_token_and_keeps_the_link(tmp_path: Path):
    cfg = alembic_config(tmp_path)
    upgrade_to(cfg, "0122")
    with _database(tmp_path) as conn:
        conn.execute(
            "INSERT INTO server (machine_id, name, url, token_enc, version, owner_account_id, plex_pass, capabilities) "
            "VALUES ('m1', 'Home', 'http://pms:32400', 'ciphertext', '1.43.3', 42, 1, '{}')"
        )

    command.upgrade(cfg, "0123")

    with _database(tmp_path) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(server)")]
        stored = conn.execute("SELECT machine_id, url, owner_account_id FROM server").fetchall()
    assert columns == ["id", "machine_id", "url", "owner_account_id"]
    assert stored == [("m1", "http://pms:32400", 42)]


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        (
            {"curator.provider": "ollama"},
            {"curator.provider": "openai_compatible", "curator.openai_base_url": "http://localhost:11434"},
        ),
        (
            {"curator.provider": "openai_compatible", "curator.ollama_url": "http://nas:11434"},
            {"curator.provider": "openai_compatible", "curator.openai_base_url": "http://nas:11434"},
        ),
        (
            {
                "curator.provider": "openai_compatible",
                "curator.ollama_url": "http://old:11434",
                "curator.openai_base_url": "http://llama:8080/v1",
            },
            {"curator.provider": "openai_compatible", "curator.openai_base_url": "http://llama:8080/v1"},
        ),
        ({"curator.provider": ""}, {"curator.provider": "none"}),
        # Another provider never read the old address, and must not be pointed at it.
        ({"curator.provider": "openai", "curator.ollama_url": "http://nas:11434"}, {"curator.provider": "openai"}),
        ({"runs.retention": 100}, {"runs.retention": 0}),
        ({"events.retention": 100}, {"events.retention": 0}),
        ({"runs.retention": 24}, {"runs.retention": 24}),
        ({}, {}),
    ],
    ids=[
        "ollama-by-default-address",
        "local-on-the-old-key",
        "local-with-both",
        "blank-provider",
        "hosted-provider",
        "old-run-count",
        "old-event-count",
        "months",
        "nothing-saved",
    ],
)
def test_0124_converts_settings_older_versions_saved(tmp_path: Path, saved: dict, expected: dict):
    cfg = alembic_config(tmp_path)
    upgrade_to(cfg, "0123")
    with _database(tmp_path) as conn:
        conn.execute("DELETE FROM settings")
    for key, value in saved.items():
        _write_setting(tmp_path, key, value)

    command.upgrade(cfg, "0124")

    assert _settings(tmp_path) == expected


def test_0124_renames_the_generate_poster_mode_and_fills_blank_pick_rows(tmp_path: Path):
    cfg = alembic_config(tmp_path)
    upgrade_to(cfg, "0123")
    with _database(tmp_path) as conn:
        conn.execute("UPDATE collections SET poster = ?", (json.dumps({"mode": "generate", "title": "Hi"}),))
        conn.executemany(
            "INSERT INTO picks (user_id, tmdb_id, media_type, rating_key, rank, collection_slug, section_key, "
            "library, title, reason, sources, affinity, created_at) "
            "VALUES (1, ?, 'movie', 1, 1, ?, '', '', 'T', '', '', 1.0, ?)",
            [(1, "", STAMP), (2, "gems", STAMP)],
        )

    command.upgrade(cfg, "0124")

    with _database(tmp_path) as conn:
        posters = [json.loads(poster) for (poster,) in conn.execute("SELECT poster FROM collections")]
        slugs = conn.execute("SELECT collection_slug FROM picks ORDER BY tmdb_id").fetchall()
    assert posters == [{"mode": "ai", "title": "Hi"}]
    assert slugs == [("picked",), ("gems",)]
