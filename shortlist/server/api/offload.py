"""What the routers share for reaching TMDB and Plex: getting a client, and running a blocking call away from
the event loop."""

from __future__ import annotations

import asyncio
import traceback
from collections.abc import Callable
from xml.etree.ElementTree import ParseError

import httpx
from fastapi import HTTPException
from loguru import logger
from plexapi.exceptions import PlexApiException
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.tmdb import TmdbClient

_NO_PLEX = "Plex isn't connected yet. Finish setup first."
_NO_TMDB = "Add a TMDB API key in Settings first."

#: A title, tag or company search shorter than this answers nothing: one letter matches half of TMDB.
MIN_SEARCH_CHARS = 2
#: No name or title searched for is longer, and the text goes to TMDB or Plex as typed.
MAX_SEARCH_CHARS = 200

#: What an unreachable, refusing or garbled TMDB or Plex raises. `OSError` covers `requests` errors,
#: `RuntimeError` the TMDB client and our own client errors, `ValueError` a reply that is not JSON.
_UPSTREAM_ERRORS = (OSError, httpx.HTTPError, PlexApiException, RuntimeError, ValueError, ParseError)


def plex_reader(state: State) -> PlexClient:
    """The owner's PMS (this connects: call it off the event loop), or 503 before setup."""
    plex = state.run_service.build_plex_reader()
    if plex is None:
        raise HTTPException(status_code=503, detail=_NO_PLEX)
    return plex


def tmdb_or_503(state: State) -> TmdbClient:
    """The TMDB client, or 503 while no API key is set."""
    tmdb = state.run_service.build_tmdb_only()
    if tmdb is None:
        raise HTTPException(status_code=503, detail=_NO_TMDB)
    return tmdb


async def off_loop[T](read: Callable[[], T], what: str) -> T:
    """``read()`` in a worker thread.

    A TMDB or Plex failure is a 502 and anything else is our own bug, a 500. Neither carries a credential:
    the exception is redacted and never re-raised raw, because its traceback can hold a tokened URL.
    """
    try:
        return await asyncio.get_running_loop().run_in_executor(None, read)
    except HTTPException:
        raise
    except _UPSTREAM_ERRORS as e:
        message = redact(f"{type(e).__name__}: {e}")
        logger.warning("{} failed ({})", what, message)
        raise HTTPException(status_code=502, detail=message) from e
    except Exception as e:
        where = traceback.extract_tb(e.__traceback__)[-1]
        logger.error(
            "{} failed ({}) at {}:{}: {}", what, type(e).__name__, where.filename, where.lineno, redact(str(e))
        )
        raise HTTPException(
            status_code=500, detail=f"Shortlist hit an error during {what}. The log has the details."
        ) from e
