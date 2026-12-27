"""Hide other people's rows from a new Plex account seconds after it joins.

A new account's share filter is empty, so it lists every private row until one is written. Plex offers no default for
new shares. What it does give is a message: plex.tv tells the Plex server that its sharing changed, and the server
writes that message to its debug log, which can be read live on its notification socket
(`tests/fixtures/pms_sharing_change.json`). Measured 0.03 s after an account joined.

Plex documents none of this and an owner can turn debug logging off, so the scheduled privacy sync stays the backstop.
"""

from __future__ import annotations

import asyncio
from typing import Any

import websockets
from loguru import logger

from shortlist.engine.context import EngineContext
from shortlist.engine.plex.privacy import holds_our_excludes
from shortlist.server.db.models import Delivery, User
from shortlist.server.services import jobs
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.text import count_of

#: In the log line of every sharing change. Only looked for, never parsed or logged: the socket carries every line the
#: Plex server writes.
SHARING_CHANGE = "notifySharingChange"

#: The least time between two checks. Shortlist's own filter writes send the same message, one each.
CHECK_EVERY_S = 5
RECONNECT_S = 30


class NewAccountWatch:
    """Listens for sharing changes and queues a privacy sync when an account hides nothing of ours."""

    def __init__(self, state: Any) -> None:
        self._state = state
        #: The accounts a pass was already queued for. One Plex refuses a filter for stays bare for good, and must not
        #: queue a pass on every message.
        self._asked: set[int] = set()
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
        self._asked.clear()
        self.start()

    async def _run(self) -> None:
        said = False  # one line per outage: this turns every `RECONNECT_S`, also on an install not set up yet
        while True:
            try:
                ctx = await asyncio.to_thread(self._state.run_service.build_context, dry_run=True, plex_only=True)
                # The token goes in the header: this URL reaches logs and exceptions (plex-safety rule 9).
                async with websockets.connect(
                    f"{ctx.plex.notification_socket_url()}?filters=log",
                    additional_headers={"X-Plex-Token": ctx.plex.token},
                    close_timeout=2,  # a stop waits for this
                ) as socket:
                    logger.info("new accounts: listening for Plex sharing changes")
                    said = False
                    await self._listen(ctx, socket)
            except Exception as e:
                log_failure("new accounts: not listening for sharing changes; retrying", e, "DEBUG" if said else "INFO")
                said = True
            await asyncio.sleep(RECONNECT_S)

    async def _listen(self, ctx: EngineContext, socket) -> None:
        changed = asyncio.Event()
        changed.set()  # somebody may have joined while nobody was listening
        checking = asyncio.create_task(self._check_after_each(ctx, changed))
        try:
            async for line in socket:
                if SHARING_CHANGE in line:
                    changed.set()
        finally:
            checking.cancel()
            await asyncio.gather(checking, return_exceptions=True)

    async def _check_after_each(self, ctx: EngineContext, changed: asyncio.Event) -> None:
        while True:
            await changed.wait()
            changed.clear()
            try:
                if await asyncio.to_thread(self._queue_for_new_accounts, ctx):
                    jobs.drain_in_background(self._state, "a new Plex account")
            except Exception as e:
                log_failure("new accounts: could not check; the scheduled privacy sync will", e, "WARNING")
            await asyncio.sleep(CHECK_EVERY_S)

    def _queue_for_new_accounts(self, ctx: EngineContext) -> bool:
        """Queue one privacy sync for the accounts that hide nothing of ours and that none was queued for yet."""
        with self._state.sessions() as session:
            if session.query(Delivery.rating_key).filter(Delivery.rating_key != 0).first() is None:
                return False  # no row on the server, so nothing to hide
            left_alone = {i for (i,) in session.query(User.plex_account_id).filter(User.manage_sharing.is_(False))}
        bare = {
            account.id
            for account in ctx.plextv.list_users()
            # Plex refuses a share filter on an account with a restriction profile.
            if not (account.restriction_profile or account.id in left_alone or holds_our_excludes(account))
        }
        new, self._asked = bare - self._asked, bare
        if not new:
            return False
        found = count_of(len(new), "account")
        logger.info("new accounts: {} can see everyone's rows; queuing a privacy sync", found)
        jobs.enqueue(
            self._state.sessions, "privacy.sync", {"reason": f"finding {found} that could see everyone's rows"}
        )
        return True
