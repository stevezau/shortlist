"""A row builds each of its libraries from that library's own watches and suggestions (issue #162).

A Plex collection lives in one library, so each library's copy of a row is its own row."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine import rows as rows_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.delivery import strip_marker
from shortlist.engine.models import MediaType, RowSpec, UserRunReport
from tests.conftest import make_profile, make_watched, plextv_user
from tests.unit.candidates_support import FakeCurator
from tests.unit.pipeline_support import _ranked, ctx  # noqa: F401

NEW_SHOW, SILICON_VALLEY, ANIME_WATCH = 900, 800, 700


def _show(tmdb_id: int) -> dict:
    return {"id": tmdb_id, "name": f"t{tmdb_id}", "title": f"t{tmdb_id}", "genre_ids": [], "vote_average": 8.0}


def _two_show_libraries(ctx: EngineContext, *, tv: list[int], anime: list[int], lookalikes: dict[int, list[int]]):
    """A "TV Shows" and an "Anime" library, each holding the given titles plus the watches that live there."""
    tv_section = MagicMock(type="show", key="1", title="TV Shows")
    anime_section = MagicMock(type="show", key="2", title="Anime")
    ctx.plex.sections.return_value = [tv_section, anime_section]
    ctx.plex.sections_by_type.return_value = {MediaType.SHOW: tv_section}
    tv_index = {NEW_SHOW: 9900, SILICON_VALLEY: 9800, **{t: t for t in tv}}
    anime_index = {ANIME_WATCH: 9700, **{t: t for t in anime}}
    ctx.plex.build_library_index.side_effect = lambda sec: tv_index if sec is tv_section else anime_index
    ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked([_show(t) for t in lookalikes.get(tid, [])])
    ctx.config.rows = [
        RowSpec(slug="byw", name_template="Because you watched {top_seed}", size=5, media="show", refresh_days=1)
    ]
    ctx.config.min_history = 1


def _run(ctx: EngineContext, mock_plextv) -> UserRunReport:
    mock_plextv.users = [plextv_user(100, "sarah")]
    return pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)]).users[0]


def _titles(user: UserRunReport) -> dict[str, str]:
    return {library: strip_marker(title) for library, title in user.placement_titles}


def _picks_in(user: UserRunReport, library: str) -> list[int]:
    return [p.tmdb_id for p in user.picks if p.library == library]


def test_each_library_is_named_after_a_watch_it_holds(ctx: EngineContext, mock_plextv):
    """The newest watch overall is a TV show whose look-alikes are mostly anime. Built from the ROW's
    watches, the Anime library led with it and was titled after a show it does not hold."""
    _two_show_libraries(
        ctx,
        tv=list(range(10, 20)),
        anime=list(range(50, 60)),
        lookalikes={
            NEW_SHOW: [50, 51, 52, 15, 16, 17],
            ANIME_WATCH: [53, 54, 55, 56, 57, 58],
            SILICON_VALLEY: [10, 11, 12, 13, 14],
        },
    )
    ctx.history_source.fetch.return_value = [
        make_watched("New Show", days_ago=1, media_type=MediaType.SHOW, rating_key=9900),
        make_watched("Anime Watch", days_ago=2, media_type=MediaType.SHOW, rating_key=9700),
        make_watched("Silicon Valley", days_ago=1500, media_type=MediaType.SHOW, rating_key=9800),
    ]

    titles = _titles(_run(ctx, mock_plextv))

    assert titles == {"1": "Because you watched New Show", "2": "Because you watched Anime Watch"}


def test_a_library_is_not_crowded_out_by_its_sibling(ctx: EngineContext, mock_plextv):
    """The pre-rank cut is per media type. Shared by two show libraries, the fresher watch's anime
    took every place and TV Shows got no row at all."""
    _two_show_libraries(
        ctx,
        tv=list(range(10, 15)),
        anime=list(range(50, 60)),
        lookalikes={ANIME_WATCH: list(range(50, 60)), SILICON_VALLEY: list(range(10, 15))},
    )
    ctx.config.candidates_pre_rank = 5
    ctx.history_source.fetch.return_value = [
        make_watched("Anime Watch", days_ago=1, media_type=MediaType.SHOW, rating_key=9700),
        make_watched("Silicon Valley", days_ago=60, media_type=MediaType.SHOW, rating_key=9800),
    ]

    user = _run(ctx, mock_plextv)

    assert sorted(_picks_in(user, "TV Shows")) == [10, 11, 12, 13, 14]
    assert _titles(user)["1"] == "Because you watched Silicon Valley"


def test_a_library_holding_none_of_their_watches_still_gets_a_row(ctx: EngineContext, mock_plextv):
    """Nothing they watched is in TV Shows, so it seeds from all their show watches, as it did before."""
    _two_show_libraries(
        ctx,
        tv=[10, 11, 12],
        anime=list(range(50, 55)),
        lookalikes={ANIME_WATCH: [50, 51, 52, 53, 54, 10, 11, 12]},
    )
    ctx.history_source.fetch.return_value = [
        make_watched("Anime Watch", days_ago=1, media_type=MediaType.SHOW, rating_key=9700),
    ]

    user = _run(ctx, mock_plextv)

    assert sorted(_picks_in(user, "TV Shows")) == [10, 11, 12]
    assert _titles(user)["1"] == "Because you watched Anime Watch"


def test_a_movies_and_tv_row_is_still_picked_as_one(ctx: EngineContext, mock_plextv):
    """A library alone in its type already had its own seeds and cut, so the row is not split: no extra
    gather, and its settings fingerprint (and so tonight's refresh) is what it was."""
    movies = MagicMock(type="movie", key="1", title="Movies")
    tv = MagicMock(type="show", key="2", title="TV Shows")
    ctx.plex.sections.return_value = [movies, tv]
    ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: tv}
    ctx.plex.build_library_index.side_effect = lambda sec: (
        {101: 9101, **{t: t for t in range(10, 15)}} if sec is movies else {SILICON_VALLEY: 9800}
    )
    ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked([_show(t) for t in range(10, 15)] if tid == 101 else [])
    ctx.history_source.fetch.return_value = [
        make_watched("A Film", days_ago=1, media_type=MediaType.MOVIE, rating_key=9101),
        make_watched("Silicon Valley", days_ago=2, media_type=MediaType.SHOW, rating_key=9800),
    ]
    ctx.config.rows = [RowSpec(slug="byw", name_template="Because you watched {top_seed}", size=5, media="both")]
    ctx.config.min_history = 1

    user = _run(ctx, mock_plextv)

    assert [entry["rows"] for entry in user.pool_costs] == [["byw"]]
    assert sorted(_picks_in(user, "Movies")) == [10, 11, 12, 13, 14]


