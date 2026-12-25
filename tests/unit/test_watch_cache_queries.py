"""A section sync costs a fixed number of queries, and writes nothing when nothing changed."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy import event

from shortlist.server.services.watch_cache import WatchCache
from tests.unit.test_watch_cache import server_with, sessions, sync, user_id, watched  # noqa: F401

# ruff: noqa: F811 -- a test requests the imported fixtures by name, which reads as a redefinition

TITLES = 40


def _statements(sessions, run) -> list[str]:
    seen: list[str] = []

    def record(_conn, _cursor, statement, _parameters, _context, _executemany):
        seen.append(statement)

    engine = sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", record)
    try:
        run()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return seen


def test_an_unchanged_resync_does_not_query_or_update_per_title(sessions, user_id):
    at = datetime(2026, 1, 1, tzinfo=UTC)
    items = [replace(watched(f"Film {n}", tmdb_id=n), watched_at=at) for n in range(1, TITLES + 1)]
    on_server = server_with(*range(1, TITLES + 1))
    cache = WatchCache(sessions)

    def run():
        sync(cache, sessions, user_id, items, force_full=True, reconcile=True, on_server=on_server)

    run()
    statements = _statements(sessions, run)

    assert [s for s in statements if s.startswith("UPDATE watched_titles")] == []
    assert len([s for s in statements if "FROM watched_titles" in s]) == 1


def test_a_title_the_read_lists_twice_is_cached_once(sessions, user_id):
    items = [watched("Film", tmdb_id=1), watched("Film", tmdb_id=1)]
    cache = WatchCache(sessions)

    sync(cache, sessions, user_id, items, force_full=True)

    with sessions() as session:
        assert [row.title for row in cache.watched_set(session, user_id)] == ["Film"]
