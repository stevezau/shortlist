"""The `agent_runs` rows: what each attempt looked up, what it cost and how it ended."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from shortlist.engine.agent.loop import AgentResult, built_step
from shortlist.engine.models import title_with_year
from shortlist.server.db.models import AgentRun, User, iso_utc

#: Kept for each row and person, and for tries.
RUNS_KEPT = 10
#: A try can name what a person watched, and only the page it was made on reads it back.
TRIES_KEPT_FOR = timedelta(days=30)
RUNS_LISTED = 30
#: This many scheduled runs in a row that spent tokens and made nothing, and the schedule waits out the interval.
FAILING_AFTER = 3
INTERRUPTED = "Shortlist restarted before this finished."
#: The cause of a run that looks for ideas for new rows. It is about no row, and `services.ideas` reads it back.
IDEAS = "ideas"
_ERROR_MAX = 255

#: Runs this process is working on, id -> (row, person, cause). A "running" row not in here was cut off.
_ACTIVE: dict[int, tuple[int | None, int | None, str]] = {}
_GUARD = threading.Lock()


class Busy(RuntimeError):
    """A list is already being made, so this one was not started."""


def claim(session: Session, *, collection_id: int | None, user_id: int | None, cause: str) -> int:
    """Insert a "running" row and commit it.

    Raises:
        Busy: an owner asked for a second "Try it" at once, or a second list for one row and person.
    """
    with _GUARD:
        for running_row, running_user, running_cause in _ACTIVE.values():
            if cause == "try" and running_cause == "try":
                raise Busy("Another try is still running. Wait for it to finish.")
            if cause == IDEAS and running_cause == IDEAS:
                raise Busy("Shortlist is already looking for ideas.")
            if cause == "owner" and running_cause != "try" and (running_row, running_user) == (collection_id, user_id):
                raise Busy("A list is already being made for this row.")
        run = AgentRun(
            collection_id=collection_id,
            user_id=user_id,
            status="running",
            cause=cause,
            idea="",
            steps=[],
            tokens=0,
        )
        session.add(run)
        session.commit()
        _ACTIVE[run.id] = (collection_id, user_id, cause)
        return run.id


def release(run_id: int) -> None:
    with _GUARD:
        _ACTIVE.pop(run_id, None)


def progress(sessions: Callable[[], Session], run_id: int, result: AgentResult) -> None:
    """Save what a run has looked up so far, for the page watching it. Never raises: only `finish` matters."""
    try:
        with sessions() as session:
            run = session.get(AgentRun, run_id)
            if run is not None and run.status == "running":
                run.steps = list(result.steps)
                run.tokens = result.tokens
                session.commit()
    except SQLAlchemyError as e:
        logger.warning("agent row: could not save progress ({})", type(e).__name__)


def finish(session: Session, run_id: int, result: AgentResult, *, theme_id: int | None = None) -> None:
    """Record how a run ended. The caller owns the commit; a run whose row was deleted is gone with it."""
    run = session.get(AgentRun, run_id)
    if run is None:
        return
    run.status = result.status
    run.idea = result.idea
    run.steps = list(result.steps)
    run.tokens = result.tokens
    run.error = result.error[:_ERROR_MAX] or None
    run.theme_id = theme_id
    run.finished_at = datetime.now(UTC)


@dataclass(frozen=True)
class LastList:
    name: str
    idea: str
    made_at: datetime
    #: Its titles with their year, best first.
    titles: tuple[str, ...] = ()


def _built(run: AgentRun) -> dict:
    return next((step for step in reversed(run.steps or []) if step.get("tool") == "build_row"), {})


def last_lists(session: Session, collection_id: int, user_id: int | None, limit: int = 5) -> list[LastList]:
    """The newest lists made and saved for a row (and person), newest first, "Try it" aside."""
    runs = session.scalars(
        select(AgentRun)
        .where(
            AgentRun.collection_id == collection_id,
            AgentRun.user_id.is_(None) if user_id is None else AgentRun.user_id == user_id,
            AgentRun.status == "ok",
            AgentRun.cause != "try",
        )
        .order_by(AgentRun.id.desc())
        .limit(limit)
    )
    return [_last_list(run) for run in runs]


def _last_list(run: AgentRun) -> LastList:
    built = _built(run)
    titles = tuple(title_with_year(str(t["title"]), t.get("year")) for t in built.get("titles") or [] if t.get("title"))
    return LastList(str(built.get("asked") or ""), run.idea or "", run.finished_at or run.started_at, titles)


def save_film_list(session: Session, collection_id: int, name: str, picks: list[dict]) -> None:
    """Keep the films a movie night's owner was shown; every run checks each of them again before using it."""
    titles = [
        {
            "tmdb_id": int(p["tmdb_id"]),
            "media": "movie",
            "title": str(p.get("title") or ""),
            "year": p.get("year"),
            "reason": str(p.get("reason") or "")[:140],
        }
        for p in picks
    ]
    session.add(
        AgentRun(
            collection_id=collection_id,
            status="ok",
            cause="owner",
            idea="",
            steps=[built_step(name, titles)],
            tokens=0,
            finished_at=datetime.now(UTC),
        )
    )


