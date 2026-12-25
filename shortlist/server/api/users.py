"""Users API: list with badges, enable/prefs, sync from plex.tv.

The roster reconciliation itself lives in ``services/user_sync.py`` — it has no HTTP in it and the
nightly job is its other caller, so it is not this layer's to own.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from loguru import logger
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import String, and_, cast, func, or_
from sqlalchemy.orm import Session, defer

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.models import DEFAULT_ROW_TEMPLATE
from shortlist.engine.placeholders import refusal
from shortlist.server.api.serializers import UserOut, UserPickOut, pick_dict, user_dict
from shortlist.server.auth import require_owner
from shortlist.server.db.models import (
    CollectionAudience,
    CollectionUserOverride,
    Event,
    PickRow,
    RequestCandidate,
    RestrictionSnapshotRow,
    RowDeliverySnapshot,
    Run,
    RunLogLine,
    RunUser,
    SharedRowWatch,
    ThemeHistory,
    User,
    WatchedTitle,
    WatchEvent,
    WatchSession,
    WatchStateSnapshot,
    WatchSyncState,
    iso_utc,
)
from shortlist.server.prefs import blocked_entries
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services import jobs, report_service
from shortlist.server.services.delivery_snapshots import utc
from shortlist.server.services.history_mix import NotFoundError, row_history_mix
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/users", tags=["users"], dependencies=[Depends(require_owner)])

#: Still on the server: neither gone from the Plex share nor removed by the owner.
CURRENT_PERSON = and_(User.departed_at.is_(None), User.removed_at.is_(None))


class BlockSeedBody(BaseModel):
    tmdb_id: int
    title: str = ""
    media_type: str = ""  # movie | show; blank on a client that predates it
    year: int | None = None


class UserPrefs(BaseModel):
    # There is no per-person `row_size` or `max_rating` here: a row's own size always wins and a
    # rating cap filtered nothing. Per-person row size lives on the row override
    # (PUT /users/{id}/rows/{collection_id}), which the UI actually exposes.
    row_name_tpl: str | None = None
    excluded_genres: list[str] | None = None
    # int entries are the original storage shape and are still accepted for ever; dict entries carry
    # the title, so the UI can show a name instead of "tmdb 346648". See `blocked_entries`.
    # `BlockSeedBody`, not a bare `dict`: an untyped element publishes as an opaque object in the
    # OpenAPI schema, so the SPA's generated type lost the record shape and had to re-declare it.
    blocked_seeds: list[int | BlockSeedBody] | None = None
    paused: bool | None = None

    @field_validator("row_name_tpl")
    @classmethod
    def _no_seed_in_a_per_user_name(cls, value: str | None) -> str | None:
        """A per-user row name may not use ``{top_seed}``.

        A name that follows a watch needs a fallback for people who have not got one, and that field
        is per-ROW — there is no per-USER one. Delivery does pass the ROW's fallback whichever template
        won, so this override is only safe when the row already has one; set on a row without, it
        leaves exactly the person who set it with a default row that stops being built while their
        history is thin. Nothing surfaces who is in that state either: the "no name for newcomers"
        alert reads rows, not user prefs. So the honest answer is to refuse it and point at the field
        that has a fallback beside it.
        """
        if value and (why := refusal(value, "person_name")):
            raise ValueError(why)
        return value


class UserPatch(BaseModel):
    enabled: bool | None = None
    # False = never touch this account's Plex sharing settings again, and take back out the excludes
    # already added. The account can then see other people's rows, so the UI says so at the point of
    # the choice; the API takes the owner at their word.
    manage_sharing: bool | None = None
    # What to call them in a row title. "" clears the override and falls back to Tautulli's friendly
    # name, then their Plex username. Never touches the slug, so their label (and every share filter
    # that excludes it) is unaffected.
    nickname: str | None = Field(default=None, max_length=255)
    request_tag: str | None = Field(default=None, max_length=64)  # tag added to titles requested for this user
    # The tag the *arrs put on what this person asked for (issue #127); wins over a row's tag pattern.
    requested_by_tag: str | None = Field(default=None, max_length=64)
    # The Overseerr account this person's requests come from (issue #181); 0 = automatic, by Plex sign-in.
    seerr_user_id: int | None = Field(default=None, ge=0)
    prefs: UserPrefs | None = None


class BulkEnabled(BaseModel):
    enabled: bool


class BulkEnabledOut(PassthroughModel):
    """What `POST /users/set-enabled` did: how many were touched, and how many had rows removed."""

    updated: int
    cleaned: int
    enabled: bool


class BlockedSeedOut(PassthroughModel):
    """One blocked seed, always returned as a record."""

    # The bare-int list an old install stores is normalised by blocked_entries before it reaches here
    # (shortlist/server/prefs.py).

    tmdb_id: int
    title: str
    media_type: str
    year: int | None


class BlockedSeedsOut(PassthroughModel):
    blocked_seeds: list[BlockedSeedOut]


class TitleMatchOut(PassthroughModel):
    """TMDB's own best guess for a title search, for the "block a seed" picker."""

    tmdb_id: int | None  # None if TMDB answered without an id — the caller can't block that one
    title: str
    media_type: str
    year: int | None


