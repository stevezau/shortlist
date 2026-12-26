"""Refresh rows soon after someone finishes something (`Collection.triggers`).

The listener calls `note_finish` when a session ends. The `rows.watch_refresh` job decides which rows that
owes and records each as a "waiting" `row_refreshes` entry, so a restart forgets nothing. `tick` starts ONE
contents-only run (`engine.refresh`) for whatever is due, and `settle` records how each entry ended. Nothing here
writes to Plex: only that run does, through `RunService` and the Plex writer lock like every other run.
"""

from __future__ import annotations

import asyncio
import functools
import weakref
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.breaker import Breaker
from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.models import SHARED_SLUG_PREFIX, MediaType, RunReport, WatchedItem
from shortlist.engine.timestamps import parse_iso_utc
from shortlist.server.db.models import (
    Collection,
    CollectionUserOverride,
    Job,
    RowRefresh,
    Run,
    RunSharedRow,
    RunUser,
    User,
)
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.rows.delivery_snapshots import current_snapshots
from shortlist.server.services.themes.theme_rotation import (
    audience_users,
    call_once,
    rotating_users,
    target_lock,
)
from shortlist.server.settings_store import SettingsStore

#: The run trigger of a refresh. Runs with it are left out of the run list and of "last run".
TRIGGER = "watch"
JOB_KIND = "rows.watch_refresh"
TICK_JOB_ID = "watch-refresh"
#: A run starts this long after the newest finish, so people stopping together share one run.
SETTLE = timedelta(seconds=60)
#: ...but never later than this after the oldest one.
MAX_WAIT = timedelta(minutes=5)
#: A finished title is counted as watched for this long, while the history source may not list it yet.
FINISH_KEPT = timedelta(hours=24)
#: Least time between refreshes of one row for one person, when the row names none (`trigger_gap_minutes`).
_GAP_MINUTES = {"per_person": 10, "shared": 60, "agent": 720}
_BUSY = ("queued", "running")
#: Jobs owed after a run was cut short. A refresh waits for them: while a run is going, neither can start.
_RUN_LEFTOVERS = ("privacy.sync", "run.promote")
_DONE = ("done", "unchanged", "skipped")
_BUSY_RETRY = timedelta(seconds=15)
#: A refresh whose run never reported back is tried again once.
_TRIES = 2
_FINISHES_KEPT = 10
#: Biggest first: what a refresh is recorded as when one finish was several of these.
_EVENTS = ("finished_show", "finished_season", "finished_episode", "finished_film")

_safe_mode_said = False
_TICKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _now() -> datetime:
    return datetime.now(UTC)


def refreshable(row: Collection) -> bool:
    """Whether a watch may refresh this row at all."""
    return bool(row.enabled and row.triggers and not row.movie_night and not row.trailer_row)


def has_triggers(session: Session) -> bool:
    """The one cheap check a server with no triggers pays for each finished playback."""
    return any(session.scalars(select(Collection.triggers).where(Collection.enabled.is_(True))))


def gap_of(row: Collection) -> timedelta:
    kind = "agent" if row.theme_mode == "agent" else "shared" if row.build == "shared" else "per_person"
    return timedelta(minutes=row.trigger_gap_minutes or _GAP_MINUTES[kind])


def note_finish(
    sessions, *, account_id: int, rating_key: int, show_rating_key: int | None, media_type: str, at: datetime
) -> bool:
    """Queue the decision for one finished playback. True when a job was queued.

    Args:
        sessions: The session factory.
        account_id: The plex.tv account that watched.
        rating_key: The film or episode.
        show_rating_key: The show, for an episode.
        media_type: Plex's ``movie`` or ``episode``; anything else is ignored.
        at: When the playback was last seen.
    """
    global _safe_mode_said
    if media_type not in ("movie", "episode") or (media_type == "episode" and not show_rating_key):
        return False
    with sessions() as session:
        if not has_triggers(session):
            return False
    if force_dry_run():
        if not _safe_mode_said:
            _safe_mode_said = True
            logger.info("watch refresh: safe mode is on, so finishing something refreshes no row")
        return False
    jobs.enqueue(
        sessions,
        JOB_KIND,
        {
            "account_id": account_id,
            "rating_key": rating_key,
            "show_rating_key": show_rating_key,
            "media_type": media_type,
            "at": at.isoformat(),
        },
    )
    return True


