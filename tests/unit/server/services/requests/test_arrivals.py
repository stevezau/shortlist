"""What follows when a title on someone's Watchlist arrives: once per person, and never for one that was there."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from shortlist.server.db.models import Collection, Job, Run, User, WatchlistTitle
from shortlist.server.services import jobs
from shortlist.server.services.requests import arrivals
from shortlist.server.settings_store import SettingsStore

ALEX, SAM, GONE = 1, 2, 3


@pytest.fixture
def world(sessions, monkeypatch):
    """Alex and Sam have a From your watchlist row. ``held`` is what the libraries hold, None when Plex is down."""
    monkeypatch.delenv("SHORTLIST_DRY_RUN", raising=False)
    with sessions() as session:
        for user_id, name in ((ALEX, "alex"), (SAM, "sam"), (GONE, "kim")):
            session.add(User(id=user_id, plex_account_id=user_id, username=name, slug=name, enabled=user_id != GONE))
        session.add(Collection(id=5, slug="listed", name="Listed", enabled=True, watchlist_row=True))
        session.add(Collection(id=6, slug="picked", name="Picked", enabled=True))
        session.commit()
    box = SimpleNamespace(held=set(), sessions=sessions)
    start = AsyncMock()
    box.state = SimpleNamespace(sessions=sessions, run_service=SimpleNamespace(start_run=start))
    box.start = start
    # What each item is: a trailer standing in for the title holds nothing real.
    box.trailers = set()
    plex = SimpleNamespace(
        clip_items=lambda keys: {key: key for key in keys}, holds_real_title=lambda key: key not in box.trailers
    )

    def by_tmdb(media, ids, _libraries):
        return [SimpleNamespace(rating_key=n, tmdb_id=n, media=media) for n in ids if (media.value, n) in box.held]

    table = SimpleNamespace(by_tmdb=by_tmdb, section_keys=lambda: {"1"})
    box.state.run_service.build_context = lambda **_: SimpleNamespace(plex=plex, library_table=table)
    monkeypatch.setattr(
        arrivals, "owned_titles", lambda _state, keys, **_: None if box.held is None else box.held & set(keys)
    )
    return box


def lists(box, user_id: int, tmdb_id: int, **fields) -> None:
    with box.sessions() as session:
        session.add(WatchlistTitle(user_id=user_id, tmdb_id=tmdb_id, media="movie", title=f"Film {tmdb_id}", **fields))
        session.commit()


def state_of(box) -> dict[tuple[int, int], str]:
    with box.sessions() as session:
        return {(row.user_id, row.tmdb_id): row.arrival for row in session.query(WatchlistTitle)}


def queued(box, kind: str) -> list[dict]:
    with box.sessions() as session:
        return [job.payload for job in session.query(Job).filter_by(kind=kind, status="queued")]


def test_a_title_that_lands_is_told_to_everyone_waiting_for_it_once(world):
    lists(world, ALEX, 7)
    lists(world, SAM, 7)
    lists(world, SAM, 8)
    arrivals.note(world.state, new=True)
    assert set(state_of(world).values()) == {arrivals.AWAITED}
    assert queued(world, arrivals.ROW_JOB) == []

    world.held = {("movie", 7)}
    arrivals.note(world.state)
    arrivals.note(world.state)

    assert state_of(world) == {(ALEX, 7): "arrived", (SAM, 7): "arrived", (SAM, 8): "awaited"}
    assert queued(world, arrivals.ROW_JOB) == [{"people": [ALEX, SAM]}]
    assert len(queued(world, arrivals.EMAIL_JOB)) == 1


def test_a_title_the_server_had_all_along_is_no_arrival(world):
    lists(world, ALEX, 7)
    world.held = {("movie", 7)}

    arrivals.note(world.state, new=True)

    assert state_of(world) == {(ALEX, 7): arrivals.DONE} and queued(world, arrivals.ROW_JOB) == []


def test_nothing_is_decided_while_the_libraries_cannot_be_read(world):
    lists(world, ALEX, 7)
    arrivals.note(world.state, new=True)
    world.held = None

    arrivals.note(world.state)

    assert state_of(world) == {(ALEX, 7): arrivals.AWAITED}


def test_a_title_taken_off_the_watchlist_is_not_told_about(world):
    lists(world, ALEX, 7, arrival=arrivals.AWAITED, gone_at=datetime.now(UTC))
    world.held = {("movie", 7)}

    arrivals.note(world.state)

    assert state_of(world) == {(ALEX, 7): arrivals.AWAITED} and queued(world, arrivals.EMAIL_JOB) == []


def test_later_arrivals_join_the_build_that_waits(world):
    lists(world, ALEX, 7, arrival=arrivals.AWAITED)
    lists(world, SAM, 8, arrival=arrivals.AWAITED)
    for tmdb_id in (7, 8):
        world.held.add(("movie", tmdb_id))
        arrivals.note(world.state)

    assert queued(world, arrivals.ROW_JOB) == [{"people": [ALEX, SAM]}]


@pytest.mark.parametrize("fields", [{"before_switch": True}, {"already_listed": True}, {"ago": 7}])
def test_only_a_title_just_added_counts_as_a_new_request(world, fields):
    fresh = {k: v for k, v in fields.items() if k != "ago"}
    lists(world, ALEX, 7, first_seen_at=datetime.now(UTC) - timedelta(hours=fields.get("ago", 0)), **fresh)
    lists(world, SAM, 8)

    with world.sessions() as session:
        assert [row.tmdb_id for row in arrivals.newly_asked(session)] == [8]


def test_only_the_watchlist_rows_of_people_with_rows_are_built(world):
    result = asyncio.run(arrivals.build_rows(world.state, {"people": [ALEX, GONE]}))

    world.start.assert_awaited_once_with(trigger="arrival", dry_run=False, user_ids=[ALEX], collection_ids=[5])
    assert result["detail"] == "Started a run for 1 person"


@pytest.mark.parametrize(("minutes", "waits"), [(3, True), (30, False)])
def test_builds_are_at_least_ten_minutes_apart(world, minutes, waits):
    with world.sessions() as session:
        session.add(Run(trigger="arrival", status="ok", started_at=datetime.now(UTC) - timedelta(minutes=minutes)))
        session.commit()

    if waits:
        with pytest.raises(jobs.JobPostponed):
            asyncio.run(arrivals.build_rows(world.state, {"people": [ALEX]}))
    else:
        asyncio.run(arrivals.build_rows(world.state, {"people": [ALEX]}))

    assert world.start.await_count == (0 if waits else 1)


@pytest.mark.parametrize("off", ["safe mode", "paused", "row switched off"])
def test_no_run_starts_when_nothing_may_change(world, monkeypatch, off):
    if off == "safe mode":
        monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")
    with world.sessions() as session:
        if off == "paused":
            SettingsStore(session).set("paused_all", True)
        if off == "row switched off":
            session.get(Collection, 5).enabled = False
        session.commit()

    assert asyncio.run(arrivals.build_rows(world.state, {"people": [ALEX]}))["quiet"]
    world.start.assert_not_awaited()


def test_a_trailer_that_stands_in_for_a_title_is_not_its_arrival(world):
    lists(world, ALEX, 7, asked_told_at=datetime.now(UTC))
    world.held, world.trailers = {("movie", 7)}, {7}
    arrivals.note(world.state, new=True)
    arrivals.note(world.state)
    assert state_of(world) == {(ALEX, 7): "awaited"} and queued(world, arrivals.EMAIL_JOB) == []

    world.trailers = set()
    arrivals.note(world.state)
    assert state_of(world) == {(ALEX, 7): "arrived"}
    with world.sessions() as session:
        assert session.query(WatchlistTitle).one().arrived_at is not None


def test_what_lands_while_nothing_reads_the_watchlists_is_never_an_arrival(world):
    lists(world, ALEX, 7, asked_told_at=datetime.now(UTC))
    arrivals.note(world.state, new=True)
    with world.sessions() as session:
        arrivals.stop_waiting(session)
        session.commit()
    world.held = {("movie", 7)}

    arrivals.note(world.state)
    arrivals.note(world.state, new=True)  # they are read again

    assert state_of(world) == {(ALEX, 7): "done"} and queued(world, arrivals.EMAIL_JOB) == []