class UserRunOut(PassthroughModel):
    """One run as it went for ONE person: their outcome, not the run's."""

    run_id: int
    started_at: str | None
    finished_at: str | None
    status: str
    error: str | None
    reason: str
    duration_ms: int
    run_status: str | None
    dry_run: bool
    # Free-form: `{}` for a user the run left alone, else some subset of added/removed/kept/deleted.
    # Which keys exist varies by what happened, so a model with defaults would invent the rest.
    diff: dict
    picks: list[UserPickOut]


class UserRunsSummaryOut(PassthroughModel):
    included: int
    total: int


class WatchItemOut(PassthroughModel):
    """One recent watch, from the same source recommendations are built from."""

    title: str
    tmdb_id: int | None  # None with no tmdb:// GUID — such a watch cannot be blocked as a seed
    media_type: str
    watched_at: str
    year: int | None
    season: int | None
    episode: int | None
    episode_title: str | None


class WatchedTitleOut(PassthroughModel):
    """One title from the cached watched set, the set recommendations are filtered against.

    A title held in two Plex libraries is cached once per library and merged here. `libraries` names the
    libraries it was found in.
    """

    # Issue #111. Every other field is merged to the claim the engine acts on; see _merge_watched_copies.

    title: str
    # The Plex ratingKey of the copy `title` and `year` came from, so the page can draw its artwork
    # through `GET /api/picks/{rating_key}/poster`. That route serves any library item the owner's
    # token can read, not only delivered picks — a watched title has never been a pick by definition.
    rating_key: int
    tmdb_id: int | None
    media_type: str
    watched_at: str
    year: int | None
    watch_count: int
    # Display names of the Plex libraries holding this title, sorted. Usually one; two or more is a
    # duplicate, rendered as one row. Empty for rows cached before 0087, whose
    # library name is filled in by that person's next sync.
    libraries: list[str]
    # A show's progress straight from Plex. Both None for movies and for anything reporting no
    # episode totals — which is NOT the same claim as "none of it watched", so the UI must not
    # render 0 of 0 for it.
    viewed_leaf_count: int | None
    leaf_count: int | None
    # What THIS person rated it in Plex, 0..10, or None if they never did — which is almost always.
    # Read with their own share token, so it is their rating and nobody else's.
    user_rating: float | None


class WatchedLibraryOut(PassthroughModel):
    """One Plex library this person has a cached watch in.

    `media_type` lets a page decide whether a library filter is worth showing.
    """

    # With one library per type, the Movies and Shows buttons already cover every choice (#111).

    name: str
    media_type: str  # movie | show


class WatchedPageOut(PassthroughModel):
    """A page of the watched set, plus how complete the set behind it is.

    The staleness fields come with each page because the list is a cache.
    """

    items: list[WatchedTitleOut]
    # How many TITLES match the filters — the same thing `items` counts. Smaller than `synced_titles`
    # on a server that holds anything in two libraries.
    total: int
    # Every library this person has a cached watch in, sorted, for the page's library filter. Never
    # narrowed by the `library` parameter, or picking one would empty the control that picked it.
    libraries: list[WatchedLibraryOut]
    # None when any library has never had a full read — see `user_watched`.
    last_full_sync_at: str | None
    # Rows in the cache: one per library COPY, summed across this person's libraries. Deliberately
    # not the same number as `total` — the UI says "library copies" so the two can't read as a
    # contradiction.
    synced_titles: int
    # At or below this 0..10 rating, a title stops seeding this person's rows. None = Plex ratings
    # are switched off server-wide, so no rating is acting on anything.
    dislike_threshold: float | None
    # False when this account's ratings look tool-written (Kometa and friends sync IMDb scores into
    # the same field) — none of them are used, whatever the threshold says. The page has to state
    # this, or a row of visible low ratings that change nothing reads as a broken feature.
    ratings_trusted: bool
    # How many titles they have rated AT ALL, across the whole set rather than this page — the
    # difference between "nobody rates things" and "you are looking at the wrong page".
    rated_count: int


class UserSyncOut(PassthroughModel):
    added: int
    updated: int
    total: int


