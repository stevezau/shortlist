"""The two library jobs and what the status page says about them. They read Plex and write `library.db` only."""

from __future__ import annotations

from collections.abc import Collection

from loguru import logger
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plex_pms import content_sections
from shortlist.engine.library import meaning, reader
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import MediaType
from shortlist.engine.timestamps import as_utc
from shortlist.server.db.models import Job
from shortlist.server.services.library import live
from shortlist.server.services.watching.stream import STREAM_CONNECTED_KEY, STREAM_DOWN_SINCE_KEY
from shortlist.server.settings_store import SettingsStore
from shortlist.server.text import count_of

#: How long one job reads scores for.
INDEX_RATINGS_S = 120.0
UPDATE_RATINGS_S = 60.0
RATINGS_FAILED = "Ratings couldn't be read from Plex. The next check tries again."
#: How long one job reads vectors for, so a first read of a big library never holds a job slot for long.
INDEX_VECTORS_S = 120.0
UPDATE_VECTORS_S = 60.0

_KINDS = ("library.index", "library.update")

VECTORS_FAILED = (
    "Shortlist couldn't compare your titles. Searching by word still works. "
    "Restart Shortlist, and check the log if this stays."
)
READ_FAILED = "The last library read failed. See the Jobs page."
RETRYING = "Plex couldn't be read just now. Shortlist will try again in a few minutes."


def _similarity_on(state) -> bool:
    with state.sessions() as session:
        return bool(SettingsStore(session).get("library.similarity"))


def _read_vectors(state, table: LibraryTable, stop_after_s: float) -> tuple[meaning.ReadResult | None, str | None]:
    """Read the missing vectors. Never raises.

    Returns:
        What was read (None when nothing was tried) and why vectors are not being made, if they are not.
    """
    embedder = state.run_service.embedder
    if embedder is None:
        return None, None
    why_not = embedder.why_not()
    if why_not:
        return None, why_not
    try:
        return meaning.read_missing(table, embedder, stop_after_s=stop_after_s), None
    except Exception as e:
        logger.warning("library vectors: could not be read ({}: {})", type(e).__name__, redact(str(e)))
        return None, VECTORS_FAILED


def _table(ctx) -> LibraryTable:
    if ctx.library_table is None:
        raise RuntimeError("no library table is configured")
    return ctx.library_table


def _with_ratings(detail: str, ratings: reader.RatingsResult) -> str:
    """``detail``, saying so when scores could not be read. Never a ``problem``: search works without them."""
    return f"{detail.rstrip('.')}. {RATINGS_FAILED}" if ratings.failed else detail


def run_index(state, ctx, relist: Collection[str] = (), *, full: bool = False) -> dict:
    """Bring the table up to date for every film and TV library, then read scores and vectors for a while.

    ``relist`` names libraries to list in full whatever Plex says about them; ``full`` is all of them.
    """
    table = _table(ctx)
    sections = content_sections(ctx.plex.sections())
    if full:
        relist = {str(section.key) for section in sections}
    listed = reader.refresh_library(table, ctx.plex, sections, relist=relist, by_changes=True)
    table.drop_sections({str(section.key) for section in sections})
    ratings = reader.read_ratings(table, ctx.plex, stop_after_s=INDEX_RATINGS_S)
    read, problem = None, None
    vectors_on = _similarity_on(state)
    if vectors_on:
        read, problem = _read_vectors(state, table, INDEX_VECTORS_S)
    # Only while it gets somewhere, or a read that always stops short would queue itself for ever.
    if (read and read.done and read.left) or (ratings.read and ratings.left and not ratings.failed):
        live.queue_index(state.sessions)
    if listed.failed:
        raise RuntimeError(
            f"could not index {listed.failed} of {len(sections)} libraries; they keep what they had (see the log)"
        )
    detail = (
        f"{count_of(table.counts().titles, 'title')} in {count_of(len(table.section_keys()), 'library', 'libraries')}"
    )
    if read and read.left:
        detail += f"; {read.left:,} still to read"
    if problem:
        detail += f". {problem}"
    return {"detail": _with_ratings(detail, ratings), **({"problem": problem} if vectors_on else {})}


