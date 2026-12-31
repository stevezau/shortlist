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
from typing import Annotated, Literal, get_args

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import ColumnElement, and_, func, or_, select, text, true
from sqlalchemy.orm import Session

from shortlist.engine.clients.tmdb import TmdbError
from shortlist.engine.models import HoldFilter, MediaType, TitleKey
from shortlist.engine.requests.holds import held_by, is_story_film, match_exception, match_hold
from shortlist.engine.threads import map_in_context
from shortlist.server.api.offload import MIN_SEARCH_CHARS, off_loop, tmdb_or_503
from shortlist.server.auth import BrowserOwnerDep, require_owner
from shortlist.server.db.models import Collection, PickOffer, RequestCandidate, User, WatchlistTitle, iso_utc
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.db.session import title_contains
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.services.requests.actions import (
    UNDECIDED,
    UNSETTLED_CLAIM_STATUSES,
    SentService,
    apply_inbox_action,
    sent_services,
)
from shortlist.server.services.requests.asked import who_asked
from shortlist.server.services.requests.send import (
    ArrReach,
    RowSourceState,
    SendRefused,
    check_request_sources,
    fetch_request_statuses,
    send_inbox_requests,
)
from shortlist.server.services.requests.suggestions import (
    needs_the_owner,
    on_a_watchlist,
    shown_titles,
    watchlisted,
)
from shortlist.server.services.requests.watchlists import effective_mode, read_for, waiting_reasons
from shortlist.server.services.rows.views import row_display_name
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.settings_store import WATCHLIST_STATE_KEY, SettingsStore

router = APIRouter(prefix="/requests", tags=["requests"], dependencies=[Depends(require_owner)])


def _tmdb_failure_level(error: Exception) -> str:
    """TMDB not answering is expected and quiet. Anything else is a bug here and must not pass for an outage."""
    return "DEBUG" if isinstance(error, TmdbError | httpx.HTTPError) else "ERROR"


class RequestWhyOut(PassthroughModel):
    user: str  # whose taste surfaced it
    row: str  # the row that wanted it; its name may still hold placeholders such as {library_name}
    seed: str  # the history title behind it ("because you watched …"); "" for seedless sources
    source: str  # the candidate source that produced it


class OnWatchlistOut(PassthroughModel):
    """One person whose Plex Watchlist holds the title. Shown to the owner only."""

    name: str
    since: str | None  # when they added it; None when it was already there the first time their list was read
    offered: Literal["", "email", "trailer"] = ""  # where Shortlist last put it in front of them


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
    held_by: str = ""  # the request filter's reason for not auto-sending it ("genre Music"); "" when not held
    excluded: bool = False  # on a Sonarr/Radarr exclusion list — the inbox warns approving is a no-op
    arr_slug: str | None = None  # the arr titleSlug -> the sent log deep-links straight to its page
    updated_at: str | None  # when this row last changed state (the "sent at" for a sent item)
    # The app the newest successful send went to. Null for a title not sent, or sent with no record of it.
    sent_via: SentService | None = None
    # Live Arr download status is fetched separately via GET /requests/status (one round-trip for the
    # whole inbox) and merged in the UI — it is NOT carried on the list payload, which would force an
    # Arr call per row on every list fetch.
    # Which row claimed it — what decides the Sonarr/Radarr target an approval will use.
    # Null for anything queued before per-row settings, which falls back to the global config.
    row_slug: str | None = None
    watchlist: list[OnWatchlistOut] = Field(default_factory=list)
    # The names of the people who are shown it now: in their row in Plex, and in an email from the last 60 days.
    in_rows: list[str] = Field(default_factory=list)
    emailed: list[str] = Field(default_factory=list)
    # Set on a waiting Watchlist title that is held only by the weekly limit.
    waiting_reason: str = ""