# -- deciding -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Facts:
    """What is known about one finished playback."""

    tmdb_id: int | None
    title: str
    year: int | None
    section_key: str
    genres: tuple[str, ...]


def _title_facts(state, rating_key: int) -> _Facts | None:
    """The film's or show's facts from the searchable library copy, or from Plex for one added since."""
    library = state.run_service.library_table
    rows = library.get([rating_key]) if library is not None else []
    if rows:
        row = rows[0]
        return _Facts(row.tmdb_id, row.title, row.year, row.section_key, tuple(row.genres.split("\n")))
    plex = state.run_service.build_context(dry_run=True, plex_only=True).plex
    found = plex.title_facts(rating_key)
    if found is None or found["section_key"] in plex.trailer_library_keys:
        return None  # a trailer clip stands in for a title nobody has watched
    return _Facts(
        found["tmdb_id"], found["title"], found["year"], found["section_key"], tuple(found.get("genres") or ())
    )


def _show_counts(state, user_id: int, episode_key: int, show_key: int, *, season: bool) -> tuple[int, int, bool]:
    """(episodes of the show they have watched, counting this one; episodes held; whether this was the last one
    they had left of its season). (1, 0, False) when unreadable; the season is read only when ``season``.
    """
    try:
        ctx = state.run_service.build_context(dry_run=True, plex_only=True)
        with state.sessions() as session:
            profiles = state.run_service.enabled_profiles(session, [user_id])
        token = ctx.history_source.server_token_for(profiles[0]) if profiles else None
        if not token:
            return 1, 0, False
        theirs = ctx.plex.as_account(token)
        try:
            viewed_this = theirs.watch_counts(episode_key)[0]
            _, watched, held = theirs.watch_counts(show_key)
            season_done = season and theirs.season_finished(show_key, episode_key)
        finally:
            theirs.close()
    except Exception as e:
        logger.warning("watch refresh: could not read how much of the show they have watched ({})", type(e).__name__)
        return 1, 0, False
    # Plex may not have counted the episode yet.
    return max(watched + (0 if viewed_this else 1), 1), held, season_done


def _matching_triggers(row: Collection, events: set[str], facts: _Facts, *, in_row: bool) -> list[str]:
    """The events of this row's triggers that this finish satisfies, biggest first.

    A stored trigger may predate `genre_rule`, `any_library` and `in_row`.
    """
    genres = {g.casefold() for g in facts.genres}
    matched = set()
    for trigger in row.triggers or []:
        listed = {str(g).casefold() for g in trigger.get("genres") or []}
        libraries = set()
        if not trigger.get("any_library"):
            libraries = {str(k) for k in trigger.get("libraries") or row.library_keys or []}
        if (
            trigger.get("event") in events
            and (not listed or bool(listed & genres) != (trigger.get("genre_rule") == "except"))
            and (not libraries or facts.section_key in libraries)
            and (in_row or not trigger.get("in_row"))
        ):
            matched.add(trigger["event"])
    return sorted(matched, key=_EVENTS.index)


def _was_in_row(session: Session, row: Collection, user_id: int, finish: dict) -> bool:
    """Whether the finished title was in this row as last delivered to this person (or in the shared row)."""
    shared = row.build == "shared"
    return any(
        (item.get("tmdb_id") == finish["tmdb_id"] and item.get("media_type") == finish["media"])
        or item.get("rating_key") == finish["rating_key"]
        for snapshot in current_snapshots(session, user_id=None if shared else user_id)
        if snapshot.collection_slug == row.slug and snapshot.shared == shared
        for item in snapshot.picks
    )


def _holds_kind(state, rows: list[Collection], media: MediaType, section_key: str) -> set[int]:
    """The ids of the rows with a library of this kind to build in.

    Plex is asked only for a row whose chosen libraries do not include the one just watched from.
    """
    unsure = [r for r in rows if r.library_keys and section_key not in {str(k) for k in r.library_keys}]
    held = {r.id for r in rows} - {r.id for r in unsure}
    if unsure:
        plex = state.run_service.build_context(dry_run=True, plex_only=True).plex
        of_kind = {str(s.key) for s in plex.sections() if section_kind(s) is media}
        held |= {r.id for r in unsure if of_kind & {str(k) for k in r.library_keys}}
    return held