def _watch_depths(session) -> dict[int, int]:
    """user_id -> how many DISTINCT watched titles we last read for them.

    ``prefs["history_depth"]`` is the count of their watched set from the last read, which the
    share-token source returns as one item per distinct title (a 40-episode binge is one title). The
    daily ``sync_watched`` job refreshes it for EVERY enabled user (and the owner), not just ones a
    run processed — so a skipped or never-run user no longer shows "0 titles" forever (the beta bug
    that reported 0 for all 42 accounts while the log showed watches synced).
    """
    depths: dict[int, int] = {}
    for user in session.query(User).all():
        depth = (user.prefs or {}).get("history_depth")
        if isinstance(depth, int):
            depths[user.id] = depth
    return depths


def _unhidden_row_counts(session) -> dict[str, int]:
    """username -> how many of OTHER people's rows the last run found this account able to see.

    Plex refuses a label hide-list for a managed account with a parental Restriction Profile, so those
    accounts are left out of the privacy filters entirely. Shortlist used to assume that was harmless
    because such an account sees no collections at all — true of `little_kid`, false of `older_kid`.
    The run now measures it instead of assuming, and this is how the measurement reaches the UI.

    Keyed by username because that is the identifier the engine has at run time: the slug is ours, and
    a nickname can change between the run and this request.
    """
    # The latest run that MEASURED, not merely the latest that finished — see `_rows_we_cannot_hide`
    # in notifications.py. An errored or aborted run carries no measurement, and reading it as "nobody
    # is exposed" would wipe the badge off the Users list while the exposure is still there.
    run = next(
        (
            r
            for r in session.query(Run).filter(Run.finished_at.isnot(None)).order_by(Run.finished_at.desc()).limit(50)
            if "unhideable_rows" in (r.stats or {})
        ),
        None,
    )
    exposed = ((run.stats or {}).get("unhideable_rows") or {}) if run else {}
    return {name: len(keys) for name, keys in exposed.items()}


def _pick_watching(session: Session) -> dict[int, tuple[int, datetime | None]]:
    """Per user with any pick: distinct titles watched in the last 30 days, and the latest watch ever.

    Shared-row watches count too, as on the dashboard (`report_service._counts`): a title on both a
    personal and a shared row is ONE title, so the two sides are UNIONed per person, never added.

    Two grouped queries for everyone. DISTINCT title, not pick row: a title recommended over several
    runs is one title, so counting rows would skew the figure. `||` via .concat(), NOT func.concat:
    the latter compiles to SQLite's concat() scalar, which only exists in SQLite >= 3.44 — the
    runtime image ships 3.40, so it would 500.
    """
    title = cast(PickRow.tmdb_id, String).concat("-").concat(PickRow.media_type)
    shared_title = cast(SharedRowWatch.tmdb_id, String).concat("-").concat(SharedRowWatch.media_type)
    # `watched_at` is stored as UTC; SQLite drops the offset on write, so compare against UTC.
    cutoff = datetime.now(UTC) - timedelta(days=30)
    recent = (
        session.query(PickRow.user_id.label("user_id"), title.label("title"))
        .filter(PickRow.watched_at >= cutoff)
        .union(
            session.query(SharedRowWatch.user_id, shared_title).filter(SharedRowWatch.watched_at >= cutoff),
        )
        .subquery()
    )
    counts = dict(session.query(recent.c.user_id, func.count()).group_by(recent.c.user_id).all())
    last = {
        user_id: at
        for user_id, at in session.query(PickRow.user_id, func.max(PickRow.watched_at)).group_by(PickRow.user_id)
    }
    for user_id, at in session.query(SharedRowWatch.user_id, func.max(SharedRowWatch.watched_at)).group_by(
        SharedRowWatch.user_id
    ):
        if at is not None and (last.get(user_id) is None or at > last[user_id]):
            last[user_id] = at
    return {user_id: (counts.get(user_id, 0), at) for user_id, at in last.items()}


def _latest_run_ids(session: Session):
    """Subquery of (user_id, run_id): each person's most recent run."""
    return (
        session.query(RunUser.user_id.label("user_id"), func.max(RunUser.run_id).label("run_id"))
        .group_by(RunUser.user_id)
        .subquery()
    )


def _last_runs(session: Session) -> dict[int, tuple[int, datetime | None]]:
    """user_id -> (their latest run id, when that run finished). One grouped query for everyone."""
    latest = _latest_run_ids(session)
    rows = session.query(latest.c.user_id, latest.c.run_id, Run.finished_at).join(Run, Run.id == latest.c.run_id).all()
    return {user_id: (run_id, finished_at) for user_id, run_id, finished_at in rows}


