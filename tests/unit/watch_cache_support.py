"""A watch cache database and a fake server to sync it from."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from shortlist.engine.clients.plex_pms import WatchedRead
from shortlist.engine.models import MediaType, WatchedItem
from shortlist.server.db.models import User
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.on_server import OnServer
from tests.db_helpers import disposing_engine

SECTION = "1"


@pytest.fixture
def sessions(tmp_path: Path):
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        yield make_session_factory(engine)


@pytest.fixture
def user_id(sessions):
    with sessions() as session:
        user = User(username="sarah", slug="sarah", plex_account_id=1, user_type="shared", enabled=True)
        session.add(user)
        session.commit()
        return user.id


def profile():
    return SimpleNamespace(username="sarah", slug="sarah")


_SAME_AS_TMDB = object()


def watched(title: str, *, tmdb_id: int, days_ago: float = 1, rating_key=_SAME_AS_TMDB) -> WatchedItem:
    """A watched title. `rating_key=None` really means none — the default mirrors tmdb_id."""
    return WatchedItem(
        title=title,
        media_type=MediaType.MOVIE,
        watched_at=datetime.now(UTC) - timedelta(days=days_ago),
        tmdb_id=tmdb_id,
        rating_key=tmdb_id if rating_key is _SAME_AS_TMDB else rating_key,
    )


def sync(
    cache,
    sessions,
    user_id,
    items=(),
    *,
    reader=None,
    media_type=MediaType.MOVIE,
    repair_dates=None,
    reconcile=False,
    section=SECTION,
    covers_window=True,
    library="",
    on_server=None,
    capture=None,
):
    """Run one section sync against a reader that returns `items`.

    `reader` replaces that reader, for a test about what the read itself does (raising, answering
    differently the second time, making no coverage claim). `items`, `covers_window` and `capture`
    are then unused.

    `capture` collects one entry per read made, so a test can count them.

    `covers_window` is the reader's claim that it saw the whole library. The cache deletes only after a
    read that makes it; pass False to model a truncated walk.

    A healthy PMS is this with its defaults: an un-watched title is simply absent from the next call. Whether
    the real `PlexClient.watched_titles` claims coverage only when it has it is covered against real HTTP in
    `test_clients_watched.py::TestWatchedWindowCoverage`.
    """

    def read():
        if capture is not None:
            capture.append("read")
        return WatchedRead(items=list(items), covers_window=covers_window)

    with sessions() as session:
        outcome = cache.sync_section(
            session,
            profile(),
            user_id,
            section,
            media_type,
            reader or read,
            library=library,
            repair_dates=repair_dates,
            reconcile=reconcile,
            on_server=on_server,
        )
        session.commit()
    return outcome


def server_with(*tmdb_ids: int, placeholders: tuple[int, ...] = ()) -> OnServer:
    """What the server holds: these titles as real items, and these rating keys as Agregarr placeholders."""
    return OnServer(titles=frozenset(tmdb_ids), placeholders=frozenset(placeholders))