def run_update(state, ctx, sections: dict[str, list[int]]) -> dict:
    """Read the named titles again, in the libraries the table holds. One it does not hold yet is new, so a read of
    every library is queued.

    Raises:
        Exception: Plex could not be read. The titles keep what they had and the job is retried.
    """
    table = _table(ctx)
    held = table.section_keys()
    wanted = {key: ids for key, ids in sections.items() if key in held}
    found = {str(section.key): section for section in content_sections(ctx.plex.sections())}
    if new := sections.keys() & found.keys() - held:
        live.queue_index(state.sessions)
    if not wanted:
        reading = f"Reading {count_of(len(new), 'new library', 'new libraries')}"
        return {"detail": reading if new else "Nothing to update"}
    changed = sum(
        reader.refresh_titles(table, ctx.plex, found[key], ids) for key, ids in wanted.items() if key in found
    )
    changed_ids = {int(i) for key, ids in wanted.items() if key in found for i in ids}
    ratings = reader.read_ratings(table, ctx.plex, stop_after_s=UPDATE_RATINGS_S, only=changed_ids)
    problem = None
    vectors_on = _similarity_on(state)
    if vectors_on:
        _read, problem = _read_vectors(state, table, UPDATE_VECTORS_S)
    detail = f"Updated {count_of(changed, 'title')}"
    if problem:
        detail += f". {problem}"
    return {"detail": _with_ratings(detail, ratings), **({"problem": problem} if vectors_on else {})}


def is_followed(state) -> bool:
    """Whether Plex's live events have kept the table true, so it can be trusted without listing a library again.

    They have when the connection has been up since before the last full check began, and no library job is waiting,
    running or has failed since.
    """
    stream = getattr(state, "watch_stream", None)
    since = stream.library_followed_since if stream else None
    if since is None:
        return False
    with state.sessions() as session:
        checked = (
            session.query(func.max(Job.started_at))
            .filter(Job.kind == "library.index", Job.status == "done", Job.started_at >= since)
            .scalar()
        )
        if checked is None:
            return False
        # By time, not id: an update that waited behind the check can hold changes from after it.
        failed = and_(Job.status == "failed", or_(Job.finished_at.is_(None), Job.finished_at >= checked))
        unsettled = or_(Job.status.in_(("queued", "running")), failed)
        return session.query(Job.id).filter(Job.kind.in_(_KINDS), unsettled).first() is None


def last_problem(session: Session) -> str | None:
    """What went wrong with the latest library job that had something to say."""
    finished = (
        session.query(Job.status, Job.result)
        .filter(Job.kind.in_(_KINDS), Job.status.in_(("done", "failed")))
        .order_by(Job.finished_at.desc(), Job.id.desc())
        .limit(20)
    )
    for status, result in finished:
        if status == "failed":
            return READ_FAILED
        if "problem" in (result or {}):
            return result["problem"]
    return None


def status(state) -> dict:
    """What `GET /library/status` answers. No Plex call."""
    enabled = _similarity_on(state)
    table = state.run_service.library_table
    counts = table.counts() if table else None
    problem = None
    if enabled:
        embedder = state.run_service.embedder
        problem = embedder.why_not() if embedder else None
        if problem is None:
            with state.sessions() as session:
                # A read in progress is already trying again, so the last one's trouble is old news.
                problem = None if _is_reading(session) else last_problem(session)
    with state.sessions() as session:
        store = SettingsStore(session)
        connected, down = store.get(STREAM_CONNECTED_KEY), store.get(STREAM_DOWN_SINCE_KEY)
        checked_at, updated_at = (_last_done(session, kind) for kind in _KINDS)
        reading = _is_reading(session)
        if not reading and _will_retry(session):
            problem = RETRYING
    return {
        "enabled": enabled,
        "titles": counts.titles if counts else 0,
        "films": table.count_media(MediaType.MOVIE) if table else 0,
        "ready": counts.ready if counts else 0,
        "problem": problem,
        "reading": reading,
        "live": bool(connected) and not down,
        "checked_at": checked_at,
        "updated_at": updated_at,
    }


def _is_reading(session: Session) -> bool:
    return session.query(Job.id).filter(Job.kind == "library.index", Job.status == "running").first() is not None


def _will_retry(session: Session) -> bool:
    """Whether the newest library job failed and is waiting for its next try."""
    newest = session.query(Job.status, Job.error).filter(Job.kind.in_(_KINDS)).order_by(Job.id.desc()).first()
    return newest is not None and newest.status == "queued" and bool(newest.error)


def _last_done(session: Session, kind: str) -> str | None:
    finished = (
        session.query(Job.finished_at)
        .filter(Job.kind == kind, Job.status == "done", Job.finished_at.is_not(None))
        .order_by(Job.finished_at.desc())
        .first()
    )
    return as_utc(finished[0]).isoformat() if finished else None
