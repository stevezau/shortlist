"""Keep Overseerr from taking a trailer clip for the title itself.

Overseerr's full scan of Plex marks every film it finds as available, the film of a clip included. It then answers a
request for that film without sending it on. A show's clip is a special, which it counts only with its "special
episodes" setting on, and the show is then partly available. Each one is put back to "unknown", which leaves it open to
ask for, or to what its open request makes it.

A request already waiting in Overseerr is closed by the same scan, so a clip goes as soon as its title is asked for.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import and_, or_
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.seerr import SeerrClient
from shortlist.engine.models import MediaType, TitleKey
from shortlist.server.db.models import TRAILER_ON_DISK, TrailerFile
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services import jobs
from shortlist.server.services.library import index as library_index
from shortlist.server.services.requests.title_state import owned_titles
from shortlist.server.services.trailers.removal import on_record
from shortlist.server.services.trailers.state import Key
from shortlist.server.settings_store import SettingsStore
from shortlist.server.text import count_of

#: A title stays marked after its clip has gone, until Overseerr's own daily check.
_MARK_OUTLASTS_CLIP = timedelta(days=2)
_ASKED = ("awaiting_approval", "queued", "downloading")


def put_right(state: State, only: Iterable[Key] | None = None) -> None:
    """Undo each "available" Overseerr took from a clip, and drop the clips of titles asked for there. Never raises.

    ``only`` looks at these titles alone.
    """
    try:
        _put_right(state, set(only) if only is not None else None)
    except Exception as e:
        logger.warning("trailers: Overseerr could not be checked for clips it took for films ({})", describe_error(e))


def _put_right(state: State, only: set[Key] | None) -> None:
    recent = and_(TrailerFile.state == "gone", TrailerFile.last_used_at > datetime.now(UTC) - _MARK_OUTLASTS_CLIP)
    with state.sessions() as session:
        if SettingsStore(session, state.secrets).get("paused_all"):
            return
        records = session.query(TrailerFile).filter(or_(TrailerFile.state.in_((*TRAILER_ON_DISK, "leaving")), recent))
        clips = {(r.media, r.tmdb_id): r for r in records if only is None or (r.media, r.tmdb_id) in only}
    sources = state.run_service.build_request_sources_only()[0] if clips else None
    if not (sources and sources.overseerr):
        return
    client = SeerrClient(sources.overseerr)
    held = client.media_state()
    marked = {key for key in clips if client.on_the_server(_title_key(key))}
    asked = {key for key in clips if key not in marked and held.get(_title_key(key)) in _ASKED}
    if marked and force_dry_run():
        logger.info("trailers: safe mode, so Overseerr still takes {} for the title", count_of(len(marked), "clip"))
    elif marked:
        asked |= _put_back(state, client, marked, clips)
    drop_clips(state, asked)


def _put_back(state: State, client: SeerrClient, marked: set[Key], clips: dict[Key, TrailerFile]) -> set[Key]:
    """Put back the marked titles no library holds. Returns those with an open request."""
    asked: set[Key] = set()
    owned = owned_titles(state, marked, followed=library_index.is_followed(state))
    for key in marked - owned if owned is not None else ():
        record = clips[key]

        def write(key: Key = key) -> bool:
            status = client.put_back(_title_key(key))
            if status in ("pending", "processing"):
                asked.add(key)
            return bool(status)

        try:
            on_record(state, "trailers.overseerr", write, title=record.title, tmdb_id=record.tmdb_id)
        except Exception as e:  # the others still get theirs
            logger.warning("trailers: Overseerr may still have '{}' as available ({})", record.title, describe_error(e))
    return asked


def _title_key(key: Key) -> TitleKey:
    return TitleKey(key[1], MediaType(key[0]))


def drop_clips(state: State, asked: Iterable[Key]) -> None:
    """Queue the removal of the clips of titles that have been asked for."""
    asked = set(asked)
    with state.sessions() as session:
        listed = session.query(TrailerFile.media, TrailerFile.tmdb_id).filter(TrailerFile.state.in_(TRAILER_ON_DISK))
        asked &= {(media, tmdb_id) for media, tmdb_id in listed}
    if asked and not force_dry_run():
        jobs.enqueue(state.sessions, "trailers.remove", {"asked": sorted(map(list, asked))})
