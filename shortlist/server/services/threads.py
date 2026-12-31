"""Running a blocking call from a background task that may be cancelled."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from typing import Any

#: The longest a cancel waits for a call already running. One stuck on a Plex that does not answer is let go.
STOP_WAIT_S = 5


async def in_thread[T](call: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """`asyncio.to_thread`, except that a cancel waits for the thread. Cancelling does not end it, and a shutdown
    closes the database next: a thread that reads it after that opens it again and leaves it open."""
    running = asyncio.create_task(asyncio.to_thread(call, *args, **kwargs))
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.gather(running, return_exceptions=True), STOP_WAIT_S)
        raise
