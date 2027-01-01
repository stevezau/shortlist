"""Keeping another row's titles out of a row without a theme, and a trailer row's fewest titles."""

from __future__ import annotations

import dataclasses
from unittest.mock import MagicMock

import pytest

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.models import EngineConfig, MediaType, OverTime, Pick, RowSpec, TitleKey
from shortlist.engine.plex.delivery import row_marker
from shortlist.engine.rows.trailers import TrailerTitle
from tests.conftest import MemorySnapshotStore, fake_media_item, make_profile, make_watched, plextv_user

POOL = list(range(41, 53))  # twelve films TMDB calls similar, all in the library, best-rated first


@pytest.fixture
def ctx(engine_config: EngineConfig, mock_plextv, mock_tmdb, mock_curator) -> EngineContext:
    plex = MagicMock()
    movies = MagicMock(type="movie", key="1", title="Movies")
    shows = MagicMock(type="show", key="2", title="TV Shows")
    movies.collections.return_value = []
    shows.collections.return_value = []
    plex.sections.return_value = [movies, shows]
    plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: shows}
    plex.build_library_index.side_effect = lambda section, **kwargs: (
        {900: 999, **{t: 1000 + t for t in POOL}} if section.key == "1" else {}
    )
    plex.owned_collections.return_value = {}
    plex.find_owned_collections.return_value = []
    plex.stored_label.side_effect = lambda collection, label, *, extra=None, required=(): label
    plex.fetch_items.side_effect = lambda keys: ([fake_media_item(k, f"item{k}") for k in keys], [])
    history = MagicMock()
    history.fetch.return_value = [make_watched("Die Hard", days_ago=i, rating_key=999) for i in range(1, 5)]
    mock_tmdb.suggestions.return_value = [
        ({"id": t, "title": f"Film {t}", "genre_ids": [28], "vote_average": 9.0 - (t - 41) * 0.1}, 1.0) for t in POOL
    ]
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


class LatestPicks:
    def __init__(self, latest: dict[str, set[int]], shown: set[int] = frozenset()):
        self.by_row = latest
        self.shown = shown

    def first_shown_since(self, user_slug, row_slug, since) -> set[TitleKey]:
        return {(t, MediaType.MOVIE) for t in self.shown}

    def latest(self, user_slug: str, row_slug: str) -> set[TitleKey]:
        return {(t, MediaType.MOVIE) for t in self.by_row.get(row_slug, set())}


def _row(slug: str, size: int = 5, **extra) -> RowSpec:
    return RowSpec(slug=slug, name_template=slug.title(), size=size, media="movie", **extra)


def _keeping_out(slug: str = "b", **extra) -> RowSpec:
    return _row(slug, over_time=OverTime(avoid_rows=("a",)), **extra)


def _run(ctx: EngineContext):
    return pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)]).users[0]


def _last_night(ids: list[int], slug: str = "b") -> dict:
    """What a row showed last night, best first."""
    return {
        ("sarah", slug, "1"): [
            Pick(
                tmdb_id=t,
                rating_key=1000 + t,
                title=f"Film {t}",
                rank=i + 1,
                reason="kept",
                media_type=MediaType.MOVIE,
                collection_slug=slug,
                section_key="1",
                library="Movies",
            )
            for i, t in enumerate(ids)
        ]
    }


def _ids(person, slug: str) -> list[int]:
    return [p.tmdb_id for p in person.picks if p.collection_slug == slug]


