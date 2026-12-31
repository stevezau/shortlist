"""Watching the Watchlist feeds: who is read the moment they add a title, and what a failure leaves behind."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import respx

from shortlist.engine.clients.plex_watchlist import COMMUNITY
from shortlist.engine.clients.plex_watchlist_feed import DISCOVER, NoFeedError
from shortlist.server.db.models import Job, User
from shortlist.server.services import jobs
from shortlist.server.services.requests import watchlist_feed
from shortlist.server.services.requests.watchlist_feed import WatchlistFeedWatch
from shortlist.server.settings_store import WATCHLIST_STATE_KEY, SettingsStore
from tests.log_support import captured_messages

FIXTURES = Path(__file__).parents[4] / "fixtures"
#: The two people on the recorded feed, by community id and plex.tv account id.
HEAT, UP = "11a111111a1a111a", "22b222222b2b222b"
ALEX, SAM, OWNER = 1001, 1002, 1
ADDRESSES = {
    "watchlist": "https://rss.plex.tv/own-11111111",
    "friendsWatchlist": "https://rss.plex.tv/friends-22222222",
}


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def _item(who: str, title: str, at: str) -> dict:
    return {"author": who, "guids": [title], "pubDate": at}


class _Plex:
    """plex.tv as the watcher meets it. Each feed answers 304 to the tag it last gave."""

    def __init__(self, router):
        self.items = {"watchlist": [], "friendsWatchlist": _fixture("plextv_watchlist_feed.json")["items"]}
        friends = _fixture("plex_community_friends.json")
        for entry, community in zip(friends["data"]["allFriendsV2"], (HEAT, UP), strict=True):
            entry["user"]["id"] = community
        self.friends = friends
        self.fail: httpx.Response | Exception | None = None
        self.address = router.post(f"{DISCOVER}/rss").mock(side_effect=self._address)
        self.friend_list = router.post(COMMUNITY).mock(side_effect=lambda _r: httpx.Response(200, json=self.friends))
        for kind, address in ADDRESSES.items():
            router.get(url__startswith=address).mock(side_effect=self._feed(kind))

    def _address(self, request):
        kind = json.loads(request.content)["feedType"]
        return httpx.Response(200, json={"RSSInfo": [{"url": ADDRESSES[kind]}]})

    def _feed(self, kind):
        def answer(request):
            if isinstance(self.fail, Exception):
                raise self.fail
            if self.fail is not None:
                return self.fail
            tag = f'"{len(self.items[kind])}"'
            if request.headers.get("If-None-Match") == tag:
                return httpx.Response(304)
            return httpx.Response(200, json={"items": self.items[kind]}, headers={"etag": tag})

        return answer


@pytest.fixture
def world(threaded_sessions, secrets, monkeypatch):
    """The owner, two friends of theirs, lists last read between the feed's first and second newest items."""
    with threaded_sessions() as session:
        session.add(User(plex_account_id=OWNER, username="owner", slug="owner", enabled=True, user_type="owner"))
        session.add(User(plex_account_id=ALEX, username="alex", slug="alex", enabled=True))
        session.add(User(plex_account_id=SAM, username="sam", slug="sam", enabled=True))
        store = SettingsStore(session, secrets)
        store.set("plex.token", "secret-token")
        store.set("requests.enabled", True)
        store.set("requests.watchlist_mode", "wait")
        store.set(WATCHLIST_STATE_KEY, {"read_at": "2026-12-30T19:30:00+00:00"})
        session.commit()

    def setting(key, value):
        with threaded_sessions() as session:
            SettingsStore(session, secrets).set(key, value)
            session.commit()

    def queued() -> list[dict]:
        with threaded_sessions() as session:
            return [job.payload for job in session.query(Job).filter_by(kind="watchlists.read").order_by(Job.id)]

    state = SimpleNamespace(sessions=threaded_sessions, secrets=secrets)
    with respx.mock(assert_all_called=False) as router:
        yield SimpleNamespace(
            state=state,
            watch=WatchlistFeedWatch(state),
            plex=_Plex(router),
            sessions=threaded_sessions,
            set=setting,
            queued=queued,
        )


def _switch_off(world, username: str) -> None:
    with world.sessions() as session:
        session.query(User).filter_by(username=username).one().enabled = False
        session.commit()


