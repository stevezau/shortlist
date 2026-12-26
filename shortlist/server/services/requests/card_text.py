"""Rewrite the request cards already listed when the owner changes their language. Touches nothing in Plex."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from loguru import logger
from sqlalchemy import text as sql_text
from sqlalchemy import update

from shortlist.engine.models import MediaType
from shortlist.engine.picking.limits import DETAILS_WORKERS, LookupGuard
from shortlist.engine.threads import map_in_context
from shortlist.server.db.models import RequestCandidate
from shortlist.server.settings_store import SettingsStore


def rewrite_card_text(state) -> str:
    """Put every listed request's title, synopsis and poster into the current ``requests.display_language``.

    Returns:
        What it did, for the Jobs page.

    Raises:
        RuntimeError: TMDB could not be read for some cards. The rest are written; run it again for those.
    """
    tmdb = state.run_service.build_tmdb_only()
    if tmdb is None:
        return "No TMDB key, so the cards keep their text"
    with state.sessions() as session:
        language = _display_language(session, state)
        keys = [
            (tmdb_id, media_type)
            for tmdb_id, media_type in session.query(RequestCandidate.tmdb_id, RequestCandidate.media_type)
            .filter(RequestCandidate.hidden.is_(False))
            .all()
        ]
    guard = LookupGuard()

    def read(key: tuple[int, str]):
        tmdb_id, media_type = key
        return guard.call(f"{media_type} {tmdb_id}", lambda: tmdb.card_text(tmdb_id, MediaType(media_type), language))

    with ThreadPoolExecutor(max_workers=DETAILS_WORKERS, thread_name_prefix="card-text") as pool:
        results = map_in_context(pool, read, keys)

    written = 0
    with state.sessions() as session:
        session.execute(sql_text("BEGIN IMMEDIATE"))
        if _display_language(session, state) != language:
            return "The language changed again, so the newer job does it"
        for (tmdb_id, media_type), got in zip(keys, results, strict=True):
            card = got[0] if got else None
            if card is None:
                continue
            fields = {"title": card.title, "overview": card.overview, "poster_path": card.poster_path}
            # By title, not id: SQLite reuses the ids of deleted rows. `updated_at` is pinned because the
            # Requests page shows it as the sent date and sorts by it, and the column bumps itself otherwise.
            session.execute(
                update(RequestCandidate)
                .where(RequestCandidate.tmdb_id == tmdb_id, RequestCandidate.media_type == media_type)
                .values({name: value for name, value in fields.items() if value})
                .values(updated_at=RequestCandidate.updated_at)
            )
            written += 1
        session.commit()
    logger.info("request cards: {} of {} rewritten in {}", written, len(keys), language)
    unread = guard.failures + guard.skipped
    if unread:
        raise RuntimeError(f"TMDB could not be read for {unread} request card(s): {guard.reason}")
    return f"{written} card(s) rewritten"


def _display_language(session, state) -> str:
    return SettingsStore(session, state.secrets).get("requests.display_language")