def test_a_library_whose_sources_are_down_leaves_the_other_built(ctx: EngineContext, mock_plextv, monkeypatch):
    """Each split library gathers on its own, so one failing is that library's problem: it is left as it is
    (not removed), and its sibling is still delivered."""
    _two_show_libraries(
        ctx,
        tv=list(range(10, 15)),
        anime=list(range(50, 55)),
        lookalikes={ANIME_WATCH: list(range(50, 55)), SILICON_VALLEY: list(range(10, 15))},
    )
    ctx.history_source.fetch.return_value = [
        make_watched("Anime Watch", days_ago=1, media_type=MediaType.SHOW, rating_key=9700),
        make_watched("Silicon Valley", days_ago=60, media_type=MediaType.SHOW, rating_key=9800),
    ]
    real_gather = rows_mod._gather_pool

    def anime_is_down(ctx_, seeds, library_index, **kwargs):
        if any(seed.tmdb_id == ANIME_WATCH for seed in seeds):
            raise RuntimeError("tmdb is down")
        return real_gather(ctx_, seeds, library_index, **kwargs)

    monkeypatch.setattr(rows_mod, "_gather_pool", anime_is_down)

    user = _run(ctx, mock_plextv)

    assert sorted(_picks_in(user, "TV Shows")) == [10, 11, 12, 13, 14]
    assert _picks_in(user, "Anime") == []
    assert not ctx.plex.delete_owned_collection.called