def _newest_titles(session: Session, collection_id: int) -> list[dict]:
    """The titles of a row's newest good run; empty when it has none."""
    run = session.scalars(
        select(AgentRun)
        .where(AgentRun.collection_id == collection_id, AgentRun.status == "ok", AgentRun.cause != "try")
        .order_by(AgentRun.id.desc())
        .limit(1)
    ).first()
    return [] if run is None else _built(run).get("titles") or []


def saved_films(session: Session, collection_id: int) -> tuple[tuple[int, str], ...]:
    """The (tmdb_id, reason) list of a row's newest good run; empty when it has none."""
    return tuple((int(t["tmdb_id"]), str(t.get("reason") or "")) for t in _newest_titles(session, collection_id))


def saved_film_titles(session: Session, collection_id: int) -> list[dict]:
    """The title and year of each film on a movie night's saved list, in list order."""
    return [{"title": str(t.get("title") or ""), "year": t.get("year")} for t in _newest_titles(session, collection_id)]


def progress_view(run: AgentRun) -> dict:
    """How a run is going, or how it ended, and what it looked up."""
    status, error = run.status, run.error
    if status == "running" and run.id not in _ACTIVE:
        status, error = "failed", INTERRUPTED
    return {
        "id": run.id,
        "status": status,
        "steps": [
            {k: step.get(k) for k in ("tool", "asked", "found", "held", "order", "seen")}
            | {k: step.get(k) or [] for k in ("names", "terms", "rating_keys")}
            for step in run.steps or []
        ],
        "tokens": run.tokens or 0,
        "error": error,
        "started_at": iso_utc(run.started_at),
        "finished_at": None if run.finished_at is None else iso_utc(run.finished_at),
    }


def view(session: Session, run: AgentRun) -> dict:
    """One run as the API shows it."""
    built = _built(run)
    person = None if run.user_id is None else session.get(User, run.user_id)
    return progress_view(run) | {
        "collection_id": run.collection_id,
        "user_id": run.user_id,
        "person": None if person is None else person.display_name,
        "cause": run.cause,
        "name": str(built.get("asked") or ""),
        "idea": run.idea or "",
        "picks": list(built.get("titles") or []),
        "missing": list(built.get("missing") or []),
    }


def failing_since(session: Session, collection_id: int, user_id: int | None) -> datetime | None:
    """When the newest of `FAILING_AFTER` scheduled or watch-made runs started, if they all failed or were capped
    after using tokens with no list made since. Else None."""
    mine = (
        AgentRun.collection_id == collection_id,
        AgentRun.user_id.is_(None) if user_id is None else AgentRun.user_id == user_id,
    )
    made = session.scalar(select(func.max(AgentRun.id)).where(*mine, AgentRun.status == "ok", AgentRun.cause != "try"))
    recent = session.scalars(
        select(AgentRun)
        .where(*mine, AgentRun.cause.in_(("schedule", "event")), AgentRun.id > (made or 0))
        .order_by(AgentRun.id.desc())
        .limit(FAILING_AFTER)
    ).all()
    if len(recent) < FAILING_AFTER or any(r.status not in ("failed", "capped") or not r.tokens for r in recent):
        return None
    return recent[0].started_at


def prune_agent_runs(session: Session) -> int:
    """Keep the newest `RUNS_KEPT` runs of each row and person, and as many tries, and always the newest "ok" one.

    No try is kept longer than `TRIES_KEPT_FOR`.
    """
    # Tries of a row not saved yet are counted together, whoever they were tried on. A saved row's tries are
    # counted apart from its lists, so trying never pushes a list's record out.
    person = case((AgentRun.collection_id.is_(None), None), else_=AgentRun.user_id)
    tried = AgentRun.cause == "try"
    age = func.row_number().over(partition_by=(AgentRun.collection_id, person, tried), order_by=AgentRun.id.desc())
    ok = AgentRun.status == "ok"
    ok_age = func.row_number().over(
        partition_by=(AgentRun.collection_id, person, tried, ok), order_by=AgentRun.id.desc()
    )
    ranked = select(AgentRun.id, AgentRun.status, age.label("age"), ok_age.label("ok_age")).subquery()
    newest_ok = and_(ranked.c.status == "ok", ranked.c.ok_age == 1)
    old = select(ranked.c.id).where(ranked.c.age > RUNS_KEPT, ~newest_ok)
    expired = and_(tried, AgentRun.started_at < datetime.now(UTC) - TRIES_KEPT_FOR)
    return session.query(AgentRun).filter(or_(AgentRun.id.in_(old), expired)).delete(synchronize_session=False)
