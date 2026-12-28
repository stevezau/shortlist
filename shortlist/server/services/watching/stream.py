"""The PMS notification socket — the only place a PARTIAL watch exists.

Plex publishes no partial-play API. `unwatched=0` gives a binary flag that does not move until a film
is ~90% played, and the server's own history log records completions only (probed: an episode at 73%
with no `viewCount` had no entry). So someone who watches twenty minutes and gives up is invisible to
every read Shortlist makes — and that is the difference between "nobody opened this pick" and "the row
got them to press play and the title lost them", which is a fact about the recommendation.

`/:/websockets/notifications` pushes `PlaySessionStateNotification`, and it is deliberately thin:

    {"sessionKey": "556", "ratingKey": "456294", "viewOffset": 1294833, "state": "paused", ...}

No user. No runtime. Both are assembled here — identity by resolving `sessionKey` against
`/status/sessions`, runtime from the same read — which is exactly why Tautulli keeps its own database
rather than querying Plex for this.

Measured against a live server before any of this was written (240s, 234 events, 10 sessions):

* events arrive per session about every **10 seconds** (median; max 15), roughly one a second across
  the whole server — so state is held in memory and flushed on a throttle. A write per event would be
  a write per second to record that ten seconds passed.
* `viewOffset` advances **1:1 with wall clock** (+231,978 ms over 232 s), so it is a real progress
  measure, not an estimate.
* a `stopped` state DOES arrive on a clean end (2 of 2 observed, both gone from `/status/sessions`
  afterwards) — but a client that crashes or drops off the network never sends one, which is why
  there is a timeout as well.
* **identity must be resolved on the first PLAYING event, never on a stop.** 8 of 10 sessions resolved
  immediately; one of the two that did not had `stopped` as the only state we ever saw, and by then
  the session had already left `/status/sessions` with nothing left to identify it.

Nothing here writes to Plex. It reads two endpoints and writes rows to our own database.
"""

from __future__ import annotations

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree

import httpx
import websockets
from loguru import logger
from plexapi.exceptions import PlexApiException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from shortlist.server.db.models import Job, Setting, WatchSession
from shortlist.server.services import jobs
from shortlist.server.services.library import live as library_live
from shortlist.server.services.runs.pick_outcomes import session_finished
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.trailers import played as trailer_played
from shortlist.server.services.watching import refresh as watch_refresh
from shortlist.server.services.watching.identity import verified_owner_account_id
from shortlist.server.settings_store import SettingsStore

#: How long a session may go unheard-from before we call it over. Comfortably above the ~10s cadence
#: and the 15s worst case measured live, so a slow client is not repeatedly closed and reopened.
SESSION_TIMEOUT = timedelta(minutes=5)
#: How often in-memory progress is written back. Tautulli uses the same 60s idea for the same reason.
FLUSH_EVERY = timedelta(seconds=60)
#: `/status/sessions` is re-read at most this often. One read answers every session, so a burst of new
#: sessions costs one call, not one each.
SESSION_CACHE_TTL = timedelta(seconds=5)
#: Below this, a session is a misfire rather than a start — a mis-click, an autoplay preview, a client
#: probing the file. Tautulli calls the same idea its "ignore interval".
MIN_START_SECONDS = 60
#: Live references to in-flight wake futures. `run_coroutine_threadsafe` hands back a future nothing
#: else holds, and a bare one can be garbage-collected mid-flight. Jobs likewise retain their
#: drain tasks in each app's lifecycle.
_WAKES: set = set()

#: How far past an item's stated runtime an offset may sit and still be believed. Genuine end-of-file
#: overshoot is real (container padding, imprecise metadata); anything beyond this is a reading that
#: belongs to a different item. See `_is_overshoot`.
OVERSHOOT_TOLERANCE = 1.05


def _library_deleted(notes) -> bool:
    """Whether these activity notes say Plex finished deleting a library (`pms_library_deleted.json`)."""
    return any(
        isinstance(note, dict)
        and note.get("event") == "ended"
        and isinstance(note.get("Activity"), dict)
        and note["Activity"].get("type") == "library.delete"
        for note in (notes if isinstance(notes, list) else [])
    )


def _is_overshoot(offset: int, duration_ms: int | None) -> bool:
    """Is this offset too far past the runtime to be this item's progress?

    An offset past the end of the item is not progress, it is a reading that belongs to something
    else: auto-play to the next episode moves the offset before the `ratingKey` catches up, so the two
    briefly describe different items. Every offset goes through here, the opening one included
    (`_Live`), because `_flush` only ever raises the stored mark.

    Unknown runtime means unknowable overshoot, so nothing is rejected.

    Args:
        offset: The playback position reported for the item, in milliseconds.
        duration_ms: The item's runtime, or None when Plex did not report one.

    Returns:
        True when the offset should be discarded rather than recorded.
    """
    return bool(duration_ms) and offset > duration_ms * OVERSHOOT_TOLERANCE


