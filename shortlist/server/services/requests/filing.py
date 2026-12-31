"""Putting titles nobody's library holds on the Requests page, for the owner to decide."""

from __future__ import annotations

from loguru import logger
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.models import MediaType, MissingTitle, RequestWhy
from shortlist.engine.requests.missing import drop_what_apps_have
from shortlist.server.db.models import Collection, RequestCandidate, User
from shortlist.server.services.requests.title_state import (
    handled_titles,
    once_held,
    owned_titles,
    past_suggesting,
)
from shortlist.server.settings_store import SettingsStore

#: ``(media, tmdb id)``, the pair a title is stored under.
Key = tuple[str, int]


def missing_title(tmdb, key: Key, year: int | None, wanted_by: dict) -> MissingTitle | None:
    """The title as the inbox files it, or None when TMDB could not say what it is. ``year`` stands in for a
    date TMDB lacks; ``wanted_by`` is the fields that say who wants it."""
    media, tmdb_id = MediaType(key[0]), key[1]
    try:
        details = tmdb.details(tmdb_id, media)
    except Exception as e:
        logger.warning("requests: TMDB {} could not be read ({})", tmdb_id, describe_error(e))
        return None
    name = details.get("title") or details.get("name")
    if not name:
        logger.info("requests: TMDB {} has no title, left out of Requests", tmdb_id)
        return None
    date = str(details.get("release_date") or details.get("first_air_date") or "")
    return MissingTitle(
        tmdb_id=tmdb_id,
        title=name,
        media_type=media,
        year=int(date[:4]) if date[:4].isdigit() else year,
        rating=float(details.get("vote_average") or 0.0),
        vote_count=int(details.get("vote_count") or 0),
        imdb_id=details.get("imdb_id") or "",
        poster_path=details.get("poster_path") or "",
        overview=details.get("overview") or "",
        language=details.get("original_language") or "",
        **wanted_by,
    )


def why_json(w: RequestWhy) -> dict:
    """One reason as a request keeps it, with `account_id` when the reason records whose account it is.

    `row` is the name the person sees. `row_slug` is what finds the row's Radarr or Sonarr when the owner approves
    months later.
    """
    kept = {"user": w.user, "row": w.row, "seed": w.seed, "source": w.source, "row_slug": w.row_slug}
    return kept | ({"account_id": w.account_id} if w.account_id else {})


def as_missing(row: RequestCandidate) -> MissingTitle:
    """A title on file, as the checks a send goes through take it."""
    return MissingTitle(
        tmdb_id=row.tmdb_id,
        title=row.title,
        media_type=MediaType(row.media_type),
        year=row.year,
        rating=row.rating,
        vote_count=row.vote_count,
        language=row.language or "",
        demand=row.demand,
    )


def on_file(session: Session) -> dict[Key, RequestCandidate]:
    """Every title on the Requests page or in its records."""
    return {(row.media_type, row.tmdb_id): row for row in session.query(RequestCandidate)}


def put_on_file(
    session: Session, title: MissingTitle, *, status: str, rows: dict[Key, RequestCandidate]
) -> RequestCandidate | None:
    """File a title with this status, over the suggestion it was until now. None, with nothing changed, for one that
    waits, was sent or was rejected.

    Args:
        session: The caller's write transaction.
        title: The title, with who wants it and why.
        status: "pending" or "suggested".
        rows: `on_file`, read in the same transaction.
    """
    key = (title.media_type.value, title.tmdb_id)
    held = rows.get(key)
    if held is not None and held.status != "suggested":
        return None
    row = held or RequestCandidate(tmdb_id=title.tmdb_id, media_type=title.media_type.value)
    row.title, row.year, row.imdb_id = title.title, title.year, title.imdb_id
    row.poster_path, row.overview, row.language = title.poster_path, title.overview, title.language
    row.rating, row.vote_count, row.demand = title.rating, title.vote_count, title.demand
    row.tags, row.wanters = sorted(title.tags), sorted(title.wanters)
    row.why = [why_json(w) for w in title.why]
    row.status = status
    if held is None:
        session.add(row)
    return row


def _join(waiting: RequestCandidate, who: dict, wanted_by: dict) -> None:
    """Record that one more list asks for a title already waiting. A JSON column is replaced, never appended to."""

    def asker(why: dict) -> tuple[int, str | None]:
        return why.get("account_id") or 0, why.get("row_slug")  # a list for everyone names no account

    if asker(who) in map(asker, waiting.why or []):
        return
    waiting.why = [*(waiting.why or []), who]
    new = wanted_by["wanters"] - set(waiting.wanters or [])
    if new:
        waiting.wanters = sorted({*(waiting.wanters or []), *new})
        waiting.demand = (waiting.demand or 0) + len(new)
    waiting.tags = sorted({*(waiting.tags or []), *wanted_by["tags"]})


def file_waiting(state: State, *, collection_id: int, user_id: int | None, titles: list[dict]) -> int:
    """Put titles an AI agent row asked for on the Requests page, waiting for the owner. Nothing is ever sent.

    The same checks as a Watchlist title: sent, declined, owned, once held, already listed and excluded titles are
    left out. A title already waiting gains this list's person and row instead.

    Args:
        state: The app state.
        collection_id: The row that asked, named as the reason.
        user_id: The person its list was for, recorded as the one who wants it; None for a row for everyone.
        titles: Each with tmdb_id, media and year.

    Returns:
        How many were added.
    """
    cfg, tmdb = state.run_service.build_requests_context()
    if cfg is None:
        logger.info("agent row {}: requests are off, so {} titles were not filed", collection_id, len(titles))
        return 0
    asked: dict[Key, int | None] = {(str(t["media"]), int(t["tmdb_id"])): t.get("year") for t in titles}
    owned = owned_titles(state, asked)
    if owned is None:
        logger.warning("agent row {}: the libraries could not be read, so nothing was filed", collection_id)
        return 0
    with state.sessions() as session:
        row = session.get(Collection, collection_id)
        user = None if user_id is None else session.get(User, user_id)
        if row is None or (user_id is not None and user is None):
            return 0
        slug = row.slug
        why = RequestWhy(
            user.username if user else "",
            row.name,
            source="agent",
            row_slug=slug,
            account_id=user.plex_account_id if user else 0,
        )
        wanted_by = {
            "demand": 1,
            "tags": {user.slug} if user and cfg.auto_user_tag else set(),
            "wanters": {user.username} if user else set(),
            "why": [why],
        }
        skip = owned | handled_titles(session) | once_held(session, asked) | past_suggesting(session)
    found = [
        title
        for key, year in asked.items()
        if key not in skip and (title := missing_title(tmdb, key, year, wanted_by)) is not None
    ]
    wanted = drop_what_apps_have(cfg, tmdb, found) if found else []

    added = 0
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        if not SettingsStore(session, state.secrets).get("requests.enabled"):
            return 0
        # Read again: the lookups above take time, and a run may have filed or sent one meanwhile.
        held = on_file(session)
        for key in asked:
            if key in held and held[key].status == "pending":
                _join(held[key], why_json(why), wanted_by)
        for title in wanted:
            if not title.excluded and (filed := put_on_file(session, title, status="pending", rows=held)):
                filed.row_slug = slug
                added += 1
        session.commit()
    logger.info("agent row {}: added {} of {} titles to Requests", collection_id, added, len(titles))
    return added
