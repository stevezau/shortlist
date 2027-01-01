"""A row named after a watch fills up with titles like it, before titles from the person's genres."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.models import EngineConfig, MediaType, Pick, RowSpec
from tests.conftest import MemorySnapshotStore, fake_media_item, make_profile, make_watched, plextv_user

SIMILAR = set(range(41, 47))  # six films TMDB calls similar to the one watched
GENRE = set(range(61, 69))  # eight from the person's genres, all rated higher
NAMED = "Because you watched {top_seed}"


@pytest.fixture
def ctx(engine_config: EngineConfig, mock_plextv, mock_tmdb, mock_curator) -> EngineContext:
    plex = MagicMock()
    movies = MagicMock(type="movie", key="1", title="Movies")
    movies.collections.return_value = []
    plex.sections.return_value = [movies]
    plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
    plex.build_library_index.return_value = {900: 999, **{t: 1000 + t for t in SIMILAR | GENRE}}
    plex.owned_collections.return_value = {}
    plex.find_owned_collections.return_value = []
    plex.stored_label.side_effect = lambda collection, label, *, extra=None, required=(): label
    plex.fetch_items.side_effect = lambda keys: ([fake_media_item(k, f"item{k}") for k in keys], [])
    history = MagicMock()
    history.fetch.return_value = [make_watched("Die Hard", days_ago=i, rating_key=999) for i in range(1, 5)]

    def film(tmdb_id: int, rating: float) -> dict:
        return {"id": tmdb_id, "title": f"Film {tmdb_id}", "genre_ids": [28], "vote_average": rating}

    mock_tmdb.suggestions.return_value = [(film(t, 6.5), 0.8) for t in sorted(SIMILAR)]
    mock_tmdb.discover.side_effect = lambda media_type, genre_ids, **kw: [film(t, 9.0) for t in sorted(GENRE)]
    mock_tmdb.genre_names.return_value = {28: "Action"}
    mock_tmdb.genre_ids_for.return_value = [28]
    mock_plextv.users = [plextv_user(100, "sarah")]
    return EngineContext(
        config=engine_config,
        plex=plex,
        plextv=mock_plextv,
        tmdb=mock_tmdb,
        history_source=history,
        curator=mock_curator,
        snapshots=MemorySnapshotStore(),
    )


def _ids(ctx: EngineContext, name: str, size: int) -> set[int]:
    ctx.config.candidate_sources = ["tmdb_similar", "tmdb_discover"]
    ctx.config.candidates_pre_rank = 20
    ctx.config.rows = [RowSpec(slug="r", name_template=name, size=size, media="movie")]
    return {p.tmdb_id for p in pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)]).users[0].picks}


def test_it_holds_only_similar_titles_when_there_are_enough(ctx):
    assert _ids(ctx, NAMED, 5) < SIMILAR


def test_genre_titles_fill_what_the_similar_ones_leave(ctx):
    ids = _ids(ctx, NAMED, 8)

    assert len(ids) == 8
    assert ids > SIMILAR


def test_a_row_named_after_nothing_still_blends_them(ctx):
    ids = _ids(ctx, "Picked for You", 5)

    assert ids & SIMILAR and ids & GENRE


def test_a_refresh_swaps_out_genre_titles_first(ctx):
    """The row as it was built before: genre titles in every other place."""
    ctx.previous_picks = {
        ("sarah", "r", "1"): [
            Pick(
                tmdb_id=t,
                rating_key=1000 + t,
                title=f"Film {t}",
                rank=i + 1,
                reason="kept",
                media_type=MediaType.MOVIE,
                collection_slug="r",
                section_key="1",
                library="Movies",
                seed_tmdb_id=900 if t in SIMILAR else None,
                seed_title="Die Hard" if t in SIMILAR else None,
            )
            for i, t in enumerate([41, 61, 42, 62, 43, 63])
        ]
    }

    ids = _ids(ctx, NAMED, 6)
    assert ids & SIMILAR > {41, 42}
    assert len(ids & GENRE) <= 2