def _add(world, who: str, title: str, kind: str = "friendsWatchlist") -> None:
    world.plex.items[kind] = [_item(who, title, "Thu, 31 Dec 2026 09:00:00 GMT"), *world.plex.items[kind]]


def test_the_first_look_reads_only_who_added_something_since_the_last_full_read(world):
    assert world.watch.check() is True

    assert world.queued() == [{"accounts": [ALEX]}]
    assert world.watch.checked_at is not None
    assert world.watch.covers(ALEX) and world.watch.covers(SAM) and world.watch.covers(OWNER)


def test_a_later_look_reads_only_what_is_new(world):
    world.watch.check()

    assert world.watch.check() is False
    _add(world, UP, "tmdb://1")
    assert world.watch.check() is True

    assert world.queued() == [{"accounts": [ALEX]}, {"accounts": [SAM]}]


def test_a_title_on_the_owners_own_feed_reads_the_owner(world):
    world.watch.check()
    _add(world, "whoever-plex-calls-the-owner", "tmdb://2", "watchlist")

    world.watch.check()

    assert world.queued()[-1] == {"accounts": [OWNER]}


def test_an_unknown_name_reads_the_friend_list_once_more(world):
    world.watch.check()
    assert world.plex.friend_list.call_count == 1
    _add(world, UP, "tmdb://3")
    world.watch.check()
    assert world.plex.friend_list.call_count == 1

    with world.sessions() as session:
        session.add(User(plex_account_id=1003, username="kim", slug="kim", enabled=True))
        session.commit()
    world.plex.friends["data"]["allFriendsV2"].append({"user": {"id": "new-friend", "idRaw": 1003}})
    _add(world, "new-friend", "tmdb://4")
    world.watch.check()
    world.watch.check()

    assert world.plex.friend_list.call_count == 2
    assert world.queued()[-1] == {"accounts": [1003]}


def test_someone_switched_off_is_not_read(world):
    _switch_off(world, "alex")

    assert world.watch.check() is False

    assert world.queued() == []
    assert not world.watch.covers(ALEX) and world.watch.covers(SAM)


def test_someone_who_is_not_a_friend_is_not_covered(world):
    world.plex.friends["data"]["allFriendsV2"].pop()

    world.watch.check()

    assert world.watch.covers(ALEX) and not world.watch.covers(SAM)


@pytest.mark.parametrize("why", ["nothing needs them", "never read", "no token"])
def test_with_nothing_to_watch_for_plex_is_not_asked(world, why):
    world.watch.check()
    asked = world.plex.address.call_count
    if why == "nothing needs them":
        world.set("requests.watchlist_mode", "off")
    elif why == "never read":
        world.set(WATCHLIST_STATE_KEY, {})
    else:
        world.set("plex.token", "")

    assert world.watch.check() is False

    assert world.watch.checked_at is None and not world.watch.covers(ALEX)
    assert world.plex.address.call_count == asked


def test_a_changed_plex_token_asks_for_the_feeds_again(world):
    world.watch.check()
    world.set("plex.token", "another-token")

    world.watch.check()

    tokens = [call.request.headers["X-Plex-Token"] for call in world.plex.address.calls]
    assert tokens == ["secret-token"] * 2 + ["another-token"] * 2


class _Enough(Exception):
    pass


def _run(world, monkeypatch, looks: int, between=lambda _look: None) -> list[float]:
    """The watcher's loop for ``looks`` looks, with the waits it asked for and none of them waited."""
    waits: list[float] = []
    drained: list[str] = []

    async def sleep(seconds: float) -> None:
        for _ in range(3):  # lets a drain the look started run
            await asyncio.wait_for(asyncio.to_thread(lambda: None), 5)
        waits.append(seconds)
        if len(waits) == looks:
            raise _Enough
        between(len(waits))

    async def drain(_state, kind: str) -> int:
        drained.append(kind)
        return 0

    clock = SimpleNamespace(sleep=sleep, create_task=asyncio.create_task)
    monkeypatch.setattr(watchlist_feed, "asyncio", clock)
    monkeypatch.setattr(jobs, "drain_kind", drain)
    with pytest.raises(_Enough):
        asyncio.run(world.watch._run())
    world.drained = drained
    return waits


