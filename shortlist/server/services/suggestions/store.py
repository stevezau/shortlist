"""The `suggestions` table: checking the rows again, and what the owner decided."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.curator import make_curator, provider_configured
from shortlist.engine.curator.base import Curator
from shortlist.engine.models import MediaType
from shortlist.server.db.models import DEFAULT_SLUG, Collection, Suggestion, iso_utc
from shortlist.server.services.runs.context_builder import curator_kwargs
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.suggestions import proposal, rules
from shortlist.server.services.suggestions.facts import row_facts
from shortlist.server.settings_store import SettingsStore

#: How long a declined suggestion stays away, for the same row and kind.
DECLINED_DAYS = 90

_CHECKING = threading.Lock()


@dataclass(frozen=True)
class Outcome:
    open: int = 0
    added: int = 0
    dropped: int = 0
    busy: bool = False


def enabled(session: Session) -> bool:
    return bool(SettingsStore(session).get("rows.suggest_enabled"))


def open_views(session: Session) -> list[dict]:
    """The open suggestions in the order they were made."""
    rows = session.scalars(select(Suggestion).where(Suggestion.status == "open").order_by(Suggestion.id))
    return [
        {
            "id": s.id,
            "kind": s.kind,
            "collection_id": s.collection_id,
            "title": s.title,
            "reason": s.reason,
            "made_at": iso_utc(s.made_at),
        }
        for s in rows
    ]


def holds(session: Session, secrets, suggestion: Suggestion, now: datetime | None = None) -> bool:
    """Whether the facts behind a suggestion about a row are still true."""
    if suggestion.collection_id is None:
        return True
    for row in row_facts(session, secrets, now or datetime.now(UTC)):
        if row.collection_id == suggestion.collection_id:
            return any(c.kind == suggestion.kind for c in rules.for_row(row))
    return False


def check(state, *, now: datetime | None = None) -> Outcome:
    """Count the facts again and bring the open suggestions up to date. At most one AI call.

    A check already running is left to finish: two at once would pay twice and offer everything twice.
    """
    if not _CHECKING.acquire(blocking=False):
        return Outcome(busy=True)
    try:
        return _check(state, now or datetime.now(UTC))
    finally:
        _CHECKING.release()


def _check(state, now: datetime) -> Outcome:
    with state.sessions() as session:
        facts = row_facts(session, state.secrets, now)
        candidates = [c for row in facts for c in rules.for_row(row)]
        default = str(SettingsStore(session, state.secrets).get("row.name_template") or "")
        existing = [
            proposal.scrub(session, default if row.slug == DEFAULT_SLUG else row.name_template or row.name)
            for row in session.scalars(select(Collection).order_by(Collection.sort_order, Collection.id))
        ]
        may_propose = (rules.NEW_AGENT_ROW, None) not in _declined(session, now)
        curator = _curator(session, state.secrets)

    proposed = None
    trending = proposal.Trending()
    if curator is not None and may_propose:
        trending = _owned_trending(state)
        if trending.count >= rules.MIN_TRENDING_OWNED:
            proposed = proposal.propose(curator, existing, trending)

    found = {(c.kind, c.collection_id): c for c in candidates}
    if proposed is not None:
        found[(proposed.kind, None)] = proposed

    added = dropped = 0
    with state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # read what is open, then write
        rows_now = set(session.scalars(select(Collection.id)))
        declined = _declined(session, now)
        open_now = {
            (s.kind, s.collection_id): s for s in session.scalars(select(Suggestion).where(Suggestion.status == "open"))
        }
        for key, suggestion in open_now.items():
            if key in found:
                continue
            if key[0] == rules.NEW_AGENT_ROW and _new_row_holds(suggestion, existing, trending):
                suggestion.reason = trending.reason  # the count moves even when the AI proposes nothing
                continue
            session.delete(suggestion)
            dropped += 1
            logger.info("suggestions: dropped '{}', it no longer holds", suggestion.kind)
        for key, candidate in found.items():
            if key in declined or (candidate.collection_id is not None and candidate.collection_id not in rows_now):
                continue
            suggestion = open_now.get(key)
            if suggestion is None:
                suggestion = Suggestion(kind=candidate.kind, collection_id=candidate.collection_id, made_at=now)
                session.add(suggestion)
                added += 1
            suggestion.title = candidate.title[:255]
            suggestion.reason = candidate.reason[:512]
            suggestion.payload = dict(candidate.payload)
        session.flush()
        total = len(open_views(session))
        session.commit()
    return Outcome(open=total, added=added, dropped=dropped)


def _declined(session: Session, now: datetime) -> set[tuple[str, int | None]]:
    rows = session.execute(
        select(Suggestion.kind, Suggestion.collection_id).where(
            Suggestion.status == "declined", Suggestion.decided_at > now - timedelta(days=DECLINED_DAYS)
        )
    )
    return {(row.kind, row.collection_id) for row in rows}


def _new_row_holds(suggestion: Suggestion, existing: list[str], trending: proposal.Trending) -> bool:
    """A proposed row the AI did not renew is kept while there is still enough trending and no row has its name."""
    name = str((suggestion.payload or {}).get("name") or "")
    return trending.count >= rules.MIN_TRENDING_OWNED and name.casefold() not in {row.casefold() for row in existing}


def _curator(session: Session, secrets) -> Curator | None:
    store = SettingsStore(session, secrets)
    if not provider_configured(str(store.get("curator.provider") or "").strip().lower()):
        return None
    try:
        curator = make_curator(str(store.get("curator.provider")), **curator_kwargs(store.get))
    except Exception as e:
        log_failure("suggestions: could not set up the AI provider", e, "WARNING", with_message=False)
        return None
    return curator if curator.can_complete else None


def _owned_trending(state) -> proposal.Trending:
    """The titles trending on TMDB this week that the libraries hold; empty without TMDB or a library index."""
    tmdb = state.run_service.build_tmdb_only()
    table = state.run_service.library_table
    if tmdb is None or table is None:
        return proposal.Trending()
    titles: list[str] = []
    try:
        for media in (MediaType.MOVIE, MediaType.SHOW):
            ids = [item["id"] for item in tmdb.trending(media) if item.get("id")]
            titles += [f"{row.title} ({row.year})" if row.year else row.title for row in table.by_tmdb(media, ids)]
    except Exception as e:
        log_failure("suggestions: could not read what is trending", e, "WARNING", with_message=False)
        return proposal.Trending()
    return proposal.Trending(tuple(titles))