def _rows_for(session: Session, user: User, media: MediaType) -> list[Collection]:
    """The rows with triggers that build this kind of title for this person."""
    muted = set(
        session.scalars(
            select(CollectionUserOverride.collection_id).where(
                CollectionUserOverride.user_id == user.id, CollectionUserOverride.muted.is_(True)
            )
        )
    )
    return [
        row
        for row in session.scalars(select(Collection).where(Collection.enabled.is_(True)).order_by(Collection.id))
        if refreshable(row)
        and row.id not in muted
        and row.media in (media.value, "both")
        and any(member.id == user.id for member in audience_users(session, row))
    ]


def _eligible(session: Session, user: User | None) -> bool:
    """Whether runs build for this person now."""
    return (
        user is not None
        and not (user.prefs or {}).get("paused")
        and not (user.restricted and user.restriction_profile)
        and session.scalar(select(User.id).where(User.id == user.id, *BUILT_FOR)) is not None
    )


def decide(state, payload: dict) -> str:
    """The `rows.watch_refresh` job: record which rows one finish owes a refresh. Reads only."""
    if force_dry_run():
        return "Safe mode is on, so no row is refreshed"
    episode = payload["media_type"] == "episode"
    media = MediaType.SHOW if episode else MediaType.MOVIE
    with state.sessions() as session:
        if SettingsStore(session).get("paused_all"):
            return "All runs are paused"
        user = session.scalar(select(User).where(User.plex_account_id == payload["account_id"]))
        if not _eligible(session, user):
            return "Nobody rows are built for watched that"
        user_id = user.id
        rows = _rows_for(session, user, media)
        if not rows:
            return "No row refreshes on that"
        wanted = {t.get("event") for row in rows for t in row.triggers}
    title_key = payload["show_rating_key"] if episode else payload["rating_key"]
    facts = _title_facts(state, title_key)
    if facts is None:
        return "Plex no longer has that title, or it was a trailer clip"
    events = {"finished_episode"} if episode else {"finished_film"}
    viewed, held = (None, None)
    if episode:
        viewed, held, season_done = _show_counts(
            state, user_id, payload["rating_key"], title_key, season="finished_season" in wanted
        )
        show_done = bool(held) and viewed >= held
        if show_done:
            events.add("finished_show")
        if show_done or season_done:
            events.add("finished_season")
    finish = {
        "user_id": user_id,
        "tmdb_id": facts.tmdb_id,
        "media": media.value,
        "rating_key": title_key,
        "section_key": facts.section_key,
        "title": facts.title,
        "year": facts.year,
        "viewed": viewed,
        "held": held,
        "at": payload["at"],
    }
    holds = _holds_kind(state, rows, media, facts.section_key)
    owed = 0
    with state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # a tick claims these same entries
        for row in session.scalars(select(Collection).where(Collection.id.in_(holds))):
            in_row = any(t.get("in_row") for t in row.triggers) and _was_in_row(session, row, user_id, finish)
            matched = _matching_triggers(row, events, facts, in_row=in_row)
            if not matched:
                continue
            owed += 1
            _wait(session, row, None if row.build == "shared" else user_id, matched, finish)
        session.commit()
    if owed:
        arm_if_owed(state)  # for the soonest due, so a steady stream of finishes cannot postpone a run
    return f"{owed} row(s) to refresh" if owed else "No row refreshes on that"


def _wait(session: Session, row: Collection, user_id: int | None, events: list[str], finish: dict) -> None:
    """Add the finish to the row's one waiting entry for this person, making it when there is none."""
    entry = session.scalars(
        select(RowRefresh).where(
            RowRefresh.collection_id == row.id,
            RowRefresh.user_id.is_(None) if user_id is None else RowRefresh.user_id == user_id,
            RowRefresh.status == "waiting",
        )
    ).first()
    if entry is None:
        entry = RowRefresh(collection_id=row.id, user_id=user_id, status="waiting", cause={})
        session.add(entry)
    same = (finish["user_id"], finish["rating_key"])
    finishes = [f for f in entry.cause.get("finishes", []) if (f["user_id"], f["rating_key"]) != same]
    entry.cause = {
        **entry.cause,
        "event": events[0],
        "title": finish["title"],
        "year": finish["year"],
        "finishes": [*finishes, finish][-_FINISHES_KEPT:],
        # Kept apart from the finishes, whose list is cut short: a later run of films must not drop the show.
        "media": sorted({*entry.cause.get("media", []), finish["media"]}),
        # A newer finish wants its own list from an agent row.
        "listed": False,
    }
    entry.at = _now()