def test_a_new_watch_in_one_library_does_not_rebuild_its_sibling_as_a_settings_change(ctx: EngineContext, mock_plextv):
    """A split library's seed budget is its type's share of the row's, and that share moves as they watch.
    It is not a setting: TV Shows, whose watches did not change, must refresh as usual tomorrow, not throw
    its row away as "settings_changed"."""
    second_anime = 701
    _two_show_libraries(
        ctx,
        tv=list(range(10, 20)),
        anime=list(range(50, 60)),
        lookalikes={
            ANIME_WATCH: list(range(50, 56)),
            SILICON_VALLEY: list(range(10, 16)),
            second_anime: list(range(54, 60)),
        },
    )
    tv_section, _anime_section = ctx.plex.sections.return_value
    tv_index = {SILICON_VALLEY: 9800, **{t: t for t in range(10, 20)}}
    anime_index = {ANIME_WATCH: 9700, second_anime: 9701, **{t: t for t in range(50, 60)}}
    ctx.plex.build_library_index.side_effect = lambda sec: tv_index if sec is tv_section else anime_index
    ctx.history_source.fetch.return_value = [
        make_watched("Anime Watch", days_ago=1, media_type=MediaType.SHOW, rating_key=9700),
        make_watched("Silicon Valley", days_ago=60, media_type=MediaType.SHOW, rating_key=9800),
    ]
    first_night = _run(ctx, mock_plextv)
    previous: dict[tuple[str, str, str], list] = {}
    for pick in first_night.picks:
        previous.setdefault(("sarah", pick.collection_slug, str(pick.section_key)), []).append(pick)
    ctx.previous_picks = previous
    ctx.previous_recipes = {key: picks[0].recipe for key, picks in previous.items()}
    ctx.history_source.fetch.return_value = [
        make_watched("Anime Two", days_ago=0, media_type=MediaType.SHOW, rating_key=9701),
        *ctx.history_source.fetch.return_value,
    ]

    second_night = _run(ctx, mock_plextv)

    decisions = {s["library"]: s["decision"] for s in second_night.trace["selection"]}
    assert decisions == {"TV Shows": "refreshed", "Anime": "seed_moved"}


@pytest.mark.parametrize("name", ["✨ {library_name} Picked for You", "Fresh finds"])
def test_a_row_not_named_after_a_watch_is_not_crowded_out_either(ctx: EngineContext, mock_plextv, name: str):
    """The shared cut starved a library whatever the row's name: Picked for You in TV Shows got nothing."""
    _two_show_libraries(
        ctx,
        tv=list(range(10, 15)),
        anime=list(range(50, 60)),
        lookalikes={ANIME_WATCH: list(range(50, 60)), SILICON_VALLEY: list(range(10, 15))},
    )
    ctx.config.rows = [RowSpec(slug="picked", name_template=name, size=5, media="show", refresh_days=1)]
    ctx.config.candidates_pre_rank = 5
    ctx.history_source.fetch.return_value = [
        make_watched("Anime Watch", days_ago=1, media_type=MediaType.SHOW, rating_key=9700),
        make_watched("Silicon Valley", days_ago=60, media_type=MediaType.SHOW, rating_key=9800),
    ]

    user = _run(ctx, mock_plextv)

    assert sorted(_picks_in(user, "TV Shows")) == [10, 11, 12, 13, 14]
    assert sorted(_picks_in(user, "Anime")) == [50, 51, 52, 53, 54]


def test_a_movies_and_two_show_libraries_row_splits_only_the_show_libraries(ctx: EngineContext, mock_plextv):
    """Movies is alone in its type, so it stays with the row; the two show libraries are each built alone."""
    movies = MagicMock(type="movie", key="3", title="Movies")
    tv_section = MagicMock(type="show", key="1", title="TV Shows")
    anime_section = MagicMock(type="show", key="2", title="Anime")
    ctx.plex.sections.return_value = [movies, tv_section, anime_section]
    ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: tv_section}
    indexes = {
        "3": {101: 9101, **{t: t for t in range(30, 35)}},
        "1": {SILICON_VALLEY: 9800, **{t: t for t in range(10, 15)}},
        "2": {ANIME_WATCH: 9700, **{t: t for t in range(50, 60)}},
    }
    ctx.plex.build_library_index.side_effect = lambda sec: indexes[sec.key]
    lookalikes = {101: range(30, 35), ANIME_WATCH: range(50, 60), SILICON_VALLEY: range(10, 15)}
    ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked([_show(t) for t in lookalikes.get(tid, [])])
    ctx.config.rows = [RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=5, media="both")]
    ctx.config.min_history = 1
    ctx.config.candidates_pre_rank = 5
    ctx.history_source.fetch.return_value = [
        make_watched("A Film", days_ago=1, media_type=MediaType.MOVIE, rating_key=9101),
        make_watched("Anime Watch", days_ago=1, media_type=MediaType.SHOW, rating_key=9700),
        make_watched("Silicon Valley", days_ago=60, media_type=MediaType.SHOW, rating_key=9800),
    ]

    user = _run(ctx, mock_plextv)

    assert len(user.pool_costs) == 3
    assert sorted(_picks_in(user, "Movies")) == [30, 31, 32, 33, 34]
    assert sorted(_picks_in(user, "TV Shows")) == [10, 11, 12, 13, 14]
    assert sorted(_picks_in(user, "Anime")) == [50, 51, 52, 53, 54]