def _preview_titles(session: Session) -> dict[int, list[str]]:
    """user_id -> the first three titles (by rank) of their latest run. One query for everyone."""
    latest = _latest_run_ids(session)
    rows = (
        session.query(PickRow.user_id, PickRow.title)
        .join(latest, (PickRow.user_id == latest.c.user_id) & (PickRow.run_id == latest.c.run_id))
        .order_by(PickRow.user_id, PickRow.rank, PickRow.id)
        .all()
    )
    previews: dict[int, list[str]] = {}
    for user_id, title in rows:
        titles = previews.setdefault(user_id, [])
        if len(titles) < 3:
            titles.append(title)
    return previews


def _user_payloads(session: Session, users: list[User]) -> list[dict]:
    """The `UserOut` payload of each user, so the list and a single edit cannot report different activity.

    Each metric is one grouped query for everyone, never one per person.
    """
    depths = _watch_depths(session)
    exposed = _unhidden_row_counts(session)
    pick_watching = _pick_watching(session)
    last_runs = _last_runs(session)
    previews = _preview_titles(session)
    out = []
    for user in users:
        picks_watched_30d, last_pick_watched_at = pick_watching.get(user.id, (None, None))
        last = last_runs.get(user.id)
        out.append(
            user_dict(
                user,
                depths.get(user.id, 0),
                last[1] if last else None,
                picks_watched_30d,
                last_pick_watched_at,
                previews.get(user.id, []),
                exposed.get(user.username, 0),
            )
        )
    return out


@router.get("", response_model=list[UserOut])
def list_users(request: Request) -> list[dict]:
    """Every person with their badges, watch depth, picks watched in 30 days and a pick preview."""
    # A plain def, not async def: a handful of synchronous queries would stall SSE and other requests on the event
    # loop.
    with request.app.state.sessions() as session:
        users = session.query(User).filter(User.removed_at.is_(None)).order_by(User.username).all()
        return _user_payloads(session, users)


@router.post("/set-enabled", response_model=BulkEnabledOut)
async def set_all_users_enabled(body: BulkEnabled, request: Request) -> dict:
    """Enable or disable every user at once.

    Disabling removes each newly disabled person's rows from Plex now and writes their share filters, the
    same cleanup the per-person toggle does. Enabling gives back the shared rows that disabling hid, and
    their own rows rebuild on the next run. Best effort and audited.
    """
    from shortlist.server.assistant.row_effects import queue_convergence_in_session
    from shortlist.server.services.person_changes import apply_person_in_session, prepare_person_in_session

    state = request.app.state

    def save() -> tuple[int, int, bool]:
        with state.sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            # Enabling is for people still on the server. Disabling also reaches anyone who left while still
            # enabled, because their rows are still to be removed.
            covered = CURRENT_PERSON if body.enabled else or_(CURRENT_PERSON, User.enabled.is_(True))
            users = session.query(User).filter(covered).all()
            mutations = [prepare_person_in_session(session, user.id, UserPatch(enabled=body.enabled)) for user in users]
            cleaned = sum(bool(user.enabled and not body.enabled) for user in users)
            steps = []
            privacy_step = None
            for mutation in mutations:
                apply_person_in_session(session, mutation)
                for step in mutation.steps:
                    if step["kind"] == "privacy.sync":
                        privacy_step = step
                    else:
                        steps.append(step)
            # Finish every person's cleanup before the global filter pass. A failed
            # privacy request must not prevent a later person's collections being removed.
            if privacy_step is not None:
                steps.append(privacy_step)
            if steps:
                queue_convergence_in_session(session, steps, domain="people")
            total = len(users)
            session.commit()
            return total, cleaned, bool(steps)

    total, cleaned, queued = await asyncio.to_thread(save)
    if queued:
        await jobs.drain_now(state, "people enablement changed")
    return {"updated": total, "cleaned": cleaned, "enabled": body.enabled}


def fetch_seerr_identity(state, account_id: int) -> dict:
    """What Overseerr reports for one account, stored with the choice so a later reset that reuses the id shows.

    Raises:
        HTTPException: 409 when Overseerr is not connected, 502 when it cannot be read, 400 when it has no
            such account. Nothing is saved in any of these cases.
    """
    from shortlist.engine.clients.seerr import SeerrClient
    from shortlist.engine.models import SeerrTarget
    from shortlist.server.api.settings import _service_error_detail

    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        url = (store.get("requests.overseerr.url") or "").strip()
        api_key = store.get("requests.overseerr.apikey") or ""
    if not url or not api_key:
        raise HTTPException(
            status_code=409, detail="Overseerr isn't connected yet. Connect it in Settings, then choose the account."
        )
    try:
        identities = SeerrClient(SeerrTarget(url=url, api_key=api_key)).user_identities()
    except Exception as e:
        raise HTTPException(
            status_code=502, detail=f"{_service_error_detail('Overseerr', url, e)} The choice was not saved."
        ) from e
    if account_id not in identities:
        raise HTTPException(
            status_code=400,
            detail=f"Overseerr has no account number {account_id}. Pick one from the list.",
        )
    return identities[account_id]


