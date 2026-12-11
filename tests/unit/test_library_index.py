"""`section_index` keeps a finished scan even when the run's cache cannot take it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services import library_index
from tests.db_helpers import disposing_engine

SECTIONS = [
    SimpleNamespace(key="1", type="movie", title="Movies"),
    SimpleNamespace(key="2", type="show", title="TV Shows"),
]


@pytest.fixture
def sessions(tmp_path: Path):
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        yield make_session_factory(engine)


class _LockedCache:
    def get(self, key):
        return None

    def set(self, key, value, ttl):
        raise RuntimeError("database is locked")


def test_a_cache_write_that_fails_still_returns_and_holds_the_scan():
    plex = MagicMock()
    plex.section_signature.return_value = "sig"
    plex.build_library_index.return_value = {1: 101}
    section = SimpleNamespace(key="1", title="Movies")

    first = library_index.section_index(plex, _LockedCache(), section)
    second = library_index.section_index(plex, _LockedCache(), section)

    assert first == second == {1: 101}
    assert plex.build_library_index.call_count == 1
