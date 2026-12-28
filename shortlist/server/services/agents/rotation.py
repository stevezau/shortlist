"""The scheduled half: the `themes.rotate` job makes a new list for every agent row that is due one."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.breaker import Breaker
from shortlist.server.db.models import Collection, User
from shortlist.server.services.agents import lists, records
from shortlist.server.services.agents.lists import PAUSED, AgentDeps, backing_off, make_list, note_answer
from shortlist.server.services.audit import add_audit
from shortlist.server.services.themes.theme_rotation import (
    DEFAULT_THEME_DAYS,
    RotationOutcome,
    call_once,
    rotating_users,
    target_lock,
)
from shortlist.server.settings_store import SettingsStore

#: What a run says for a row it could not make a first list for.
NO_LIST_MADE = "No list could be made for this row. {error}"
NO_LIST_BACKING_OFF = (
    "This row has no list. Its AI has failed several times in a row, so a run waits. Make a new list now still tries."
)
NO_LIST_UNANSWERING = (
    "The AI provider isn't answering, so no list was made for this row. Check it under Settings, Connections."
)
NO_LIST_ALL_PAUSED = "All runs were paused before this row's list was made."
NO_LIST_STOPPED = (
    "The AI failed for the three people before this one, so no more lists were tried. "
    "Check the log, then press Make a new list now."
)
NO_LIST_IN_DRY_RUN = "This row has no list yet. A real run makes one first, then builds the row. A dry run makes none."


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
        last = next(iter(records.last_lists(session, collection.id, None, 1)), None)
        made_at = None if last is None or collection.theme_id is None else last.made_at
    else:
        made_at = lists.current_since(session, collection.id, user_id)
    # A row that keeps failing would spend its token limit every night.
    if backing_off(session, collection, user_id, now):
        return False
    # By the day, as Explore is: a clock comparison would slip a day whenever this pass starts earlier.
    return (
        made_at is None or now.date() >= (made_at + timedelta(days=collection.theme_days or DEFAULT_THEME_DAYS)).date()
    )


def rotate_agent_rows(deps: AgentDeps, *, now: datetime, dry_run: bool = False) -> list[RotationOutcome]:
    """One pass over every agent row. A dry run reports what is due, with no AI call and nothing saved.

    Once the AI provider stops answering, rows still waiting keep the list they have.
    """
    deps = replace(deps, tools=call_once(deps.tools))
    breaker = Breaker()
    outcomes: list[RotationOutcome] = []
    unusable_rows: set[int] = set()
    for collection_id, user_id in agent_targets(deps.sessions):
        try:
            action = _rotate_one(deps, collection_id, user_id, now, breaker, dry_run, unusable_rows)
        except Exception as e:
            logger.warning("agent row {}: kept its list ({})", collection_id, type(e).__name__)
            action = "failed"
        outcomes.append(RotationOutcome(collection_id, user_id or 0, action))
    return outcomes


def _rotate_one(
    deps: AgentDeps,
    collection_id: int,
    user_id: int | None,
    now: datetime,
    breaker: Breaker,
    dry_run: bool,
    unusable_rows: set[int],
) -> str:
    # The second of two passes waits here, then finds nothing due.
    with target_lock(collection_id, user_id or 0):
        with deps.sessions() as session:
            collection = session.get(Collection, collection_id)
            if collection is None or not collection.enabled or not lists.still_wanted(collection, user_id):
                return "kept"
            if not _due(session, collection, user_id, now):
                return "kept"
            if collection.ai_paused:
                return "skipped_paused"
            if reason := deps.unusable(collection.agent_scope, "schedule"):
                # The reason is the row's, so one entry covers everyone on it.
                if not dry_run and collection_id not in unusable_rows:
                    unusable_rows.add(collection_id)
                    add_audit(
                        session,
                        "agent.list",
                        "info",
                        collection_id=collection_id,
                        user_id=None,
                        action="kept",
                        detail=reason,
                    )
                    session.commit()
                return "kept"
            if dry_run:
                return "authored_current"
            if breaker.open:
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
    note_answer(breaker, result)
    return "authored_current" if result.status == "ok" else "failed"


def attempt_list(
    deps: AgentDeps,
    breaker: Breaker,
    collection_id: int,
    user_id: int | None,
    *,
    cause: str,
    finished: tuple[str, int | None] | None = None,
    only_missing: bool = False,
) -> tuple[str, str]:
    """One list for a row (and person), under its lock and the spending rules every unasked-for list follows.

    Args:
        deps: What making lists needs.
        breaker: Open once the AI provider stops answering; told how this call went.
        collection_id: The agent row.
        user_id: The person, or None for a row for everyone.
        cause: What the `agent_runs` row records.
        finished: The (title, year) the person just finished, when that is why.
        only_missing: Leave a row that already has a list alone.

    Returns:
        (outcome, error): "made", "not_needed", "no_ai", "backing_off", "unanswering" or "failed", with the reason
        for "no_ai" and "failed".

    Raises:
        records.Busy: an owner's list for this row and person is already being made.
    """
    with target_lock(collection_id, user_id or 0):
        with deps.sessions() as session:
            collection = session.get(Collection, collection_id)
            if collection is None or not lists.still_wanted(collection, user_id):
                return "not_needed", ""
            if only_missing and lists.has_list(session, collection, user_id):
                return "not_needed", ""
            if reason := deps.unusable(collection.agent_scope, cause):
                return "no_ai", reason
            if backing_off(session, collection, user_id, datetime.now(UTC)):
                return "backing_off", ""
            if breaker.open:
                return "unanswering", ""
            run_id = records.claim(session, collection_id=collection_id, user_id=user_id, cause=cause)
        result = lists.make_list(deps, run_id, finished=finished)  # looked up so a test can replace it
    note_answer(breaker, result)
    return ("made", "") if result.status == "ok" else ("failed", result.error)


def _all_paused(deps: AgentDeps) -> bool:
    with deps.sessions() as session:
        return bool(SettingsStore(session, deps.secrets).get("paused_all"))


def make_missing_lists(
    deps: AgentDeps,
    collection_ids: list[int],
    user_ids: list[int] | None,
    *,
    dry_run: bool,
    cancelled: Callable[[], bool] = lambda: False,
) -> dict[tuple[str, str], str]:
    """The first list of each named agent row that has none, before the run that builds it.

    Args:
        deps: What making lists needs.
        collection_ids: The rows the run names; only enabled agent rows among them are looked at.
        user_ids: The people the run is for, or None for everyone.
        dry_run: Write nothing and ask no AI; say a list would be made.
        cancelled: Whether the run was asked to stop.

    Returns:
        (person's slug, or "" for a row for everyone; row slug) -> why that row has no list, in words.
    """
    notes: dict[tuple[str, str], str] = {}
    wanted: list[tuple[int, int | None, str, str, bool]] = []
    if _all_paused(deps):
        return notes
    with deps.sessions() as session:
        rows = session.scalars(
            select(Collection).where(
                Collection.id.in_(collection_ids),
                Collection.enabled.is_(True),
                Collection.theme_mode == "agent",
            )
        )
        for collection in rows:
            if collection.agent_scope != "person" and user_ids is not None:
                continue  # a run for some people builds no row for everyone, so its list would go unused
            if collection.agent_scope == "person":
                people: list[User | None] = [
                    user for user in rotating_users(session, collection) if user_ids is None or user.id in user_ids
                ]
            else:
                people = [None]
            for user in people:
                user_id = None if user is None else user.id
                if not lists.has_list(session, collection, user_id):
                    slug = "" if user is None else user.slug
                    wanted.append((collection.id, user_id, slug, collection.slug, bool(collection.ai_paused)))
    deps = replace(deps, tools=call_once(deps.tools))
    breaker = Breaker()
    failed_in_a_row: dict[int, int] = {}
    for collection_id, user_id, person, row_slug, paused in wanted:
        if cancelled():
            break
        if paused:
            note = PAUSED
        elif dry_run:
            note = NO_LIST_IN_DRY_RUN
        elif _all_paused(deps):
            note = NO_LIST_ALL_PAUSED
        elif failed_in_a_row.get(collection_id, 0) >= records.FAILING_AFTER:
            note = NO_LIST_STOPPED  # each try spends tokens, and the row's words are the same for everyone
        else:
            try:
                outcome, error = attempt_list(deps, breaker, collection_id, user_id, cause="owner", only_missing=True)
            except Exception as e:
                logger.warning("agent row {}: no first list was made ({})", collection_id, type(e).__name__)
                outcome = "failed"
                error = str(e) if isinstance(e, records.Busy) else "The log has the details."
            if outcome in ("made", "failed"):
                failed_in_a_row[collection_id] = 0 if outcome == "made" else failed_in_a_row.get(collection_id, 0) + 1
            note = {
                "backing_off": NO_LIST_BACKING_OFF,
                "unanswering": NO_LIST_UNANSWERING,
                "failed": NO_LIST_MADE.format(error=error),
                "no_ai": NO_LIST_MADE.format(error=error),
            }.get(outcome, "")
        if note:
            notes[(person, row_slug)] = note
    return notes
