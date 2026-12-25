"""The Sonarr/Radarr approval inbox: list wanted-but-missing titles, send the chosen ones, reject the rest.

A request asks a download app for a file — it touches no Plex object. It is gated only on the owner
session and on requests being configured. Sending runs in a
worker thread (the Arr/TMDB clients are sync) and respects ``dry_run`` and safe mode.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, and_, func, or_, select, text, true
from sqlalchemy.orm import Session

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.models import HoldFilter, MediaType
from shortlist.engine.request_config import resolve_request_config
from shortlist.engine.request_holds import is_story_film, match_exception, match_hold
from shortlist.engine.requests import RequestBatch, request_titles_by_row
from shortlist.engine.threads import map_in_context
from shortlist.server.api.offload import MIN_SEARCH_CHARS, off_loop, tmdb_or_503
from shortlist.server.auth import BrowserOwnerDep, require_owner
from shortlist.server.db.models import Collection, RequestCandidate, User, iso_utc
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.services.context_builder import row_request_overrides
from shortlist.server.services.row_views import row_display_name

router = APIRouter(prefix="/requests", tags=["requests"], dependencies=[Depends(require_owner)])


class RequestWhyOut(PassthroughModel):
    user: str  # whose taste surfaced it
    row: str  # the row that wanted it (the name the user sees)
    seed: str  # the history title behind it ("because you watched …"); "" for seedless sources
    source: str  # the candidate source that produced it


class RequestCandidateOut(PassthroughModel):
    id: int
    tmdb_id: int
    media_type: str
    title: str
    year: int | None
    imdb_id: str = ""  # "tt…" for a direct IMDb link; "" -> the UI falls back to an IMDb search
    # TMDB poster path ("/abc.jpg"). The UI builds the image URL and its size; "" -> placeholder tile.
    poster_path: str = ""
    # TMDB's synopsis, so an unfamiliar title can be judged in the inbox; "" -> no paragraph is drawn.
    overview: str = ""
    rating: float
    vote_count: int
    # TMDB's `original_language` (ISO 639-1, lowercase). "" -> unknown, and the inbox draws no chip:
    # a title queued before 0085, or one only a non-TMDB source ever surfaced.
    language: str = ""
    demand: int
    tags: list[str]
    wanters: list[str]
    why: list[RequestWhyOut]  # per (person, row) provenance — which row, and why it got here
    status: str
    detail: str
    excluded: bool = False  # on a Sonarr/Radarr exclusion list — the inbox warns approving is a no-op
    arr_slug: str | None = None  # the arr titleSlug -> the sent log deep-links straight to its page
    updated_at: str | None  # when this row last changed state (the "sent at" for a sent item)
    # Live Arr download status is fetched separately via GET /requests/status (one round-trip for the
    # whole inbox) and merged in the UI — it is NOT carried on the list payload, which would force an
    # Arr call per row on every list fetch.
    # Which row claimed it — what decides the Sonarr/Radarr target an approval will use.
    # Null for anything queued before per-row settings, which falls back to the global config.
    row_slug: str | None = None


class RequestAction(StrictRequestModel):
    #: Bounded because every handler feeds this straight into `.in_()`. SQLite's compiled parameter
    #: ceiling (SQLITE_MAX_VARIABLE_NUMBER, 999 on older builds) turns an over-long list into an
    #: OperationalError — a 500 with a SQL string in it — rather than a refusal the caller can read.
    ids: list[int] = Field(max_length=1000)
    dry_run: bool = False


InboxStatus = Literal["pending", "sent", "rejected"]
InboxSort = Literal["recent", "rating", "demand"]

# Largest page the inbox list returns.
MAX_PAGE = 200
DEFAULT_PAGE = 100
MAX_INBOX_SEARCH = 200


@dataclass
class InboxFilters:
    """What the owner has narrowed the inbox to. Shared by the paged list and the id list so "select every
    title" acts on exactly the titles the list shows."""

    status: InboxStatus
    sort: InboxSort
    wanted_by: set[str]
    media_type: str | None
    min_rating: float
    min_votes: int
    language: str | None  # None = any; "" = the titles with no language recorded
    q: str


def inbox_filters(
    status: Annotated[InboxStatus, Query(description="Which tab: waiting, sent or rejected.")] = "pending",
    sort: Annotated[InboxSort, Query(description="Newest change, best rated, or most wanted first.")] = "recent",
    wanted_by: Annotated[
        list[str] | None,
        Query(description="Only titles at least one of these people wanted (the `wanters` usernames)."),
    ] = None,
    media_type: Annotated[Literal["movie", "show"] | None, Query(description="Omitted means both.")] = None,
    min_rating: Annotated[float, Query(ge=0, description="Hide titles rated below this.")] = 0,
    min_votes: Annotated[int, Query(ge=0, description="Hide titles with fewer votes than this.")] = 0,
    language: Annotated[
        str | None,
        Query(
            max_length=16,
            description="Original language (ISO 639-1). Empty means no language recorded. Omitted means any.",
        ),
    ] = None,
    q: Annotated[
        str,
        Query(
            max_length=MAX_INBOX_SEARCH,
            description="Free text, matched against the title and the names of the people who wanted it.",
        ),
    ] = "",
) -> InboxFilters:
    return InboxFilters(
        status=status,
        sort=sort,
        wanted_by={name for name in (wanted_by or []) if name},
        media_type=media_type,
        min_rating=min_rating,
        min_votes=min_votes,
        language=language,
        q=q.strip().lower(),
    )


class LanguageFacet(PassthroughModel):
    code: str  # "" = no language recorded
    count: int


class PersonFacet(PassthroughModel):
    username: str
    count: int


class StatusCounts(PassthroughModel):
    pending: int = 0
    sent: int = 0
    rejected: int = 0


class MediaCounts(PassthroughModel):
    movie: int = 0
    show: int = 0


class RequestPageOut(PassthroughModel):
    items: list[RequestCandidateOut]
    total: int  # titles matching every filter, across all pages
    counts: StatusCounts  # per tab, with every filter except `status`
    languages: list[LanguageFacet]  # on this tab, with every filter except `language`
    people: list[PersonFacet]  # on this tab, with every filter except `wanted_by`
    media: MediaCounts  # on this tab, with every filter except `media_type`