@router.patch("/{user_id}", response_model=UserOut)
async def patch_user(user_id: int, patch: UserPatch, request: Request) -> dict:
    from shortlist.server.assistant.row_effects import queue_convergence_in_session
    from shortlist.server.services.person_changes import apply_person_in_session, prepare_person_in_session

    state = request.app.state
    identity = None
    if patch.seerr_user_id:
        # Read before the transaction opens: the database write lock is never held across a network call.
        # Choosing the current account again reads too, which replaces a stale stored identity.
        identity = await asyncio.get_running_loop().run_in_executor(
            None, fetch_seerr_identity, state, patch.seerr_user_id
        )

    def save() -> tuple[dict, bool]:
        with state.sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            mutation = prepare_person_in_session(session, user_id, patch, seerr_identity=identity)
            user = apply_person_in_session(session, mutation)
            if mutation.steps:
                queue_convergence_in_session(session, mutation.steps, domain="people")
            session.commit()
            return _user_payloads(session, [user])[0], bool(mutation.steps)

    result, queued = await asyncio.to_thread(save)
    if queued:
        await jobs.drain_now(state, "person preferences changed")
    return result


def _change_blocked_seeds(request: Request, user_id: int, change: Callable[[list[dict]], list[dict]]) -> dict:
    """Apply ``change`` to a person's blocked titles through the same locked, audited write as their PATCH."""
    from shortlist.server.services.person_changes import apply_person_in_session, prepare_person_in_session

    with request.app.state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # `prefs` is read, changed and written back
        user = session.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="user not found")
        entries = change(blocked_entries(user.prefs or {}))
        patch = UserPatch(prefs=UserPrefs(blocked_seeds=entries))
        apply_person_in_session(session, prepare_person_in_session(session, user_id, patch))
        session.commit()
    return {"blocked_seeds": entries}


@router.post("/{user_id}/blocked-seeds", response_model=BlockedSeedsOut)
def block_seed(user_id: int, body: BlockSeedBody, request: Request) -> dict:
    """Stop a title being used as a seed for this person's recommendations.

    The title is not banned. That watch stops shaping their picks, which suits a one-off that is not
    representative of them.
    """
    entry = BlockSeedBody(tmdb_id=body.tmdb_id, title=body.title, media_type=body.media_type, year=body.year)

    def add(entries: list[dict]) -> list[dict]:
        kept = [e for e in entries if e["tmdb_id"] != body.tmdb_id]
        return sorted([*kept, entry.model_dump()], key=lambda e: (e["title"].lower(), e["tmdb_id"]))

    return _change_blocked_seeds(request, user_id, add)


@router.delete("/{user_id}/blocked-seeds/{tmdb_id}", response_model=BlockedSeedsOut)
def unblock_seed(user_id: int, tmdb_id: int, request: Request) -> dict:
    """Unblock a title so it can be used as a seed again."""
    return _change_blocked_seeds(request, user_id, lambda entries: [e for e in entries if e["tmdb_id"] != tmdb_id])


@router.get("/search/titles", response_model=list[TitleMatchOut])
async def search_titles(request: Request, q: str, media_type: str = "movie") -> list[dict]:
    """Look a title up on TMDB, for the "block a seed" picker.

    Owner only. Returns at most one match per query, TMDB's best guess, since the caller only needs a
    tmdb_id.
    """
    if media_type not in ("movie", "show"):
        raise HTTPException(status_code=422, detail="media_type must be 'movie' or 'show'")
    query = q.strip()
    if not query:
        return []
    # The requests-only context: a TMDB client without connecting to the PMS or building the LLM
    # curator, neither of which a title lookup needs.
    _config, tmdb = request.app.state.run_service.build_requests_context()
    if tmdb is None:
        raise HTTPException(status_code=503, detail="TMDB is not configured. Add an API key in Settings.")

    def lookup():
        return tmdb.search(query, media_type)

    try:
        found = await asyncio.get_running_loop().run_in_executor(None, lookup)
    except Exception as e:
        logger.warning("TMDB title search failed ({})", type(e).__name__)
        raise HTTPException(status_code=502, detail=redact(f"{type(e).__name__}: {e}")) from e
    if not found:
        return []
    date = found.get("release_date") or found.get("first_air_date") or ""
    return [
        {
            "tmdb_id": found.get("id"),
            "title": found.get("title") or found.get("name") or query,
            "media_type": media_type,
            "year": int(date[:4]) if date[:4].isdigit() else None,
        }
    ]


