"""Keep Overseerr from taking a trailer clip for the film itself.

Overseerr's full scan of Plex marks every film it finds as available, the film of a clip included. It then answers a
request for that film without sending it on. Each one is put back to "unknown", which leaves it open to ask for. A
show's clip is a special, which Overseerr never counts.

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
from shortlist.server.services.audit import add_audit
from shortlist.server.services.requests.title_state import owned_titles
from shortlist.server.services.trailers.state import Key
from shortlist.server.settings_store import SettingsStore

#: A film stays marked after its clip has gone, until Overseerr's own daily check.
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
    if not clips:
        return
    sources = state.run_service.build_request_sources_only()[0]
    if not (sources and sources.overseerr) or (owned := owned_titles(state, clips, refresh=False)) is None:
        return
    client = SeerrClient(sources.overseerr)
    held = client.media_state()
    for key, record in clips.items():
        media_id = client.available_id(_title_key(key))
        if media_id is None or key in owned or key[0] != MediaType.MOVIE.value:
            continue
        dry_run = force_dry_run()
        if not dry_run:
            client.mark_unknown(media_id)
        with state.sessions() as session:
            details = {"title": record.title, "tmdb_id": record.tmdb_id, "dry_run": dry_run}
            add_audit(session, "trailers.overseerr", "info", **details)
            session.commit()
    drop_clips(state, [key for key in clips if held.get(_title_key(key)) in _ASKED])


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
