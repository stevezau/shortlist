"""The film indexes a movie night preview takes from the stored library, beside the ones a run reads from Plex."""

from __future__ import annotations

import pytest

from shortlist.engine.clients.plex_pms import content_sections, section_kind
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import EngineConfig, MediaType
from shortlist.engine.plex.indexes import build_indexes, film_indexes_from_table
from tests.conftest import make_profile
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import clients, engine_ctx
from tests.integration.engine.engine_vs_fake_support import fakes as fakes


@pytest.fixture
def ctx(fakes, tmp_path):
    state, pms_url, _ = fakes
    return engine_ctx(
        state, *clients(state, pms_url), EngineConfig(), library_table=LibraryTable(tmp_path / "library.db")
    )


def _films(ctx) -> list:
    return [s for s in content_sections(ctx.plex.sections()) if section_kind(s) is MediaType.MOVIE]


def test_the_stored_library_gives_the_films_a_run_would_read(ctx):
    seeds, library = build_indexes(ctx, [make_profile("ada")], ctx.plex.sections())
    by_section, films = ctx.section_index, _films(ctx)

    stored_seeds, stored = film_indexes_from_table(ctx, films)

    assert stored == {MediaType.MOVIE: library[MediaType.MOVIE], MediaType.SHOW: {}}
    assert stored[MediaType.MOVIE]
    assert stored_seeds.items() <= seeds.items()
    assert ctx.section_index == {str(s.key): by_section[str(s.key)] for s in films}


def test_a_library_that_was_never_stored_is_left_to_plex(ctx):
    assert film_indexes_from_table(ctx, _films(ctx)) is None
