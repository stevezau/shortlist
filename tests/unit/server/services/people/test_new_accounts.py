"""Noticing a new Plex account from the Plex server's own log, and queueing the pass that hides rows from it."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.clients.plextv import PlexTvUser
from shortlist.engine.models import UserType
from shortlist.server import main
from shortlist.server.db.models import Collection, Delivery, Job, RestrictionSnapshotRow, User
from shortlist.server.services import jobs, threads
from shortlist.server.services.people import new_accounts
from shortlist.server.services.people.new_accounts import NewAccountWatch

FIXTURES = Path(__file__).parents[4] / "fixtures"
ORDINARY_LINE, SHARING_CHANGE = (
    json.dumps(frame) for frame in json.loads((FIXTURES / "pms_sharing_change.json").read_text())
)
HIDING = "label!=shortlistgroup_0_0%2Cshortlistgroup_0_1"


def _account(plex_id: int, hides: str = "", profile: str = "", tv: str | None = None) -> PlexTvUser:
    return PlexTvUser(
        id=plex_id,
        username=f"account{plex_id}",
        user_type=UserType.SHARED,
        home=False,
        restricted=bool(profile),
        protected=False,
        filters={"filterMovies": hides, "filterTelevision": hides if tv is None else tv},
        restriction_profile=profile,
    )


class Socket:
    """The websocket: hands out what the test puts in `lines`; an exception is raised, as a dropped connection does.
    `StopAsyncIteration` is a connection Plex closed properly."""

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
    """A server with one row on it, whose plex.tv accounts are whatever the test puts in `roster`. It starts with
    account 1, whose filter Shortlist has written."""
    with threaded_sessions() as session:
        session.add(Collection(name="Picked", slug="picked", enabled=True))
        session.add(Delivery(collection_slug="picked", user_slug="sarah", library_key="1", rating_key=9001))
        session.commit()
    w = SimpleNamespace(
        sessions=threaded_sessions,
        roster=[_account(1, HIDING)],
        reads=0,
        built=0,
        sockets=[],
        urls=[],
        headers=[],
        drains=[],
        rows=[{"title": "Picked"}],
    )

    def written_before(plex_id: int, **fields) -> None:
        with threaded_sessions() as session:
            user = User(plex_account_id=plex_id, username=f"account{plex_id}", slug=f"account{plex_id}", **fields)
            session.add(user)
            session.flush()
            session.add(RestrictionSnapshotRow(user_id=user.id))
            session.commit()

    written_before(1)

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
    plex.owned_row_surfaces = lambda flags: list(w.rows)

    def build_context(**_):
        w.built += 1
        return ctx

    state = SimpleNamespace(sessions=threaded_sessions, run_service=SimpleNamespace(build_context=build_context))
    monkeypatch.setattr(new_accounts.websockets, "connect", connect)
    monkeypatch.setattr(new_accounts, "CHECK_EVERY_S", 0)
    monkeypatch.setattr(new_accounts, "RETRY_S", 0)
    monkeypatch.setattr(jobs, "drain_in_background", lambda state, reason: w.drains.append(reason))
    w.watch, w.ctx = NewAccountWatch(state), ctx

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

    w.queued, w.say, w.play, w.written_before = queued, say, play, written_before
    return w


def test_an_account_that_joins_gets_a_privacy_sync_at_once(world):
    async def scenario():
        assert world.queued() == [], "everyone already hides our rows"
        world.roster.append(_account(2))
        await world.say(SHARING_CHANGE)
        await until(lambda: world.drains)

    world.play(scenario)

    assert world.queued() == ["finding 1 account that may see rows not meant for them"]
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


@pytest.mark.parametrize("why", ["left alone", "restriction profile", "no row built yet", "every row off"])
def test_an_account_there_is_nothing_to_write_for_queues_nothing(world, why):
    with world.sessions() as session:
        if why == "no row built yet":
            session.query(Delivery).delete()
        if why == "every row off":  # an uninstall leaves the delivery records behind
            session.query(Collection).update({"enabled": False})
            world.rows = []
        session.commit()
    world.written_before(2, manage_sharing=why != "left alone")
    world.roster.append(_account(2, profile="older_kid" if why == "restriction profile" else ""))

    assert world.watch._queue_for_new_accounts(world.ctx, set()) == set()
    assert world.queued() == []


def test_someone_who_joins_after_an_uninstall_stopped_partway_gets_a_pass(world):
    """It switches every row off before it deletes any, so its rows can still be on the server."""
    with world.sessions() as session:
        session.query(Collection).update({"enabled": False})
        session.commit()
    world.roster.append(_account(2))

    assert world.watch._queue_for_new_accounts(world.ctx, set()) == {2}
    assert len(world.queued()) == 1
    assert world.built == 1, "a client kept from before the uninstall would still list every row"


@pytest.mark.parametrize(
    ("movies", "tv", "why"),
    [
        (HIDING, "", "nothing hides the TV rows"),
        (f"contentRating=G|{HIDING}", HIDING, "Plex ignores an exclude joined by a |"),
    ],
)
def test_a_filter_that_names_our_labels_and_hides_nothing_still_counts(world, movies, tv, why):
    world.written_before(2)
    world.roster.append(_account(2, movies, tv=tv))

    assert world.watch._queue_for_new_accounts(world.ctx, set()) == {2}, why


def test_someone_invited_with_the_labels_still_gets_a_pass(world):
    """The labels do not hide a shared row limited to other people. Only the first pass writes that exclude."""
    world.roster.append(_account(2, HIDING))
    assert world.watch._queue_for_new_accounts(world.ctx, set()) == {2}

    world.written_before(2)
    assert world.watch._queue_for_new_accounts(world.ctx, set()) == set()


def test_messages_soon_after_a_check_do_not_each_make_another(world, monkeypatch):
    """A run that writes 50 filters sends 50 messages over a minute."""
    monkeypatch.setattr(new_accounts, "CHECK_EVERY_S", 3600)

    async def scenario():
        for _ in range(5):  # one at a time, each taken before the next
            world.sockets[-1].lines.put_nowait(SHARING_CHANGE)
            await until(lambda: world.sockets[-1].lines.empty())
            await asyncio.sleep(0.02)
        assert world.reads == 1, "only the check made on connecting"

    world.play(scenario)


def test_a_message_during_a_check_makes_one_more(world):
    """The list being read may be older than the account the message is about."""
    reading = threading.Event()
    read = world.ctx.plextv.list_users

    def slow_read():
        accounts = read()
        assert reading.wait(5)
        return accounts

    async def scenario():
        world.ctx.plextv.list_users = slow_read
        await world.say(SHARING_CHANGE)
        world.roster = [*world.roster, _account(2)]  # joins once the list has been read
        world.sockets[-1].lines.put_nowait(SHARING_CHANGE)
        await until(lambda: world.sockets[-1].lines.empty())
        reading.set()
        await until(lambda: world.drains)

    world.play(scenario)

    assert len(world.queued()) == 1


@pytest.mark.parametrize("what", ["plex.tv", "database"])
def test_a_failed_check_is_made_again_without_another_message(world, monkeypatch, what):
    """Plex sends one message per join, so a check that failed must not wait for the next one. It starts again from
    the saved settings: the token may be what failed."""
    enqueue, failures = jobs.enqueue, []

    def locked_once(*args, **kwargs):
        if not failures:
            failures.append("locked")
            raise RuntimeError("database is locked")
        return enqueue(*args, **kwargs)

    async def scenario():
        joined = [*world.roster, _account(2)]
        if what == "database":
            monkeypatch.setattr(jobs, "enqueue", locked_once)
            world.roster = joined
        else:
            world.roster = ConnectionError("plex.tv is down")
        await world.say(SHARING_CHANGE)
        world.roster = joined
        await until(lambda: world.drains)

    world.play(scenario)

    assert len(world.queued()) == 1
    assert world.built >= 2


@pytest.mark.parametrize("end", [ConnectionError("dropped"), StopAsyncIteration()], ids=["dropped", "closed"])
def test_a_lost_connection_is_made_again_and_the_token_never_goes_in_the_address(world, end):
    async def scenario():
        world.sockets[-1].lines.put_nowait(end)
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


@pytest.mark.parametrize("busy", ["connecting", "checking"])
def test_a_stop_waits_for_the_thread_it_interrupts(world, busy):
    """Cancelling does not end a thread, and the app closes the database next."""
    entered, release, left = threading.Event(), threading.Event(), []
    owner, name = (
        (world.watch._state.run_service, "build_context") if busy == "connecting" else (world.ctx.plextv, "list_users")
    )
    call = getattr(owner, name)

    def slow(**kwargs):
        entered.set()
        assert release.wait(5)
        left.append(busy)
        return call(**kwargs)

    setattr(owner, name, slow)

    async def run() -> None:
        world.watch.start()
        await until(entered.is_set)
        stopping = asyncio.create_task(world.watch.stop())
        await asyncio.sleep(0.05)
        assert not stopping.done()
        release.set()
        await stopping
        assert left == [busy]

    asyncio.run(run())


def test_a_stop_does_not_wait_for_ever_on_a_plex_that_never_answers(world, monkeypatch):
    monkeypatch.setattr(threads, "STOP_WAIT_S", 0.05)
    entered, release = threading.Event(), threading.Event()

    def never(**_):
        entered.set()
        release.wait(5)

    world.watch._state.run_service.build_context = never

    async def run() -> None:
        world.watch.start()
        await until(entered.is_set)
        try:
            await asyncio.wait_for(world.watch.stop(), 2)
        finally:
            release.set()

    asyncio.run(run())


def test_the_app_starts_it_and_stops_it(tmp_path, monkeypatch):
    calls: list[str] = []

    async def stop(self) -> None:
        calls.append("stop")

    monkeypatch.setattr(NewAccountWatch, "start", lambda self: calls.append("start"))
    monkeypatch.setattr(NewAccountWatch, "stop", stop)
    monkeypatch.setattr(main, "build_scheduler", lambda app: MagicMock())
    monkeypatch.setattr(main, "_start_watch_stream", lambda app: (None, None))

    with TestClient(main.create_app(config_dir=tmp_path)):
        assert calls == ["start"]

    assert calls == ["start", "stop"]