def test_the_queued_read_is_run_at_once_and_the_feeds_asked_again_seconds_later(world, monkeypatch):
    waits = _run(world, monkeypatch, 2)

    assert waits == [watchlist_feed.CHECK_EVERY_S] * 2
    assert world.drained == ["watchlists.read"]


def test_a_failed_look_starts_again_from_the_last_full_read_so_nothing_is_lost(world, monkeypatch):
    def between(look: int) -> None:
        world.plex.fail = httpx.Response(500) if look == 1 else None

    waits = _run(world, monkeypatch, 3, between)

    assert waits[1] == watchlist_feed.RETRY_S
    assert world.queued() == [{"accounts": [ALEX]}] * 2


def test_an_outage_is_said_once_and_so_is_its_end(world, monkeypatch):
    def between(look: int) -> None:
        world.plex.fail = httpx.Response(500) if look < 4 else None

    with captured_messages("INFO") as logged:
        _run(world, monkeypatch, 5, between)

    said = [line for line in logged if "not watching" in line or "watching for new titles" in line]
    assert ["not watching" in line for line in said] == [False, True, False]


def test_each_full_read_reads_the_friend_list_again(world):
    """Somebody who is a friend now is watched before they add anything, and one who has left no longer is."""
    world.watch.check()
    world.plex.friends["data"]["allFriendsV2"] = [
        friend for friend in world.plex.friends["data"]["allFriendsV2"] if friend["user"]["idRaw"] != ALEX
    ]
    world.set(WATCHLIST_STATE_KEY, {"read_at": "2026-12-30T20:00:00+00:00"})

    world.watch.check()

    assert not world.watch.covers(ALEX) and world.watch.covers(SAM)


def test_an_account_with_no_feed_is_left_for_hours_after_three_refusals(world, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(watchlist_feed.time, "monotonic", lambda: now[0])
    world.plex.address.mock(side_effect=None, return_value=httpx.Response(403))

    assert _run(world, monkeypatch, 5) == [watchlist_feed.RETRY_S] * 5
    assert world.watch.checked_at is None and world.plex.address.call_count == 3

    now[0] += watchlist_feed.NO_FEED_RETRY_S
    with pytest.raises(NoFeedError):
        world.watch.check()


def test_another_plex_token_is_tried_at_once_after_the_last_was_refused(world, monkeypatch):
    world.plex.address.mock(side_effect=None, return_value=httpx.Response(403))
    _run(world, monkeypatch, 4)
    world.set("plex.token", "another-token")

    with pytest.raises(NoFeedError):
        world.watch.check()


def test_the_wait_is_longer_while_nothing_needs_the_watchlists(world, monkeypatch):
    world.set("requests.watchlist_mode", "off")

    assert _run(world, monkeypatch, 1) == [watchlist_feed.RETRY_S]


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("no route to https://rss.plex.tv/friends-22222222 secret-token"),
        httpx.Response(500, text="https://rss.plex.tv/friends-22222222 secret-token"),
        httpx.Response(200, text="https://rss.plex.tv/friends-22222222 secret-token"),
        None,
    ],
    ids=["offline", "http error", "not json", "working"],
)
def test_neither_the_address_nor_the_token_reaches_the_log(world, monkeypatch, failure):
    world.plex.fail = failure

    with captured_messages("DEBUG", format="{message} {exception}") as logged:
        _run(world, monkeypatch, 2)

    said = "\n".join(logged)
    assert "watchlist feed" in said
    assert "rss.plex.tv" not in said and "secret-token" not in said


def test_stopping_forgets_the_feeds_and_a_reconnect_starts_over(world, monkeypatch):
    """A replaced server or a shutdown: nothing read from the old one is kept."""

    async def forever(_self) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(WatchlistFeedWatch, "_run", forever)
    world.watch.check()

    async def scenario() -> None:
        world.watch.start()
        first = world.watch._task
        await world.watch.reconnect()
        assert first.cancelled() and world.watch._task is not first
        assert world.watch.checked_at is None and not world.watch.covers(ALEX)
        second = world.watch._task
        await world.watch.stop()
        assert second.cancelled() and world.watch._task is None

    asyncio.run(scenario())

    world.watch.check()
    assert world.plex.address.call_count == 4


def test_a_checked_time_is_now(world):
    before = datetime.now(UTC)

    world.watch.check()

    assert before <= world.watch.checked_at <= datetime.now(UTC)