class _Live:
    """One playback session as we are watching it happen, before it is worth a write."""

    __slots__ = (
        "account_id",
        "duration_ms",
        "end_reason",
        "flushed_at",
        "last_seen_at",
        "max_offset_ms",
        "media_type",
        "rating_key",
        "row_id",
        "session_key",
        "show_rating_key",
        "started_at",
    )

    def __init__(
        self,
        session_key: str,
        account_id: int,
        rating_key: int,
        show_rating_key: int | None,
        media_type: str,
        duration_ms: int | None,
        offset_ms: int,
        now: datetime,
    ) -> None:
        self.session_key = session_key
        self.account_id = account_id
        self.rating_key = rating_key
        self.show_rating_key = show_rating_key
        self.media_type = media_type
        self.started_at = now
        self.last_seen_at = now
        # DROPPED, not clamped, and not trusted just because it is the first thing we saw — see
        # `_is_overshoot`. Zero is the honest floor here: we know the session exists, and we do not
        # know how far in they are.
        self.max_offset_ms = 0 if _is_overshoot(offset_ms, duration_ms) else offset_ms
        self.duration_ms = duration_ms
        self.row_id: int | None = None
        self.flushed_at = now
        #: Set when the session is being closed, so the next write ends its row too.
        self.end_reason: str | None = None

    @property
    def seconds(self) -> float:
        return (self.last_seen_at - self.started_at).total_seconds()


#: When the socket last CONNECTED, and when the current outage began (cleared on every connect).
#: `STREAM_DOWN_SINCE_KEY` is what `notifications._playback_listener_down` reads; the connected
#: timestamp is a diagnostic breadcrumb — it answers "when did this last work" from the settings
#: table when the log has already rotated past the answer. Both live here because this is what writes
#: them, and a key spelled in two files is a key that drifts.
STREAM_CONNECTED_KEY = "watch.stream_connected_at"
STREAM_DOWN_SINCE_KEY = "watch.stream_down_since"

#: How long the socket must be down before the owner is told. Deliberately far longer than any
#: restart or redeploy: a container recreate takes seconds, a Plex restart a minute or two, and
#: alerting on those would train the owner to ignore the bell. An outage this long is not a blip.
STREAM_DOWN_ALERT_MINUTES = 45

#: How long a connection must survive before it counts as RECOVERY rather than a flap. Comfortably
#: above a handshake-then-drop, comfortably below the alert threshold.
STABLE_AFTER_S = 60

#: The wait before reconnecting a dropped socket: the first retry, then doubling up to the cap. The cap
#: bounds how long a recovered PMS goes unnoticed.
MIN_RECONNECT_DELAY_S = 5
MAX_RECONNECT_DELAY_S = 120


def end_open_sessions(session: Session, *criteria) -> int:
    """End the open sessions matching `criteria` at the last moment they were actually observed.

    The caller commits.
    """
    rows = session.query(WatchSession).filter(WatchSession.ended_at.is_(None), *criteria).all()
    for row in rows:
        row.ended_at = row.last_seen_at
        row.end_reason = "orphaned"
    return len(rows)