class RequestAction(StrictRequestModel):
    #: Bounded because every handler feeds this straight into `.in_()`. SQLite's compiled parameter
    #: ceiling (SQLITE_MAX_VARIABLE_NUMBER, 999 on older builds) turns an over-long list into an
    #: OperationalError — a 500 with a SQL string in it — rather than a refusal the caller can read.
    ids: list[int] = Field(max_length=1000)
    dry_run: bool = False


InboxStatus = Literal["pending", "asked", "suggested", "sent", "rejected"]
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
    status: Annotated[
        InboxStatus,
        Query(
            description=(
                "`pending` is every waiting title. `asked` is those on someone's Plex Watchlist now. `suggested` is "
                "the rest, with the titles people are shown in Plex or by email. `sent` and `rejected` are the logs."
            )
        ),
    ] = "pending",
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
    asked: int = 0
    suggested: int = 0
    sent: int = 0
    rejected: int = 0
    #: What the owner is told about: `asked` while people can ask on their Watchlists, else `pending`.
    needs_you: int = 0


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


def _wanter_entries(wanters: ColumnElement):
    """One row per entry of a `wanters` list, the entry in column `value`."""
    return func.json_each(wanters).table_valued("value")


def _wanters_exist(condition: Callable[[ColumnElement], ColumnElement]) -> ColumnElement:
    """True when some entry of the row's `wanters` list satisfies `condition` (called on the entry)."""
    entries = _wanter_entries(RequestCandidate.wanters)
    return select(1).select_from(entries).where(condition(entries.c.value)).correlate(RequestCandidate).exists()


def _in_tab(status: InboxStatus) -> ColumnElement:
    waiting = RequestCandidate.status == "pending"
    if status == "asked":
        return and_(waiting, on_a_watchlist())
    if status == "suggested":
        return or_(RequestCandidate.status == "suggested", and_(waiting, ~on_a_watchlist()))
    return RequestCandidate.status == status


def _watchlist_entries(session: Session, page: list[RequestCandidate]) -> dict[TitleKey, list[OnWatchlistOut]]:
    """Who has each title on this page on their Watchlist, earliest first."""
    ids = [r.tmdb_id for r in page]
    offered = {
        (o.user_id, o.media, o.tmdb_id): o.channel
        for o in session.scalars(select(PickOffer).where(PickOffer.tmdb_id.in_(ids)).order_by(PickOffer.offered_at))
    }
    rows = session.execute(
        watchlisted()
        .add_columns(User)
        .where(WatchlistTitle.tmdb_id.in_(ids))
        .order_by(WatchlistTitle.first_seen_at, WatchlistTitle.id)
    )
    out: dict[TitleKey, list[OnWatchlistOut]] = {}
    for entry, user in rows:
        out.setdefault(TitleKey(entry.tmdb_id, MediaType(entry.media)), []).append(
            OnWatchlistOut(
                name=user.display_name or user.username,
                since=None if entry.already_listed else iso_utc(entry.first_seen_at),
                offered=offered.get((user.id, entry.media, entry.tmdb_id), ""),
            )
        )
    return out


def _who_is_shown(session: Session, page: list[RequestCandidate]) -> dict[tuple[str, int], tuple[list[str], list[str]]]:
    """Each undecided title on this page with the names of who has it in their row now, and of who was emailed it."""
    ids = [r.tmdb_id for r in page if r.status in UNDECIDED]
    if not ids or effective_mode(SettingsStore(session).get) == "off":
        return {}
    names = {u.id: u.display_name or u.username for u in session.query(User)}
    return {
        key: (
            sorted((names[user_id] for user_id in shown.in_rows), key=str.lower),
            sorted((names[user_id] for user_id in shown.emailed), key=str.lower),
        )
        for key, shown in shown_titles(session, ids).items()
    }