class UserPickOutcomeOut(PassthroughModel):
    """One title this person was recommended and then played."""

    tmdb_id: int
    media_type: str
    title: str
    #: The row that was showing it when they pressed play.
    row: str
    #: `finished` | `dropped` | `bounced` | `watching`. See `resolve_outcomes` — `watching` means
    #: either no percentage was ever observed, or it is too recent to call (`SETTLING_HOURS`).
    outcome: str
    #: How far in they got, or null when no live session ever measured it. Always null for a series:
    #: an episode's progress is not the show's.
    percent: int | None
    watched_at: str | None
    finished_at: str | None


@router.get("/{user_id}/outcomes", response_model=list[UserPickOutcomeOut])
def user_outcomes(user_id: int, request: Request) -> list[dict]:
    """What this person did with the picks they were given: finished, part-watched, or abandoned.

    Uses the same classification as the dashboard.
    """
    # Reuses resolve_outcomes so the user page and the dashboard cannot disagree about a title. A plain def
    # because resolve_outcomes is synchronous and walks the picks table; Starlette runs it in a worker thread.
    with request.app.state.sessions() as session:
        if session.get(User, user_id) is None:
            raise HTTPException(status_code=404, detail="user not found")
        outcomes = report_service.resolve_outcomes(session, None)
        # Filtered on the USER only. An extra `watched_at is not None` test here would be redundant with
        # `resolve_outcomes`' own gate for the ordinary case and wrong for
        # the rest: an entry it lets through — finished, never separately credited — is one the
        # dashboard counts and this page hid, so the two disagreed about the same title. One place
        # decides what an outcome is, and it is not this one.
        mine = [(key, entry) for key, entry in outcomes.items() if key[0] == user_id]
        namer = report_service.RowNamer(
            session, SettingsStore(session).get("row.name_template") or DEFAULT_ROW_TEMPLATE
        )
        # Newest first: "what did they just watch" is the question, not "what did they watch in 2019".
        #
        # Sorted on the DATETIME, with a floor — not on `str(...)`. Dropping the `watched_at` filter
        # above admitted one new class, finished-but-never-separately-credited, and those carry
        # `watched_at = None`. `str(None)` is `"None"`, which compares ABOVE every `"2026-…"`, so
        # reversed it sorted to the very top: an untimestamped row from any era announced as the most
        # recent thing they watched.
        floor = datetime.min.replace(tzinfo=UTC)
        mine.sort(key=lambda kv: utc(kv[1]["watched_at"] or kv[1]["finished_at"] or floor), reverse=True)
        return [
            {
                "tmdb_id": key[1],
                "media_type": key[2],
                "title": entry["title"],
                "row": namer.label(entry["row"], entry["library"]),
                "outcome": entry["outcome"],
                "percent": entry["percent"],
                "watched_at": iso_utc(entry["watched_at"]) if entry["watched_at"] else None,
                "finished_at": iso_utc(entry["finished_at"]) if entry["finished_at"] else None,
            }
            for key, entry in mine
        ]


@router.get("/{user_id}/runs", response_model=list[UserRunOut])
def user_runs(user_id: int, request: Request, limit: int = Query(15, ge=1, le=50)) -> list[dict]:
    """This person's recent run results: status, what changed, and the picks with their reasons."""
    with request.app.state.sessions() as session:
        if session.get(User, user_id) is None:
            raise HTTPException(status_code=404, detail="user not found")
        run_users = (
            session.query(RunUser)
            .options(defer(RunUser.trace))  # about 100 KB a run, and not part of this response
            .filter_by(user_id=user_id)
            .join(RunUser.run)
            .order_by(RunUser.run_id.desc())
            .limit(limit)
            .all()
        )
        out = []
        for ru in run_users:
            run = session.get(Run, ru.run_id)
            picks = session.query(PickRow).filter_by(user_id=user_id, run_id=ru.run_id).order_by(PickRow.rank).all()
            out.append(
                {
                    "run_id": ru.run_id,
                    "started_at": iso_utc(run.started_at) if run else None,
                    "finished_at": iso_utc(run.finished_at) if run else None,
                    "status": ru.status,
                    "error": ru.error,
                    # Why a non-failing outcome happened ("no watch history yet"). Without it a
                    # `skipped` reads as a failure, which is the opposite of what it means.
                    "reason": ru.reason or "",
                    "duration_ms": ru.duration_ms,
                    "run_status": run.status if run else None,
                    "dry_run": run.dry_run if run else False,
                    "diff": ru.diff or {},
                    "picks": [pick_dict(p) for p in picks],
                }
            )
        return out


