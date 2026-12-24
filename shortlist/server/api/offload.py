"""Running a router's blocking TMDB or Plex call away from the event loop."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from fastapi import HTTPException
from loguru import logger
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plex_pms import PlexClient

_NO_PLEX = "Plex isn't connected yet. Finish setup first."


def plex_reader(state: State) -> PlexClient:
    """The owner's PMS (this connects: call it off the event loop), or 503 before setup."""
    plex = state.run_service.build_plex_reader()
    if plex is None:
        raise HTTPException(status_code=503, detail=_NO_PLEX)
    return plex


async def off_loop[T](read: Callable[[], T], what: str) -> T:
    """``read()`` in a worker thread. A TMDB or Plex failure is a 502 whose message carries no credential."""
    try:
        return await asyncio.get_running_loop().run_in_executor(None, read)
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("{} failed ({})", what, type(e).__name__)
        raise HTTPException(status_code=502, detail=redact(f"{type(e).__name__}: {e}")) from e