def _inbox_conditions(session: Session, f: InboxFilters) -> dict[str, ColumnElement]:
    """One condition per filter, by name, so a facet can leave out its own."""
    conditions: dict[str, ColumnElement] = {
        "hidden": ~RequestCandidate.hidden,
        "status": _in_tab(f.status),
        "thresholds": and_(RequestCandidate.rating >= f.min_rating, RequestCandidate.vote_count >= f.min_votes),
    }
    if f.media_type:
        conditions["media_type"] = RequestCandidate.media_type == f.media_type
    if f.language is not None:
        conditions["language"] = func.coalesce(RequestCandidate.language, "") == f.language
    if f.wanted_by:
        conditions["wanted_by"] = _wanters_exist(lambda value: value.in_(f.wanted_by))
    if f.q:
        by_display_name = [u.username for u in session.query(User).all() if f.q in (u.display_name or "").lower()]
        conditions["q"] = or_(
            title_contains(RequestCandidate.title, f.q),
            _wanters_exist(lambda value: or_(title_contains(value, f.q), value.in_(by_display_name))),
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


def _candidate_out(
    r: RequestCandidate,
    row_names: dict[str, str],
    sent_via: dict[TitleKey, SentService],
    watchlists: dict[TitleKey, list[OnWatchlistOut]],
    shown: dict[tuple[str, int], tuple[list[str], list[str]]],
    waits: dict[tuple[str, int], str],
) -> RequestCandidateOut:
    """``row_names`` is what each row is called now, by slug. The stored name is the fallback for a row that has
    since been deleted, or a title queued before its row's slug was stored. ``shown`` is who each title is in front of
    now: the names with it in their row, and the names it was emailed to."""
    in_rows, emailed = shown.get((r.media_type, r.tmdb_id), ([], []))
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
        held_by=held_by(r.detail or ""),
        excluded=bool(r.excluded),
        arr_slug=r.arr_slug,
        row_slug=r.row_slug,
        updated_at=iso_utc(r.updated_at),
        sent_via=sent_via.get(_title_key(r)) if r.status == "sent" else None,
        watchlist=watchlists.get(_title_key(r), []),
        in_rows=in_rows,
        emailed=emailed,
        waiting_reason=waits.get((r.media_type, r.tmdb_id), ""),
    )


def _title_key(r: RequestCandidate) -> TitleKey:
    return TitleKey(r.tmdb_id, MediaType(r.media_type))


