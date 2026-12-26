"""0136 adds the agent, trigger, offer, trailer and watchlist settings and tables, all off for existing rows."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, columns, db_file, indexes, insert, insert_user

pytestmark = pytest.mark.real_migrations

NEW_TABLES = (
    "agent_runs",
    "ai_similar_lists",
    "suggestions",
    "pick_offers",
    "row_refreshes",
    "trailer_files",
    "watchlist_titles",
    "missing_picks",
)

#: column -> the value an existing row reads after the upgrade.
ROW_DEFAULTS = {
    "agent_prompt": "",
    "agent_scope": "everyone",
    "agent_tools": "[]",
    "agent_changes": "[]",
    "agent_max_steps": 10,
    "agent_max_tokens": 150000,
    "agent_max_searches": 6,
    "agent_history": 50,
    "agent_ask_missing": 0,
    "popular_days": None,
    "hide_watched": 0,
    "triggers": "[]",
    "trigger_gap_minutes": None,
    "movie_night": 0,
    "ends_at": None,
    "trailer_row": 0,
}


def _seed_at_0135(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0135")
    with closing(sqlite3.connect(db_file(tmp_path))) as conn, conn:
        insert(conn, "collections", slug="kept", name="Kept row", size=7)
        insert_user(conn, 42, nickname="Saz")
    return cfg


def test_0136_keeps_existing_rows_and_people_and_gives_them_the_defaults(tmp_path):
    cfg = _seed_at_0135(tmp_path)

    command.upgrade(cfg, "0136")

    with closing(sqlite3.connect(db_file(tmp_path))) as conn:
        row = conn.execute(f"SELECT name, size, {', '.join(ROW_DEFAULTS)} FROM collections WHERE slug = 'kept'")
        assert row.fetchone() == ("Kept row", 7, *ROW_DEFAULTS.values())
        person = conn.execute("SELECT nickname, email_picks FROM users WHERE plex_account_id = 42")
        assert person.fetchone() == ("Saz", None)
    assert indexes(tmp_path, "pick_offers")["ix_pick_offers_user_title"] == ["user_id", "tmdb_id", "media"]
    assert indexes(tmp_path, "row_refreshes")["ix_row_refreshes_target"] == ["collection_id", "user_id", "at"]


def test_0136_downgrade_removes_what_it_added_and_can_be_upgraded_again(tmp_path):
    cfg = _seed_at_0135(tmp_path)
    command.upgrade(cfg, "0136")

    command.downgrade(cfg, "0135")

    assert not set(ROW_DEFAULTS) & set(columns(tmp_path, "collections"))
    assert "email_picks" not in columns(tmp_path, "users")
    assert not any(columns(tmp_path, table) for table in NEW_TABLES)
    with closing(sqlite3.connect(db_file(tmp_path))) as conn:
        assert conn.execute("SELECT name, size FROM collections WHERE slug = 'kept'").fetchone() == ("Kept row", 7)
    command.upgrade(cfg, "0136")
    assert all(columns(tmp_path, table) for table in NEW_TABLES)


@pytest.mark.parametrize("parent", ["collections", "users"])
def test_deleting_a_row_or_a_person_takes_their_refresh_records(tmp_path, parent):
    cfg = _seed_at_0135(tmp_path)
    command.upgrade(cfg, "0136")

    with closing(sqlite3.connect(db_file(tmp_path))) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        row_id = conn.execute("SELECT id FROM collections WHERE slug = 'kept'").fetchone()[0]
        user_id = conn.execute("SELECT id FROM users WHERE plex_account_id = 42").fetchone()[0]
        insert(conn, "row_refreshes", collection_id=row_id, user_id=user_id)

        conn.execute(f"DELETE FROM {parent} WHERE id = ?", (row_id if parent == "collections" else user_id,))

        assert conn.execute("SELECT count(*) FROM row_refreshes").fetchone() == (0,)
