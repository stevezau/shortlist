"""A title only Trakt found is checked against excluded genres with TMDB's genre names."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shortlist.engine.models import MediaType
from shortlist.engine.picking.candidates import WebSearchRequest
from shortlist.engine.rows.pools import _gather_pool
from tests.unit.engine.picking.candidates_support import seed

_GENRES = {18: "Drama", 878: "Science Fiction"}


def _ctx(genres: list[str], list_item) -> SimpleNamespace:
    """A run whose one source is Trakt, returning title 700 with Trakt's own genre words."""
    tmdb = MagicMock()
    tmdb.genre_names.return_value = _GENRES
    tmdb.genre_ids_for.return_value = [18]
    tmdb.list_item.side_effect = list_item
    trakt = MagicMock()
    trakt.related.return_value = [{"tmdb_id": 700, "title": "Far Orbit", "year": 2019, "genres": genres}]
    ctx = MagicMock()
    ctx.tmdb, ctx.trakt = tmdb, trakt
    ctx.config.franchise = 0.0
    ctx.config.genre_avoidance = 0.0
    ctx.config.credit_web_titles = False
    ctx.library_genre_counts = {}
    return ctx


def _gather(ctx, *, excluded: set[str]):
    return _gather_pool(
        ctx,
        [seed(1)],
        {MediaType.MOVIE: {700: 7000}, MediaType.SHOW: {}},
        excluded_genres=excluded,
        sources=["trakt"],
        web=WebSearchRequest(recent_count=1),
    )


def _item(*genre_ids: int):
    return lambda tmdb_id, media_type: {
        "id": tmdb_id,
        "genre_ids": list(genre_ids),
        "vote_average": 8.1,
        "vote_count": 900,
    }


@pytest.mark.parametrize("trakt_genres", [["science-fiction"], []])
def test_an_excluded_genre_is_found_whatever_trakt_said_about_it(trakt_genres):
    gathered = _gather(_ctx(trakt_genres, _item(878)), excluded={"Science Fiction"})

    assert gathered.in_library == []
    assert [(c.tmdb_id, why) for c, why in gathered.dropped] == [(700, "excluded_genre")]


def test_a_trakt_title_is_ranked_and_named_with_tmdbs_description():
    gathered = _gather(_ctx(["science-fiction"], _item(878)), excluded=set())

    (title,) = gathered.in_library
    assert (title.genres, title.rating, title.vote_count) == (["Science Fiction"], 8.1, 900)


def _down(tmdb_id, media_type):
    raise RuntimeError("TMDB 503")


@pytest.mark.parametrize("list_item", [_down, lambda tmdb_id, media_type: None])
def test_a_title_tmdb_cannot_describe_is_left_out_of_a_row_with_exclusions(list_item):
    gathered = _gather(_ctx(["drama"], list_item), excluded={"Science Fiction"})

    assert gathered.in_library == []


def test_a_title_tmdb_cannot_describe_stays_without_trakts_genre_words_when_nothing_is_excluded():
    gathered = _gather(_ctx(["science-fiction"], _down), excluded=set())

    (title,) = gathered.in_library
    assert title.genres == []


def test_a_title_no_library_holds_is_not_looked_up():
    ctx = _ctx(["drama"], _item(18))

    _gather_pool(
        ctx,
        [seed(1)],
        {MediaType.MOVIE: {}, MediaType.SHOW: {}},
        excluded_genres=set(),
        sources=["trakt"],
        web=WebSearchRequest(),
    )

    ctx.tmdb.list_item.assert_not_called()
