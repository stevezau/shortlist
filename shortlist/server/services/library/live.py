"""What Plex's notification socket says changed in a library, and the queued jobs that read it again."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from shortlist.server.db.models import Job
from shortlist.server.services import jobs

#: A burst is queued once it has been quiet this long, or this long after its first event.
QUIET_S = 10.0
MAX_WAIT_S = 60.0
#: More changes than this is a scan or a refresh of a whole library, which `library.index` lists in full.
MAX_IDS = 200
#: Such a refresh is listed once, when it has been quiet this long, or this long after it began.
BIG_QUIET_S = 120.0
BIG_MAX_WAIT_S = 1800.0
#: The least time between two indexes queued because the live connection came up.
RECONNECT_GAP = timedelta(minutes=1)
#: Marks an index Shortlist queued by itself, the same way as one from the timer: the web app puts up no message
#: when it starts.
NOBODY_ASKED = {"scheduled": True}

_LIBRARY = "com.plexapp.plugins.library"
_FILM_OR_SHOW = (1, 2)
#: 5 = Plex finished reading the item, 9 = it was deleted.
_SETTLED = (5, 9)


class PendingChanges:
    """The changed ratingKeys per library, held until the burst is over."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._ids: dict[str, set[int]] = {}
        self._first = self._last = 0.0

    def add(self, entry: dict) -> None:
        """Take one `TimelineEntry`. Seasons, episodes, tags and half-read items are ignored.

        Raises:
            AttributeError, KeyError, TypeError, ValueError: the entry is not the shape Plex sends.
        """
        if entry.get("identifier") != _LIBRARY:
            return
        if entry.get("type") not in _FILM_OR_SHOW or entry.get("state") not in _SETTLED:
            return
        section, item = str(int(entry["sectionID"])), int(entry["itemID"])
        now = self._clock()
        if not self._ids:
            self._first = now
        ids = self._ids.setdefault(section, set())
        # Only something new holds the burst open: Plex repeats an item's last event.
        if item not in ids:
            ids.add(item)
            self._last = now

    @property
    def held(self) -> bool:
        """Whether any change is waiting to be queued. Safe to ask from any thread."""
        return bool(self._ids)

    def wait_s(self) -> float | None:
        """Seconds until `take_due` has something, or None when nothing is held."""
        if not self._ids:
            return None
        big = sum(len(ids) for ids in self._ids.values()) > MAX_IDS
        quiet, longest = (BIG_QUIET_S, BIG_MAX_WAIT_S) if big else (QUIET_S, MAX_WAIT_S)
        return max(0.0, min(self._last + quiet, self._first + longest) - self._clock())

    def take_due(self) -> dict[str, list[int]]:
        """The changes of a finished burst, which are then forgotten; empty while it is still going."""
        return self.take() if self.wait_s() == 0 else {}

    def take(self) -> dict[str, list[int]]:
        """Everything held, which is then forgotten."""
        ids, self._ids = self._ids, {}
        return {section: sorted(found) for section, found in ids.items()}


def index_waiting(sessions: sessionmaker[Session], statuses: tuple[str, ...] = ("queued", "running")) -> bool:
    """Whether a `library.index` is already in any of ``statuses``."""
    with sessions() as session:
        found = session.query(Job.id).filter(Job.kind == "library.index", Job.status.in_(statuses)).first()
        return found is not None


def queue_index(sessions: sessionmaker[Session]) -> None:
    """Queue `library.index` unless one has yet to start. One that is running does not count: it asks for more."""
    if not index_waiting(sessions, ("queued",)):
        jobs.enqueue(sessions, "library.index", NOBODY_ASKED)


def _relist_in_session(session: Session, sections: set[str]) -> None:
    """Queue an index that lists these libraries in full: an edit moves nothing that says a library changed."""
    waiting = (
        session.query(Job)
        .filter(Job.kind == "library.index", Job.status == "queued", Job.started_at.is_(None))
        .order_by(Job.id)
        .first()
    )
    if waiting is None:
        jobs.enqueue_in_session(session, "library.index", {**NOBODY_ASKED, "relist": sorted(sections)})
    else:
        held = waiting.payload or {}
        waiting.payload = {**held, "relist": sorted(sections | set(held.get("relist", [])))}


def queue_index_on_connect(sessions: sessionmaker[Session]) -> bool:
    """The live connection came up, so events may have been missed. A flapping socket must not queue one
    per reconnect.

    Returns:
        False when it is too soon after the last one, or that one is still reading: ask again later. What changed
        since it began would otherwise stay missed until the next scheduled read.
    """
    if index_waiting(sessions, ("queued",)):
        return True
    if index_waiting(sessions, ("running",)):
        return False
    since = datetime.now(UTC) - RECONNECT_GAP
    with sessions() as session:
        recent = session.query(Job.payload).filter(Job.kind == "library.index", Job.created_at > since)
        if any((payload or {}).get("connected") for (payload,) in recent):
            return False
    jobs.enqueue(sessions, "library.index", {**NOBODY_ASKED, "connected": True})
    return True


def queue_update(sessions: sessionmaker[Session], sections: dict[str, list[int]]) -> None:
    """Queue `library.update` for these titles, adding them to one that has not started yet."""
    with sessions() as session:
        # The write lock before the read, so the worker cannot claim the job between the two.
        session.execute(text("BEGIN IMMEDIATE"))
        waiting = (
            session.query(Job)
            .filter(Job.kind == "library.update", Job.status == "queued", Job.started_at.is_(None))
            .order_by(Job.id)
            .first()
        )
        held = (waiting.payload or {}).get("sections", {}) if waiting else {}
        merged = {key: sorted({*held.get(key, []), *sections.get(key, [])}) for key in {*held, *sections}}
        too_many = sum(len(ids) for ids in merged.values()) > MAX_IDS
        if too_many:
            if waiting:
                session.delete(waiting)
            _relist_in_session(session, set(merged))
        elif waiting:
            waiting.payload = {"sections": merged}
        else:
            jobs.enqueue_in_session(session, "library.update", {"sections": merged})
        session.commit()
