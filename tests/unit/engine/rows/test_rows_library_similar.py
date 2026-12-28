"""Which rows use "Similar titles in your library", what they may draw on, and what still removes a title it found."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import MagicMock

import pytest

from shortlist.engine.library.table import TitleRow
from shortlist.engine.models import MediaType, RowSpec
from shortlist.engine.picking.candidates import LibrarySimilar, WebSearchRequest
from shortlist.engine.rows.pools import _gather_pool
from shortlist.engine.rows.settings import effective_row_sources
from shortlist.engine.themes.seasons import SeasonTitles
from tests.conftest import make_profile
from tests.unit.engine.picking.candidates_support import seed
from tests.unit.engine.pipeline_support import _policy, _serve_libraries

SOURCE = "library_similar"


class ByLibrary:
    """``SimilarTitles`` over two libraries: library "1" holds title 10, library "2" title 20."""

    def __init__(self) -> None:
        self.held = {"1": 10, "2": 20}
        self.table = None

    def prepare(self, rows) -> None:
        pass

    def nearest(self, to, *, section_keys=(), **kwargs):
        return [
            TitleRow(key, tid, tid, MediaType.MOVIE, f"T{tid}", genres="Drama")
            for key, tid in self.held.items()
            if key in section_keys
        ]


@pytest.fixture(autouse=True)
def described(ctx, mock_tmdb):
    mock_tmdb.details.return_value = {}
    mock_tmdb.genre_names.side_effect = lambda media: {18: "Drama"}
    mock_tmdb.genre_ids_for.return_value = [18]
    mock_tmdb.list_item.side_effect = lambda tmdb_id, media: {"id": tmdb_id, "title": "x", "genre_ids": [18]}


def two_libraries(ctx) -> None:
    sections = [MagicMock(key=key, type="movie", title=f"Films {key}") for key in ("1", "2")]
    _serve_libraries(ctx, *sections)
    ctx.delivery_sections = sections
    ctx.section_index = {"1": {10: 1010}, "2": {20: 1020}}
    ctx.similar_titles = ByLibrary()


def row(slug: str, libraries: list[str]) -> RowSpec:
    return RowSpec(slug=slug, name_template=slug, size=5, candidate_sources=[SOURCE], library_keys=libraries)


def pools(ctx, *specs: RowSpec) -> list[list[int]]:
    policy = _policy(ctx, make_profile("sarah", account_id=100), specs=list(specs))
    policy.library_index = {MediaType.MOVIE: {10: 1010, 20: 1020}, MediaType.SHOW: {}}
    policy.seeds_for = lambda spec: [seed(1)]
    return [sorted(c.tmdb_id for c in policy.pools_for(spec)[1]) for spec in specs]


def test_each_row_searches_only_its_own_libraries(ctx):
    two_libraries(ctx)

    assert pools(ctx, row("one", ["1"]), row("two", ["2"]), row("any", [])) == [[10], [20], [10, 20]]


def test_a_row_is_left_unbuilt_while_the_library_is_being_read(ctx):
    two_libraries(ctx)
    ctx.similar_titles = MagicMock(nearest=MagicMock(return_value=None))
    spec = row("one", ["1"])
    policy = _policy(ctx, make_profile("sarah", account_id=100), specs=[spec])
    policy.seeds_for = lambda spec: [seed(1)]

    assert policy.pools_for(spec) is None
    assert "isn't ready" in policy.held_for_setup["one"]


def gathered(ctx, **kwargs) -> tuple[list[int], dict[int, str]]:
    found = _gather_pool(
        ctx,
        [seed(1)],
        {MediaType.MOVIE: {10: 1010, 20: 1020}, MediaType.SHOW: {}},
        sources=[SOURCE],
        web=WebSearchRequest(),
        library=LibrarySimilar(ByLibrary(), {"1", "2"}),
        **{"excluded_genres": set(), **kwargs},
    )
    return sorted(c.tmdb_id for c in found.in_library), {c.tmdb_id: why for c, why in found.dropped}


@pytest.mark.parametrize(
    ("kwargs", "why"),
    [
        ({"excluded_genres": {"Drama"}}, "excluded_genre"),
        ({"watched_exclusions": {(10, MediaType.MOVIE), (20, MediaType.MOVIE)}}, "already_watched"),
        ({"visible": lambda keys: set()}, "hidden_by_their_restrictions"),
    ],
)
def test_the_usual_exclusions_still_remove_its_titles(ctx, kwargs, why):
    assert gathered(ctx, **kwargs) == ([], {10: why, 20: why})


def test_a_seasonal_row_still_holds_only_its_season(ctx):
    season = SeasonTitles(ids={MediaType.MOVIE: frozenset({20})}, in_library={})

    assert gathered(ctx, season=season) == ([20], {10: "not_in_season"})


def test_seasonal_rows_keep_the_source_and_ai_rows_do_not():
    spec = RowSpec(slug="s", name_template="s", size=5, candidate_sources=[SOURCE, "tmdb_similar"])

    assert effective_row_sources(replace(spec, seasons=["christmas"]), []) == (SOURCE, "tmdb_similar")
    assert effective_row_sources(replace(spec, agent=MagicMock()), []) == ("tmdb_similar",)
    assert effective_row_sources(replace(spec, theme=MagicMock()), []) == ("tmdb_similar",)
