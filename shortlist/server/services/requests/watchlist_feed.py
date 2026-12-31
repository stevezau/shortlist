"""Notice a title added to a Watchlist within seconds, and read that person's list right away.

The ``watchlists.read`` job reads every list every half hour. This watches Plex's two Watchlist feeds (see
`clients.plex_watchlist_feed`) and queues the same job for just the people who added something. It decides nothing: a
feed only says whose list to read. Someone who is not a friend of the owner is on no feed, and an owner without Plex
Pass has none, so the half-hourly read stays for them and for anything missed here.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_watchlist import PlexWatchlistClient
from shortlist.engine.clients.plex_watchlist_feed import FRIENDS, OWN, Added, NoFeedError, WatchlistFeed
from shortlist.server.services import jobs
from shortlist.server.services.requests.watchlists import JOB_KIND, FeedReader, feed_reader
from shortlist.server.services.threads import in_thread
from shortlist.server.text import count_of

#: How often the feeds are asked. An unchanged one answers with an empty 304.
CHECK_EVERY_S = 10
#: The wait after a failed check, and while nothing needs the Watchlists.
RETRY_S = 60
#: How long before an account Plex gives no feed is tried again, once it has refused `_REFUSALS` times in a row.
NO_FEED_RETRY_S = 6 * 3600
_REFUSALS = 3


@dataclass(frozen=True)
class _Refused:
    """An account Plex gives no feed: usually one without Plex Pass, and now and then a hiccup of Plex's."""

    token: str = field(default="", repr=False)
    times: int = 0
    until: float = 0.0  # `time.monotonic`

    def again(self, token: str) -> _Refused:
        times = self.times + 1 if token == self.token else 1
        return _Refused(token, times, time.monotonic() + NO_FEED_RETRY_S if times >= _REFUSALS else 0.0)


class WatchlistFeedWatch:
    """Asks both feeds every few seconds while something needs the Watchlists."""

    def __init__(self, state: Any) -> None:
        self._state = state
        self._task: asyncio.Task[None] | None = None
        #: When both feeds last answered; None while they are not being watched.
        self.checked_at: datetime | None = None
        #: Whether the last check worked; None before the first. An outage is logged once.
        self._working: bool | None = None
        self._refused = _Refused()
        self._forget()

    def _forget(self) -> None:
        self._token = ""
        self._feeds: dict[str, WatchlistFeed] = {}
        #: What each feed held at the last read.
        self._seen: dict[str, frozenset[Added]] = {}
        #: Community id -> plex.tv account id, for each friend. A feed names people by the first.
        self._friends: dict[str, int] | None = None
        #: Whose additions the feeds show, by account id.
        self._covered: frozenset[int] = frozenset()
        #: The full read the friend list was read after: each one reads it again, for a friend who came or went.
        self._friends_as_of: datetime | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._close()

    async def reconnect(self) -> None:
        """Start again from the saved settings, for a replaced Plex server."""
        await self.stop()
        self.start()

    def covers(self, account_id: int) -> bool:
        """Whether a title this person adds is noticed within seconds."""
        return self.checked_at is not None and account_id in self._covered

    def _close(self) -> None:
        for feed in self._feeds.values():
            feed.close()
        self.checked_at = None
        self._forget()

    async def _run(self) -> None:
        while True:
            wait = float(CHECK_EVERY_S)
            try:
                if await in_thread(self.check):
                    jobs.drain_kind_in_background(self._state, JOB_KIND)  # only that kind: it writes nothing to Plex
                elif self.checked_at is None:
                    wait = RETRY_S  # nothing needs the Watchlists
            except NoFeedError as e:
                logger.info("watchlist feed: {}, so Watchlists are read on their schedule only", e)
                self._close()
                wait = RETRY_S
            except Exception as e:
                level = "DEBUG" if self._working is False else "INFO"
                logger.log(level, "watchlist feed: not watching; trying again ({})", describe_error(e))
                self._close()  # so the next look starts from the last full read, and nothing seen here is lost
                self._working = False
                wait = RETRY_S
            await self._wait(wait)

    async def _wait(self, seconds: float) -> None:
        """The pause between looks; a method so a test can run the loop without sleeping."""
        await asyncio.sleep(seconds)

    def check(self) -> bool:
        """Ask both feeds once. Returns whether anybody's list is to be read."""
        reader = feed_reader(self._state)
        if reader is None or (reader.token == self._refused.token and time.monotonic() < self._refused.until):
            self._close()
            return False
        if reader.token != self._token:
            self._close()
            self._token = reader.token
            self._feeds = {kind: WatchlistFeed(reader.token, kind) for kind in (OWN, FRIENDS)}
        try:
            fresh = {kind: self._fresh(kind, reader) for kind in self._feeds}
        except NoFeedError:
            self._refused = self._refused.again(reader.token)
            raise
        self._refused = _Refused()
        people = self._people(reader, {added.who for added in fresh[FRIENDS]})
        if fresh[OWN]:
            people |= reader.people & {reader.owner}
        self.checked_at = datetime.now(UTC)
        if not self._working:
            self._working = True
            logger.info("watchlist feed: watching for new titles")
        if not people:
            return False
        who = count_of(len(people), "person", "people")
        logger.info("watchlist feed: reading the Watchlists of {} who added a title", who)
        jobs.enqueue(self._state.sessions, JOB_KIND, {"accounts": sorted(people)})
        return True

    def _fresh(self, kind: str, reader: FeedReader) -> frozenset[Added]:
        """What this feed gained since the last look or, on the first, since every list was last read."""
        found = self._feeds[kind].read()
        if found is None:
            return frozenset()
        before = self._seen.get(kind)
        self._seen[kind] = found
        return frozenset(a for a in found if a.at > reader.read_at) if before is None else found - before

    def _people(self, reader: FeedReader, names: set[str]) -> set[int]:
        """The switched-on people behind these community ids."""
        if self._friends is None or self._friends_as_of != reader.read_at or names - self._friends.keys():
            friends = PlexWatchlistClient(reader.token).friends()
            self._friends = {community: account for account, community in friends.items()}
            self._friends_as_of = reader.read_at
        self._covered = reader.people & {reader.owner, *self._friends.values()}
        return {self._friends[name] for name in names if name in self._friends} & reader.people