# -- starting -------------------------------------------------------------------------------------


def _finish_times(entry: RowRefresh) -> list[datetime]:
    return [at for f in entry.cause.get("finishes", []) if (at := parse_iso_utc(f.get("at")))] or [entry.at]


def _close(session: Session, entry: RowRefresh, status: str, reason: str, *, ran: bool = False, **counts) -> None:
    """End an entry and audit it (plex-safety rule 10). The audit names no title."""
    entry.status = status
    entry.added, entry.removed = counts.get("added", 0), counts.get("removed", 0)
    entry.cause = {**entry.cause, "reason": reason, "ran": ran}
    entry.at = _now()
    add_audit(
        session,
        "row.refresh",
        "info",
        run_id=entry.cause.get("run_id"),
        collection_id=entry.collection_id,
        user_id=entry.user_id,
        status=status,
        added=entry.added,
        removed=entry.removed,
        reason=reason,
    )


def _reconcile(session: Session) -> None:
    """Entries marked running whose run is over without having reported them: try once more, or give up."""
    for entry in session.scalars(select(RowRefresh).where(RowRefresh.status == "running")):
        run_id = entry.cause.get("run_id")
        run = session.get(Run, run_id) if run_id else None
        if run is not None and run.status in _BUSY:
            continue
        cancelled = run is not None and bool((run.stats or {}).get("cancel_requested"))
        if cancelled or entry.cause.get("tries", 0) >= _TRIES:
            _close(session, entry, "skipped", "The refresh did not finish. The next run updates the row.")
        else:
            entry.status = "waiting"


def _rebuilt_since(session: Session, row: Collection, user_id: int | None, since: datetime) -> bool:
    """Whether another run started after ``since`` and built this row (for this person)."""
    runs = session.scalars(
        select(Run.id).where(Run.trigger != TRIGGER, Run.status == "ok", Run.dry_run.is_(False), Run.started_at > since)
    ).all()
    if not runs:
        return False
    if user_id is None:
        query = select(RunSharedRow.run_id).where(
            RunSharedRow.run_id.in_(runs), RunSharedRow.collection_slug == row.slug, RunSharedRow.status == "ok"
        )
        return session.scalars(query).first() is not None
    reports = session.scalars(
        select(RunUser.breakdown).where(RunUser.run_id.in_(runs), RunUser.user_id == user_id, RunUser.status == "ok")
    )
    return any(entry.get("row_slug") == row.slug for breakdown in reports for entry in breakdown or [])


def _due_at(session: Session, row: Collection, entry: RowRefresh) -> datetime:
    """When a waiting entry may run: once its finishes have settled and the row's gap is over."""
    times = _finish_times(entry)
    due = min(max(times) + SETTLE, min(times) + MAX_WAIT)
    earlier = session.scalars(
        select(RowRefresh)
        .where(
            RowRefresh.collection_id == row.id,
            RowRefresh.user_id.is_(None) if entry.user_id is None else RowRefresh.user_id == entry.user_id,
            RowRefresh.status.in_(_DONE),
        )
        .order_by(RowRefresh.at.desc())
        .limit(20)
    )
    ran = next((old.at for old in earlier if old.cause.get("ran")), None)
    return due if ran is None else max(due, ran + gap_of(row))


@dataclass(frozen=True)
class _Due:
    """One entry claimed for this tick's run."""

    entry_id: int
    row_id: int
    user_id: int | None
    agent_scope: str | None
    title: str
    year: int | None
    listed: bool


def _must_wait(session: Session) -> bool:
    """Whether a run is going, or work a run left behind has to go first."""
    leftovers = select(Job.id).where(Job.kind.in_(_RUN_LEFTOVERS), Job.status.in_(_BUSY)).limit(1)
    running = select(Run.id).where(Run.status.in_(_BUSY)).limit(1)
    return session.scalar(running) is not None or session.scalar(leftovers) is not None