@router.get("/{user_id}/runs/summary", response_model=UserRunsSummaryOut)
def user_runs_summary(user_id: int, request: Request) -> dict:
    """How many runs included this person, against how many there have been. A run is server-wide, so the pair
    is the honest figure.
    """
    with request.app.state.sessions() as session:
        if session.get(User, user_id) is None:
            raise HTTPException(status_code=404, detail="user not found")
        included = session.query(func.count(RunUser.user_id)).filter(RunUser.user_id == user_id).scalar() or 0
        total = session.query(func.count(Run.id)).scalar() or 0
        return {"included": included, "total": total}


@router.get("/{user_id}/history", response_model=list[WatchItemOut])
async def user_history(user_id: int, request: Request, limit: int = Query(25, ge=1, le=100)) -> list[dict]:
    """Recent watch history for this person, from Tautulli or Plex, the same source recommendations use."""

    def fetch():
        return request.app.state.run_service.user_history(user_id, limit=limit)

    try:
        rows = await asyncio.get_running_loop().run_in_executor(None, fetch)
    except Exception as e:
        # A PMS or plex.tv error can carry a tokened URL — redact before it reaches the response (rule 9).
        logger.warning("user-history fetch failed for user {} ({})", user_id, type(e).__name__)
        raise HTTPException(status_code=502, detail=redact(f"{type(e).__name__}: {e}")) from e
    if rows is None:
        raise HTTPException(status_code=404, detail="user not found")
    return rows


class HistoryMixItemOut(PassthroughModel):
    """One title in a person's history mix."""

    title: str
    year: int | None
    media_type: str
    tmdb_id: int | None  # None with no tmdb:// GUID — such a title cannot be blocked as a seed


class HistoryMixOut(PassthroughModel):
    """The titles one row's AI web search draws from a person's history this week, in their three groups."""

    recent: list[HistoryMixItemOut]
    favourites: list[HistoryMixItemOut]
    older: list[HistoryMixItemOut]
    favourite_count: int  # the effective count: how many favourites the row searches
    older_count: int


@router.get("/{user_id}/history-mix", response_model=HistoryMixOut)
async def user_history_mix(user_id: int, request: Request, collection_id: int = Query(..., ge=1)) -> dict:
    """This week's history mix for one person on one row: the recent, favourite and older titles it searches.

    Reads their live history from Plex, so the UI fetches it on demand rather than with the page.
    """
    state = request.app.state

    def build() -> dict:
        with state.sessions() as session:
            return row_history_mix(
                session,
                state.secrets,
                profile_for=state.run_service.profile_with_history,
                user_id=user_id,
                collection_id=collection_id,
            )

    try:
        return await asyncio.get_running_loop().run_in_executor(None, build)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except Exception as e:
        # A PMS error can carry a tokened URL — redact before it reaches the response (rule 9).
        logger.warning("history-mix fetch failed for user {} ({})", user_id, type(e).__name__)
        raise HTTPException(status_code=502, detail=redact(f"{type(e).__name__}: {e}")) from e


