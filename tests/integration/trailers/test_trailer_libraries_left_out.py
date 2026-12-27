"""A trailer library holds only stand-ins, so nothing but the trailer row may count or build what is in it."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from shortlist.engine.clients.plex_pms import PlexClient, content_sections
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import TRAILER_SOURCE, MediaType, RowSpec, UserProfile, UserType
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.indexes import build_indexes
from shortlist.engine.rows.targets import target_sections
from shortlist.engine.watching.history import ShareTokenWatchSource
from shortlist.server.db.models import PickRow, TrailerFile, User
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.requests import title_state
from shortlist.server.services.runs.pick_history import DbPickHistory
from shortlist.server.services.settings import connection_choices
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.watching import events
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import disposing_engine
from tests.fakes.fake_plex import FakeHistoryEntry
from tests.integration.engine.engine_vs_fake_support import EngineConfig, clients, engine_ctx, roster
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes
from tests.integration.trailers.trailer_support import (
    ONLY_STAND_IN,
    STAND_IN_KEY,
    TRAILERS,
    add_trailer_library,
    trailer_client,
)


@pytest.fixture
def server(fakes):
    state, pms_url, _ = fakes
    add_trailer_library(state)
    return state, pms_url, trailer_client(state, pms_url)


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


def test_no_other_row_targets_a_trailer_library_and_a_trailer_row_targets_nothing_else(server):
    sections = server[2].sections()

    assert TRAILERS not in [s.key for s in target_sections(sections, _row())]
    assert TRAILERS not in [s.key for s in target_sections(sections, _row(library_keys=[str(TRAILERS)]))]
    assert [s.key for s in target_sections(sections, _row(trailer_row=True))] == [TRAILERS]


def test_the_cold_start_library_is_never_a_trailer_library(server):
    server[0].sections.pop(1)

    assert MediaType.MOVIE not in server[2].sections_by_type()


def test_the_library_index_and_table_hold_nothing_from_a_trailer_library(server, tmp_path):
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section(str(TRAILERS), "indexed-before-it-was-one", [])
    ctx = _context(server, [_row(), _row(trailer_row=True)], library_table=table)
    users = [UserProfile(username="sarah", plex_account_id=100, user_type=UserType.SHARED)]

    seed_index, library_index = build_indexes(ctx, users, ctx.plex.sections())

    assert ONLY_STAND_IN not in library_index[MediaType.MOVIE]
    assert STAND_IN_KEY not in seed_index
    assert str(TRAILERS) not in ctx.section_index
    assert str(TRAILERS) not in table.section_keys()
    assert TRAILERS in [s.key for s in ctx.delivery_sections]


def test_a_direct_index_of_a_trailer_library_is_empty(server):
    plex = server[2]
    trailer = next(s for s in plex.sections() if s.key == TRAILERS)

    assert plex.build_library_index(trailer) == {}


def test_the_request_check_does_not_count_a_stand_in_as_owned(server, tmp_path):
    ctx = SimpleNamespace(plex=server[2], library_table=LibraryTable(tmp_path / "library.db"))
    state = SimpleNamespace(run_service=SimpleNamespace(build_context=lambda **_: ctx))
    real = next(iter(server[0].movies.values())).tmdb_id

    owned = title_state.owned_titles(state, [("movie", ONLY_STAND_IN), ("movie", real)])

    assert owned == {("movie", real)}


def test_a_page_asks_the_stored_library_and_never_lists_it_again(server, tmp_path, monkeypatch):
    table = LibraryTable(tmp_path / "library.db")
    ctx = SimpleNamespace(plex=server[2], library_table=table)
    state = SimpleNamespace(run_service=SimpleNamespace(build_context=lambda **_: ctx))
    real = ("movie", next(iter(server[0].movies.values())).tmdb_id)
    assert title_state.owned_titles(state, [real], refresh=False) is None  # nothing stored yet

    title_state.owned_titles(state, [real])
    monkeypatch.setattr(title_state, "refresh_library", lambda *_: pytest.fail("listed the library"))

    assert title_state.owned_titles(state, [real, ("movie", ONLY_STAND_IN)], refresh=False) == {real}


def test_playing_a_stand_in_is_never_watch_history(server):
    state, pms_url, plex = server
    plextv = clients(state, pms_url)[1]
    sarah = next(u for u in roster(plextv) if u.username == "sarah")
    state.history.append(FakeHistoryEntry(account_id=sarah.plex_account_id, rating_key=STAND_IN_KEY, viewed_at=1))

    watched = ShareTokenWatchSource(plex, plextv, owner_token=state.owner_token).fetch(sarah)

    assert STAND_IN_KEY not in [w.rating_key for w in watched]


def test_every_item_in_a_trailer_library_is_a_stand_in_even_without_its_label(server):
    state, _, plex = server
    state.sections[TRAILERS].items[STAND_IN_KEY].labels = []

    assert plex.placeholder_keys(TRAILERS, MediaType.MOVIE) == {STAND_IN_KEY}
    assert STAND_IN_KEY in events._trailer_keys(plex)


def test_a_run_builds_no_ordinary_row_in_a_trailer_library(server):
    state = server[0]
    ctx = _context(server, [_row()])

    report = engine_run(ctx, roster(ctx.plextv))

    assert report.ok
    assert state.collections
    assert not [c for c in state.collections.values() if c.section_id == TRAILERS]
    assert not [p for user in report.users for p in user.picks if p.rating_key == STAND_IN_KEY]


def test_the_library_picker_and_its_counts_leave_trailer_libraries_out(server, sessions, monkeypatch):
    with sessions() as session:
        trailer_state.update_in_transaction(session, libraries={"movie": str(TRAILERS)})
        SettingsStore(session).set_in_transaction("trailers.movie_plex_path", "/data/trailers")
        session.commit()
    plain = PlexClient(server[1], server[0].owner_token)
    monkeypatch.setattr(connection_choices, "saved_plex_client", lambda store: plain)
    monkeypatch.setattr(connection_choices, "cached_plex_read", lambda state, key, read: read())

    listed = connection_choices.read_libraries(SimpleNamespace(sessions=sessions, secrets=None))

    assert str(TRAILERS) not in [library["key"] for library in listed]
    assert len(listed) == len(content_sections(plain.sections())) == 2


def test_a_library_stays_a_trailer_library_while_a_clip_of_ours_is_recorded_in_it(sessions):
    with sessions() as session:
        session.add(TrailerFile(tmdb_id=1, media="movie", section_key="7", folder="x", state="ready"))
        session.add(TrailerFile(tmdb_id=2, media="movie", section_key="8", folder="y", state="gone"))
        session.commit()

        assert trailer_state.library_keys(session) == {"7"}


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