class TestKeepOutOnARowWithoutATheme:
    def test_it_leaves_out_the_other_rows_titles(self, ctx):
        ctx.config.rows = [_row("a"), _keeping_out()]

        person = _run(ctx)

        assert len(_ids(person, "a")) == len(_ids(person, "b")) == 5
        assert not set(_ids(person, "a")) & set(_ids(person, "b"))
        assert person.exclusions_skipped == []

    def test_off_leaves_the_row_as_it_was(self, ctx):
        ctx.config.rows = [_row("a"), _row("b")]

        person = _run(ctx)

        assert _ids(person, "a") == _ids(person, "b")

    def test_a_short_pool_is_filled_back_to_size_and_not_reported(self, ctx):
        ctx.config.rows = [_row("a", size=8), _keeping_out()]  # the pool keeps the best ten: 41 to 50

        person = _run(ctx)

        kept_out = set(_ids(person, "a"))
        assert len(_ids(person, "b")) == 5
        assert set(_ids(person, "b")) - kept_out == {49, 50}
        assert person.exclusions_skipped == []

    def test_with_nothing_else_left_the_row_is_full_and_says_so(self, ctx):
        ctx.config.rows = [_row("a", size=12), _keeping_out()]

        person = _run(ctx)

        assert len(_ids(person, "b")) == 5
        assert person.exclusions_skipped == ["b"]

    def test_a_row_built_alone_keeps_out_what_the_other_row_last_showed(self, ctx):
        """A refresh after a watch builds only the rows it was asked for."""
        shown = {41, 42, 43, 44, 45}
        ctx.pick_history = LatestPicks({"a": shown})
        ctx.config.rows = [_row("a"), _keeping_out()]
        ctx.config.build_only = frozenset({"b"})

        person = _run(ctx)

        assert len(_ids(person, "b")) == 5
        assert not set(_ids(person, "b")) & shown

    def test_a_refresh_night_with_nothing_allowed_keeps_last_nights_titles(self, ctx):
        prior = [41, 42, 43, 44, 45]
        ctx.previous_picks = _last_night(prior)
        ctx.pick_history = LatestPicks({"a": set(POOL) - set(prior)})
        ctx.config.rows = [_keeping_out(refresh_days=1)]

        person = _run(ctx)

        assert sorted(_ids(person, "b")) == prior

    @pytest.mark.parametrize("refresh_days", [1, 7])
    def test_a_title_the_other_row_has_since_picked_is_swapped_out(self, ctx, refresh_days):
        """Most nights a row keeps what it had, and the other row has changed by then."""
        ctx.previous_picks = _last_night([41, 42, 43, 44, 45])
        ctx.pick_history = LatestPicks({"a": {41, 44}})
        ctx.config.rows = [_keeping_out(refresh_days=refresh_days)]

        ids = set(_ids(_run(ctx), "b"))

        assert len(ids) == 5
        assert not ids & {41, 44}
        assert {42, 43} <= ids

    def test_only_as_many_are_swapped_as_there_are_new_titles_and_the_best_stay(self, ctx):
        ctx.previous_picks = _last_night([41, 42, 43, 44, 45])
        ctx.pick_history = LatestPicks({"a": {41, 42, 43, 46, 47, 48, 49}})  # the pool is 41 to 50, so 50 is left
        ctx.config.rows = [_keeping_out(refresh_days=7)]

        assert set(_ids(_run(ctx), "b")) == {41, 42, 44, 45, 50}

    def test_a_no_repeat_window_never_drops_the_rows_own_titles(self, ctx):
        """Everything a row shows was shown lately."""
        ctx.previous_picks = _last_night([41, 42, 43, 44, 45])
        ctx.pick_history = LatestPicks({"a": {41}}, shown={41, 42, 43, 44, 45})
        ctx.config.rows = [
            _row("b", refresh_days=7, over_time=OverTime(avoid_rows=("a",), repeat_cooldown_days=30)),
        ]

        assert set(_ids(_run(ctx), "b")) == {42, 43, 44, 45, 46}

    def test_a_row_set_never_to_refresh_keeps_its_titles(self, ctx):
        ctx.previous_picks = _last_night([41, 42, 43, 44, 45])
        ctx.pick_history = LatestPicks({"a": {41, 44}})
        ctx.config.rows = [_keeping_out(refresh_days=0)]

        assert set(_ids(_run(ctx), "b")) == {41, 42, 43, 44, 45}


def _clip(tmdb_id: int, media: MediaType) -> TrailerTitle:
    section = "1" if media is MediaType.MOVIE else "2"
    return TrailerTitle("soon", tmdb_id, media, f"Soon {tmdb_id}", section, 7000 + tmdb_id)


class TestATrailerRowsFewestTitles:
    @pytest.fixture
    def trailers(self, ctx):
        """Two film clips and three show clips for Sarah, with her copy of the row already in both libraries."""
        ctx.trailer_ledger = {
            100: [_clip(t, MediaType.MOVIE) for t in (301, 302)] + [_clip(t, MediaType.SHOW) for t in (401, 402, 403)]
        }
        copies = {}
        for key in ("1", "2"):
            copies[key] = MagicMock(title="Soon" + row_marker(100), ratingKey=5000 + int(key), labels=[])
            copies[key].items.return_value = []
        ctx.plex.find_owned_collections.side_effect = lambda section, label: (
            [copies[section.key]] if label == "shortlist_sarah" else []
        )
        ctx.delivered_keys = {("sarah", "soon", key): copy.ratingKey for key, copy in copies.items()}
        ctx.config.rows = [RowSpec(slug="soon", name_template="Soon", size=10, media="both", trailer_row=True)]
        return ctx, copies

    @staticmethod
    def _libraries(person) -> list[str]:
        return sorted({p.section_key for p in person.picks})

    def test_off_shows_it_in_both_libraries(self, trailers):
        ctx, _copies = trailers

        person = _run(ctx)

        assert self._libraries(person) == ["1", "2"]
        assert person.removed_deliveries == []

    def test_only_the_library_under_the_minimum_loses_the_row(self, trailers):
        ctx, copies = trailers
        ctx.config.rows = [dataclasses.replace(ctx.config.rows[0], min_titles=3)]

        person = _run(ctx)

        assert self._libraries(person) == ["2"]
        ctx.plex.delete_owned_collection.assert_called_once_with(copies["1"])
        assert person.removed_deliveries == [{"row_slug": "soon", "library_key": "1"}]
        entry = next(e for e in person.trace["selection"] if e["library"] == "Movies")
        assert (entry["delivered"], entry["below_min"]) == (0, {"found": 2, "needed": 3})

    def test_a_row_smaller_than_the_minimum_only_has_to_be_full(self, trailers):
        ctx, _copies = trailers
        ctx.config.rows = [dataclasses.replace(ctx.config.rows[0], size=2, min_titles=3)]

        person = _run(ctx)

        assert self._libraries(person) == ["1", "2"]