@router.get("/{user_id}/watched", response_model=WatchedPageOut)
async def user_watched(
    user_id: int,
    request: Request,
    q: str = Query("", max_length=200, description="Case-insensitive substring of the title."),
    media_type: str = Query("", pattern="^(movie|show)?$"),
    library: str = Query("", max_length=255, description="Display name of a Plex library; empty for all."),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict:
    """Search one person's watched set.

    Reads the local watched cache, so unlike `/history` it does not call Plex. It searches the whole set and
    shows the titles the recommender excludes. A title held in two libraries is merged and names both.
    """
    page = request.app.state.run_service.user_watched(
        user_id, q=q, media_type=media_type, library=library, limit=limit, offset=offset
    )
    if page is None:
        raise HTTPException(status_code=404, detail="user not found")
    return page


@router.post("/sync", response_model=UserSyncOut)
async def sync_users(request: Request) -> dict:
    """Pull shared and Home users, and the owner, from plex.tv into the users table. Safe to repeat.

    Queued as a `sync.users` job and run inline, so the button still returns counts. The job renames
    Shortlist collections on Plex when a display name has changed, so it waits for any run in flight.
    """
    # sync.users is a writer despite its name. The job runner's _claimable refuses to start a writer while a run
    # is in flight, and the runner holds plex_writer_lock() for the duration. Calling the function directly
    # bypassed both, so a rename mid-run could make a live row look orphaned, and converge deletes orphans.
    from shortlist.server.db.models import Job
    from shortlist.server.services.jobs import enqueue, run_pending

    state = request.app.state
    job_id = enqueue(state.sessions, "sync.users")
    await run_pending(state)
    with state.sessions() as session:
        job = session.get(Job, job_id)
        result = dict(job.result or {})
        # Read INSIDE the session. It worked outside only because the factory is
        # `expire_on_commit=False` and `close()` detaches without expiring — a property of the
        # factory, not of this code, and one that would turn into a DetachedInstanceError the day it
        # changed. `job` is never None (we just enqueued it), but reading it here says so.
        status = job.status if job is not None else "queued"
        error = job.error
    # A failed attempt leaves the job queued for a retry with its error set, so the status alone reads as
    # "waiting for a run".
    if error:
        raise HTTPException(status_code=502, detail=redact(error))
    # Still queued means a run holds the writer lock. The row stays, the worker retries — say so
    # rather than reporting a sync that has not happened yet.
    result.setdefault("added", 0)
    result.setdefault("updated", 0)
    result.setdefault("total", 0)
    result["queued"] = status in ("queued", "running")
    return result


#: Every table keyed to `users.id`, split by what Remove does with it. A new one must join a list.
ERASED_BY_USER_ID = (
    RowDeliverySnapshot,
    PickRow,
    SharedRowWatch,
    RunUser,
    WatchedTitle,
    WatchSyncState,
    ThemeHistory,
    CollectionUserOverride,
)
#: Kept: the only copy of their original share filters (plex-safety rule 2), what undoes a history transfer,
#: and the owner's choice of who a shared row is for.
KEPT_BY_USER_ID = (RestrictionSnapshotRow, WatchStateSnapshot, CollectionAudience)


def _erase_person(session: Session, user: User) -> dict[type, int]:
    """Delete what was recorded about a departed person, leaving what their rows and uninstall still need.

    The `users` row stays, with the account, slug and group codes that rows and share filters on the server
    resolve through, and the owner's settings (`manage_sharing`, request tags), so a re-invite keeps them.

    Returns:
        How many rows went from each table in `ERASED_BY_USER_ID`.
    """
    deleted = {
        model: session.query(model).filter(model.user_id == user.id).delete(synchronize_session=False)
        for model in ERASED_BY_USER_ID
    }
    for model in (WatchEvent, WatchSession):
        session.query(model).filter(model.plex_account_id == user.plex_account_id).delete(synchronize_session=False)
    session.query(RunLogLine).filter(RunLogLine.user_slug == user.slug).delete(synchronize_session=False)
    for candidate in session.query(RequestCandidate):
        if user.username in candidate.wanters:
            candidate.wanters = [name for name in candidate.wanters if name != user.username]
            candidate.demand = len(candidate.wanters)
        why = [entry for entry in candidate.why if entry.get("user") != user.username]
        if len(why) != len(candidate.why):
            candidate.why = why
    user.nickname = user.friendly_name = user.avatar_url = ""
    user.prefs = {}
    user.seerr_user_id, user.seerr_identity = 0, None
    return deleted


class RemovedOut(PassthroughModel):
    """What `DELETE /users/{id}` dropped. `user_id` is still valid: the person is archived, not deleted."""

    user_id: int
    picks_deleted: int
    runs_deleted: int


@router.delete("/{user_id}", response_model=RemovedOut)
async def remove_departed_user(user_id: int, request: Request) -> dict:
    """Archive someone Plex no longer has: erase their watching and run history and hide them from the list.

    The person's record stays, because it anchors their saved share filter snapshot, which uninstall
    restores from. Refused with 409 for anyone still on the share. Their share-filter excludes are not
    touched here; once their collection is gone, the next privacy pass prunes the dead label.
    """
    # restriction_snapshots is keyed to users.id with ON DELETE RESTRICT (migration 0055) and holds the only copy
    # of the account's original share filters (plex-safety rule 2). Uninstall skips any snapshot whose user row is
    # gone, so deleting the row would cost that person their restore. The prune runs under both guards in
    # sync_user_restrictions.
    state = request.app.state
    with state.sessions() as session:
        user = session.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=404, detail="user not found")
        if user.departed_at is None:
            raise HTTPException(
                status_code=409,
                detail=f"{user.display_name} still shares this server. Turn them off instead of removing them.",
            )
        deleted = _erase_person(session, user)
        picks, runs = deleted[PickRow], deleted[RunUser]
        user.removed_at = datetime.now(UTC)
        user.enabled = False
        session.add(
            Event(
                scope="user.removed",
                level="warning",
                message={
                    "user": user.username,
                    "slug": user.slug,
                    "picks_deleted": picks,
                    "runs_deleted": runs,
                    "at": datetime.now(UTC).isoformat(),
                },
            )
        )
        session.commit()
        logger.warning("{} removed by the owner — {} picks and {} run rows dropped", user.username, picks, runs)
        return {"user_id": user_id, "picks_deleted": picks, "runs_deleted": runs}
