"""Which films a movie night may hold, and how they are ranked."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import (
    Candidate,
    EngineConfig,
    MediaType,
    RowSpec,
    UserProfile,
    UserType,
    WatchedItem,
)
from shortlist.engine.rows import movie_night
from shortlist.engine.rows.pools import RowPolicy

FILMS = {1: "Comedy", 2: "Comedy", 3: "Horror", 4: "Comedy", 5: "Drama", 6: "Comedy"}
SPEC = RowSpec(slug="night", name_template="Movie night", size=12, media="movie", shared=True, audience={1, 2})


def _ctx(tmp_path, *, hidden: dict[str, set[int]] | None = None):
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section(
        "1",
        "sig",
        [TitleRow("1", 100 + i, i, MediaType.MOVIE, f"Film {i}", genres=genre) for i, genre in FILMS.items()],
    )
    ctx = MagicMock()
    ctx.config = EngineConfig()
    ctx.concurrency = 1
    ctx.library_table = table
    ctx.delivery_sections = [SimpleNamespace(key="1", type="movie", title="Movies")]
    ctx.section_index = {"1": {i: 100 + i for i in FILMS}}
    ctx.discover_watched = None
    ctx.run_at = None
    ctx.token_for_user = lambda user: user.username
    ctx.plex.visible_to.side_effect = lambda token, keys: set(keys) - (hidden or {}).get(token, set())
    return ctx


def _person(account: int, name: str, watched: tuple[int, ...] = (), **fields) -> UserProfile:
    history = [WatchedItem(f"Film {i}", MediaType.MOVIE, datetime(2026, 1, 1, tzinfo=UTC), tmdb_id=i) for i in watched]
    # A history that is never empty, so nothing tries to fetch one.
    history.append(WatchedItem("Elsewhere", MediaType.MOVIE, datetime(2025, 1, 1, tzinfo=UTC), tmdb_id=999))
    return UserProfile(
        username=name, plex_account_id=account, user_type=UserType.SHARED, slug=name, history=history, **fields
    )


@pytest.fixture
def pools(monkeypatch):
    """Each person's pool, by name: {tmdb_id: rating}."""
    scores: dict[str, dict[int, float]] = {}

    def pools_for(self: RowPolicy, spec):
        ranked = [
            Candidate(tmdb_id, f"Film {tmdb_id}", MediaType.MOVIE, rating=rating)
            for tmdb_id, rating in scores.get(self.user.username, {}).items()
        ]
        return ranked, ranked, ranked

    monkeypatch.setattr(RowPolicy, "pools_for", pools_for)
    return scores


def _eligible(ctx, people):
    return movie_night.eligible(ctx, SPEC, people, seed_index={}, library_index={})


def _ids(night) -> list[int]:
    return [title.tmdb_id for title in night.titles]


def test_no_source_that_sends_watched_titles_to_the_ai_is_used(tmp_path):
    ctx = _ctx(tmp_path)
    spec = replace(SPEC, candidate_sources=["ai_similar", "llm_web", "tmdb_discover"])

    assert movie_night.night_sources(ctx, spec) == ["tmdb_discover"]


def test_the_person_who_likes_it_least_decides_the_order(tmp_path, pools):
    pools["ann"] = {1: 10.0, 2: 6.0, 4: 5.0}
    pools["bob"] = {1: 1.0, 2: 6.0, 4: 10.0}

    night = _eligible(_ctx(tmp_path), [_person(1, "ann"), _person(2, "bob")])

    # 1 is Ann's favourite and Bob's least: it ranks behind both titles that suit the two of them.
    assert _ids(night)[:3] == [2, 4, 1]


def test_a_title_in_one_pool_is_scored_for_the_other_by_genre(tmp_path, pools):
    pools["ann"] = {3: 9.0, 6: 9.0}

    night = _eligible(_ctx(tmp_path), [_person(1, "ann"), _person(2, "bob", watched=(1, 2))])

    # Bob watches comedies, so the comedy outranks the horror film Ann's pool offered just as strongly.
    assert _ids(night).index(6) < _ids(night).index(3)