def test_a_library_holding_none_of_their_watches_falls_back_to_watches_of_its_own_type(ctx: EngineContext, mock_plextv):
    """Movies + a "4K Movies" copy, all their watches in Movies. 4K falls back to all their watches, and on a
    movies-and-TV row that once meant their shows too: show seeds, which find nothing a movie library holds,
    took places from films and left 4K a thinner, different row from the same films."""
    movies = MagicMock(type="movie", key="1", title="Movies")
    movies_4k = MagicMock(type="movie", key="3", title="4K Movies")
    tv_section = MagicMock(type="show", key="2", title="TV Shows")
    ctx.plex.sections.return_value = [movies, movies_4k, tv_section]
    ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: tv_section}
    films = list(range(30, 40))
    indexes = {
        "1": {101: 9101, 102: 9102, **{t: t for t in films}},
        "3": {101: 9401, 102: 9402, **{t: t + 400 for t in films}},
        "2": {SILICON_VALLEY: 9800, 801: 9801},
    }
    ctx.plex.build_library_index.side_effect = lambda sec: indexes[sec.key]
    lookalikes = {101: films[:5], 102: films[5:], SILICON_VALLEY: list(range(10, 15)), 801: list(range(15, 20))}
    ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked([_show(t) for t in lookalikes.get(tid, [])])
    ctx.config.rows = [RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=10, media="both")]
    ctx.config.min_history = 1
    ctx.config.max_seeds = 4
    ctx.history_source.fetch.return_value = [
        make_watched("Show One", days_ago=1, media_type=MediaType.SHOW, rating_key=9800),
        make_watched("Show Two", days_ago=2, media_type=MediaType.SHOW, rating_key=9801),
        make_watched("Film One", days_ago=3, media_type=MediaType.MOVIE, rating_key=9101),
        make_watched("Film Two", days_ago=4, media_type=MediaType.MOVIE, rating_key=9102),
    ]

    user = _run(ctx, mock_plextv)

    assert sorted(_picks_in(user, "4K Movies")) == sorted(_picks_in(user, "Movies")) == films


