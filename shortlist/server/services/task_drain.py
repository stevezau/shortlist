"""Waiting out a service's own background tasks before what they use is closed."""

from __future__ import annotations

import asyncio


async def finish_tasks(tasks: set[asyncio.Task]) -> None:
    """Wait until every task in ``tasks`` has finished, including any added while waiting.

    The tasks are never cancelled: their work runs in executor threads, which cancelling an await does not
    stop. A cancellation of the caller is raised only once they have all finished.

    Args:
        tasks: The live set of tasks. Finished ones are removed from it.

    Raises:
        asyncio.CancelledError: The caller was cancelled while waiting.
    """
    cancelled = False
    while tasks:
        pending = asyncio.gather(*tuple(tasks), return_exceptions=True)
        while not pending.done():
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                cancelled = True
        # A gather of tasks that are all done completes at once, without handing the loop back, so their
        # done callbacks may not have run yet. Drop them here, or this loop spins for ever.
        tasks.difference_update([task for task in tasks if task.done()])
    if cancelled:
        raise asyncio.CancelledError
