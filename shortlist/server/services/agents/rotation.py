"""The scheduled half: the `themes.rotate` job makes a new list for every agent row that is due one."""

from __future__ import annotations

from datetime import datetime, timedelta

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.breaker import Breaker
from shortlist.server.db.models import Collection, ThemeHistory
from shortlist.server.services.agents import records
from shortlist.server.services.agents.lists import AgentDeps, make_list
from shortlist.server.services.audit import add_audit
from shortlist.server.services.themes.theme_rotation import (
    DEFAULT_THEME_DAYS,
    RotationOutcome,
    call_once,
    rotating_users,
    target_lock,
)


def agent_targets(sessions) -> list[tuple[int, int | None]]:
    """(row, person) for every list an enabled agent row holds; the person is None for a row for everyone."""
    with sessions() as session:
        targets: list[tuple[int, int | None]] = []
        for row in session.scalars(
            select(Collection).where(Collection.enabled.is_(True), Collection.theme_mode == "agent")
        ):
            if row.agent_scope == "person":
                targets += [(row.id, user.id) for user in rotating_users(session, row)]
            else:
                targets.append((row.id, None))
        return targets


def _due(session: Session, collection: Collection, user_id: int | None, now: datetime) -> bool:
    if user_id is None:
        last = records.last_list(session, collection.id, None)
        made_at = None if last is None or collection.theme_id is None else last.made_at
    else:
        made_at = session.scalars(
            select(ThemeHistory.started_at)
            .where(
                ThemeHistory.collection_id == collection.id,
                ThemeHistory.user_id == user_id,
                ThemeHistory.state == "current",
                ThemeHistory.theme_id.is_not(None),
            )
            .order_by(ThemeHistory.id.desc())
            .limit(1)
        ).first()
    # A row that keeps failing would spend its token limit every night: count the last attempt as a list made.
    failing = records.failing_since(session, collection.id, user_id)
    if failing is not None:
        made_at = failing if made_at is None else max(made_at, failing)
    # By the day, as Explore is: a clock comparison would slip a day whenever this pass starts earlier.
    return (
        made_at is None or now.date() >= (made_at + timedelta(days=collection.theme_days or DEFAULT_THEME_DAYS)).date()
    )


def rotate_agent_rows(deps: AgentDeps, *, now: datetime, dry_run: bool = False) -> list[RotationOutcome]:
    """One pass over every agent row. A dry run reports what is due, with no AI call and nothing saved.

    Once the AI provider stops answering, rows still waiting keep the list they have.
    """
    deps = AgentDeps(deps.sessions, deps.secrets, call_once(deps.tools), deps.library, deps.profile_for)
    breaker = Breaker()
    outcomes: list[RotationOutcome] = []
    for collection_id, user_id in agent_targets(deps.sessions):
        try:
            action = _rotate_one(deps, collection_id, user_id, now, breaker, dry_run)
        except Exception as e:
            logger.warning("agent row {}: kept its list ({})", collection_id, type(e).__name__)
            action = "failed"
        outcomes.append(RotationOutcome(collection_id, user_id or 0, action))
    return outcomes


def _rotate_one(
    deps: AgentDeps, collection_id: int, user_id: int | None, now: datetime, breaker: Breaker, dry_run: bool
) -> str:
    # The second of two passes waits here, then finds nothing due.
    with target_lock(collection_id, user_id or 0):
        with deps.sessions() as session:
            collection = session.get(Collection, collection_id)
            if collection is None or not collection.enabled or not _due(session, collection, user_id, now):
                return "kept"
            paused = bool(collection.ai_paused)
            if dry_run:
                return "skipped_paused" if paused else "authored_current"
            if breaker.open and not paused:
                add_audit(
                    session,
                    "agent.list",
                    "info",
                    collection_id=collection_id,
                    user_id=user_id,
                    action="kept",
                    detail="The AI provider isn't answering, so no new list was made. The next pass tries again.",
                )
                session.commit()
                return "kept"
            run_id = records.claim(session, collection_id=collection_id, user_id=user_id, cause="schedule")
        result = make_list(deps, run_id)
    if paused:
        return "skipped_paused"
    if result.provider_failed:
        breaker.failed()
    elif result.tokens:
        breaker.succeeded()
    return "authored_current" if result.status == "ok" else "failed"
