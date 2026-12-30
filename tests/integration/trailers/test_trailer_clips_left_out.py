"""A clip sits in the owner's own library, so nothing but its trailer row may count, pick or show it as a title."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import TRAILER_SOURCE, MediaType, RowSpec, UserProfile, UserType
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.indexes import build_indexes
from shortlist.engine.watching.history import ShareTokenWatchSource
from shortlist.server.db.models import PickRow, TrailerFile, User
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.requests import title_state
from shortlist.server.services.runs.pick_history import DbPickHistory
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.watching import events
from tests.db_helpers import disposing_engine
from tests.fakes.fake_plex import FakeHistoryEntry, FakeMovie
from tests.integration.engine.engine_vs_fake_support import EngineConfig, clients, engine_ctx, roster
from tests.integration.trailers.trailer_support import (
    CLIP_KEY,
    CLIP_TITLE,
    FILMS,
    ONLY_CLIP,
    add_clip,
    clip_client,
)


@pytest.fixture
def server(fakes):
    state, pms_url, _ = fakes
    add_clip(state)
    return state, pms_url, clip_client(state, pms_url)


@pytest.fixture
def sessions(tmp_path):
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        yield make_session_factory(engine)


def _context(server, rows, **collaborators):
    state, pms_url, plex = server
    config = EngineConfig(row_size=12, min_history=5, rows=rows, rows_defined=True)
    return engine_ctx(state, plex, clients(state, pms_url)[1], config, **collaborators)


def _row(**kwargs) -> RowSpec:
    return RowSpec(slug="picked", name_template="Picked", size=12, **kwargs)


def _films(plex):
    return next(s for s in plex.sections() if s.key == FILMS)


def _state(server, tmp_path):
    ctx = SimpleNamespace(plex=server[2], library_table=LibraryTable(tmp_path / "library.db"))
    return SimpleNamespace(run_service=SimpleNamespace(build_context=lambda **_: ctx)), ctx


def test_the_library_index_and_table_do_not_hold_a_title_the_server_has_only_as_a_clip(server, tmp_path):
    table = LibraryTable(tmp_path / "library.db")
    ctx = _context(server, [_row()], library_table=table)
    users = [UserProfile(username="sarah", plex_account_id=100, user_type=UserType.SHARED)]

    seed_index, library_index = build_indexes(ctx, users, ctx.plex.sections())

    assert ONLY_CLIP not in library_index[MediaType.MOVIE]
    assert CLIP_KEY not in seed_index
    assert len(library_index[MediaType.MOVIE]) == len(server[0].movies) - 1
    assert ONLY_CLIP not in server[2].build_library_index(_films(server[2]))


def test_a_clip_is_in_the_index_once_the_real_film_is_in_its_item(server):
    server[0].item(CLIP_KEY).file = "/media/clips/x {edition-Trailer}.mp4"
    server[0].item(CLIP_KEY).more_files = ["/media/Movies/x.mkv"]

    assert server[2].build_library_index(_films(server[2]))[ONLY_CLIP] == CLIP_KEY


def test_a_search_and_the_top_rated_list_leave_a_clip_out(server):
    plex = server[2]

    assert plex.search_titles(CLIP_TITLE) == []
    assert ONLY_CLIP not in [tmdb_id for tmdb_id, _ in plex.top_rated(_films(plex), 5)]
    # Both would have found it: it is the best rated film there.
    plex.clip_keys = frozenset()
    plex._top_rated_cache.clear()
    assert [title.title for title in plex.search_titles(CLIP_TITLE)] == [CLIP_TITLE]
    assert plex.top_rated(_films(plex), 5)[0][0] == ONLY_CLIP


def test_the_request_check_does_not_count_a_clip_as_owned(server, tmp_path):
    state, _ = _state(server, tmp_path)
    real = next(iter(server[0].movies.values())).tmdb_id

    owned = title_state.owned_titles(state, [("movie", ONLY_CLIP), ("movie", real)])

    assert owned == {("movie", real)}


def test_a_page_asks_the_stored_library_and_never_lists_it_again(server, tmp_path, monkeypatch):
    state, _ = _state(server, tmp_path)
    real = ("movie", next(iter(server[0].movies.values())).tmdb_id)
    assert title_state.owned_titles(state, [real], refresh=False) is None  # nothing stored yet

    title_state.owned_titles(state, [real])
    monkeypatch.setattr(title_state, "refresh_library", lambda *_: pytest.fail("listed the library"))

    assert title_state.owned_titles(state, [real, ("movie", ONLY_CLIP)], refresh=False) == {real}


def test_a_title_only_a_deleted_library_held_is_no_longer_owned(server, tmp_path):
    other = server[0].add_section(9, "movie", "Other")
    other.items[950] = FakeMovie(950, "Elsewhere", 2020, 1, 888888, 7.0)
    state, ctx = _state(server, tmp_path)
    assert title_state.owned_titles(state, [("movie", 888888)]) == {("movie", 888888)}

    del server[0].sections[9]
    ctx.plex = clip_client(server[0], server[1])

    assert title_state.owned_titles(state, [("movie", 888888)], refresh=False) == set()


def test_playing_a_clip_is_never_watch_history(server):
    state, pms_url, plex = server
    plextv = clients(state, pms_url)[1]
    sarah = next(u for u in roster(plextv) if u.username == "sarah")
    state.scrobble(sarah.plex_account_id, CLIP_KEY)
    state.history.append(FakeHistoryEntry(account_id=sarah.plex_account_id, rating_key=CLIP_KEY, viewed_at=1))
    token = f"server-{sarah.plex_account_id}"

    watched = ShareTokenWatchSource(plex, plextv, owner_token=state.owner_token).fetch(sarah)
    copied = plex.read_watch_state([(FILMS, MediaType.MOVIE)], token)

    assert CLIP_KEY not in [w.rating_key for w in watched]
    assert CLIP_KEY not in [item.rating_key for item in copied.items.values()]
    assert CLIP_KEY in events._trailer_keys(plex)
    plex.clip_keys = frozenset()
    assert CLIP_KEY in [
        item.rating_key for item in plex.read_watch_state([(FILMS, MediaType.MOVIE)], token).items.values()
    ]


def test_a_run_picks_a_clip_for_no_ordinary_row(server):
    state = server[0]
    ctx = _context(server, [_row()])

    report = engine_run(ctx, roster(ctx.plextv))

    assert report.ok
    assert state.collections
    assert not [p for user in report.users for p in user.picks if p.rating_key == CLIP_KEY]
    assert not [c for c in state.collections.values() if CLIP_KEY in c.item_keys]


def test_the_clip_keys_are_the_items_of_clips_on_record(sessions):
    with sessions() as session:
        session.add(TrailerFile(tmdb_id=1, media="movie", section_key="1", folder="x", state="ready", rating_key=7))
        session.add(TrailerFile(tmdb_id=2, media="movie", section_key="1", folder="y", state="leaving", rating_key=8))
        session.add(TrailerFile(tmdb_id=3, media="movie", section_key="1", folder="z", state="gone"))
        session.commit()

        assert trailer_state.clip_keys(session) == {7, 8}


def test_a_trailer_rows_picks_never_count_as_held_shown_or_played(sessions):
    with sessions() as session:
        user = User(plex_account_id=1, username="sarah", slug="sarah")
        session.add(user)
        session.flush()
        for tmdb_id, sources in ((1, TRAILER_SOURCE), (2, "tmdb_similar")):
            session.add(
                PickRow(
                    user_id=user.id,
                    tmdb_id=tmdb_id,
                    media_type="movie",
                    rating_key=50 + tmdb_id,
                    rank=1,
                    collection_slug="row",
                    sources=sources,
                )
            )
        session.commit()

        assert title_state.once_held(session, [("movie", 1), ("movie", 2)]) == {("movie", 2)}
        assert set(events.tmdb_by_rating_key(session)) == {52}
    shown = DbPickHistory(sessions).first_shown_since("sarah", "row", date(2000, 1, 1))
    assert {key.tmdb_id for key in shown} == {2}
