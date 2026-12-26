"""0130 classifies the inbox reasons already stored, so a failed send keeps its protection."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from tests.migration_helpers import alembic_config, run_migrations, upgrade_to

_ROWS = [
    # tmdb_id, status, detail, send_failed
    (1, "pending", "Sonarr GET /lookup returned HTTP 503", 1),
    (2, "rejected", "Radarr could not find this title", 1),
    (3, "pending", "over your per-run limit of 5", 0),
    (4, "pending", "rating below auto_min_rating (7.5)", 0),
    (5, "pending", "held by your request filter: genre Music", 0),
    (6, "pending", "max_per_run (5) already filled", 0),
    (7, "pending", "", 0),
    (8, "sent", "Added to Radarr", 0),
    # The note openings are matched exactly, not the way LIKE reads them.
    (9, "pending", "maxXperXrun went wrong", 1),
]


def test_stored_failures_are_marked_and_notes_are_not(tmp_path: Path):
    upgrade_to(alembic_config(tmp_path), "0129")
    with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
        columns = {row[1]: row for row in con.execute("PRAGMA table_info(request_candidates)")}
        # Every column the schema insists on and has no default for, whatever it is.
        required = [name for name, row in columns.items() if row[3] and row[4] is None and not row[5]]
        for tmdb_id, status, detail, _ in _ROWS:
            values = {name: "[]" if name in ("tags", "wanters", "why") else 0 for name in required}
            values |= {"tmdb_id": tmdb_id, "media_type": "movie", "title": "A Film", "status": status, "detail": detail}
            con.execute(
                f"INSERT INTO request_candidates ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                list(values.values()),
            )
        con.commit()

    run_migrations(tmp_path)

    with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
        marked = con.execute("SELECT tmdb_id, send_failed FROM request_candidates ORDER BY tmdb_id").fetchall()
    assert marked == [(tmdb_id, failed) for tmdb_id, _, _, failed in _ROWS]
