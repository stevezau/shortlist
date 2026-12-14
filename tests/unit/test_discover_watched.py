"""Reading the owner's watch state from Plex Discover for titles the server holds only as a trailer."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from shortlist.engine.clients.plextv import DiscoverState
from shortlist.engine.discover_watched import DiscoverWatched, read_discover_watched
from shortlist.engine.models import MediaType

MOVIES = SimpleNamespace(key="1", type="movie")
SHOWS = SimpleNamespace(key="2", type="show")
HEX = {"film": "a" * 24, "show": "b" * 24, "other": "c" * 24}


def _film(*, tmdb: int = 10, views: int = 1, kind: str = "movie") -> DiscoverState:
    return DiscoverState(kind=kind, tmdb_ids=frozenset({tmdb}), view_count=views)


def _show(*, tmdb: int = 20, viewed: int = 2, total: int = 23) -> DiscoverState:
    return DiscoverState(kind="show", tmdb_ids=frozenset({tmdb}), viewed_leaf_count=viewed, leaf_count=total)


def _ctx(
    *,
    section_index: dict[str, dict[int, int]],
    guids: dict[str, dict[int, str] | None],
    answer: dict[str, DiscoverState] | Exception,
) -> MagicMock:
    ctx = MagicMock()
    ctx.section_index = section_index
    ctx.plex.placeholder_guids.side_effect = lambda key, kind: guids.get(str(key))
    if isinstance(answer, Exception):
        ctx.plextv.discover_user_state.side_effect = answer
    else:
        ctx.plextv.discover_user_state.return_value = answer
    return ctx


def _trailer_only_ctx(answer, **kw) -> MagicMock:
    """Film 10 (key 100) and show 20 (key 200) are held only as trailers."""
    return _ctx(
        section_index={"1": {10: 100}, "2": {20: 200}},
        guids={"1": {100: f"plex://movie/{HEX['film']}"}, "2": {200: f"plex://show/{HEX['show']}"}},
        answer=answer,
        **kw,
    )


_LEAKY_URL = "https://discover.provider.plex.tv/library/metadata/abc?X-Plex-Token=owner-secret-token"


class TestReadDiscoverWatched:
    def test_a_watched_film_and_a_started_show_are_returned(self):
        ctx = _trailer_only_ctx({HEX["film"]: _film(), HEX["show"]: _show()})

        found = read_discover_watched(ctx, [MOVIES, SHOWS])

        assert found == DiscoverWatched(movies=frozenset({10}), shows={20: (2, 23)}, checked=2, answered=2, matched=2)
        ctx.plextv.discover_user_state.assert_called_once()
        assert sorted(ctx.plextv.discover_user_state.call_args.args[0]) == sorted([HEX["film"], HEX["show"]])

    def test_an_unwatched_film_and_an_unstarted_show_are_not_returned(self):
        ctx = _trailer_only_ctx({HEX["film"]: _film(views=0), HEX["show"]: _show(viewed=0)})
        found = read_discover_watched(ctx, [MOVIES, SHOWS])
        assert (found.movies, found.shows, found.checked) == (frozenset(), {}, 2)

    def test_a_show_with_no_episode_count_is_not_returned(self):
        ctx = _trailer_only_ctx({HEX["show"]: _show(viewed=1, total=0)})
        assert read_discover_watched(ctx, [MOVIES, SHOWS]).shows == {}

    def test_an_answer_naming_another_tmdb_id_is_skipped(self):
        ctx = _trailer_only_ctx({HEX["film"]: _film(tmdb=999), HEX["show"]: _show(tmdb=999)})
        found = read_discover_watched(ctx, [MOVIES, SHOWS])
        assert (found.movies, found.shows) == (frozenset(), {})

    def test_titles_discover_left_out_or_named_differently_are_counted_apart(self):
        ctx = _ctx(
            section_index={"1": {10: 100, 11: 101, 12: 102}},
            guids={
                "1": {
                    100: f"plex://movie/{HEX['film']}",
                    101: f"plex://movie/{HEX['other']}",
                    102: f"plex://movie/{'d' * 24}",
                }
            },
            answer={HEX["film"]: _film(), HEX["other"]: _film(tmdb=999)},
        )
        found = read_discover_watched(ctx, [MOVIES])
        assert (found.checked, found.answered, found.matched, found.movies) == (3, 2, 1, frozenset({10}))

    def test_an_answer_of_the_wrong_type_is_skipped(self):
        ctx = _trailer_only_ctx({HEX["film"]: _film(kind="show")})
        assert read_discover_watched(ctx, [MOVIES, SHOWS]).movies == frozenset()

    def test_a_guid_that_is_not_a_plex_one_is_never_asked_about(self):
        ctx = _ctx(
            section_index={"1": {10: 100}},
            guids={"1": {100: "local://12345"}},
            answer={},
        )
        found = read_discover_watched(ctx, [MOVIES])
        assert found.checked == 0
        ctx.plextv.discover_user_state.assert_not_called()

    def test_a_film_with_a_real_copy_is_never_asked_about(self):
        """Index key 100 is a real copy: the section lists no placeholder with that key."""
        ctx = _ctx(section_index={"1": {10: 100}}, guids={"1": {}}, answer={})
        assert read_discover_watched(ctx, [MOVIES]).checked == 0
        ctx.plextv.discover_user_state.assert_not_called()

    def test_a_title_with_a_real_copy_in_another_library_is_never_asked_about(self):
        ctx = _ctx(
            section_index={"1": {10: 100}, "3": {10: 300}},
            guids={"1": {100: f"plex://movie/{HEX['film']}"}, "3": {}},
            answer={},
        )
        other_movies = SimpleNamespace(key="3", type="movie")
        assert read_discover_watched(ctx, [MOVIES, other_movies]).checked == 0
        ctx.plextv.discover_user_state.assert_not_called()

    def test_a_library_whose_placeholders_are_unknown_counts_every_title_as_a_real_copy(self):
        ctx = _ctx(section_index={"1": {10: 100}}, guids={"1": None}, answer={})
        assert read_discover_watched(ctx, [MOVIES]).checked == 0

    def test_a_trailer_only_title_in_two_libraries_is_asked_once(self):
        ctx = _ctx(
            section_index={"1": {10: 100}, "3": {10: 300}},
            guids={"1": {100: f"plex://movie/{HEX['film']}"}, "3": {300: f"plex://movie/{HEX['film']}"}},
            answer={HEX["film"]: _film()},
        )
        other_movies = SimpleNamespace(key="3", type="movie")
        found = read_discover_watched(ctx, [MOVIES, other_movies])
        assert ctx.plextv.discover_user_state.call_args.args[0] == [HEX["film"]]
        assert found.checked == 1 and found.movies == {10}

    def test_a_library_no_row_targets_is_left_out(self):
        ctx = _ctx(section_index={}, guids={"1": {100: f"plex://movie/{HEX['film']}"}}, answer={})
        assert read_discover_watched(ctx, [MOVIES]) == DiscoverWatched()

    @pytest.mark.parametrize(
        "error",
        [
            # Each error's own text carries the URL and the token, as an httpx error can: the warning
            # must not repeat it.
            httpx.ReadTimeout(f"timed out reading {_LEAKY_URL}"),
            httpx.HTTPStatusError(
                f"Server error '500' for url '{_LEAKY_URL}'",
                request=httpx.Request("GET", _LEAKY_URL),
                response=httpx.Response(500),
            ),
            RuntimeError(f"failed: {_LEAKY_URL}"),
        ],
    )
    def test_a_failed_read_is_empty_and_the_warning_names_no_credential(self, error, capsys):
        from loguru import logger

        messages: list[str] = []
        sink = logger.add(messages.append, level="WARNING")
        try:
            ctx = _trailer_only_ctx(error)
            found = read_discover_watched(ctx, [MOVIES, SHOWS])
        finally:
            logger.remove(sink)

        assert found == DiscoverWatched()
        assert len(messages) == 1 and type(error).__name__ in messages[0]
        assert "owner-secret-token" not in messages[0] and "discover.provider" not in messages[0]

    def test_a_run_with_nothing_to_ask_makes_no_request(self):
        ctx = _ctx(section_index={}, guids={}, answer={})
        assert read_discover_watched(ctx, []) == DiscoverWatched()
        ctx.plextv.discover_user_state.assert_not_called()


def test_the_media_type_is_taken_from_the_section():
    ctx = _trailer_only_ctx({})
    read_discover_watched(ctx, [MOVIES, SHOWS])
    assert [c.args for c in ctx.plex.placeholder_guids.call_args_list] == [
        ("1", MediaType.MOVIE),
        ("2", MediaType.SHOW),
    ]
