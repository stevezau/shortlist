"""`section_index` keeps a finished scan even when the run's cache cannot take it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shortlist.engine.models import MediaType
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services import library_index
from shortlist.server.services.watch_cache import OnServer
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


class TestOnServer:
    """`on_server`: what a person's libraries hold, from the libraries they can read."""

    @staticmethod
    def _plex(library: dict[str, dict[int, int]], trailers: dict[str, frozenset[int]] | None = None) -> MagicMock:
        plex = MagicMock()
        plex.section_signature.side_effect = lambda section: f"sig-{section.key}"
        plex.build_library_index.side_effect = lambda section, genre_counts=None: dict(library.get(section.key, {}))
        plex.placeholder_keys.side_effect = lambda key, _media: (trailers or {}).get(key, frozenset())
        return plex

    def test_an_unreadable_placeholder_list_is_could_not_tell(self, sessions):
        plex = self._plex({"1": {10: 100}})
        plex.placeholder_keys.side_effect = lambda key, _media: None

        assert library_index.on_server(plex, sessions, SECTIONS, MediaType.MOVIE) is None

    def test_an_unreadable_library_index_is_could_not_tell(self, sessions):
        plex = self._plex({})
        plex.build_library_index.side_effect = RuntimeError("scan failed")

        assert library_index.on_server(plex, sessions, SECTIONS, MediaType.MOVIE) is None

    def test_a_placeholder_is_not_a_title_on_the_server_but_is_listed_as_one(self, sessions):
        plex = self._plex({"1": {10: 100, 11: 101}}, {"1": frozenset({101})})

        found = library_index.on_server(plex, sessions, SECTIONS, MediaType.MOVIE)

        assert found == OnServer(titles=frozenset({10}), placeholders=frozenset({101}))

    def test_libraries_of_the_other_media_type_are_skipped(self, sessions):
        plex = self._plex({"1": {10: 100}, "2": {20: 200}})

        found = library_index.on_server(plex, sessions, SECTIONS, MediaType.MOVIE)

        assert found is not None and found.titles == {10}

    def test_a_library_not_handed_in_is_not_asked(self, sessions):
        plex = self._plex({"1": {10: 100}, "3": {30: 300}})

        found = library_index.on_server(plex, sessions, [SECTIONS[0]], MediaType.MOVIE)

        assert found is not None and found.titles == {10}