def _claim_due(sessions, now: datetime) -> list[_Due]:
    """Mark every due entry running and return them; drop the ones nothing is owed for any more."""
    with sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # `decide` adds finishes to these same entries
        _reconcile(session)
        if SettingsStore(session).get("paused_all") or _must_wait(session):
            session.commit()
            return []
        due: list[_Due] = []
        for entry in session.scalars(select(RowRefresh).where(RowRefresh.status == "waiting").order_by(RowRefresh.id)):
            row = session.get(Collection, entry.collection_id)
            if row is None or not refreshable(row):
                _close(session, entry, "skipped", "The row no longer refreshes when someone watches.")
                continue
            if entry.user_id is not None and not _eligible(session, session.get(User, entry.user_id)):
                _close(session, entry, "skipped", "Rows are not being built for them right now.")
                continue
            if entry.user_id is not None and all(u.id != entry.user_id for u in rotating_users(session, row)):
                _close(session, entry, "skipped", "They no longer get this row.")
                continue
            if _rebuilt_since(session, row, entry.user_id, max(_finish_times(entry))):
                _close(session, entry, "skipped", "A later run already rebuilt this row.")
                continue
            if _due_at(session, row, entry) > now:
                continue
            entry.status = "running"
            entry.cause = {**entry.cause, "tries": entry.cause.get("tries", 0) + 1, "run_id": None}
            due.append(
                _Due(
                    entry.id,
                    row.id,
                    entry.user_id,
                    row.agent_scope if row.theme_mode == "agent" else None,
                    entry.cause.get("title", ""),
                    entry.cause.get("year"),
                    bool(entry.cause.get("listed")),
                )
            )
        session.commit()
        return due


def _make_agent_lists(state, due: list[_Due]) -> None:
    """A new list for each due agent row, before the run that delivers it.

    The same spending rules as the schedule: a paused row makes none, three failures in a row wait out the row's
    days, and once the provider stops answering the rest keep their list. A row for everyone is never told who
    watched or what.
    """
    # Imported here: the agent package reaches back into the runs service.
    from shortlist.server.services.agents import records
    from shortlist.server.services.agents.lists import AgentDeps, backing_off, deps_from, make_list, note_answer

    wanted = [d for d in due if d.agent_scope is not None and not d.listed]
    if not wanted:
        return
    base = deps_from(state)
    deps = AgentDeps(base.sessions, base.secrets, call_once(base.tools), base.library, base.profile_for)
    breaker = Breaker()
    for item in wanted:
        user_id = item.user_id if item.agent_scope == "person" else None
        note = ""
        try:
            with target_lock(item.row_id, user_id or 0):
                with deps.sessions() as session:
                    row = session.get(Collection, item.row_id)
                    if row is not None and backing_off(session, row, user_id, _now()):
                        note = "Its AI has failed several times in a row, so it kept its list."
                    elif breaker.open:
                        note = "The AI provider isn't answering, so it kept its list."
                    else:
                        run_id = records.claim(session, collection_id=item.row_id, user_id=user_id, cause="event")
                if not note:
                    finished = (item.title, item.year) if user_id is not None and item.title else None
                    result = make_list(deps, run_id, finished=finished)
                    note_answer(breaker, result)
                    if result.status != "ok":
                        note = result.error
        except Exception as e:
            logger.warning("watch refresh: row {} kept its list ({})", item.row_id, type(e).__name__)
            note = "A new list could not be made, so it kept its list."
        with deps.sessions() as session:
            entry = session.get(RowRefresh, item.entry_id)
            if entry is not None:
                entry.cause = {**entry.cause, "listed": True, "note": note}
                session.commit()


def _put_back(sessions, ids: list[int]) -> None:
    """A claimed entry whose run could not start yet: it waits, and the attempt does not count."""
    with sessions() as session:
        for entry in session.scalars(select(RowRefresh).where(RowRefresh.id.in_(ids), RowRefresh.status == "running")):
            entry.status = "waiting"
            entry.cause = {**entry.cause, "tries": max(0, entry.cause.get("tries", 1) - 1)}
        session.commit()