@pytest.mark.parametrize(
    ("changes", "gone"),
    [
        ({"watched": (1,)}, 1),
        ({"blocked_seeds": {2}}, 2),
        ({"excluded_genres": {"horror"}}, 3),
    ],
)
def test_one_persons_history_block_or_exclusion_takes_a_title_out(tmp_path, pools, changes, gone):
    pools["ann"] = dict.fromkeys(FILMS, 5.0)

    night = _eligible(_ctx(tmp_path), [_person(1, "ann"), _person(2, "bob", **changes)])

    assert set(_ids(night)) == set(FILMS) - {gone}


def _many_genres(ctx, tmdb_id: int, genres: str) -> None:
    """Give one film genres past the two it is ranked by."""
    film = ctx.library_table.by_tmdb(MediaType.MOVIE, [tmdb_id])[0]
    ctx.library_table.update_titles("1", [replace(film, genres=genres)], gone=[])


def test_a_genre_someone_excludes_is_left_out_wherever_plex_lists_it(tmp_path, pools):
    pools["ann"] = dict.fromkeys(FILMS, 5.0)
    ctx = _ctx(tmp_path)
    _many_genres(ctx, 6, "Comedy\nDrama\nFamily\nHorror")

    night = _eligible(ctx, [_person(1, "ann"), _person(2, "bob", excluded_genres={"horror"})])

    assert set(_ids(night)) == set(FILMS) - {3, 6}


def test_a_film_with_many_genres_ranks_by_its_main_ones(tmp_path, pools):
    pools["ann"] = {5: 9.0, 6: 9.0}
    ctx = _ctx(tmp_path)
    _many_genres(ctx, 3, "Drama")
    _many_genres(ctx, 6, "Comedy\nDrama\nFamily\nMystery\nWar\nWestern")

    night = _eligible(ctx, [_person(1, "ann"), _person(2, "bob", watched=(1, 2, 3))])

    # Bob mostly watches comedies: its four other genres must not drop it below a drama.
    assert _ids(night).index(6) < _ids(night).index(5)


def test_a_title_one_person_cannot_see_is_left_out(tmp_path, pools):
    pools["ann"] = dict.fromkeys(FILMS, 5.0)

    night = _eligible(_ctx(tmp_path, hidden={"bob": {105}}), [_person(1, "ann"), _person(2, "bob")])

    assert 5 not in _ids(night) and len(night.titles) == 5


@pytest.mark.parametrize("failure", ["history", "visibility", "token"])
def test_someone_who_cannot_be_read_gives_no_titles_and_is_named(tmp_path, pools, failure):
    ctx = _ctx(tmp_path)
    bob = _person(2, "bob")
    if failure == "history":
        bob.history_read_failed = True
    elif failure == "visibility":
        read = ctx.plex.visible_to.side_effect

        def visible(token, keys):
            if token == "bob":
                raise RuntimeError("unreachable")
            return read(token, keys)

        ctx.plex.visible_to.side_effect = visible
    else:
        ctx.token_for_user = lambda user: None if user.username == "bob" else user.username
    pools["ann"] = dict.fromkeys(FILMS, 5.0)

    night = _eligible(ctx, [_person(1, "ann"), bob])

    assert (night.titles, night.unreadable) == ((), ("bob",))


def test_the_ai_web_search_is_never_a_source(tmp_path):
    ctx = _ctx(tmp_path)
    ctx.config.candidate_sources = ["llm_web", "trakt"]

    assert movie_night.night_sources(ctx, SPEC) == ["trakt"]