def _like_pattern(needle: str) -> str:
    """`needle` as a contains-pattern for `LIKE ... ESCAPE '\\'`, so a typed `%` or `_` matches itself."""
    escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _wanter_entries(wanters: ColumnElement):
    """One row per entry of a `wanters` list, the entry in column `value`."""
    return func.json_each(wanters).table_valued("value")


def _wanters_exist(condition: Callable[[ColumnElement], ColumnElement]) -> ColumnElement:
    """True when some entry of the row's `wanters` list satisfies `condition` (called on the entry)."""
    entries = _wanter_entries(RequestCandidate.wanters)
    return select(1).select_from(entries).where(condition(entries.c.value)).correlate(RequestCandidate).exists()


def _inbox_conditions(session: Session, f: InboxFilters) -> dict[str, ColumnElement]:
    """One condition per filter, by name, so a facet can leave out its own."""
    conditions: dict[str, ColumnElement] = {
        "hidden": ~RequestCandidate.hidden,
        "status": RequestCandidate.status == f.status,
        "thresholds": and_(RequestCandidate.rating >= f.min_rating, RequestCandidate.vote_count >= f.min_votes),
    }
    if f.media_type:
        conditions["media_type"] = RequestCandidate.media_type == f.media_type
    if f.language is not None:
        conditions["language"] = func.coalesce(RequestCandidate.language, "") == f.language
    if f.wanted_by:
        conditions["wanted_by"] = _wanters_exist(lambda value: value.in_(f.wanted_by))
    if f.q:
        pattern = _like_pattern(f.q)
        by_display_name = [u.username for u in session.query(User).all() if f.q in (u.display_name or "").lower()]
        conditions["q"] = or_(
            func.py_lower(RequestCandidate.title).like(pattern, escape="\\"),
            _wanters_exist(
                lambda value: or_(func.py_lower(value).like(pattern, escape="\\"), value.in_(by_display_name))
            ),
        )
    return conditions


def _matching(conditions: dict[str, ColumnElement], *leave_out: str) -> ColumnElement:
    return and_(*(c for name, c in conditions.items() if name not in leave_out))


def _ordering(sort: InboxSort) -> list[ColumnElement]:
    """Every order ends in `id`, so offset paging never repeats or skips a row that ties on the rest."""
    c = RequestCandidate
    if sort == "rating":
        return [c.rating.desc(), c.demand.desc(), c.id.desc()]
    if sort == "demand":
        return [c.demand.desc(), c.rating.desc(), c.id.desc()]
    return [c.updated_at.desc(), c.id.desc()]


def _begin_read(session: Session) -> None:
    """Open a read transaction, so every query this request makes sees one snapshot. Python's sqlite3 opens none
    for a plain SELECT, so without it a write between the page and its counts would make them disagree. The
    session's close ends it; nothing is written.
    """
    session.execute(text("BEGIN"))


def _filtered_ordered(f: InboxFilters, conditions: dict[str, ColumnElement], *columns: ColumnElement):
    """`select(*columns)` over the titles every filter keeps, in list order: the one place both live."""
    return select(*columns).where(_matching(conditions)).order_by(*_ordering(f.sort))


def _matching_ids(session: Session, f: InboxFilters) -> list[int]:
    conditions = _inbox_conditions(session, f)
    return list(session.scalars(_filtered_ordered(f, conditions, RequestCandidate.id)))


def _facet_counts(session: Session, conditions: dict[str, ColumnElement], column: ColumnElement, leave_out: str):
    """`(value, rows)` for each value of `column`, over the rows every filter but `leave_out` keeps."""
    query = select(column, func.count()).where(_matching(conditions, leave_out)).group_by(column)
    return session.execute(query).all()


def _candidate_out(r: RequestCandidate, row_names: dict[str, str]) -> RequestCandidateOut:
    """``row_names`` is what each row is called now, by slug. The stored name is the fallback for a row that has
    since been deleted, or a title queued before its row's slug was stored."""
    return RequestCandidateOut(
        id=r.id,
        tmdb_id=r.tmdb_id,
        media_type=r.media_type,
        title=r.title,
        year=r.year,
        imdb_id=r.imdb_id or "",
        poster_path=r.poster_path or "",
        overview=r.overview or "",
        rating=r.rating,
        vote_count=r.vote_count,
        language=r.language or "",
        demand=r.demand,
        tags=list(r.tags or []),
        wanters=list(r.wanters or []),
        why=[RequestWhyOut(**{**w, "row": row_names.get(w.get("row_slug", ""), w["row"])}) for w in (r.why or [])],
        status=r.status,
        detail=r.detail,
        excluded=bool(r.excluded),
        arr_slug=r.arr_slug,
        row_slug=r.row_slug,
        updated_at=iso_utc(r.updated_at),
    )


