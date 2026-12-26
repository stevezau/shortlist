"""The two library jobs and what the status page says about them. They read Plex and write `library.db` only."""

from __future__ import annotations

import threading
from collections.abc import Collection

from loguru import logger

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plex_pms import content_sections
from shortlist.engine.library import meaning, reader
from shortlist.engine.library.table import LibraryTable
from shortlist.server.db.models import Job
from shortlist.server.services.library import live
from shortlist.server.settings_store import SettingsStore
from shortlist.server.text import count_of

#: How long one job reads vectors for, so a first read of a big library never holds a job slot for long.
INDEX_VECTORS_S = 120.0
UPDATE_VECTORS_S = 60.0

VECTORS_FAILED = "What your titles are about could not be read. Word search still works; see the log."
READ_FAILED = "The last library read failed. See the Jobs page."

# Both jobs are read-only, so the queue may start them together: an index's older listing would overwrite an
# update's newer titles, and two embedders would take twice the memory.
_ONE_AT_A_TIME = threading.Lock()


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


def run_index(state, ctx, relist: Collection[str] = ()) -> dict:
    """Bring the table up to date for every film and TV library, then read vectors for a while.

    ``relist`` names libraries to list in full whatever Plex says about them.
    """
    table = _table(ctx)
    with _ONE_AT_A_TIME:
        sections = content_sections(ctx.plex.sections())
        listed = reader.refresh_library(table, ctx.plex, sections, relist=relist)
        table.drop_sections({str(section.key) for section in sections})
        read, problem = None, None
        vectors_on = _similarity_on(state)
        if vectors_on:
            read, problem = _read_vectors(state, table, INDEX_VECTORS_S)
    # Only while it gets somewhere, or a read that always stops short would queue itself for ever.
    if read and read.done and read.left:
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
    return {"detail": detail, **({"problem": problem} if vectors_on else {})}


def run_update(state, ctx, sections: dict[str, list[int]]) -> dict:
    """Read the named titles again, in the libraries the table holds.

    Raises:
        Exception: Plex could not be read. The titles keep what they had and the job is retried.
    """
    table = _table(ctx)
    with _ONE_AT_A_TIME:
        held = table.section_keys()
        wanted = {key: ids for key, ids in sections.items() if key in held}
        if not wanted:
            return {"detail": "Nothing to update"}
        found = {str(section.key): section for section in content_sections(ctx.plex.sections())}
        changed = sum(
            reader.refresh_titles(table, ctx.plex, found[key], ids) for key, ids in wanted.items() if key in found
        )
        problem = None
        vectors_on = _similarity_on(state)
        if vectors_on:
            _read, problem = _read_vectors(state, table, UPDATE_VECTORS_S)
    detail = f"Updated {count_of(changed, 'title')}"
    if problem:
        detail += f". {problem}"
    return {"detail": detail, **({"problem": problem} if vectors_on else {})}


def _last_problem(state) -> str | None:
    """What went wrong with the latest library job that had something to say."""
    with state.sessions() as session:
        finished = (
            session.query(Job.status, Job.result)
            .filter(Job.kind.in_(("library.index", "library.update")), Job.status.in_(("done", "failed")))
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
        problem = (embedder.why_not() if embedder else None) or _last_problem(state)
    return {
        "enabled": enabled,
        "titles": counts.titles if counts else 0,
        "ready": counts.ready if counts else 0,
        "problem": problem,
    }
