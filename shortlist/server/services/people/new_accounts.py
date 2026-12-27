"""Hide other people's rows from a new Plex account seconds after it joins.

A new account's share filter is empty, so it lists every private row until one is written. Plex offers no default for
new shares. What it does give is a message: plex.tv tells the Plex server that its sharing changed, and the server
writes that message to its debug log, which can be read live on its notification socket
(`tests/fixtures/pms_sharing_change.json`). Measured 0.03 s after an account joined.

Plex documents none of this and an owner can turn debug logging off, so the scheduled privacy sync stays the backstop.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import Any

import websockets
from loguru import logger

from shortlist.engine.context import EngineContext
from shortlist.engine.plex.privacy import lacks_our_excludes
from shortlist.server.db.models import Collection, Delivery, RestrictionSnapshotRow, User
from shortlist.server.services import jobs
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.text import count_of

#: In the log line of every sharing change. Only looked for, never parsed or logged: the socket carries every line the
#: Plex server writes.
SHARING_CHANGE = "notifySharingChange"

#: The least time between two checks. Shortlist's own filter writes send the same message, one each.
CHECK_EVERY_S = 5
#: The wait before starting again after a dropped connection or a failed check.
RETRY_S = 30
#: The longest a stop waits for a read already running. One stuck on a Plex that does not answer is let go.
STOP_WAIT_S = 5


class NewAccountWatch:
    """Listens for sharing changes and queues a privacy sync when an account can see rows that are not for it."""

    def __init__(self, state: Any) -> None:
        self._state = state
        #: The accounts a pass was already queued for. One Plex refuses a filter for stays bare for good, and must not
        #: queue a pass on every message.
        self._asked: set[int] = set()
        #: Whether the last attempt worked, so an outage is one log line and its end another. None before the first.
        self._working: bool | None = None
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def reconnect(self) -> None:
        """Start again from the saved settings, for a replaced Plex server."""
        await self.stop()
        self._asked = set()
        self.start()

    @staticmethod
    async def _in_thread[T](call: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """`asyncio.to_thread`, except that a cancel waits for the thread. Cancelling does not end it, and a shutdown
        closes the database next: a thread that reads it after that opens it again and leaves it open."""
        running = asyncio.create_task(asyncio.to_thread(call, *args, **kwargs))
        try:
            return await asyncio.shield(running)
        except asyncio.CancelledError:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), STOP_WAIT_S)
            raise

    async def _run(self) -> None:
        while True:
            try:
                # Built again each time, so a changed address or token is picked up.
                ctx = await self._in_thread(self._state.run_service.build_context, dry_run=True, plex_only=True)
                # The token goes in the header: this URL reaches logs and exceptions (plex-safety rule 9).
                async with websockets.connect(
                    f"{ctx.plex.notification_socket_url()}?filters=log",
                    additional_headers={"X-Plex-Token": ctx.plex.token},
                    close_timeout=2,  # a stop waits for this
                ) as socket:
                    await self._listen(ctx, socket)
            except Exception as e:
                level = "DEBUG" if self._working is False else "INFO"
                log_failure("new accounts: not watching for new Plex accounts; trying again", e, level)
                self._working = False
            await asyncio.sleep(RETRY_S)

    async def _listen(self, ctx: EngineContext, socket) -> None:
        """Until the connection ends or a check fails, which raises. Both are followed by a check on connecting again,
        so nobody who joined meanwhile is missed."""
        changed = asyncio.Event()
        changed.set()  # somebody may have joined while nobody was listening

        async def read() -> None:
            async for line in socket:
                if SHARING_CHANGE in line:
                    changed.set()

        tasks = [asyncio.create_task(read()), asyncio.create_task(self._check_after_each(ctx, changed))]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _check_after_each(self, ctx: EngineContext, changed: asyncio.Event) -> None:
        while True:
            await changed.wait()
            changed.clear()
            exposed = await self._in_thread(self._queue_for_new_accounts, ctx, self._asked)
            if exposed - self._asked:
                jobs.drain_in_background(self._state, "a new Plex account")
            self._asked = exposed
            if not self._working:
                self._working = True
                logger.info("new accounts: watching for new Plex accounts")
            await asyncio.sleep(CHECK_EVERY_S)

    def _queue_for_new_accounts(self, ctx: EngineContext, asked: set[int]) -> set[int]:
        """Queue one privacy sync if any account that may see rows that are not for it is not in ``asked``.

        Returns:
            Every such account: its share filter enforces nothing of ours, or Shortlist has never written to it. The
            second is someone invited with our labels, which hide private rows but not a shared row limited to others.
        """
        with self._state.sessions() as session:
            built = session.query(Delivery.rating_key).filter(Delivery.rating_key != 0).first()
            if built is None:
                return set()  # no row to hide
            every_row_off = session.query(Collection.id).filter_by(enabled=True).first() is None
            left_alone = {i for (i,) in session.query(User.plex_account_id).filter(User.manage_sharing.is_(False))}
            written = {i for (i,) in session.query(User.plex_account_id).join(RestrictionSnapshotRow)}
        exposed = {
            account.id
            for account in ctx.plextv.list_users()
            # Plex refuses a share filter on an account with a restriction profile.
            if not (account.restriction_profile or account.id in left_alone)
            and (account.id not in written or lacks_our_excludes(account))
        }
        new = exposed - asked
        if new and every_row_off and not self._rows_left_on_plex():
            return set()
        if new:
            found = count_of(len(new), "account")
            logger.info("new accounts: {} may see rows that are not for them; queuing a privacy sync", found)
            reason = f"finding {found} that may see rows not meant for them"
            jobs.enqueue(self._state.sessions, "privacy.sync", {"reason": reason})
        return exposed

    def _rows_left_on_plex(self) -> bool:
        """An uninstall switches every row off first and keeps the delivery records, so only Plex can say whether it
        got as far as deleting them. After a finished one every account hides nothing, and nothing may be written."""
        # A new client: the listener's own may hold a library list from days ago.
        ctx = self._state.run_service.build_context(dry_run=True, plex_only=True)
        return bool(ctx.plex.owned_row_surfaces(flags=False))