class WatchStream:
    """Holds the socket open, keeps live sessions in memory, and persists them as they settle."""

    def __init__(self, session_factory: sessionmaker[Session], build_context, *, drain=None) -> None:
        self._sessions = session_factory
        self._build_context = build_context
        #: Wakes the job worker the moment a credit pass is queued, instead of leaving it to sit out
        #: the worker's 60s tick. Optional so a test can build a listener without the whole app
        #: state; when absent the job still runs, just on the next tick.
        self._drain = drain
        #: The listener's own loop, captured in `run()`. `_queue_reconcile` is called from a worker
        #: THREAD, so waking the loop needs a handle to it rather than `get_running_loop()`.
        self._loop: asyncio.AbstractEventLoop | None = None
        #: Set by `stop()`. The shutdown path still flushes every live session, and each `_close`
        #: queues a credit pass — but waking the worker then races a lifespan that has already shut
        #: the scheduler down on purpose. The credit is queued either way and runs at the next boot.
        self._stopping = False
        self._live: dict[str, _Live] = {}
        #: Library changes waiting for their burst to end (see `_on_timeline`).
        self._library = library_live.PendingChanges()
        #: A connection came up too soon after the last full read to queue another, so one is still due.
        self._index_owed = False
        #: A finished burst has been taken and its job is not saved yet.
        self._library_saving = False
        self._snapshot: dict[str, dict] = {}
        self._snapshot_at: datetime | None = None
        self._stop = asyncio.Event()
        #: Set by `reconnect()`: the saved server changed, so the socket and its context are out of date.
        self._reconnect = asyncio.Event()
        #: Held while a session is being stored, so `reconnect()` can wait for that and nothing else.
        self._storing = asyncio.Lock()
        self._delay = MIN_RECONNECT_DELAY_S
        #: When the database was last checked for sessions nobody is tracking.
        self._swept_at: datetime | None = None
        #: Unexpected failures already logged as errors, as (what failed, exception class).
        self._reported: set[tuple[str, type[Exception]]] = set()
        #: Whether the "no Plex context" line has already been written for the current outage. The
        #: retry loop turns every 60s; without this it logs the same line 1,440 times a day.
        self._context_logged = False
        #: When the CURRENT connection came up, in memory only. Used to tell a real recovery from a
        #: socket that is merely flapping.
        self._up_since: datetime | None = None
        #: The start of the outage this process is in, so a flap can resume it at its original time
        #: rather than restarting the clock.
        self._outage_since: str | None = None
        # Its OWN single thread, not the loop's default executor. That pool is shared with
        # `engine_run` (minutes to hours), `prefill_history`, the job worker and ~20 API handlers, and
        # is `min(32, cpu_count + 4)` wide — six slots on a 2-CPU box, several held for the length of a
        # run. Starved of a thread, this listener's writes do not run slowly, they do not START, and
        # the message loop parks behind them. One worker also serialises our own writes, so two
        # flushes for the same session can never race.
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="watch-stream")
        self._pool_shutdown: asyncio.Future[None] | None = None

    @property
    def library_followed_since(self) -> datetime | None:
        """Since when every library change Plex reported has been queued; None while one is held or may be lost."""
        unsettled = self._library.held or self._library_saving or self._index_owed
        return None if unsettled else self._up_since

    # -- health --------------------------------------------------------------------------
    #
    # A dropped socket is normal and self-healing, so none of this escalates a blip: the loop below
    # logs at INFO and retries for ever. What it could NOT do before is tell the owner apart a
    # two-second reconnect from six hours down — both looked identical, and a listener that is quietly
    # dead means partial watches (the one signal Plex's watched flag cannot give us) silently stop
    # being recorded while every number on the dashboard still looks plausible.
    #
    # So two timestamps go in `settings`, and `notifications._playback_listener_down` turns them into
    # a bell alert once the outage passes a threshold long enough that a restart never trips it.

    async def _mark_connected(self) -> None:
        """Clear the outage, the DB half OFF the event loop.

        The health write opens a session and commits, and a SQLite write can park on `busy_timeout`
        for up to five seconds, so it runs on `self._pool` and not on the thread reading the socket.

        Clearing here is OPTIMISTIC, and `_mark_dropped` can take it back. See `STABLE_AFTER_S`.
        """
        self._context_logged = False  # a NEW outage says so again
        self._up_since = datetime.now(UTC)
        await self._in_pool(lambda: self._write_health(connected=True))
        # Whatever changed in the libraries while nobody was listening was never reported.
        await self._persist(self._queue_library_index)

    async def _mark_dropped(self) -> None:
        """The socket went away. Record the outage — but only start a NEW one if the connection that
        just died had actually been working.

        The health signal is "the handshake succeeded", not "frames are arriving": a PMS under memory
        pressure, or a reverse proxy with a short idle timeout, ACCEPTS the websocket and drops it
        seconds later. So a connection that lasted less than `STABLE_AFTER_S` is not recovery. The
        outage it interrupted resumes from its ORIGINAL start (or a flapping server would never reach
        the alert threshold), and the reconnect backoff keeps growing. A connection that did last puts
        the backoff back to its shortest.
        """
        up_since, self._up_since = self._up_since, None
        brief = up_since is not None and (datetime.now(UTC) - up_since).total_seconds() < STABLE_AFTER_S
        if up_since is not None and not brief:
            self._delay = MIN_RECONNECT_DELAY_S
        await self._in_pool(lambda: self._write_health(connected=False, resume=brief))

    async def _note_context_failure(self) -> bool:
        """Record a context-build failure and report whether Plex is configured — ONE pool round-trip.

        Both halves need the database and both must stay off the event loop, so they share a hop
        rather than taking one each on a loop that turns every 60 seconds.
        """

        def work() -> bool:
            if not self._plex_is_configured():
                return False
            self._write_health(connected=False)
            return True

        return await self._in_pool(work)

    def _plex_is_configured(self) -> bool:
        """Has anyone finished setup? Read from settings, never inferred from the failure itself —
        the exception type is the same whether the server is missing or merely unreachable.

        Reads the rows directly rather than going through `SettingsStore`, and that is not a shortcut:
        `plex.token` is a secret, and a store without a `SecretBox` RAISES on it rather than returning
        a value (rule 9, `_require_box`). Going through the store would have thrown on every call, been
        swallowed below, and returned False for ever — so the alert this exists to raise would never
        have fired on a real server.

        TRUTHINESS, not existence, and the difference is a bug the owner would have had to live with:
        clearing the Plex fields in Settings leaves `{"v": ""}` rows behind, so an existence test says
        "configured" while `build_plex_only` — which tests the values — raises "not configured yet".
        The listener would then stamp an outage every 60 seconds and, 45 minutes later, raise a warning
        that cannot be dismissed and can never clear, telling the owner to check a server that is not
        broken. Both questions must have one answer.

        Only the truthiness of the token is read, never its value, so nothing is decrypted and no token
        comes near a log line — the same trick `SettingsStore.all_public` uses for redaction.
        """
        try:
            with self._sessions() as session:
                values = {
                    key: value
                    for key, value in session.query(Setting.key, Setting.value)
                    .filter(Setting.key.in_(("plex.url", "plex.token")))
                    .all()
                }
                return all(bool((values.get(k) or {}).get("v")) for k in ("plex.url", "plex.token"))
        except Exception as e:
            # Cannot tell. Stay quiet rather than alert on a database blip.
            self._log_failure("plex credentials check failed; not alerting", e, (SQLAlchemyError,))
            return False

    def _write_health(self, *, connected: bool, resume: bool = False) -> None:
        """Record the connect/disconnect moment. Never raises — health reporting must not be able to
        take down the thing it reports on.

        `resume` re-opens the outage this process was already in, at its original start, rather than
        beginning a new one — see `_mark_dropped`.
        """
        try:
            with self._sessions() as session:
                store = SettingsStore(session)
                now = datetime.now(UTC).isoformat()
                if connected:
                    store.set(STREAM_CONNECTED_KEY, now)
                    store.set(STREAM_DOWN_SINCE_KEY, None)
                elif resume and self._outage_since:
                    store.set(STREAM_DOWN_SINCE_KEY, self._outage_since)
                elif not store.get(STREAM_DOWN_SINCE_KEY):
                    # FIRST failure only: the outage is dated from when it started, not from the most
                    # recent retry, or the age would reset every few seconds and never cross a
                    # threshold.
                    self._outage_since = now
                    store.set(STREAM_DOWN_SINCE_KEY, now)
                session.commit()
        except Exception as e:
            self._log_failure("watch-stream: could not record health", e, (SQLAlchemyError,))

    def _log_failure(self, what: str, error: Exception, expected: tuple[type[Exception], ...]) -> None:
        """An expected failure stays at debug. Anything else is a bug here: logged as an error once per
        kind, because playback events arrive every few seconds."""
        level = "DEBUG"
        if not isinstance(error, expected) and (what, type(error)) not in self._reported:
            self._reported.add((what, type(error)))
            level = "ERROR"
        log_failure(what, error, level)

    # -- lifecycle -----------------------------------------------------------------------

    def close_orphans(self) -> int:
        """Close sessions this process cannot possibly still be watching.

        Live sessions exist in memory; a restart empties that and leaves their rows with
        `ended_at IS NULL` for ever, reading as "still playing" long after the person went to bed —
        and nothing else would ever close them, because the socket only reports sessions that are
        still going. Called once at startup. `last_seen_at` is used as the end, not now(): that is the
        last moment we actually observed, and inventing a later one would overstate the watch.
        """
        closed = self._close_unowned()
        if closed:
            logger.info("watch-stream: closed {} session(s) left open by a restart", closed)
        return closed

    def _close_abandoned(self) -> None:
        """End stored sessions that nothing in memory is tracking any more: a close that could not be
        written leaves its row reading as "still playing" until the next restart otherwise."""
        owned = [live.row_id for live in self._live.values() if live.row_id is not None]
        closed = self._close_unowned(
            WatchSession.last_seen_at < datetime.now(UTC) - SESSION_TIMEOUT, WatchSession.id.notin_(owned)
        )
        if closed:
            logger.info("watch-stream: closed {} session(s) whose end was never saved", closed)
            self._queue_reconcile()

    def _close_unowned(self, *criteria) -> int:
        """`end_open_sessions` in a transaction of its own."""
        with self._sessions() as session:
            closed = end_open_sessions(session, *criteria)
            if closed:
                session.commit()
            return closed

    async def run(self) -> None:
        """Connect, and keep reconnecting until asked to stop.

        A dropped socket is a normal event, not an error: every gap it leaves is covered by the play
        log on the next sweep, which is server-side and reaches back years. So this logs at INFO and
        tries again rather than escalating.
        """
        # GUARDED: it writes at boot, where it races the other startup writers for SQLite's single writer
        # slot. A missed sweep leaves stale `ended_at IS NULL` rows; an exception here would kill the
        # listener for the life of the process.
        # The loop is captured here, not in `__init__`: it only exists once `run()` is awaited, and
        # `_queue_reconcile` needs a handle to it from a worker thread.
        self._loop = asyncio.get_running_loop()
        try:
            await self._in_pool(self.close_orphans)
        except Exception as e:
            log_failure("watch-stream: could not close orphaned sessions; carrying on", e, "WARNING")
        while not self._stop.is_set():
            if self._reconnect.is_set():
                self._reconnect.clear()
                self._forget_sessions()  # an event already being handled may have opened one since
            try:
                ctx = await self._in_pool(lambda: self._build_context(dry_run=True, plex_only=True))
            except Exception as e:
                # TWO different failures land here and they need opposite treatment. Before setup
                # there is no Plex to listen to, and telling a brand new install its playback listener
                # is down reports the absence of a server nobody has connected yet. But
                # `build_plex_only` also reaches the PMS (`plex.machine_id`), so a CONFIGURED server
                # that is unreachable raises in exactly the same place — and that is the outage the
                # alert exists for. Left undistinguished, the one case worth reporting was the one
                # case that never reported.
                configured = await self._note_context_failure()
                # ONCE per outage, not once per retry. This loop turns every 60 seconds, so an install
                # that has never finished setup would otherwise write 1,440 identical lines a day into
                # the file the Logs page reads.
                if not self._context_logged:
                    self._context_logged = True
                    unset = "" if configured else " (Plex not set up yet)"
                    log_failure(f"watch-stream: no Plex context, retrying every 60s{unset}", e, "INFO")
                await self._sleep(60)
                continue
            try:
                await self._listen(ctx, on_connected=self._mark_connected)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await self._mark_dropped()  # first: it decides the delay the line below reports
                log_failure(f"watch-stream: socket closed, reconnecting in {self._delay}s", e, "INFO")
                await self._sleep(self._delay)
                self._delay = min(self._delay * 2, MAX_RECONNECT_DELAY_S)
        await self._persist(self._close_all, "stopped")
        await self._persist(self._queue_library_update, self._library.take())

    def stop(self) -> None:
        # `_stopping` FIRST. `run()`'s last act is `_close_all`, which closes every live session and
        # queues a credit pass for each — and waking the worker at that point races a lifespan that
        # has already stopped the scheduler on purpose. The jobs stay queued and run at the next boot.
        self._stopping = True
        self._stop.set()

    async def reconnect(self) -> None:
        """Drop the socket and every tracked session, then connect again from the saved settings.

        For a replaced Plex server. Nothing tracked is written: its item keys are the old server's, and the
        replacement ends the stored rows itself. Returns once any write already under way has finished, without
        waiting for a connection attempt: one to a server that is gone can take minutes.
        """
        self._forget_sessions()
        self._delay = MIN_RECONNECT_DELAY_S
        self._reconnect.set()
        async with self._storing:
            pass

    def _forget_sessions(self) -> None:
        self._live, self._snapshot, self._snapshot_at = {}, {}, None
        self._library.take()  # changes noted on the old server, by its item keys
        self._index_owed = True  # so nothing is followed until the new connection has queued a full check

    async def shutdown(self) -> None:
        """Join the private worker after the listener coroutine has stopped.

        Cancelling the listener's executor await cannot stop its database write. Keep the pool
        alive until that write closes its connection, even if shutdown itself is cancelled.
        """
        self.stop()
        if self._pool_shutdown is None:
            self._pool_shutdown = asyncio.get_running_loop().run_in_executor(
                None, lambda: self._pool.shutdown(wait=True)
            )
        pending = self._pool_shutdown
        cancelled = False
        while not pending.done():
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                cancelled = True
        pending.result()
        if cancelled:
            raise asyncio.CancelledError

    async def _in_pool(self, fn, *args):
        """Run a blocking call on OUR thread, never the shared default executor."""
        if self._pool_shutdown is not None:
            raise RuntimeError("Watch stream is shutting down; its worker no longer accepts work")
        return await asyncio.get_running_loop().run_in_executor(self._pool, lambda: fn(*args))

    async def _sleep(self, seconds: float) -> None:
        """Wait, cut short by `stop()` or `reconnect()`."""
        waiting = [asyncio.ensure_future(event.wait()) for event in (self._stop, self._reconnect)]
        try:
            await asyncio.wait(waiting, timeout=seconds, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiting:
                waiter.cancel()

    async def _persist(self, fn, *args) -> None:
        """Run a write off the event loop, and never let it take the connection down with it.

        A flush landing while a run holds the SQLite writer for longer than `busy_timeout` raises —
        and with no guard that propagated all the way to `run()`, which logged "socket closed
        (OperationalError)" and started backing off. Losing one progress write is not a reason to
        stop listening, and the log should not blame the network for the database.
        """
        try:
            async with self._storing:
                await self._in_pool(fn, *args)
        except Exception as e:
            log_failure("watch-stream: could not persist session state", e, "WARNING")

    async def _listen(self, ctx, *, on_connected=None) -> None:
        url = ctx.plex.notification_socket_url()
        # Token in the HEADER, never the query string (rule 9) — this URL reaches logs and exceptions.
        async with websockets.connect(
            url, additional_headers={"X-Plex-Token": ctx.plex.token}, ping_interval=30, ping_timeout=15
        ) as socket:
            logger.info("watch-stream: listening for playback events")
            if on_connected is not None:
                await on_connected()
            # A fresh connection means the PMS may have restarted, which is both what drops the
            # socket AND what restarts `sessionKey` numbering at 1. Anything still tracked belongs to
            # the old numbering and would silently absorb a new play's offsets.
            await self._persist(self._close_all, "replaced")
            # The snapshot has to go with it: `_current_sessions` returns the stale copy when the re-read
            # fails, which is what a still-booting PMS does, and a new session under a reused key would
            # resolve to the previous session's account.
            self._snapshot, self._snapshot_at = {}, None
            while not self._stop.is_set():
                # Raced against the stop event rather than waited on with a timeout. Parked in a 30s
                # `recv()` with no frames arriving — an idle server, which is when nobody is playing
                # and shutdown is most likely — `run()` took up to 30s to notice `stop()`, while the
                # lifespan allows 5. So `_close_all("stopped")` was never reached and every restart
                # left orphans behind, which is what made the boot sweep above load-bearing.
                recv = asyncio.ensure_future(socket.recv())
                stopping = asyncio.ensure_future(self._stop.wait())
                moved = asyncio.ensure_future(self._reconnect.wait())
                due = self._library.wait_s()
                done, _ = await asyncio.wait(
                    {recv, stopping, moved},
                    timeout=30 if due is None else min(30, due),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if stopping in done or moved in done:
                    stopping.cancel()
                    moved.cancel()
                    recv.cancel()
                    return
                stopping.cancel()
                moved.cancel()
                if recv not in done:
                    # ORDER MATTERS: cancel, THEN housekeep, then loop round to a fresh `recv()`.
                    # `_housekeep` returns without awaiting when nothing is due, so there is no
                    # guaranteed suspension point between cancelling this read and issuing the next
                    # one — and two overlapping reads on one connection raise `ConcurrencyError`.
                    # What makes it safe is that `Task.cancel` schedules via `call_soon`, which is
                    # FIFO, so the cancelled task always clears the library's in-progress state
                    # before the next `recv()` runs. Swap these two lines and every idle tick
                    # (30s, on a quiet server) raises.
                    recv.cancel()
                    await self._housekeep()
                    continue
                raw = recv.result()
                await self._on_message(ctx, raw)
                await self._housekeep()

    # -- events --------------------------------------------------------------------------

    async def _on_message(self, ctx, raw) -> None:
        try:
            container = json.loads(raw).get("NotificationContainer", {})
        except (ValueError, AttributeError):
            return
        if not isinstance(container, dict):
            return
        if container.get("type") == "timeline":
            self._on_timeline(container.get("TimelineEntry"))
            return
        if container.get("type") == "activity":
            if _library_deleted(container.get("ActivityNotification")):
                await self._persist(self._queue_library_check)
            return
        if container.get("type") != "playing":
            return
        for event in container.get("PlaySessionStateNotification", []) or []:
            # PER EVENT, so one odd frame cannot end tracking for everybody. `viewOffset` and
            # `ratingKey` are parsed with `int()`, and a non-numeric value there would raise all the
            # way out to `run()` — which treats it as a dropped socket, reconnects, and closes every
            # live session as `replaced`, so one client sending one strange frame would fragment every
            # watch in progress. These payload shapes are not fixture-backed, so they are assumptions.
            try:
                await self._on_playing(ctx, event)
            except Exception as e:
                self._log_failure("watch-stream: unusable playing event", e, (ValueError, TypeError))

    def _on_timeline(self, entries) -> None:
        """Note which films and shows changed. Memory only: `_housekeep` queues the job once the burst ends."""
        for entry in entries if isinstance(entries, list) else []:
            try:
                self._library.add(entry)
            except Exception as e:
                self._log_failure(
                    "watch-stream: unusable library event", e, (AttributeError, KeyError, TypeError, ValueError)
                )

    async def _on_playing(self, ctx, event: dict) -> None:
        session_key = str(event.get("sessionKey") or "")
        if not session_key:
            return
        state = event.get("state") or ""
        offset = int(event.get("viewOffset") or 0)
        now = datetime.now(UTC)

        live = self._live.get(session_key)
        if live is not None and int(event.get("ratingKey") or 0) not in (live.rating_key, 0):
            # Plex reuses `sessionKey` — it is unique only while a session is live. A different title
            # under a key we are tracking means the old session ended without telling us and this is
            # a new one, so close it rather than merging two people's playback into one row.
            await self._persist(self._close, session_key, live, "replaced")
            live = None
        if live is None:
            # A session whose FIRST event is a stop cannot be identified: it has already left
            # `/status/sessions` (observed live), so there is nothing to resolve it against. Dropping
            # it is correct — we only ever needed the start.
            if state == "stopped":
                return
            live = await self._open(ctx, session_key, event, offset, now)
            if live is None:
                return

        live.last_seen_at = now
        # DROPPED rather than clamped. Clamping to 100% would turn a bad reading into the strongest
        # claim the report can make — "they finished it" — when the truth was 89%. See `_is_overshoot`
        # for why, and for why it is a function rather than a line of code here.
        if _is_overshoot(offset, live.duration_ms):
            logger.debug(
                "watch-stream: ignoring offset {}ms past the {}ms runtime of {}",
                offset,
                live.duration_ms,
                live.rating_key,
            )
        else:
            live.max_offset_ms = max(live.max_offset_ms, offset)

        if state == "stopped":
            await self._persist(self._close, session_key, live, "stopped")
            return
        if now - live.flushed_at >= FLUSH_EVERY:
            await self._persist(self._flush, live)

    async def _open(self, ctx, session_key: str, event: dict, offset: int, now: datetime) -> _Live | None:
        """Start tracking a session — resolving who it is and how long the item runs."""
        snapshot = await self._current_sessions(ctx)
        found = snapshot.get(session_key)
        if not found or not found.get("account_id"):
            # Unresolvable: no user, so no attribution is possible and a guess would be worse than
            # nothing. The play log still records the completion later if there is one.
            return None
        rating_key = int(event.get("ratingKey") or found.get("rating_key") or 0)
        if not rating_key:
            return None
        # The snapshot must be describing THIS play. After a PMS restart the cache can still hold the
        # previous key numbering, and `_current_sessions` deliberately returns a stale copy when the
        # re-read fails — which is what a still-booting PMS does. A snapshot naming a different title
        # under this key is evidence about something else, and taking its `account_id` credits the
        # wrong person.
        if found.get("rating_key") and int(found["rating_key"]) != rating_key:
            logger.debug("watch-stream: session {} describes a different title than the snapshot", session_key)
            return None
        live = _Live(
            session_key=session_key,
            account_id=int(found["account_id"]),
            rating_key=rating_key,
            show_rating_key=found.get("show_rating_key"),
            media_type=found.get("media_type") or "",
            duration_ms=found.get("duration_ms"),
            offset_ms=offset,
            now=now,
        )
        self._live[session_key] = live
        return live

    async def _current_sessions(self, ctx) -> dict[str, dict]:
        """`/status/sessions`, cached briefly — one read answers every session on the server."""
        now = datetime.now(UTC)
        if self._snapshot_at is not None and now - self._snapshot_at < SESSION_CACHE_TTL:
            return self._snapshot
        try:
            self._snapshot = await self._in_pool(self._read_active_sessions, ctx)
            self._snapshot_at = now
        except Exception as e:
            self._log_failure(
                "watch-stream: could not read active sessions",
                e,
                (httpx.HTTPError, PlexApiException, ElementTree.ParseError, OSError, SQLAlchemyError),
            )
        return self._snapshot

    def _read_active_sessions(self, ctx) -> dict[str, dict]:
        """Resolve the PMS-local owner only against the linked, authenticated server identity."""
        with self._sessions() as session:
            owner_account_id = verified_owner_account_id(session, ctx.plex)
        return ctx.plex.active_sessions(owner_account_id=owner_account_id)

    async def _housekeep(self) -> None:
        """Close sessions that stopped talking to us.

        A `stopped` state does arrive on a clean end, but a client that crashes or loses the network
        never sends one — Tautulli schedules a force-stop for exactly this reason rather than waiting.
        `end_reason` records which of the two happened instead of dressing one up as the other.
        """
        if self._library.wait_s() == 0:
            self._library_saving = True  # before it is taken, so no other thread sees it neither held nor queued
            await self._persist(self._queue_library_update, self._library.take_due())
        cutoff = datetime.now(UTC) - SESSION_TIMEOUT
        stale = [key for key, live in self._live.items() if live.last_seen_at < cutoff]
        for key in stale:
            # Per session, so one failure does not stop the sweep for the rest of the round.
            live = self._live.get(key)
            if live is not None:
                await self._persist(self._close, key, live, "timeout")
        now = datetime.now(UTC)
        if self._swept_at is None or now - self._swept_at >= FLUSH_EVERY:
            self._swept_at = now
            await self._persist(self._close_abandoned)
            if self._index_owed:
                await self._persist(self._queue_library_index)

    # -- persistence ---------------------------------------------------------------------

    def _flush(self, live: _Live) -> None:
        """Write progress back in one transaction, inserting the row on first flush and ending it when
        the session is being closed (`live.end_reason`).

        The FIRST insert also asks for the credit pass, so someone who starts a pick and settles in for
        two hours is credited now and not when they stop: `event_credits` reads `watch_sessions`, not
        `ended_at`. A closing write does not ask; `_close` does.
        """
        # Stamped on ATTEMPT, not on success. Set after the commit, a failed write left `flushed_at`
        # stale, so `now - flushed_at >= FLUSH_EVERY` stayed true and every subsequent event retried —
        # each one blocking the message loop for up to the 5s busy timeout. With several sessions past
        # their window and a run holding the writer, frames back up behind `max_queue=16`, the
        # transport pauses, pongs stop, `ping_timeout` tears the connection down, and the reconnect
        # closes every session as `replaced`. A slow database became lost watch data.
        live.flushed_at = datetime.now(UTC)
        first_insert = live.row_id is None
        with self._sessions() as session:
            if first_insert:
                row = WatchSession(
                    plex_account_id=live.account_id,
                    session_key=live.session_key,
                    rating_key=live.rating_key,
                    show_rating_key=live.show_rating_key,
                    media_type=live.media_type,
                    started_at=live.started_at,
                    last_seen_at=live.last_seen_at,
                    max_offset_ms=live.max_offset_ms,
                    duration_ms=live.duration_ms,
                )
                session.add(row)
            else:
                row = session.get(WatchSession, live.row_id)
                if row is None:
                    return
                row.last_seen_at = live.last_seen_at
                row.max_offset_ms = max(row.max_offset_ms, live.max_offset_ms)
            if live.end_reason is not None:
                row.ended_at = live.last_seen_at
                row.end_reason = live.end_reason
            session.flush()
            row_id = row.id
            session.commit()
        # Only now: an id from a rolled-back insert would name a row that does not exist.
        live.row_id = row_id
        # AFTER the commit, so the pass can see the row it is being asked about.
        if first_insert and live.end_reason is None:
            self._queue_reconcile(live.account_id)

    def _close(self, session_key: str, live: _Live, reason: str) -> None:
        """Finish a session, or discard it if it was too short to mean anything."""
        self._live.pop(session_key, None)
        # Before the short-session return: a trailer clip is 8 seconds long.
        self._note_clip_play(live)
        if live.seconds < MIN_START_SECONDS and live.row_id is None:
            # Never persisted and barely played: a mis-click, not a start.
            return
        live.end_reason = reason
        # TWO attempts, because this is the one signal in the feature with no other source: a completed
        # watch is recoverable from the play log tomorrow, a partial one is recorded nowhere else. The
        # failure to expect is a SQLite writer lock held past `busy_timeout`, which raises.
        for attempt in range(1, 3):
            try:
                self._flush(live)
                break
            except Exception as e:
                if attempt < 2:
                    continue
                lost = (
                    "a partial watch is lost, the play log cannot recover one"
                    if live.row_id is None
                    else "its latest progress is lost"
                )
                log_failure(
                    f"watch-stream: could not persist a {int(live.seconds)}s session for account "
                    f"{live.account_id}: {lost}",
                    e,
                    "WARNING",
                )
                return
        self._queue_reconcile(live.account_id)
        self._note_finish(live)

    def _note_clip_play(self, live: _Live) -> None:
        """Queue the reset of a played trailer clip, which Plex counts as watching the real title."""
        if trailer_played.note_play(
            self._sessions,
            account_id=live.account_id,
            rating_key=live.rating_key,
            show_rating_key=live.show_rating_key,
        ):
            self._wake_the_worker()

    def _note_finish(self, live: _Live) -> None:
        """Tell the watch refresh about a title watched to the end. Never raises."""
        try:
            if session_finished(live.max_offset_ms, live.duration_ms) and watch_refresh.note_finish(
                self._sessions,
                account_id=live.account_id,
                rating_key=live.rating_key,
                show_rating_key=live.show_rating_key,
                media_type=live.media_type,
                at=live.last_seen_at,
            ):
                self._wake_the_worker()
        except Exception as e:
            self._log_failure("watch-stream: could not queue a row refresh", e, (SQLAlchemyError,))

    def _wake_the_worker(self) -> None:
        """Run the queued pass NOW rather than at the worker's next tick.

        The queue survives a crash, coalesces one person's repeated stops into one pass, and keeps the
        credit scan off this socket's thread. Without a wake, though, a job queued just after the
        worker's 60s tick waits out the rest of it.

        `drain_now` is the same call the API handlers make for exactly this reason ("an operator who
        just changed something should see it take effect"). The listener simply never made it.

        Thread-safe by construction: this runs in the listener's worker pool, so the coroutine is
        handed to the loop rather than awaited here, and the future is not waited on — the socket
        must not park behind a credit pass.

        Three things this deliberately does NOT do:

        * It does not run while a nightly run holds the SQLite writer. Only the job HANDLER goes to
          an executor; the claim around it (`BEGIN IMMEDIATE`) is synchronous on the loop, and
          against a held writer it stalls the loop (websocket, SSE streams and requests) for the full
          `busy_timeout` and then raises anyway. So it is skipped and the tick picks the job up when
          the run ends.
        * It does not drain the whole queue. Several job kinds write to Plex or plex.tv, and this fires
          on every session start and stop, including from `_close_all` on the way out, after the
          lifespan has deliberately stopped the scheduler. `drain_kind` runs the read-only pass this
          asked for and nothing else.
        * It does not drop the future. A bare task can be garbage-collected mid-flight; this keeps
          its own reference, while jobs retain the actual drain task in the app's lifecycle.
        """
        if self._drain is None or self._loop is None or self._stopping:
            return
        if self._loop.is_closed():
            return
        try:
            future = asyncio.run_coroutine_threadsafe(self._drain(), self._loop)
        except RuntimeError:  # loop closed between the check and the call
            return
        _WAKES.add(future)
        future.add_done_callback(_WAKES.discard)

    def _queue_library_update(self, changed: dict[str, list[int]]) -> None:
        """Queue the read of what changed. Never raises: a full read is owed for anything lost here."""
        try:
            if changed:
                library_live.queue_update(self._sessions, changed)
                self._wake_the_worker()
        except Exception as e:
            self._index_owed = True
            self._log_failure("watch-stream: could not queue the library update", e, (SQLAlchemyError,))
        finally:
            self._library_saving = False

    def _queue_library_index(self) -> None:
        try:
            self._index_owed = not library_live.queue_index_on_connect(self._sessions)
        except Exception as e:
            self._index_owed = True
            self._log_failure("watch-stream: could not queue the library index", e, (SQLAlchemyError,))

    def _queue_library_check(self) -> None:
        """A library was deleted: drop its titles. Plex sends no event for them one by one."""
        try:
            library_live.queue_index(self._sessions)
            self._wake_the_worker()
        except Exception as e:
            self._index_owed = True
            self._log_failure("watch-stream: could not queue the library index", e, (SQLAlchemyError,))

    def _queue_reconcile(self, account_id: int | None = None) -> None:
        """Ask for one person's credit, or everyone's when None, now rather than at the next scheduled sync.

        Someone watches twenty minutes of a pick and stops. The row earned that — but the fact lived
        only in `watch_sessions` until the nightly sync hours later, so the dashboard showed nothing
        and the feature read as broken to the person who had just tested it.

        A QUEUED job rather than the work itself: this runs on the listener's single thread, and the
        credit pass reads the whole event log. Doing it inline would park the socket behind it, which
        is the one thing this thread must never do. Coalesced per person, because a player that drops and
        comes back wants one pass, not several identical ones.

        Never raises. A credit that does not happen now happens at the nightly sync; a listener that
        dies because a queue insert failed loses every partial watch until the process restarts.
        """
        payload = {} if account_id is None else {"account_id": account_id}
        try:
            with self._sessions() as session:
                queued = (
                    session.query(Job.payload)
                    # QUEUED only, never running. A pass that started before the flush above has
                    # already read `watch_sessions`, so skipping because of it drops this session's
                    # final offset with nothing left to re-queue it.
                    .filter(Job.kind == "watch.reconcile", Job.status == "queued")
                    .all()
                )
                if any(waiting in (payload, {}) for (waiting,) in queued):
                    # Already queued — but still WAKE. An earlier wake can fail and leave its job
                    # sitting; without a nudge here the next session start returns at this line and
                    # nothing ever retries, which is the whole tick wait coming back silently.
                    self._wake_the_worker()
                    return
            jobs.enqueue(self._sessions, "watch.reconcile", payload)
            self._wake_the_worker()
        except Exception as e:
            self._log_failure("watch-stream: could not queue the credit pass", e, (SQLAlchemyError,))

    def _close_all(self, reason: str) -> None:
        """Close every tracked session, and let none of them stop the others.

        The memory state is cleared UP FRONT: this is called when the key numbering may have restarted,
        and a session left in `_live` because its write failed would go on absorbing a new play's
        offsets under a reused key. A busy database is also the condition most likely to coincide with
        a reconnect, so an early abort here defeated the guard exactly when it was needed.
        """
        pending, self._live = list(self._live.items()), {}
        for key, live in pending:
            try:
                self._close(key, live, reason)
            except Exception as e:
                log_failure("watch-stream: could not close a session", e, "WARNING")
