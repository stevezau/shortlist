"""Putting titles nobody's library holds on the Requests page, for the owner to decide."""

from __future__ import annotations

from loguru import logger
from sqlalchemy import text
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.models import MediaType, MissingTitle, RequestWhy
from shortlist.engine.requests.missing import drop_what_apps_have
from shortlist.server.db.models import Collection, RequestCandidate, User
from shortlist.server.services.requests.title_state import handled_titles, once_held, owned_titles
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


def _why(w: RequestWhy) -> dict:
    return {
        "user": w.user,
        "row": w.row,
        "seed": "",
        "source": w.source,
        "row_slug": w.row_slug,
        "account_id": w.account_id,
    }


def candidate(title: MissingTitle) -> RequestCandidate:
    return RequestCandidate(
        tmdb_id=title.tmdb_id,
        media_type=title.media_type.value,
        title=title.title,
        year=title.year,
        imdb_id=title.imdb_id,
        poster_path=title.poster_path,
        overview=title.overview,
        rating=title.rating,
        vote_count=title.vote_count,
        language=title.language,
        demand=title.demand,
        tags=sorted(title.tags),
        wanters=sorted(title.wanters),
        why=[_why(w) for w in title.why],
        status="pending",
    )


def _join(waiting: RequestCandidate, who: dict, wanted_by: dict) -> None:
    """Record that one more list asks for a title already waiting. A JSON column is replaced, never appended to."""
    asked_before = {(why.get("account_id"), why.get("row_slug")) for why in waiting.why or []}
    if (who["account_id"], who["row_slug"]) in asked_before:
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
        skip = owned | handled_titles(session) | once_held(session, asked)
        skip |= {(m, t) for m, t in session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id)}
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
        on_file = {(m, t) for m, t in session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id)}
        for waiting in session.query(RequestCandidate).filter(
            RequestCandidate.status == "pending", RequestCandidate.tmdb_id.in_([tmdb_id for _m, tmdb_id in asked])
        ):
            if (waiting.media_type, waiting.tmdb_id) in asked:
                _join(waiting, _why(why), wanted_by)
        for title in wanted:
            if title.excluded or (title.media_type.value, title.tmdb_id) in on_file:
                continue
            row = candidate(title)
            row.row_slug = slug
            session.add(row)
            added += 1
        session.commit()
    logger.info("agent row {}: added {} of {} titles to Requests", collection_id, added, len(titles))
    return added