def _busy(sessions) -> bool:
    with sessions() as session:
        return _must_wait(session)


async def tick(state) -> None:
    """Start one run for everything due, then arm the next tick for what is still owed."""
    lock = _TICKS.setdefault(asyncio.get_running_loop(), asyncio.Lock())
    if lock.locked() or force_dry_run():
        return  # the tick that holds the lock arms the next one
    async with lock:
        try:
            await _start_due(state)
        except Exception:
            logger.exception("watch refresh: could not start; the next tick tries again")
        finally:
            await asyncio.to_thread(arm_if_owed, state, _BUSY_RETRY)


async def _start_due(state) -> None:
    sessions = state.sessions
    due = await asyncio.to_thread(_claim_due, sessions, _now())
    if not due:
        return
    ids = [d.entry_id for d in due]
    try:
        await asyncio.to_thread(_make_agent_lists, state, due)
        # A run that started while the agent worked goes first.
        if await asyncio.to_thread(_busy, sessions):
            await asyncio.to_thread(_put_back, sessions, ids)
            return
        # A shared row counts everybody's history, so its run cannot be narrowed to who finished something.
        people = {d.user_id for d in due if d.user_id is not None}
        user_ids = None if any(d.user_id is None for d in due) else sorted(people)
        run_id = await state.run_service.start_run(
            trigger=TRIGGER,
            dry_run=False,
            user_ids=user_ids,
            collection_ids=sorted({d.row_id for d in due}),
            refresh_ids=ids,
        )
    except BaseException:
        await asyncio.to_thread(_put_back, sessions, ids)
        raise
    logger.info("watch refresh: run {} started for {} row refresh(es)", run_id, len(ids))


def arm(state, delay: timedelta) -> None:
    """Schedule one tick ``delay`` from now, replacing any already scheduled.

    One-off jobs rather than an interval, so a server with nothing owed does nothing at all.
    """
    scheduler = getattr(state, "scheduler", None)
    if scheduler is None:  # an app started without background services
        return
    scheduler.add_job(
        functools.partial(tick, state),
        "date",
        run_date=_now() + delay,
        id=TICK_JOB_ID,
        name=TICK_JOB_ID,
        replace_existing=True,
        misfire_grace_time=None,
        max_instances=3,
    )


def _next_delay(sessions, busy_retry: timedelta) -> timedelta | None:
    """How long until something is owed again, or None when nothing is."""
    with sessions() as session:
        entries = session.scalars(select(RowRefresh).where(RowRefresh.status.in_(("waiting", "running")))).all()
        if not entries:
            return None
        if any(e.status == "running" for e in entries) or _must_wait(session):
            return busy_retry
        if SettingsStore(session).get("paused_all"):
            return timedelta(minutes=5)
        due = [_due_at(session, row, e) for e in entries if (row := session.get(Collection, e.collection_id))]
        wait = min(due, default=_now()) - _now()
    return min(max(wait, timedelta(seconds=2)), timedelta(hours=1))


def arm_if_owed(state, busy_retry: timedelta = _BUSY_RETRY) -> None:
    """Arm a tick when a refresh is waiting: at boot, and after each tick."""
    try:
        if (delay := _next_delay(state.sessions, busy_retry)) is not None:
            arm(state, delay)
    except Exception as e:
        logger.warning("watch refresh: could not schedule the next check ({})", type(e).__name__)


# -- the run's side -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Plan:
    """What one refresh run is for."""

    #: (person's slug, row slug), with "" for a shared row (`EngineConfig.refresh_targets`).
    targets: frozenset[tuple[str, str]]
    #: Person's slug -> what they just finished (`EngineContext.just_watched`).
    just_watched: dict[str, list[WatchedItem]]
    #: Target -> the kinds of title finished (`EngineConfig.refresh_media`).
    media: dict[tuple[str, str], frozenset[MediaType]]


def _watched_item(finish: dict) -> WatchedItem:
    show = finish["media"] == MediaType.SHOW.value
    return WatchedItem(
        title=finish["title"],
        media_type=MediaType(finish["media"]),
        watched_at=parse_iso_utc(finish["at"]) or _now(),
        tmdb_id=finish["tmdb_id"],
        year=finish["year"],
        rating_key=finish["rating_key"],
        section_key=finish["section_key"],
        watch_count=finish["viewed"] or 1,
        viewed_leaf_count=(finish["viewed"] or 1) if show else None,
        leaf_count=(finish["held"] or None) if show else None,
    )


