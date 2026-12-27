"""What the routers share for reaching outside services: getting a TMDB or Plex client, running a blocking call
away from the event loop, and wording a failure."""

from __future__ import annotations

import asyncio
import traceback
from collections.abc import Callable
from typing import Annotated
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError

import httpx
from fastapi import HTTPException, Query
from loguru import logger
from plexapi.exceptions import PlexApiException
from starlette.datastructures import State

from shortlist.engine.clients.arr import ArrError
from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.seerr import SeerrError
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.server.coded_error import PLEX_NOT_CONNECTED, TMDB_KEY_MISSING, CodedError
from shortlist.server.services.setup.messages import NO_PLEX, NO_TMDB
from shortlist.server.settings_store import UnreadableSecret

#: A title, tag or company search shorter than this answers nothing: one letter matches half of TMDB.
MIN_SEARCH_CHARS = 2
#: No name or title searched for is longer, and the text goes to TMDB or Plex as typed.
MAX_SEARCH_CHARS = 200
#: A search box's `q`, so no search takes text of any length.
SearchText = Annotated[str, Query(max_length=MAX_SEARCH_CHARS)]

#: What an unreachable, refusing or garbled TMDB or Plex raises. `OSError` covers `requests` errors,
#: `RuntimeError` the TMDB client and our own client errors, `ValueError` a reply that is not JSON.
_UPSTREAM_ERRORS = (OSError, httpx.HTTPError, PlexApiException, RuntimeError, ValueError, ParseError)


def plex_reader(state: State) -> PlexClient:
    """The owner's PMS (this connects: call it off the event loop), or 503 before setup."""
    plex = state.run_service.build_plex_reader()
    if plex is None:
        raise CodedError(503, NO_PLEX, PLEX_NOT_CONNECTED)
    return plex


def tmdb_or_503(state: State) -> TmdbClient:
    """The TMDB client, or 503 while no API key is set."""
    tmdb = state.run_service.build_tmdb_only()
    if tmdb is None:
        raise CodedError(503, NO_TMDB, TMDB_KEY_MISSING)
    return tmdb


async def off_loop[T](read: Callable[[], T], what: str) -> T:
    """``read()`` in a worker thread.

    A TMDB or Plex failure is a 502 and anything else is our own bug, a 500. Neither carries a credential:
    the exception is redacted and never re-raised raw, because its traceback can hold a tokened URL.
    """
    try:
        return await asyncio.get_running_loop().run_in_executor(None, read)
    except (HTTPException, UnreadableSecret, OverflowError):  # the app answers the last two itself, a 409 and a 422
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


def _origin_of(url: str) -> str:
    """``scheme://host[:port]`` of a configured address: no credentials, path or query string."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
    except ValueError:  # a stored port can be out of range or not a number
        host = ""
    return f"{parsed.scheme}://{host}{port}" if host and parsed.scheme else "the address you entered"


def service_error_detail(app: str, url: str, error: Exception) -> str:
    """Plain-English reason a Sonarr/Radarr/Overseerr call failed, safe to show in the UI.

    The clients' own messages ("Radarr rejected the API key") already read well and carry no secret,
    so they pass through; an unreachable app and anything unexpected become a sentence naming the
    address. The exception type and text go to the server log only.
    """
    logger.warning("{} request failed ({}): {}", app, type(error).__name__, redact(str(error)))
    text = redact(str(error))
    if isinstance(error, ArrError | SeerrError) and not error.unreachable:
        return text
    return unanswered(app, url)


def unanswered(app: str, url: str) -> str:
    """The sentence for an app nothing came back from, naming the address's scheme and host only."""
    return f"{app} didn't answer at {_origin_of(url)}. Check the address and that it's running."