@router.get("", response_model=RequestPageOut)
def list_requests(
    request: Request,
    filters: Annotated[InboxFilters, Depends(inbox_filters)],
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = DEFAULT_PAGE,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RequestPageOut:
    """One tab of the inbox, one page at a time. Rows the owner cleared from the Sent log are excluded.

    `status` picks the list (default `pending`) and `sort` the order. Every filter applies before paging, so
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
        tabs = {name: func.count().filter(_in_tab(name)) for name in get_args(InboxStatus)}
        tabs["needs_you"] = func.count().filter(needs_the_owner(session))
        others = _matching(conditions, "status")
        counts = session.execute(select(*tabs.values()).select_from(c).where(others)).one()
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
        sent_via = sent_services(session, [_title_key(r) for r in page if r.status == "sent"])
        watchlists = _watchlist_entries(session, page)
        shown = _who_is_shown(session, page)
        waits = waiting_reasons(
            session,
            request.app.state.secrets,
            # One with a detail waits for that reason, whatever the week holds.
            [(r.media_type, r.tmdb_id) for r in page if r.status == "pending" and not r.excluded and not r.detail],
        )
    return RequestPageOut(
        items=[_candidate_out(r, row_names, sent_via, watchlists, shown, waits) for r in page],
        total=total or 0,
        counts=StatusCounts(**dict(zip(tabs, counts, strict=True))),
        languages=[LanguageFacet(code=code, count=n) for code, n in sorted(languages)],
        people=[PersonFacet(username=u, count=n) for u, n in sorted(people, key=lambda kv: (-kv[1], kv[0]))],
        media=MediaCounts(movie=by_media.get("movie", 0), show=by_media.get("show", 0)),
    )


class UnreadWatchlistOut(PassthroughModel):
    user_id: int
    name: str
    why: Literal["not_friend", "private", "failed"]


class WatchlistsOut(PassthroughModel):
    active: bool  # watchlist requests are switched on
    read_at: str | None  # the last pass, null before the first
    unread: list[UnreadWatchlistOut]  # people the last pass could not read
    #: When Plex's Watchlist feeds last answered; null while they are not being watched.
    feed_checked_at: str | None
    on_schedule_only: list[str]  # people the feeds don't show, by name; empty while they are not being watched


@router.get("/watchlists", response_model=WatchlistsOut)
def watchlist_status(request: Request) -> WatchlistsOut:
    """Whose Plex Watchlist the last read could not see, and why. ``private`` covers a hidden list and an empty
    one, which look the same.
    """
    state = request.app.state
    feed = getattr(state, "watchlist_feed", None)
    checked_at = feed.checked_at if feed else None
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        saved = store.get(WATCHLIST_STATE_KEY) or {}
        unread = saved.get("people") or {}
        users = session.query(User).filter(User.id.in_([int(k) for k in unread]), *BUILT_FOR)
        people = [
            UnreadWatchlistOut(user_id=u.id, name=u.display_name or u.username, why=unread[str(u.id)]) for u in users
        ]
        return WatchlistsOut(
            active=effective_mode(store.get) != "off",
            read_at=saved.get("read_at"),
            unread=sorted(people, key=lambda p: p.name.lower()),
            feed_checked_at=iso_utc(checked_at) if checked_at else None,
            on_schedule_only=sorted(
                (
                    u.display_name or u.username
                    for u in read_for(session)
                    if checked_at and not feed.covers(u.plex_account_id)
                ),
                key=str.lower,
            ),
        )


class AskedTotalsOut(PassthroughModel):
    shown: int  # person and title pairs offered in an email or a trailer row
    added: int  # person and title pairs added to a Watchlist
    added_after_shown: int  # of those, offered to that person before they added it
    in_library: int | None  # null when the libraries could not be read
    watched: int  # watched by that person after they added it


class AskedPersonOut(PassthroughModel):
    user_id: int
    name: str
    shown: int
    added: int
    in_library: int | None
    watched: int


class AskedTitleOut(PassthroughModel):
    user_id: int
    name: str
    media: Literal["movie", "show"]
    tmdb_id: int
    title: str
    year: int | None
    added_at: str  # when Shortlist first saw it on their Watchlist
    after: Literal["email", "trailer"] | None  # where Shortlist last showed it to them before that
    state: Literal["in_library", "sent", "rejected", "waiting", "in_app", "removed", ""]
    watched: bool


class AskedOut(PassthroughModel):
    totals: AskedTotalsOut
    people: list[AskedPersonOut]  # most added first, then name
    latest: list[AskedTitleOut]  # the newest 50


@router.get("/asked", response_model=AskedOut)
def requests_asked(
    request: Request,
    days: Annotated[
        Literal["30", "90"] | None, Query(description="Count the last 30 or 90 days. Omitted means all time.")
    ] = None,
) -> dict:
    """What people added to their Plex Watchlist, and what Shortlist had shown them first. Titles already on a
    Watchlist when Watchlist requests were switched on are left out.
    """
    return who_asked(request.app.state, None if days is None else int(days))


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


def _change_inbox(body: RequestAction, request: Request, auth: dict, action: str) -> int:
    """Apply one inbox action to the ids it owns, and return how many that is. A dry run counts them and
    changes nothing."""
    with request.app.state.sessions() as session:
        rows = session.query(RequestCandidate).filter(RequestCandidate.id.in_(body.ids)).all()
        changed_ids = apply_inbox_action(session, action, rows, dry_run=body.dry_run)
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


@router.post("/reject", response_model=RejectedOut)
def reject_requests(body: RequestAction, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Permanently dismiss the given waiting or suggested titles. Sent and already rejected ids are skipped, and the
    count covers only the titles changed.

    A rejected title stays on file, leaves the list, and is not queued, put in anyone's row or emailed again. Use
    `/delete` to remove a waiting title without blocking it, or to lift a rejection so a later run can surface it
    again.
    """
    count = _change_inbox(body, request, auth, "reject")
    return {"rejected": count}


class RestoredOut(PassthroughModel):
    restored: int


@router.post("/restore", response_model=RestoredOut)
def restore_requests(body: RequestAction, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Put rejected titles back on the list, as pending, so they can be sent again.

    Only rejected rows are restored. The row keeps its recorded demand, wanters, reason and tags.
    """
    count = _change_inbox(body, request, auth, "restore")
    return {"restored": count}


class DeletedOut(PassthroughModel):
    deleted: int


@router.post("/delete", response_model=DeletedOut)
def delete_requests(body: RequestAction, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Remove the given titles from the inbox entirely.

    Unlike `/reject`, the title can return to the pending queue if a later run picks it again. Use it to
    clear a title without blocking it, or to lift a rejection.

    Sent rows are never deleted: a sent id in the request is skipped. The sent record stops a title that is
    still downloading from being requested again. A suggested title is skipped too: it is listed for as long as
    it is in someone's row or was emailed lately.
    """
    count = _change_inbox(body, request, auth, "delete")
    return {"deleted": count}


class ClearedOut(PassthroughModel):
    cleared: int


@router.post("/clear", response_model=ClearedOut)
def clear_requests(body: RequestAction, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Hide the given sent titles from the send log.

    The row stays sent, so the title is still not requested again, but it no longer shows in the inbox. Only
    sent rows are cleared. Pending and rejected ids are ignored.
    """
    return {"cleared": _change_inbox(body, request, auth, "clear")}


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
    # Requests go either to Overseerr or to Radarr and Sonarr, so when this is anything but "off" the two
    # above are "off".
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
    return await asyncio.get_running_loop().run_in_executor(None, fetch_request_statuses, state)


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
            log_failure(f"hold preview: TMDB read for {row.tmdb_id} failed", e, _tmdb_failure_level(e))
            return None
        try:
            exception = match_exception(tmdb, row.tmdb_id, media_type, float(row.rating or 0.0), holds)
        except Exception as e:
            log_failure(f"hold preview: TMDB studio read for {row.tmdb_id} failed", e, _tmdb_failure_level(e))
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
    state = request.app.state
    return await asyncio.get_running_loop().run_in_executor(None, check_request_sources, state, pattern, row_id)


class SendOutcomeOut(PassthroughModel):
    """What Sonarr or Radarr said about one title. `status` is `requested`, `would_request` on a dry run, or a
    skip or error reason the owner can act on.
    """

    id: int
    title: str
    status: str
    detail: str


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
    actor = actor_of(auth, request)

    def _send() -> dict:
        try:
            return send_inbox_requests(state, body.ids, dry_run=body.dry_run, actor=actor)
        except SendRefused as error:
            raise HTTPException(status_code=409, detail=str(error)) from None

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
    from shortlist.server.db.assistant_models import AssistantRequestDispatch
    from shortlist.server.services.requests.actions import acquisition_review_token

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
    from shortlist.server.db.assistant_models import AssistantRequestDispatch
    from shortlist.server.services.requests.actions import acquisition_review_token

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
    """Put a sent title back on the list, as pending, so it can be requested again.

    The title's finished (``succeeded``) acquisition claims are released, because a claim blocks every second
    request of its title. A claim still in flight or of unknown outcome keeps its own review, so the
    request is refused while one exists. Shortlist's own auto-send may send the title on the next run.
    """
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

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
        if any(claim.status in UNSETTLED_CLAIM_STATUSES for claim in claims):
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
