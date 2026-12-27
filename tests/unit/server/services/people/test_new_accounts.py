"""Noticing a new Plex account from the Plex server's own log, and queueing the pass that hides rows from it."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from shortlist.engine.clients.plextv import PlexTvUser
from shortlist.engine.models import UserType
from shortlist.server.db.models import Delivery, Job, User
from shortlist.server.services import jobs
from shortlist.server.services.people import new_accounts
from shortlist.server.services.people.new_accounts import NewAccountWatch

FIXTURES = Path(__file__).parents[4] / "fixtures"
ORDINARY_LINE, SHARING_CHANGE = (
    json.dumps(frame) for frame in json.loads((FIXTURES / "pms_sharing_change.json").read_text())
)
HIDING = "label!=shortlistgroup_0_0%2Cshortlistgroup_0_1"


def _account(plex_id: int, hides: str = "", profile: str = "") -> PlexTvUser:
    return PlexTvUser(
        id=plex_id,
        username=f"account{plex_id}",
        user_type=UserType.SHARED,
        home=False,
        restricted=bool(profile),
        protected=False,
        filters={"filterMovies": hides, "filterTelevision": hides},
        restriction_profile=profile,
    )


class Socket:
    """The websocket: hands out what the test puts in `lines`; an exception is raised as a dropped connection."""

    def __init__(self) -> None:
        self.lines: asyncio.Queue = asyncio.Queue()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        line = await self.lines.get()
        if isinstance(line, Exception):
            raise line
        return line


async def until(predicate, *, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached in time"
        await asyncio.sleep(0.005)


@pytest.fixture
def world(threaded_sessions, monkeypatch):
    """A server with one row on it, whose plex.tv accounts are whatever the test puts in `roster`."""
    with threaded_sessions() as session:
        session.add(Delivery(collection_slug="picked", user_slug="sarah", library_key="1", rating_key=9001))
        session.commit()
    w = SimpleNamespace(
        sessions=threaded_sessions, roster=[_account(1, HIDING)], reads=0, sockets=[], urls=[], headers=[], drains=[]
    )

    def list_users():
        w.reads += 1
        if isinstance(w.roster, Exception):
            raise w.roster
        return list(w.roster)

    def connect(url, *, additional_headers, **_):
        w.urls.append(url)
        w.headers.append(additional_headers)
        w.sockets.append(Socket())
        return w.sockets[-1]

    plex = SimpleNamespace(notification_socket_url=lambda: "ws://plex:32400/:/websockets/notifications", token="secret")
    ctx = SimpleNamespace(plex=plex, plextv=SimpleNamespace(list_users=list_users))
    state = SimpleNamespace(sessions=threaded_sessions, run_service=SimpleNamespace(build_context=lambda **_: ctx))
    monkeypatch.setattr(new_accounts.websockets, "connect", connect)
    monkeypatch.setattr(new_accounts, "CHECK_EVERY_S", 0)
    monkeypatch.setattr(new_accounts, "RECONNECT_S", 0)
    monkeypatch.setattr(jobs, "drain_in_background", lambda state, reason: w.drains.append(reason))
    w.watch = NewAccountWatch(state)

    def queued() -> list[str]:
        with threaded_sessions() as session:
            return [job.payload["reason"] for job in session.query(Job).filter(Job.kind == "privacy.sync")]

    async def say(line, *, checks: int = 1) -> None:
        """Send a line and wait for the checks it should cause."""
        want = w.reads + checks
        w.sockets[-1].lines.put_nowait(line)
        await until(lambda: w.reads >= want)

    def play(scenario) -> None:
        async def run() -> None:
            w.watch.start()
            try:
                await until(lambda: w.reads >= 1)  # the check made on connecting
                await scenario()
            finally:
                await w.watch.stop()

        asyncio.run(run())

    w.queued, w.say, w.play = queued, say, play
    return w


def test_an_account_that_joins_gets_a_privacy_sync_at_once(world):
    async def scenario():
        assert world.queued() == [], "everyone already hides our rows"
        world.roster.append(_account(2))
        await world.say(SHARING_CHANGE)
        await until(lambda: world.drains)

    world.play(scenario)

    assert world.queued() == ["finding 1 account that could see everyone's rows"]
    assert len(world.drains) == 1, "the pass is started now, not at the job worker's next tick"


def test_an_ordinary_log_line_reads_nothing_from_plex_tv(world):
    """The socket carries every line the Plex server logs, several a second."""

    async def scenario():
        world.roster.append(_account(2))
        for _ in range(20):
            world.sockets[-1].lines.put_nowait(ORDINARY_LINE)
        await until(lambda: world.sockets[-1].lines.empty())
        await asyncio.sleep(0.05)
        assert world.reads == 1
        await world.say(SHARING_CHANGE)  # and the listener is alive, so the silence above means something

    world.play(scenario)


def test_someone_who_joined_while_nobody_was_listening_is_found_on_connecting(world):
    world.roster.append(_account(2))

    async def scenario():
        await until(lambda: world.drains)

    world.play(scenario)

    assert len(world.queued()) == 1


def test_an_account_that_stays_bare_is_asked_about_once_and_again_after_it_left_and_came_back(world):
    """Our own filter writes send the same message, so an account Plex refuses a filter for would otherwise queue a
    pass that writes, which sends a message, which queues a pass."""

    async def scenario():
        world.roster.append(_account(2))
        await world.say(SHARING_CHANGE)
        await until(lambda: len(world.drains) == 1)
        await world.say(SHARING_CHANGE)
        await world.say(SHARING_CHANGE)
        assert len(world.queued()) == 1

        gone = world.roster.pop()
        await world.say(SHARING_CHANGE)
        world.roster.append(gone)
        await world.say(SHARING_CHANGE)
        await until(lambda: len(world.drains) == 2)

    world.play(scenario)

    assert len(world.queued()) == 2


@pytest.mark.parametrize("why", ["left alone", "restriction profile", "no row on the server"])
def test_an_account_there_is_nothing_to_write_for_queues_nothing(world, why):
    with world.sessions() as session:
        if why == "left alone":
            session.add(User(plex_account_id=2, username="kim", slug="kim", manage_sharing=False))
        if why == "no row on the server":
            session.query(Delivery).delete()
        session.commit()
    ctx = world.watch._state.run_service.build_context()
    world.roster.append(_account(2, profile="older_kid" if why == "restriction profile" else ""))

    assert world.watch._queue_for_new_accounts(ctx) is False
    assert world.queued() == []


def test_a_burst_of_messages_is_one_check_then_one_more(world, monkeypatch):
    """A run that writes 50 filters sends 50 messages."""
    monkeypatch.setattr(new_accounts, "CHECK_EVERY_S", 0.2)

    async def scenario():
        for _ in range(50):
            world.sockets[-1].lines.put_nowait(SHARING_CHANGE)
        await until(lambda: world.reads == 2)
        await asyncio.sleep(0.4)
        assert world.reads == 2

    world.play(scenario)


def test_a_failed_check_does_not_stop_the_listener(world):
    async def scenario():
        good, world.roster = world.roster, ConnectionError("plex.tv is down")
        await world.say(SHARING_CHANGE)
        world.roster = [*good, _account(2)]
        await world.say(SHARING_CHANGE)
        await until(lambda: world.drains)

    world.play(scenario)

    assert len(world.sockets) == 1, "the connection was kept"


def test_a_dropped_connection_is_made_again_and_the_token_never_goes_in_the_address(world):
    async def scenario():
        world.sockets[-1].lines.put_nowait(ConnectionError("dropped"))
        await until(lambda: len(world.sockets) == 2)

    world.play(scenario)

    assert set(world.urls) == {"ws://plex:32400/:/websockets/notifications?filters=log"}
    assert world.headers[0] == {"X-Plex-Token": "secret"}


def test_a_replaced_server_is_listened_to_afresh(world):
    """Its accounts are the same people with empty filters, so none of them counts as already asked about."""
    world.roster.append(_account(2))

    async def scenario():
        await until(lambda: len(world.drains) == 1)
        await world.watch.reconnect()
        await until(lambda: len(world.drains) == 2)

    world.play(scenario)

    assert len(world.sockets) == 2
