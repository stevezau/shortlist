"""The film indexes a movie night preview takes from the stored library, beside the ones a run reads from Plex."""

from __future__ import annotations

from dataclasses import replace

import pytest

from shortlist.engine.clients.plex_pms import content_sections, section_kind
from shortlist.engine.library import reader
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


@pytest.mark.parametrize("stored", [True, False])
def test_genre_avoidance_counts_every_genre_the_stored_library_knows(ctx, fakes, stored):
    """A listing gives two genres a title, so without the stored library a third one looks rare on the server."""
    films = [film for film in fakes[0].movies.values() if film.media_type == "movie"]
    for film in films:
        film.genres = ["Action", "Adventure", "Horror"]
    if stored:
        reader.refresh_library(ctx.library_table, ctx.plex, ctx.plex.sections())
        reader.read_ratings(ctx.library_table, ctx.plex, stop_after_s=60)
    else:
        ctx.library_table = None
    ctx.config = replace(ctx.config, genre_avoidance=0.5)

    build_indexes(ctx, [make_profile("ada")], ctx.plex.sections())

    counts = ctx.library_genre_counts[MediaType.MOVIE]
    assert counts["Action"] > 0
    assert counts["Horror"] == (counts["Action"] if stored else 0)