def test_a_library_moving_in_or_out_of_the_split_is_not_a_settings_change(ctx: EngineContext, mock_plextv):
    """A one-watch row splits its movie libraries on a night its newest watch is a film and not on one where
    it is a show. That follows what they watched, not a setting, so it must not throw the row away. AI web
    search is what still finds films on the show night (every other source follows a watch of its own type).
    """

    class _WebCurator(FakeCurator):
        supports_native_web_search = True
        last_tokens = last_output_tokens = 0

        def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
            return [{"title": f"t{t}", "year": 2020, "media": "movie"} for t in range(30, 35)]

    ctx.curator = _WebCurator()
    ctx.tmdb.search.side_effect = lambda title, mt, year=None: (
        _show(int(title[1:])) if mt is MediaType.MOVIE and title[1:].isdigit() else None
    )
    movies = MagicMock(type="movie", key="1", title="Movies")
    movies_4k = MagicMock(type="movie", key="3", title="4K Movies")
    tv_section = MagicMock(type="show", key="2", title="TV Shows")
    ctx.plex.sections.return_value = [movies, movies_4k, tv_section]
    ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: tv_section}
    films = list(range(30, 35))
    indexes = {
        "1": {101: 9101, **{t: t for t in films}},
        "3": {101: 9401, **{t: t + 400 for t in films}},
        "2": {SILICON_VALLEY: 9800, **{t: t for t in range(10, 15)}},
    }
    ctx.plex.build_library_index.side_effect = lambda sec: indexes[sec.key]
    lookalikes = {101: films, SILICON_VALLEY: list(range(10, 15))}
    ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked([_show(t) for t in lookalikes.get(tid, [])])
    ctx.config.rows = [
        RowSpec(
            slug="picked",
            name_template="Picked",
            size=5,
            media="both",
            max_seeds=1,
            refresh_days=1,  # due on any date, so the decisions below do not depend on today
            candidate_sources=["tmdb_similar", "llm_web"],
        )
    ]
    ctx.config.min_history = 1
    film = make_watched("A Film", days_ago=2, media_type=MediaType.MOVIE, rating_key=9101)
    ctx.history_source.fetch.return_value = [film]
    first_night = _run(ctx, mock_plextv)
    previous: dict[tuple[str, str, str], list] = {}
    for pick in first_night.picks:
        previous.setdefault(("sarah", pick.collection_slug, str(pick.section_key)), []).append(pick)
    assert {key[2] for key in previous} == {"1", "3"}
    ctx.previous_picks = previous
    ctx.previous_recipes = {key: picks[0].recipe for key, picks in previous.items()}
    ctx.history_source.fetch.return_value = [
        make_watched("Silicon Valley", days_ago=0, media_type=MediaType.SHOW, rating_key=9800),
        film,
    ]

    second_night = _run(ctx, mock_plextv)

    decisions = {s["library"]: s["decision"] for s in second_night.trace["selection"]}
    # TV Shows had no row the night before, so it is built for the first time.
    assert decisions == {"Movies": "refreshed", "4K Movies": "refreshed", "TV Shows": "rebuilt"}


def test_the_trace_lists_every_library_s_own_seeds(ctx: EngineContext, mock_plextv):
    """A one-watch row follows their newest show, which is in Anime; TV Shows is split off and follows its own
    newest. The trace listed only the row's seeds, so the watch TV Shows was named after was missing from it."""
    _two_show_libraries(
        ctx,
        tv=list(range(10, 15)),
        anime=list(range(50, 55)),
        lookalikes={ANIME_WATCH: list(range(50, 55)), SILICON_VALLEY: list(range(10, 15))},
    )
    ctx.config.rows[0].max_seeds = 1
    ctx.history_source.fetch.return_value = [
        make_watched("Anime Watch", days_ago=1, media_type=MediaType.SHOW, rating_key=9700),
        make_watched("Silicon Valley", days_ago=60, media_type=MediaType.SHOW, rating_key=9800),
    ]

    user = _run(ctx, mock_plextv)

    assert _titles(user)["1"] == "Because you watched Silicon Valley"
    assert sorted(s["title"] for s in user.trace["seeds"]) == ["Anime Watch", "Silicon Valley"]
    assert user.counts.seeds == 2