def plan(session: Session, entry_ids: list[int]) -> Plan:
    """The targets of a run, and what each person finished lately, on any row."""
    entries = session.scalars(select(RowRefresh).where(RowRefresh.id.in_(entry_ids))).all()
    slugs = {i: slug for i, slug in session.execute(select(User.id, User.slug))}
    rows = {i: slug for i, slug in session.execute(select(Collection.id, Collection.slug))}
    media: dict[tuple[str, str], frozenset[MediaType]] = {}
    targets = set()
    for e in entries:
        if e.collection_id not in rows or (e.user_id is not None and e.user_id not in slugs):
            continue
        target = ("" if e.user_id is None else slugs[e.user_id], rows[e.collection_id])
        targets.add(target)
        if kinds := {MediaType(kind) for kind in e.cause.get("media", [])}:
            media[target] = media.get(target, frozenset()) | kinds
    watched: dict[str, dict[tuple, WatchedItem]] = {}
    recent = session.scalars(select(RowRefresh).where(RowRefresh.at > _now() - FINISH_KEPT).order_by(RowRefresh.id))
    for entry in {e.id: e for e in [*recent, *entries]}.values():
        for finish in entry.cause.get("finishes", []):
            item = _watched_item(finish)
            if (slug := slugs.get(finish["user_id"])) is None or item.watched_at < _now() - FINISH_KEPT:
                continue
            key = (item.media_type, item.rating_key)
            held = watched.setdefault(slug, {}).get(key)
            if held is None or (held.viewed_leaf_count or 0, held.watched_at) < (
                item.viewed_leaf_count or 0,
                item.watched_at,
            ):
                watched[slug][key] = item
    return Plan(frozenset(targets), {slug: list(items.values()) for slug, items in watched.items()}, media)


def settle(sessions, run_id: int, report: RunReport | None, *, interrupted: bool = False) -> None:
    """Record how each entry of a run ended.

    Args:
        sessions: The session factory.
        run_id: The run.
        report: What it did, or None when it failed.
        interrupted: A restart cut the run short, so an entry it never reached waits for the next one.
    """
    with sessions() as session:
        entries = [
            e
            for e in session.scalars(select(RowRefresh).where(RowRefresh.status == "running"))
            if e.cause.get("run_id") == run_id
        ]
        if not entries:
            return
        reports = {} if report is None else {u.slug: u for u in report.users}
        for entry in entries:
            row = session.get(Collection, entry.collection_id)
            person = None if entry.user_id is None else session.get(User, entry.user_id)
            if row is None:
                continue
            slug = f"{SHARED_SLUG_PREFIX}_{row.slug}" if entry.user_id is None else getattr(person, "slug", "")
            built = reports.get(slug)
            if built is None and interrupted:
                entry.status = "waiting"
                continue
            note = entry.cause.get("note", "")
            if built is None:
                failed = "The refresh run failed." if report is None else "The refresh did not reach this row."
                _close(session, entry, "skipped", failed, ran=True)
                continue
            written = [b for b in built.breakdown if b.get("row_slug") == row.slug]
            left = built.left_alone.get(row.slug, "")
            if written:
                added = sum(len(b.get("added") or []) for b in written)
                removed = sum(len(b.get("removed") or []) for b in written)
                status = "done" if added or removed else "unchanged"
                reason = " ".join(filter(None, (note, left)))
                _close(session, entry, status, reason, ran=True, added=added, removed=removed)
            else:
                why = left or built.error or built.reason or "Nothing to put in this row, so it was left as it was."
                _close(session, entry, "skipped", " ".join(filter(None, (note, why))), ran=True)
        session.commit()


def prune(session: Session, retention_months: int) -> int:
    """Delete finished refresh records older than the run history limit. 0 = keep them all."""
    if retention_months <= 0:
        return 0
    cutoff = _now() - timedelta(days=retention_months * 30)
    return (
        session.query(RowRefresh)
        .filter(RowRefresh.status.in_(_DONE), RowRefresh.at < cutoff)
        .delete(synchronize_session=False)
    )
