"""`on_server`: what a person's libraries hold, from the libraries they can read."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shortlist.engine.models import MediaType
from shortlist.engine.pipeline import encode_index_entry, index_cache_key
from shortlist.server.db.adapters import DbCache
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services import on_server as on_server_module
from shortlist.server.services.on_server import OnServer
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

        assert on_server_module.on_server(plex, sessions, SECTIONS, MediaType.MOVIE) is None

    def test_an_unreadable_library_index_is_could_not_tell(self, sessions):
        plex = self._plex({})
        plex.build_library_index.side_effect = RuntimeError("scan failed")

        assert on_server_module.on_server(plex, sessions, SECTIONS, MediaType.MOVIE) is None

    def test_a_placeholder_is_not_a_title_on_the_server_but_is_listed_as_one(self, sessions):
        plex = self._plex({"1": {10: 100, 11: 101}}, {"1": frozenset({101})})

        found = on_server_module.on_server(plex, sessions, SECTIONS, MediaType.MOVIE)

        assert found == OnServer(titles=frozenset({10}), placeholders=frozenset({101}))

    def test_libraries_of_the_other_media_type_are_skipped(self, sessions):
        plex = self._plex({"1": {10: 100}, "2": {20: 200}})

        found = on_server_module.on_server(plex, sessions, SECTIONS, MediaType.MOVIE)

        assert found is not None and found.titles == {10}

    def test_a_library_not_handed_in_is_not_asked(self, sessions):
        plex = self._plex({"1": {10: 100}, "3": {30: 300}})

        found = on_server_module.on_server(plex, sessions, [SECTIONS[0]], MediaType.MOVIE)

        assert found is not None and found.titles == {10}

    def test_a_library_index_already_in_the_cache_is_served_without_a_scan(self, sessions):
        plex = self._plex({})
        entry = encode_index_entry({10: 100, 11: 101}, {}, tallied=True)
        DbCache(sessions, kind="library_index").set(index_cache_key("1", "sig-1"), entry, 3600)
        plex.placeholder_keys.side_effect = lambda key, _media: frozenset({101}) if key == "1" else frozenset()

        found = on_server_module.on_server(plex, sessions, SECTIONS, MediaType.MOVIE)

        plex.build_library_index.assert_not_called()
        assert found == OnServer(titles=frozenset({10}), placeholders=frozenset({101}))