def test_a_saved_list_leads_and_a_mood_list_takes_nothing_else():
    titles = [movie_night.NightTitle(i, f"Film {i}", None, None, {}, 0.0, 0.0) for i in (1, 2, 3)]
    night = movie_night.Night(titles=tuple(titles))

    listed = movie_night.arrange(night, [(3, "Short and funny"), (9, "Gone")], only_chosen=True)
    topped_up = movie_night.arrange(night, [(3, "")], only_chosen=False)

    assert [(t.tmdb_id, reason) for t, reason in listed] == [(3, "Short and funny")]
    assert [t.tmdb_id for t, _ in topped_up] == [3, 1, 2]


def test_a_mood_can_choose_what_nobodys_pool_holds(tmp_path, pools):
    pools["ann"] = dict.fromkeys(range(100, 201), 5.0)  # enough that no top-up is needed
    ctx = _ctx(tmp_path)
    table = ctx.library_table
    rows = [TitleRow("1", 100 + i, i, MediaType.MOVIE, f"Film {i}", genres="Comedy", minutes=90) for i in (1, 2, 3, 4)]
    short = TitleRow("1", 105, 5, MediaType.MOVIE, "Film 5", genres="Comedy", minutes=4)
    table.replace_section("1", "sig", [*rows, short])
    ctx.similar_titles.matching.return_value = [rows[3]]
    people = [_person(1, "ann", watched=(1,)), _person(2, "bob")]
    night = replace(SPEC, mood="something funny")

    asked = movie_night.eligible(ctx, night, people, seed_index={}, library_index={})
    plain = _eligible(ctx, people)

    assert set(_ids(asked)) == {2, 3, 4}  # 1 was watched and 5 is a 4-minute short
    assert ctx.similar_titles.matching.call_args.args == ("something funny",)
    assert _ids(plain) == []


def test_a_mood_works_without_search_by_description(tmp_path, pools):
    ctx = _ctx(tmp_path)
    ctx.similar_titles = None

    night = movie_night.eligible(
        ctx, replace(SPEC, mood="funny"), [_person(1, "ann"), _person(2, "bob")], seed_index={}, library_index={}
    )

    assert set(_ids(night)) == set(FILMS)


def test_a_saved_title_that_left_every_pool_is_still_built(tmp_path, pools):
    pools["ann"] = dict.fromkeys(range(100, 201), 5.0)
    saved = replace(SPEC, mood="funny", night_picks=((2, "Short and funny"), (1, "Seen since")))
    ctx = _ctx(tmp_path)

    night = movie_night.eligible(
        ctx, saved, [_person(1, "ann", watched=(1,)), _person(2, "bob")], seed_index={}, library_index={}
    )

    assert _ids(night) == [2]
    ctx.similar_titles.matching.assert_not_called()


@pytest.mark.parametrize(("films_only", "asked"), [(True, {"media": MediaType.MOVIE}), (False, {})])
def test_only_a_preview_reads_films_alone(tmp_path, pools, films_only, asked):
    """A run builds other rows from the same history, so it must hold their shows too."""
    ctx = _ctx(tmp_path)
    ctx.history_source.fetch.side_effect = lambda person, **_kwargs: _person(1, "ann").history
    people = [replace(_person(1, "ann"), history=[]), _person(2, "bob")]

    movie_night.eligible(ctx, SPEC, people, seed_index={}, library_index={}, films_only=films_only)

    assert ctx.history_source.fetch.call_args.kwargs == asked


def test_people_are_read_at_the_same_time_and_kept_in_order(tmp_path, pools):
    ctx = _ctx(tmp_path)
    ctx.concurrency = 2
    together = threading.Barrier(2)

    def fetch(person):
        together.wait(timeout=10)  # breaks unless both people are being read at once
        if person.username != "ann":
            raise RuntimeError("unreachable")
        return _person(1, "ann", watched=(1,)).history

    ctx.history_source.fetch.side_effect = fetch
    people = [replace(_person(account, name), history=[]) for account, name in ((1, "ann"), (2, "bob"))]

    night = _eligible(ctx, people)

    assert night.unreadable == ("bob",)
    assert [item.tmdb_id for item in people[0].history] == [1, 999]