@router.get("", response_model=RequestPageOut)
def list_requests(
    request: Request,
    filters: Annotated[InboxFilters, Depends(inbox_filters)],
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = DEFAULT_PAGE,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RequestPageOut:
    """One tab of the inbox, one page at a time. Rows the owner cleared from the Sent log are excluded.

    `status` picks the tab (default `pending`) and `sort` the order. Every filter applies before paging, so
    `total` and the page describe the same titles. An `offset` past the end returns no items and the true
    `total`. `wanted_by` is repeated (`?wanted_by=sarah&wanted_by=mike`), names people by Plex username, and
    keeps a title if any of them wanted it. `language` set to an empty value means titles with no language
    recorded.

    `counts`, `languages`, `people` and `media` are for the filter controls. Each is counted with every
    filter applied except its own, so choosing one value still shows the others.
    """
    c = RequestCandidate
    with request.app.state.sessions() as session:
        _begin_read(session)
        conditions = _inbox_conditions(session, filters)
        page = session.scalars(_filtered_ordered(filters, conditions, c).limit(limit).offset(offset)).all()
        total = session.scalar(select(func.count()).where(_matching(conditions)))
        by_status = dict(_facet_counts(session, conditions, c.status, "status"))
        languages = _facet_counts(session, conditions, func.coalesce(c.language, ""), "language")
        by_media = dict(_facet_counts(session, conditions, c.media_type, "media_type"))
        entries = _wanter_entries(c.wanters)
        people = session.execute(
            select(entries.c.value, func.count(c.id.distinct()))
            .select_from(c)
            .join(entries, true())
            .where(_matching(conditions, "wanted_by"))
            .group_by(entries.c.value)
        ).all()
        row_names = {row.slug: row_display_name(session, row) for row in session.scalars(select(Collection))}
    return RequestPageOut(
        items=[_candidate_out(r, row_names) for r in page],
        total=total or 0,
        counts=StatusCounts(
            pending=by_status.get("pending", 0), sent=by_status.get("sent", 0), rejected=by_status.get("rejected", 0)
        ),
        languages=[LanguageFacet(code=code, count=n) for code, n in sorted(languages)],
        people=[PersonFacet(username=u, count=n) for u, n in sorted(people, key=lambda kv: (-kv[1], kv[0]))],
        media=MediaCounts(movie=by_media.get("movie", 0), show=by_media.get("show", 0)),
    )


@router.get("/ids", response_model=list[int])
def list_request_ids(request: Request, filters: Annotated[InboxFilters, Depends(inbox_filters)]) -> list[int]:
    """The ids of every title the same filters match, in list order and with no page limit. It lets the
    inbox act on a whole filtered tab, not just the page on screen.
    """
    with request.app.state.sessions() as session:
        _begin_read(session)
        return _matching_ids(session, filters)


class RejectedOut(PassthroughModel):
    """How many rows the action changed, which can be fewer than the ids sent. Each inbox action skips statuses
    it does not own.
    """

    # extra="allow" is on every response model in this file: a strict model drops any key it does not declare, so
    # a missed field would vanish from the payload instead of failing loudly.

    rejected: int


def _change_inbox(
    body: RequestAction,
    request: Request,
    auth: dict,
    action: str,
    changeable: ColumnElement,
    change: Callable[[Session, RequestCandidate], None],
) -> int:
    """Apply one inbox action to the ids `changeable` allows, and return how many that is. A dry run counts them
    and changes nothing."""
    with request.app.state.sessions() as session:
        rows = session.query(RequestCandidate).filter(RequestCandidate.id.in_(body.ids), changeable).all()
        changed_ids = [row.id for row in rows]  # read before the change: a deleted row is not read again
        if not body.dry_run:
            for row in rows:
                change(session, row)
        add_audit(
            session,
            f"requests.{action}",
            "info",
            ids=changed_ids,
            count=len(changed_ids),
            dry_run=body.dry_run,
            actor=actor_of(auth, request),
        )
        session.commit()
    return len(changed_ids)


def _set_status(status: InboxStatus) -> Callable[[Session, RequestCandidate], None]:
    def change(_session: Session, row: RequestCandidate) -> None:
        row.status = status

    return change


def _hide(_session: Session, row: RequestCandidate) -> None:
    row.hidden = True


@router.post("/reject", response_model=RejectedOut)
def reject_requests(body: RequestAction, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Permanently dismiss the given waiting titles. Sent and already rejected ids are skipped, and the count
    covers only the titles changed.

    A rejected title stays on file, leaves the pending list, and later runs do not queue it again. Use
    `/delete` to remove a title without blocking it, or to lift a rejection so a later run can surface it
    again.
    """
    count = _change_inbox(body, request, auth, "reject", RequestCandidate.status == "pending", _set_status("rejected"))
    return {"rejected": count}


class RestoredOut(PassthroughModel):
    restored: int


@router.post("/restore", response_model=RestoredOut)
def restore_requests(body: RequestAction, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Move rejected titles back to the pending queue (Waiting) so they can be sent again.

    Only rejected rows are restored. The row keeps its recorded demand, wanters, reason and tags.
    """
    count = _change_inbox(body, request, auth, "restore", RequestCandidate.status == "rejected", _set_status("pending"))
    return {"restored": count}


class DeletedOut(PassthroughModel):
    deleted: int


@router.post("/delete", response_model=DeletedOut)
def delete_requests(body: RequestAction, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Remove the given titles from the inbox entirely.

    Unlike `/reject`, the title can return to the pending queue if a later run picks it again. Use it to
    clear a title without blocking it, or to lift a rejection.

    Sent rows are never deleted: a sent id in the request is skipped. The sent record stops a title that is
    still downloading from being requested again.
    """
    count = _change_inbox(body, request, auth, "delete", RequestCandidate.status != "sent", Session.delete)
    return {"deleted": count}


class ClearedOut(PassthroughModel):
    cleared: int


@router.post("/clear", response_model=ClearedOut)
def clear_requests(body: RequestAction, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Hide the given sent titles from the send log.

    The row stays sent, so the title is still not requested again, but it no longer shows in the inbox. Only
    sent rows are cleared. Pending and rejected ids are ignored.
    """
    uncleared = and_(RequestCandidate.status == "sent", ~RequestCandidate.hidden)
    return {"cleared": _change_inbox(body, request, auth, "clear", uncleared, _hide)}


#: Whether an Arr answered this fetch. "off" means it isn't configured at all — a distinct thing
#: from a configured app that could not be reached, and the UI has to say which.
ArrReach = Literal["ok", "unreachable", "off"]


class ArrStatusOut(PassthroughModel):
    """Per-row download status, plus whether each app answered.

    `reach` says whether Radarr and Sonarr could be read, so an unreachable app can be told apart from an
    app that tracks none of the titles.
    """

    # A failed Arr lookup is swallowed on purpose so one app being down does not blank the other. Without `reach`,
    # an unreachable Radarr gave an all-null map, identical to a healthy Radarr tracking nothing.

    statuses: dict[int, str | None]
    radarr: ArrReach
    sonarr: ArrReach
    # "off" whenever requests route to Radarr/Sonarr, and vice versa — the two targets are
    # exclusive, so at most one of these three is ever anything but "off".
    overseerr: ArrReach = "off"


@router.get("/status", response_model=ArrStatusOut)
async def get_arr_status(request: Request) -> dict:
    """Download status from Sonarr and Radarr for every request row, keyed by request id, plus whether each app
    answered.

    Covers waiting rows as well as sent ones. A waiting title is normally absent from both apps, so a status
    there means it was added by hand. Rejected rows are skipped. A title neither app tracks is null.
    """
    # Whole-library maps, not per-title lookups, so the cost is a handful of calls however long the inbox is. Runs
    # in an executor because the Arr clients are sync.
    state = request.app.state
    svc = state.run_service

    def _fetch_statuses() -> dict:
        cfg, tmdb = svc.build_requests_context()
        if cfg is None:
            return {"statuses": {}, "radarr": "off", "sonarr": "off"}

        with state.sessions() as session:
            rows = session.query(RequestCandidate).filter(RequestCandidate.status.in_(("pending", "sent"))).all()

        if cfg.overseerr:
            # One walk of Overseerr's media table answers every row at once, movies and shows alike,
            # because it keys both by TMDB id — so none of the Sonarr v3 TVDB fallback below applies.
            from shortlist.engine.clients.seerr import SeerrClient

            try:
                state_by_key = SeerrClient(cfg.overseerr).media_state()
                reach: ArrReach = "ok"
            except Exception as e:
                state_by_key, reach = {}, "unreachable"
                logger.warning("request status: Overseerr lookup failed ({})", e)
            return {
                "statuses": {r.id: state_by_key.get((r.media_type, r.tmdb_id)) for r in rows},
                "radarr": "off",
                "sonarr": "off",
                "overseerr": reach,
            }

        # One fetch per app up front. A failure here is not fatal: the inbox simply shows no status
        # rather than erroring, which is what it did before this endpoint existed — but it is now
        # REPORTED, so "no badges" can be told apart from "nothing to badge".
        from shortlist.engine.clients.arr import RadarrClient, SonarrClient

        movies: dict[int, str] = {}
        shows_by_tvdb: dict[int, str] = {}
        shows_by_tmdb: dict[int, str] = {}
        radarr_reach: ArrReach = "off"
        sonarr_reach: ArrReach = "off"

        # Each read is a whole-library dump that takes seconds, and the two apps are independent
        # servers, so both start now: the wait is the slower read, not the sum. Results are applied
        # in the old order (Radarr, then Sonarr), and a failure is caught inside its own thread.
        def _guarded(read):
            try:
                return read(), None
            except Exception as e:
                return None, e

        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="requests-status") as pool:
            radarr_read = (
                pool.submit(_guarded, lambda: RadarrClient(cfg.radarr).status_by_tmdb()) if cfg.radarr else None
            )
            sonarr_read = (
                pool.submit(_guarded, lambda: SonarrClient(cfg.sonarr).status_by_ids()) if cfg.sonarr else None
            )
            if radarr_read:
                radarr_reach = "ok"
                result, error = radarr_read.result()
                if error is not None:
                    radarr_reach = "unreachable"
                    logger.warning("request status: Radarr lookup failed ({})", error)
                else:
                    movies = result
            if sonarr_read:
                sonarr_reach = "ok"
                result, error = sonarr_read.result()
                if error is not None:
                    sonarr_reach = "unreachable"
                    logger.warning("request status: Sonarr lookup failed ({})", error)
                else:
                    shows_by_tvdb, shows_by_tmdb = result

        statuses: dict[int, str | None] = {}
        for row in rows:
            if row.media_type == "movie":
                statuses[row.id] = movies.get(row.tmdb_id)
                continue
            # Sonarr v4 carries tmdbId on every series, so the map answers directly. On v3 it doesn't,
            # and only then is a per-title TMDB→TVDB lookup worth paying for (cached in the client).
            status = shows_by_tmdb.get(row.tmdb_id)
            if status is None and shows_by_tvdb and not shows_by_tmdb:
                try:
                    tvdb_id = tmdb.external_ids(row.tmdb_id, MediaType.SHOW).get("tvdb_id")
                # Deliberately NOT a bare `except Exception`: a wrong enum name here would raise AttributeError,
                # be swallowed to a debug line, and the fallback would silently no-op for ever on Sonarr
                # v3, leaving every show with a blank status. Only
                # a transport failure or the TMDB client's own HTTP error is tolerable here; anything
                # else is a bug and must be loud.
                except (httpx.HTTPError, RuntimeError) as e:
                    logger.debug("request status: tvdb lookup for {!r} failed ({})", row.title, e)
                    tvdb_id = None
                status = shows_by_tvdb.get(tvdb_id) if tvdb_id else None
            statuses[row.id] = status

        return {"statuses": statuses, "radarr": radarr_reach, "sonarr": sonarr_reach}

    return await asyncio.get_running_loop().run_in_executor(None, _fetch_statuses)


#: "off" = no URL + key for it; "unreachable" = configured, but the read failed; else "connected".
RowSourceState = Literal["connected", "unreachable", "off"]


class RowSourceServerOut(PassthroughModel):
    """One Radarr/Sonarr server Overseerr sends to, and whether it stamps the requester's tag."""

    kind: str  # "radarr" | "sonarr"
    name: str
    is4k: bool
    tag_requests: bool


class TagMatchOut(PassthroughModel):
    """How one requester tag on Radarr or Sonarr resolved, shown as the preview under "Use my own tags"."""

    label: str
    source: Literal["overseerr", "pattern", "override"]
    user_id: int | None  # the DB user it names; None when it names nobody on the roster
    display_name: str  # "" when it names nobody
    titles: int  # items carrying the tag, matched or not
    ambiguous: bool  # more than one person renders to this tag, so it credits nobody


class PersonReadyOut(PassthroughModel):
    user_id: int
    display_name: str
    linked: bool  # an Overseerr account carries this person's Plex id
    ready: int  # titles they asked for that are on disk, any library


class RowSourcesOut(PassthroughModel):
    """The requests-row setup check: can the row know who asked for what, and for whom?"""

    overseerr: RowSourceState
    radarr: RowSourceState
    sonarr: RowSourceState
    complete: bool  # every configured source was read in full
    problems: list[str]
    seerr_requests: int
    seerr_requesters: int
    seerr_linked: int  # requesters whose account maps to someone on the roster
    servers: list[RowSourceServerOut]
    tagged_movies: int  # movies credited to a person by a Radarr tag alone
    tagged_shows: int
    people: list[PersonReadyOut]
    tags: list[TagMatchOut]


#: The inbox's titles a hold preview reads, most-wanted first. Each costs up to two TMDB reads the first
#: time (cached after), so an inbox of thousands must not turn one chip click into a minute of calls.
HOLD_PREVIEW_LIMIT = 100
_HOLD_PREVIEW_WORKERS = 8
#: No company name is longer, and the text goes to TMDB as typed.
_MAX_COMPANY_SEARCH = 100


class HoldPreviewIn(StrictRequestModel):
    """One media type's genres, tags and exceptions the owner is considering, before they are saved."""

    # Defaults to movies: the preview, like the picks, was movies-only before shows had their own.
    media_type: Literal["movie", "show"] = "movie"
    genres: list[int] = Field(default_factory=list, max_length=30)
    tags: list[int] = Field(default_factory=list, max_length=60)
    except_companies: list[int] = Field(default_factory=list, max_length=60)
    except_min_rating: float | None = Field(default=None, ge=0.0, le=10.0)


class CompanyRefOut(PassthroughModel):
    id: int
    name: str


class HeldTitleOut(PassthroughModel):
    tmdb_id: int
    title: str
    year: int | None
    reason: str  # "genre Music" | "tag “concert film”"
    story: bool  # a story film the picks catch — a sign a pick is broader than meant (always false for a show)
    # The title's TMDB production companies, so the settings page can offer "let this studio through" from
    # the title the owner is looking at. TMDB's company search ranks the studios people mean too low to
    # find (Walt Disney Animation Studios is not in the first ten for "disney"), and the id read off the
    # title itself is the one the run will match.
    companies: list[CompanyRefOut] = Field(default_factory=list)


class ExceptedTitleOut(PassthroughModel):
    tmdb_id: int
    title: str
    year: int | None
    reason: str  # what matched, as for a held title
    exception: str  # what lets it go anyway: "studio A24" | "rated 8.7"


class HoldPreviewOut(PassthroughModel):
    checked: int  # pending titles of the asked kind read (at most HOLD_PREVIEW_LIMIT)
    waiting: int  # all pending titles of the asked kind; more than `checked` when the inbox is longer than the limit
    held: list[HeldTitleOut]
    unread: int  # pending titles TMDB couldn't answer for; a run would hold them too
    # Titles the picks match that an exception sends anyway. Empty for a caller that sends no exceptions.
    excepted: list[ExceptedTitleOut] = Field(default_factory=list)


@router.post("/hold-preview", response_model=HoldPreviewOut)
async def hold_preview(body: HoldPreviewIn, request: Request) -> dict:
    """Which waiting titles these picks would hold. Judged as a run judges them: the same genre and tag match,
    then the same exceptions, with the rating the inbox recorded. Reads TMDB through the shared cache. Nothing
    is saved.
    """
    media_type = MediaType(body.media_type)
    with request.app.state.sessions() as session:
        waiting_filter = (
            ~RequestCandidate.hidden,
            RequestCandidate.status == "pending",
            RequestCandidate.media_type == media_type.value,
        )
        waiting = session.query(func.count(RequestCandidate.id)).filter(*waiting_filter).scalar() or 0
        rows = (
            session.query(
                RequestCandidate.tmdb_id, RequestCandidate.title, RequestCandidate.year, RequestCandidate.rating
            )
            .filter(*waiting_filter)
            .order_by(RequestCandidate.demand.desc(), RequestCandidate.rating.desc(), RequestCandidate.id)
            .limit(HOLD_PREVIEW_LIMIT)
            .all()
        )
    holds = HoldFilter(
        genres=frozenset(body.genres),
        tags=frozenset(body.tags),
        except_companies=frozenset(body.except_companies),
        except_min_rating=body.except_min_rating,
    )
    if not holds.picked:
        return {"checked": len(rows), "waiting": waiting, "held": [], "unread": 0, "excepted": []}
    tmdb = tmdb_or_503(request.app.state)

    def judge(row) -> tuple[str, bool, str, list[dict]] | None:
        """``(reason, story, exception, companies)`` — ``("", False, "", [])`` for an allowed title, None if
        TMDB can't say.

        A failed exception read leaves the title held, as a run would hold it. The story flag and the
        companies come from the one cached detail payload the genre and studio checks read.
        """
        try:
            reason = match_hold(tmdb, row.tmdb_id, media_type, genres=holds.genres, tags=holds.tags)
            if not reason:
                return "", False, "", []
            details = tmdb.details(row.tmdb_id, media_type)
            story = media_type is MediaType.MOVIE and is_story_film(
                g["id"] for g in details.get("genres") or [] if "id" in g
            )
        except Exception as e:
            logger.debug("hold preview: TMDB read for {} failed ({})", row.tmdb_id, type(e).__name__)
            return None
        try:
            exception = match_exception(tmdb, row.tmdb_id, media_type, float(row.rating or 0.0), holds)
        except Exception as e:
            logger.debug("hold preview: TMDB studio read for {} failed ({})", row.tmdb_id, type(e).__name__)
            exception = ""
        companies = [
            {"id": c["id"], "name": str(c.get("name") or c["id"])}
            for c in details.get("production_companies") or []
            if isinstance(c, dict) and isinstance(c.get("id"), int)
        ]
        return reason, story, exception, companies

    def judge_all() -> list[tuple[str, bool, str, list[dict]] | None]:
        with ThreadPoolExecutor(max_workers=_HOLD_PREVIEW_WORKERS, thread_name_prefix="hold-preview") as pool:
            return map_in_context(pool, judge, rows)

    verdicts = await asyncio.to_thread(judge_all)
    held, excepted = [], []
    for r, v in zip(rows, verdicts, strict=True):
        if v is None or not v[0]:
            continue
        title = {"tmdb_id": r.tmdb_id, "title": r.title, "year": r.year, "reason": v[0]}
        if v[2]:
            excepted.append({**title, "exception": v[2]})
        else:
            held.append({**title, "story": v[1], "companies": v[3]})
    return {
        "checked": len(rows),
        "waiting": waiting,
        "held": held,
        "unread": sum(v is None for v in verdicts),
        "excepted": excepted,
    }


class CompanyOut(PassthroughModel):
    id: int
    name: str
    country: str  # ISO 3166-1 code, "" when TMDB has none — how two companies of one name are told apart
    logo_path: str = ""  # TMDB's logo path ("/abc.png"), "" when it has none; the real studios mostly do


@router.get("/tmdb-companies", response_model=list[CompanyOut])
async def tmdb_companies(
    request: Request,
    q: Annotated[str, Query(max_length=_MAX_COMPANY_SEARCH)] = "",
) -> list[dict]:
    """TMDB production companies whose name matches ``q``, best first, for the holds' "From a studio" exception.

    Re-ranked from TMDB's first two pages (`TmdbClient.search_companies`): its own order buries the studios
    an owner means under regional offices and archives of the same name.
    """
    query = q.strip()
    if len(query) < MIN_SEARCH_CHARS:
        return []
    tmdb = tmdb_or_503(request.app.state)
    return await off_loop(lambda: tmdb.search_companies(query), "TMDB company search")


@router.get("/row-sources", response_model=RowSourcesOut)
async def get_row_sources(
    request: Request,
    pattern: Annotated[
        # 128 is the stored column's length: a longer pattern could never be saved, so it is not previewed.
        str, Query(max_length=128, description="An own-tag pattern to preview, e.g. req-{username}")
    ] = "",
    row_id: Annotated[
        int | None,
        Query(
            description="The requests row being edited. Its pattern is the typed one, and every other enabled "
            "requests row's pattern joins it, because a run judges a tag against all of them. Omitted, "
            "every enabled requests row's saved pattern joins the typed one."
        ),
    ] = None,
) -> dict:
    """Read every request source once and report whether a "Your requests" row can be built from it.

    Read-only: nothing is written to Overseerr, Sonarr, Radarr or Plex. A source that is down is reported as
    unreachable with the reason in `problems`, not as a 500.
    """
    svc = request.app.state.run_service

    def _check() -> dict:
        from shortlist.engine.requests_row import RequestLedger, collect_requests

        sources, profiles, db_ids = svc.build_request_sources_only()
        patterns = {pattern} if pattern else set()
        with request.app.state.sessions() as session:
            saved = session.query(Collection.requests_tag_pattern).filter(Collection.requests_row, Collection.enabled)
            # Without a row_id nothing is being edited, so every enabled row's pattern counts, as in a run.
            others = saved if row_id is None else saved.filter(Collection.id != row_id)
            patterns |= {p.strip() for (p,) in others if p and p.strip()}
        if sources is None:
            ledger = RequestLedger(titles=[], complete=True)
        else:
            try:
                ledger = collect_requests(sources, profiles, patterns=frozenset(patterns))
            except Exception as e:
                # collect_requests swallows per-source failures itself; this is for anything that
                # goes wrong before a read starts (a client refusing its URL, say).
                logger.warning("requests row check: sources could not be read ({})", redact(str(e)))
                ledger = RequestLedger(
                    titles=[], complete=False, problems=[f"Request sources could not be read: {redact(str(e))}"]
                )
                ledger.unreadable = {
                    app
                    for app, target in (
                        ("Overseerr", sources.overseerr),
                        ("Radarr", sources.radarr),
                        ("Sonarr", sources.sonarr),
                    )
                    if target
                }

        def state(target: object, app: str) -> RowSourceState:
            # Tracks the READ, not the wording of `problems`: advice ("requester tags were found ...
            # but Overseerr isn't connected") and degradations (media dates) name an app without
            # that app being down.
            if target is None:
                return "off"
            return "unreachable" if app in ledger.unreadable else "connected"

        by_plex = {p.plex_account_id: p for p in profiles}
        tagged = [t for t in ledger.titles if "tag" in t.found_in]
        return {
            "overseerr": state(sources and sources.overseerr, "Overseerr"),
            "radarr": state(sources and sources.radarr, "Radarr"),
            "sonarr": state(sources and sources.sonarr, "Sonarr"),
            "complete": ledger.complete,
            "problems": ledger.problems,
            "seerr_requests": ledger.seerr_requests,
            "seerr_requesters": ledger.seerr_requesters,
            "seerr_linked": ledger.seerr_linked,
            "servers": ledger.seerr_servers,
            "tagged_movies": sum(1 for t in tagged if t.media_type is MediaType.MOVIE),
            "tagged_shows": sum(1 for t in tagged if t.media_type is MediaType.SHOW),
            "people": [
                {
                    "user_id": db_ids[p.plex_account_id],
                    "display_name": p.display_name,
                    "linked": p.plex_account_id in ledger.seerr_plex_ids,
                    "ready": sum(1 for t in ledger.for_person(p.plex_account_id) if t.on_disk),
                }
                for p in profiles
            ],
            "tags": [
                {
                    "label": m.label,
                    "source": m.source,
                    "user_id": db_ids.get(m.plex_account_id) if m.plex_account_id is not None else None,
                    "display_name": by_plex[m.plex_account_id].display_name if m.plex_account_id in by_plex else "",
                    "titles": m.titles,
                    "ambiguous": m.ambiguous,
                }
                for m in ledger.tag_matches
            ],
        }

    return await asyncio.get_running_loop().run_in_executor(None, _check)


class SendOutcomeOut(PassthroughModel):
    """What Sonarr or Radarr said about one title. `status` is `requested`, `would_request` on a dry run, or a
    skip or error reason the owner can act on.
    """

    id: int
    title: str
    status: str
    detail: str


_CLAIMED_DETAIL = {
    "outcome_unknown": (
        "A previous send of this title needs checking. Check the app you sent it to, "
        "then use Allow retry under \u201cSends we couldn\u2019t confirm\u201d."
    ),
    "succeeded": "This title was already sent.",
    "reserved": "A send of this title is still running.",
    "external_started": "A send of this title is still running.",
}


def _settle_unfinished_claims(session: Session, claim_ids: list[int]) -> None:
    """Close the claims a send reserved and did not finish, so they stop blocking their titles.

    A claim never started was not sent. One that started may have been, so only the owner can clear it.
    """
    from shortlist.server.assistant.operation_models import AssistantRequestDispatch

    unfinished = session.query(AssistantRequestDispatch).filter(
        AssistantRequestDispatch.id.in_(claim_ids),
        AssistantRequestDispatch.status.in_(("reserved", "external_started")),
    )
    for claim in unfinished:
        claim.status = "outcome_unknown" if claim.status == "external_started" else "refused"
        claim.finished_at = datetime.now(UTC)
        claim.result = {"detail": "The send stopped before a final outcome was recorded."}


class SendOut(PassthroughModel):
    sent: int  # counts "would_request" too on a requested dry run; 0 when safe mode forced the preview
    dry_run: bool
    outcomes: list[SendOutcomeOut]


@router.post("/send", response_model=SendOut)
async def send_requests(body: RequestAction, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Ask Sonarr or Radarr for the chosen pending titles.

    A dry run previews the outcomes without asking and leaves every row pending. A real send marks a row
    sent only when the app accepted it. Known skips leave the row available to try again. Uncertain outcomes
    keep a claim on the row until the owner checks the destination and releases it.

    Safe mode (``SHORTLIST_DRY_RUN``) makes every send a dry run, and ``sent`` is then 0.
    """
    state = request.app.state
    svc = state.run_service
    actor = actor_of(auth, request)
    safe_mode = force_dry_run()
    dry_run = safe_mode or body.dry_run

    def _send() -> dict:
        cfg, tmdb = svc.build_requests_context()
        if cfg is None:
            # Names no app: `cfg` is None precisely because requests are off, so which route the
            # owner would have used is not knowable here — and guessing named the wrong one half
            # the time.
            raise HTTPException(status_code=409, detail="Turn on requests in Settings first.")
        from types import SimpleNamespace

        from shortlist.server.services.request_actions import (
            finish_request_dispatch,
            missing_title,
            request_entry_claim_statuses,
            request_send_entry,
            reserve_request_dispatches,
            start_manual_request_dispatch,
        )

        with state.sessions() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            rows = (
                session.query(RequestCandidate)
                .filter(RequestCandidate.id.in_(body.ids), RequestCandidate.status == "pending")
                .all()
            )
            entries = [request_send_entry(session, row, cfg) for row in rows]
            # One claimed title must not stall the batch: report it and send the rest.
            claimed = {
                entry["candidate_id"]: status for entry, status in request_entry_claim_statuses(session, entries)
            }
            skipped = [
                {
                    "id": entry["candidate_id"],
                    "title": entry["title"]["title"],
                    "status": "skipped_claimed",
                    "detail": _CLAIMED_DETAIL[claimed[entry["candidate_id"]]],
                }
                for entry in entries
                if entry["candidate_id"] in claimed
            ]
            rows = [row for row in rows if row.id not in claimed]
            entries = [entry for entry in entries if entry["candidate_id"] not in claimed]
            overrides = {
                c.slug: row_request_overrides(c) for c in session.query(Collection).all() if c.build != "shared"
            }
            cfg_by_row = {"": cfg} | {slug: resolve_request_config(cfg, ov) for slug, ov in overrides.items()}
            claims = []
            if not dry_run:
                try:
                    claims = reserve_request_dispatches(session, rows, entries, origin="manual")
                except ValueError as error:
                    raise HTTPException(status_code=409, detail=str(error)) from None
            dispatch_ids = {claim.candidate_id: claim.id for claim in claims}
            session.commit()

        # Individual durable checkpoints share one invocation-local client cache and server clock.
        # No database transaction remains open during metadata reads or acquisition calls.
        batch = RequestBatch()
        outcomes = list(skipped)
        try:
            for entry in entries:
                title = {"id": entry["candidate_id"], "title": entry["title"]["title"]}
                dispatch_id = dispatch_ids.get(entry["candidate_id"])
                if dispatch_id is not None:
                    with state.sessions() as session:
                        session.execute(text("BEGIN IMMEDIATE"))
                        current = start_manual_request_dispatch(session, dispatch_id)
                        session.commit()
                    if current is None:
                        detail = "The selected candidate is no longer pending."
                        outcomes.append({**title, "status": "skipped_changed", "detail": detail})
                        continue
                slug = entry["row_slug"] if entry["row_slug"] in cfg_by_row else ""
                try:
                    report = request_titles_by_row(
                        cfg_by_row,
                        tmdb,
                        [(slug, missing_title(entry["title"]))],
                        dry_run=dry_run,
                        batch=batch,
                    )
                    outcome = report.outcomes[0] if report.outcomes else None
                    if outcome is None:
                        raise RuntimeError("The acquisition service returned no outcome")
                except Exception as e:
                    logger.warning(
                        "request send: title {} (TMDB {}) failed ({}: {})",
                        entry["candidate_id"],
                        entry["title"]["tmdb_id"],
                        type(e).__name__,
                        redact(str(e)),
                    )
                    outcome = SimpleNamespace(
                        status="error",
                        detail="The preview failed; nothing was sent."
                        if dry_run
                        else "The acquisition outcome is uncertain; check the destination before retrying.",
                        arr_slug=None,
                    )
                # Listed before the claim is settled, so the audit keeps what the app answered even if that fails.
                outcomes.append({**title, "status": outcome.status, "detail": outcome.detail})
                # A dry run has no claim, and writes nothing to the inbox row.
                if dispatch_id is not None:
                    with state.sessions() as session:
                        finish_request_dispatch(session, dispatch_id, outcome)
                        session.commit()
        finally:
            failed_statuses = ("error", "skipped_not_sent", "skipped_refused")
            failed = any(outcome["status"] in failed_statuses for outcome in outcomes)
            with state.sessions() as session:
                _settle_unfinished_claims(session, list(dispatch_ids.values()))
                add_audit(
                    session,
                    "requests.send",
                    "warning" if failed else "info",
                    dry_run=dry_run,
                    outcomes=outcomes,
                    actor=actor,
                )
                session.commit()
        # A dry run the caller asked for counts what it would send. Safe mode was not asked for, and the inbox
        # adds `sent` up as titles asked for.
        counted = () if safe_mode else ("requested", "would_request")
        sent = sum(1 for outcome in outcomes if outcome["status"] in counted)
        return {"sent": sent, "dry_run": dry_run, "outcomes": outcomes}

    return await asyncio.get_running_loop().run_in_executor(None, _send)


class AcquisitionReleaseIn(BaseModel):
    """One owner-confirmed decision on an exact terminal acquisition record."""

    model_config = {"extra": "forbid", "strict": True}
    review_token: str = Field(min_length=64, max_length=64, pattern=r"^[a-f0-9]{64}$")
    expected_status: Literal["outcome_unknown", "succeeded"]
    checked_destination: Literal[True]


class AcquisitionClaimOut(PassthroughModel):
    """One send of unknown outcome, waiting for the owner to check the destination."""

    id: int
    candidate_id: int | None
    origin: str
    title: str
    tmdb_id: int
    media_type: Literal["movie", "show"]
    destination: str
    status: Literal["outcome_unknown"]
    created_at: str
    external_started_at: str | None
    finished_at: str | None
    review_token: str


class AcquisitionClaimsOut(PassthroughModel):
    items: list[AcquisitionClaimOut]
    next_offset: int | None


class ReleasedClaimOut(PassthroughModel):
    id: int
    status: Literal["released"]


class RequestAgainOut(PassthroughModel):
    id: int
    status: Literal["pending"]


@router.get("/acquisition-claims", response_model=AcquisitionClaimsOut)
def acquisition_claims(
    request: Request,
    owner: BrowserOwnerDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> dict:
    """Show the uncertain acquisition outcomes the owner must check."""
    from shortlist.server.assistant.operation_models import AssistantRequestDispatch
    from shortlist.server.services.request_actions import acquisition_review_token

    with request.app.state.sessions() as session:
        rows = (
            session.query(AssistantRequestDispatch)
            .filter(AssistantRequestDispatch.status == "outcome_unknown")
            .order_by(AssistantRequestDispatch.id.desc())
            .offset(offset)
            .limit(limit + 1)
            .all()
        )
        items = [
            {
                "id": row.id,
                "candidate_id": row.candidate_id,
                "origin": row.origin,
                "title": row.request_body["title"]["title"],
                "tmdb_id": row.request_body["title"]["tmdb_id"],
                "media_type": row.request_body["title"]["media_type"],
                "destination": row.destination,
                "status": row.status,
                "created_at": iso_utc(row.created_at),
                "external_started_at": iso_utc(row.external_started_at),
                "finished_at": iso_utc(row.finished_at),
                "review_token": acquisition_review_token(row),
            }
            for row in rows[:limit]
        ]
        return {"items": items, "next_offset": offset + limit if len(rows) > limit else None}


@router.post("/acquisition-claims/{claim_id}/release", response_model=ReleasedClaimOut)
def release_acquisition_claim(
    claim_id: int,
    body: AcquisitionReleaseIn,
    request: Request,
    owner: BrowserOwnerDep,
) -> dict:
    """Release an exact terminal claim after the owner has checked the remote destination."""
    from shortlist.server.assistant.operation_models import AssistantRequestDispatch
    from shortlist.server.services.request_actions import acquisition_review_token

    with request.app.state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        claim = session.get(AssistantRequestDispatch, claim_id)
        if claim is None:
            raise HTTPException(status_code=404, detail="Acquisition claim not found")
        if (
            claim.status not in {"outcome_unknown", "succeeded"}
            or claim.status != body.expected_status
            or acquisition_review_token(claim) != body.review_token
        ):
            raise HTTPException(
                status_code=409, detail="The acquisition changed; review its current state before releasing it."
            )
        previous = claim.status
        claim.status = "released"
        claim.result = {
            **claim.result,
            "released_by_owner": owner.account_id,
            "released_at": datetime.now(UTC).isoformat(),
        }
        add_audit(
            session,
            "requests.claim_release",
            "warning",
            claim_id=claim.id,
            owner_account_id=owner.account_id,
            previous_status=previous,
            tmdb_id=claim.request_body["title"]["tmdb_id"],
            media_type=claim.request_body["title"]["media_type"],
            destination=claim.destination,
        )
        session.commit()
        return {"id": claim.id, "status": "released"}


@router.post("/{candidate_id}/request-again", response_model=RequestAgainOut)
def request_again(candidate_id: int, request: Request, owner: BrowserOwnerDep) -> dict:
    """Move a sent title back to Waiting so it can be requested again.

    The title's finished (``succeeded``) acquisition claims are released, because a claim blocks every second
    request of its title. A claim still in flight or of unknown outcome keeps its own review, so the
    request is refused while one exists. Shortlist's own auto-send may send the title on the next run.
    """
    from shortlist.server.assistant.operation_models import AssistantRequestDispatch

    with request.app.state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        candidate = session.get(RequestCandidate, candidate_id)
        if candidate is None:
            raise HTTPException(status_code=404, detail="Request not found")
        if candidate.status != "sent":
            raise HTTPException(status_code=409, detail="Only a title that was sent can be requested again.")
        claims = (
            session.query(AssistantRequestDispatch)
            .filter(
                or_(
                    AssistantRequestDispatch.candidate_id == candidate.id,
                    and_(
                        AssistantRequestDispatch.request_body["title"]["tmdb_id"].as_integer() == candidate.tmdb_id,
                        AssistantRequestDispatch.request_body["title"]["media_type"].as_string()
                        == candidate.media_type,
                    ),
                )
            )
            .all()
        )
        if any(claim.status in {"reserved", "external_started", "outcome_unknown"} for claim in claims):
            raise HTTPException(
                status_code=409,
                detail="This title has a send Shortlist hasn't confirmed. Resolve it under Sends we couldn't confirm, "
                "then try again.",
            )
        released = [claim for claim in claims if claim.status == "succeeded"]
        released_at = datetime.now(UTC).isoformat()
        for claim in released:
            claim.status = "released"
            claim.result = {**claim.result, "released_by_owner": owner.account_id, "released_at": released_at}
        candidate.status = "pending"
        candidate.hidden = False
        add_audit(
            session,
            "requests.request_again",
            "warning",
            candidate_id=candidate.id,
            claim_ids=sorted(claim.id for claim in released),
            tmdb_id=candidate.tmdb_id,
            media_type=candidate.media_type,
            owner_account_id=owner.account_id,
        )
        session.commit()
        return {"id": candidate.id, "status": "pending"}