@pytest.mark.parametrize(
    ("max_seeds", "films_watched"),
    [(None, []), (1, [make_watched("A Film", days_ago=5, media_type=MediaType.MOVIE, rating_key=9101)])],
    ids=["they_watch_only_shows", "a_one_watch_row_follows_a_show"],
)
def test_a_type_the_row_has_no_seed_of_is_not_crowded_out_either(
    ctx: EngineContext, mock_plextv, max_seeds: int | None, films_watched: list
):
    """The row has no film seed, so its films all come from AI web search. Movies and 4K Movies shared that
    search's one cut, and the films Movies holds took every place: 4K Movies got nothing. Each now takes its own
    cut of that one search, made with the row's seeds as before: a film the row does not follow must not start
    seeding Movies, and the same search must not be paid for once per library."""
    searched_with: list[list[str]] = []

    class _WebCurator(FakeCurator):
        supports_native_web_search = True
        last_tokens = last_output_tokens = 0

        def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
            searched_with.append([seed.title for seed in seeds])
            return [{"title": f"t{t}", "year": 2020, "media": "movie"} for t in range(30, 40)]

    def film(title: str, mt: MediaType, year: int | None = None) -> dict | None:
        if mt is not MediaType.MOVIE or not title[1:].isdigit():
            return None
        tmdb_id = int(title[1:])
        return {**_show(tmdb_id), "vote_average": 9.0 if tmdb_id < 35 else 6.0}

    ctx.curator = _WebCurator()
    ctx.tmdb.search.side_effect = film
    movies = MagicMock(type="movie", key="1", title="Movies")
    movies_4k = MagicMock(type="movie", key="3", title="4K Movies")
    tv_section = MagicMock(type="show", key="2", title="TV Shows")
    ctx.plex.sections.return_value = [movies, movies_4k, tv_section]
    ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies, MediaType.SHOW: tv_section}
    indexes = {
        "1": {101: 9101, **{t: t for t in range(30, 35)}},
        "3": {t: t + 400 for t in range(35, 40)},
        "2": {SILICON_VALLEY: 9800, **{t: t for t in range(10, 15)}},
    }
    ctx.plex.build_library_index.side_effect = lambda sec: indexes[sec.key]
    ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
        [_show(t) for t in range(10, 15)] if tid == SILICON_VALLEY else []
    )
    ctx.config.rows = [
        RowSpec(
            slug="picked",
            name_template="Picked",
            size=5,
            media="both",
            candidate_sources=["tmdb_similar", "llm_web"],
            max_seeds=max_seeds,
        )
    ]
    ctx.config.min_history = 1
    ctx.config.candidates_pre_rank = 5
    ctx.history_source.fetch.return_value = [
        make_watched("Silicon Valley", days_ago=1, media_type=MediaType.SHOW, rating_key=9800),
        *films_watched,
    ]

    user = _run(ctx, mock_plextv)

    assert sorted(_picks_in(user, "Movies")) == [30, 31, 32, 33, 34]
    assert sorted(_picks_in(user, "4K Movies")) == [35, 36, 37, 38, 39]
    assert sorted(_picks_in(user, "TV Shows")) == [10, 11, 12, 13, 14]
    assert searched_with == [["Silicon Valley"]]


def test_a_shared_search_is_billed_when_its_first_ranking_fails(ctx: EngineContext, mock_plextv, monkeypatch):
    """Movies and 4K Movies rank one AI web search. The first ranking takes the search's cost to record; when it
    raised, the second was handed a free copy and the search was never billed."""

    class _WebCurator(FakeCurator):
        supports_native_web_search = True
        last_tokens = last_output_tokens = 0

        def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
            self.last_tokens = 50
            return [{"title": f"t{t}", "year": 2020, "media": "movie"} for t in range(30, 40)]

    ctx.curator = _WebCurator()
    ctx.tmdb.search.side_effect = lambda title, mt, year=None: (
        _show(int(title[1:])) if mt is MediaType.MOVIE and title[1:].isdigit() else None
    )
    movies = MagicMock(type="movie", key="1", title="Movies")
    movies_4k = MagicMock(type="movie", key="3", title="4K Movies")
    ctx.plex.sections.return_value = [movies, movies_4k]
    ctx.plex.sections_by_type.return_value = {MediaType.MOVIE: movies}
    indexes = {"1": {t: t for t in range(30, 35)}, "3": {t: t + 400 for t in range(35, 40)}}
    ctx.plex.build_library_index.side_effect = lambda sec: indexes[sec.key]
    ctx.tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
    ctx.config.rows = [
        RowSpec(slug="picked", name_template="Picked", size=5, media="both", candidate_sources=["llm_web"])
    ]
    ctx.config.min_history = 1
    ctx.history_source.fetch.return_value = [
        make_watched("Silicon Valley", days_ago=1, media_type=MediaType.SHOW, rating_key=9800),
    ]
    real_rank = rows_mod._rank_pool
    rankings: list[int] = []

    def first_ranking_fails(*args, **kwargs):
        rankings.append(1)
        if len(rankings) == 1:
            raise RuntimeError("tmdb is down")
        return real_rank(*args, **kwargs)

    monkeypatch.setattr(rows_mod, "_rank_pool", first_ranking_fails)

    user = _run(ctx, mock_plextv)

    assert len(rankings) == 2
    assert user.llm_tokens == 50
