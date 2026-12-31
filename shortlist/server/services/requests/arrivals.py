"""What people are owed for a title on their Watchlist: word that it was asked for, and word that it arrived.

`note` looks up what is still awaited and records each arrival once (`WatchlistTitle.arrival`). It then queues the
emails (`services/email/news.py`) and a new build of each person's From your watchlist row. Nothing here writes to Plex.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy.orm import Query, Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.server.db.models import Collection, Job, Run, User, WatchlistTitle
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services import jobs
from shortlist.server.services.requests.title_state import Key, owned_titles
from shortlist.server.settings_store import SettingsStore
from shortlist.server.text import count_of

ROW_JOB = "rows.watchlist"
EMAIL_JOB = "email.requests"
AWAITED, ARRIVED, DONE = "awaited", "arrived", "done"
#: The trigger of a run made because a title arrived.
TRIGGER = "arrival"
#: Titles that arrive one after another share a run.
_ROW_GAP = timedelta(minutes=10)
#: Word that a request came in is stale after this long.
_TELL_WITHIN = timedelta(hours=6)


def newly_asked(session: Session) -> Query[WatchlistTitle]:
    """Titles just added to a Watchlist, whose person has not been told so. Not the ones listed before Watchlist
    requests were on, or before that person's list could be read."""
    return session.query(WatchlistTitle).filter(
        WatchlistTitle.gone_at.is_(None),
        WatchlistTitle.asked_told_at.is_(None),
        WatchlistTitle.already_listed.is_(False),
        WatchlistTitle.before_switch.is_(False),
        WatchlistTitle.first_seen_at > datetime.now(UTC) - _TELL_WITHIN,
    )


def newly_arrived(session: Session) -> Query[WatchlistTitle]:
    """Titles that came into a library, whose person has not been told so."""
    return session.query(WatchlistTitle).filter(WatchlistTitle.gone_at.is_(None), WatchlistTitle.arrival == ARRIVED)


def stop_waiting(session: Session) -> None:
    """Nothing reads the Watchlists any more: a title that lands from here on is not told about, now or once they are
    read again. The caller commits."""
    session.query(WatchlistTitle).filter_by(arrival=AWAITED).update({"arrival": ""})


def copies(table: LibraryTable, keys: Iterable[Key], libraries: Iterable[str]) -> list[TitleRow]:
    """Every copy of these titles in these libraries: one can be a trailer, or hidden from somebody, and another not."""
    keys = list(keys)
    return [
        row
        for library in sorted(libraries)
        for media in MediaType
        for row in table.by_tmdb(media, [tmdb_id for kind, tmdb_id in keys if kind == media.value], (library,))
    ]


def really_there(plex: PlexClient, rows: Iterable[TitleRow]) -> list[TitleRow]:
    """Those of ``rows`` whose item holds the film or show itself. The copy of the libraries can take a trailer made
    to stand in for one, Shortlist's or another tool's, for the title until the trailer has its label."""
    rows = list(rows)
    items = plex.clip_items([row.rating_key for row in rows])
    return [row for row in rows if (item := items.get(row.rating_key)) and plex.holds_real_title(item)]


def _held(state: State, keys: set[Key]) -> set[Key] | None:
    """Which of these titles a library has now, or None when Plex could not be read."""
    owned = owned_titles(state, keys, refresh=False)
    if not owned:
        return owned
    try:
        ctx = state.run_service.build_context(dry_run=True, plex_only=True)
        rows = copies(ctx.library_table, owned, ctx.library_table.section_keys())
        return {(row.media.value, row.tmdb_id) for row in really_there(ctx.plex, rows)}
    except Exception as e:
        logger.warning("requests: what arrived could not be read ({})", describe_error(e))
        return None


def note(state: State, *, new: bool = False) -> None:
    """Record which awaited titles a library has now, and queue what follows.

    Args:
        state: The app state.
        new: The Watchlists were just read: look up the titles added since too, and queue any email still owed.
    """
    looked_up = ("", AWAITED) if new else (AWAITED,)
    with state.sessions() as session:
        rows = session.query(WatchlistTitle.media, WatchlistTitle.tmdb_id).filter(
            WatchlistTitle.gone_at.is_(None), WatchlistTitle.arrival.in_(looked_up)
        )
        keys = {(media, tmdb_id) for media, tmdb_id in rows.distinct()}
    # None when Plex could not be read: looked up again at the next change or check.
    owned = _held(state, keys) if keys else None
    if owned is None and not new:
        return
    with state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        people = set() if owned is None else _settle(session, looked_up, keys, owned)
        if people:
            _queue_rows(session, people)
        if people or (new and (newly_asked(session).first() or newly_arrived(session).first())):
            _queue_email(session)
        session.commit()


def _settle(session: Session, looked_up: tuple[str, ...], keys: set[Key], owned: set[Key]) -> set[int]:
    """Record what the look-up found. Returns whom a title arrived for."""
    people: set[int] = set()
    rows = session.query(WatchlistTitle).filter(WatchlistTitle.gone_at.is_(None), WatchlistTitle.arrival.in_(looked_up))
    for row in rows:
        key = (row.media, row.tmdb_id)
        if key not in keys:
            continue  # listed while the libraries were asked
        if key not in owned:
            row.arrival = AWAITED
        elif row.arrival == AWAITED:
            row.arrival, row.arrived_at = ARRIVED, datetime.now(UTC)
            people.add(row.user_id)
        else:
            row.arrival = DONE
    session.flush()
    return people


def _queue_email(session: Session) -> None:
    if session.query(Job.id).filter_by(kind=EMAIL_JOB, status="queued").first() is None:
        jobs.enqueue_in_session(session, EMAIL_JOB)


def _queue_rows(session: Session, people: set[int]) -> None:
    """Queue a build of the From your watchlist rows of ``people``, together with the one already waiting."""
    if session.query(Collection.id).filter(Collection.enabled, Collection.watchlist_row).first() is None:
        return
    waiting = session.query(Job).filter_by(kind=ROW_JOB, status="queued").first()
    if waiting is None:
        jobs.enqueue_in_session(session, ROW_JOB, {"people": sorted(people)})
    else:
        waiting.payload = {"people": sorted({*waiting.payload["people"], *people})}


async def build_rows(state: State, payload: dict) -> dict:
    """The ``rows.watchlist`` job: one run of the From your watchlist rows, for whoever a title arrived for. The queue
    starts it only when no run is going (`jobs._WAITS_FOR_A_RUN`).

    Raises:
        JobPostponed: The last of these runs was moments ago.
    """
    with state.sessions() as session:
        if force_dry_run() or SettingsStore(session).get("paused_all"):
            return {"detail": "Safe mode is on or runs are paused, so no row was built", "quiet": True}
        wanted = User.id.in_(payload["people"])
        people = [user_id for (user_id,) in session.query(User.id).filter(wanted, *BUILT_FOR)]
        of_kind = session.query(Collection.id).filter(Collection.enabled, Collection.watchlist_row)
        rows = [row_id for (row_id,) in of_kind]
        recent = session.query(Run.id).filter(Run.trigger == TRIGGER, Run.started_at > datetime.now(UTC) - _ROW_GAP)
        too_soon = recent.first() is not None
    if not people or not rows:
        return {"detail": "Nobody's row needs it", "quiet": True}
    if too_soon:
        raise jobs.JobPostponed("the last one was moments ago")
    await state.run_service.start_run(trigger=TRIGGER, dry_run=False, user_ids=people, collection_ids=rows)
    return {"detail": f"Started a run for {count_of(len(people), 'person', 'people')}"}
