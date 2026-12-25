"""Bounded run, request and audit views without raw logs or personal traces."""

from __future__ import annotations

import re
from collections import defaultdict

from sqlalchemy import func, or_, select

from shortlist.engine.models import SkipReason
from shortlist.engine.shared_rows import SHARED_AI_ROW_REASON
from shortlist.server.assistant.contracts import ToolResult
from shortlist.server.assistant.discovery import paginate, restrict_to_ids
from shortlist.server.assistant_auth import AuthorizationDenied, Capability, require_authorized
from shortlist.server.db.assistant_models import AssistantChange, AssistantOperation
from shortlist.server.db.models import Collection, Event, RequestCandidate, Run, RunSharedRow, RunUser, iso_utc
from shortlist.server.services.run_outcomes import run_outcome_status, run_usages

# What the assistant says for each skip it can name. Anything else is left to the owner.
_SKIP_GUIDANCE = {
    SkipReason.INSUFFICIENT_COMMON_HISTORY: (
        "No title in common watch history met this row's minimum-watchers rule. "
        "Review its minimum watchers and enabled audience, or use a per-person row."
    ),
    SkipReason.INSUFFICIENT_ACTIVE_AUDIENCE: (
        "The active audience is smaller than this shared row's minimum-watchers rule. "
        "Review its enabled audience and minimum watchers, or use a per-person row."
    ),
    SkipReason.NO_ENABLED_AUDIENCE: "Enable the intended people in this row's audience before rebuilding it.",
    SkipReason.INCOMPATIBLE_SHARED_TEMPLATE: (
        "This AI row must use per-person mode; review its template and mode before rebuilding it."
    ),
}

# Runs stored without a reason code are read from their sentence, in the wording of the version that wrote them.
_COMMON_HISTORY_REASON = re.compile(
    r"No title has been watched by (?P<threshold>[1-9][0-9]*) or more of the "
    r"[1-9][0-9]* (?:person|people) in this row's audience yet\. "
    r"A shared row is built only from titles several people have watched, "
    r"so it needs (?P=threshold) of them with some viewing in common\."
)
_SMALL_AUDIENCE_REASON = re.compile(
    r"A shared row needs at least [1-9][0-9]* people with overlapping viewing, "
    r"but only [1-9][0-9]* (?:person|people) (?:is|are) in this row's audience and active in runs "
    r"\(enabled, not paused\)(?:,| \u2014) so it can never build\. Add more people to the audience, "
    r"or make this a per-person row so each of them gets their own\."
)

# The run list looks no further back than this, and reads it in chunks of two default pages.
_SCANNED_RUNS = 1000
_RUN_CHUNK = 50

# Older runs stored the wording of the version that wrote them.
_SHARED_AI_ROW_REASONS = frozenset(
    {SHARED_AI_ROW_REASON, "An AI row can't be shared: it is built per person. Make it a per-person row."}
)


def _code_from_sentence(reason: str) -> SkipReason | None:
    if len(reason) > 1024:
        return None
    if _COMMON_HISTORY_REASON.fullmatch(reason):
        return SkipReason.INSUFFICIENT_COMMON_HISTORY
    if _SMALL_AUDIENCE_REASON.fullmatch(reason):
        return SkipReason.INSUFFICIENT_ACTIVE_AUDIENCE
    if reason == "Nobody in this row's audience is enabled, so there was no history to build it from.":
        return SkipReason.NO_ENABLED_AUDIENCE
    if reason in _SHARED_AI_ROW_REASONS:
        return SkipReason.INCOMPATIBLE_SHARED_TEMPLATE
    return None


def shared_outcome_view(result: RunSharedRow, row_id: int | None, *, pick_count: int | None = None) -> dict:
    """Project only known outcome categories, never persisted free-form reasons."""
    if pick_count is None:
        pick_count = len(result.picks or [])
    reason_code = guidance = None
    if result.status == "ok" and not result.error and pick_count == 0:
        reason_code = "no_picks"
        guidance = (
            "No titles were selected. Review the row's libraries, filters, active season and audience, "
            "or ask the owner to inspect this run in Runs."
        )
    elif result.status == "skipped" or result.error:
        reason_code = "owner_review_required"
        guidance = "The owner should inspect this run in Runs for details; private error and history text is omitted."
        if result.status == "skipped" and not result.error:
            code = result.reason_code or _code_from_sentence(result.reason or "")
            if code in _SKIP_GUIDANCE:
                reason_code, guidance = str(code), _SKIP_GUIDANCE[code]
    return {
        "row_id": row_id,
        "row_slug": result.collection_slug,
        "status": result.status,
        "pick_count": pick_count,
        "has_error": bool(result.error),
        "reason_code": reason_code,
        "guidance": guidance,
    }


def _run_row_slugs(stats: dict) -> list[str]:
    """The rows a run covers: ``expected_rows`` while it is in flight, ``scope`` once it has finished."""
    expected = [item.get("slug") for item in stats.get("expected_rows") or [] if isinstance(item, dict)]
    return expected or (stats.get("scope") or {}).get("row_slugs") or []


def _page(session, query, limit: int, offset: int, view) -> dict:
    """One page read straight from SQL, with a row beyond it to say whether another page follows."""
    paginate([], limit, offset)  # refuses bad bounds before they reach the query
    found = session.scalars(query.offset(offset).limit(limit + 1)).all()
    return {
        "items": [view(item) for item in found[:limit]],
        "next_offset": offset + limit if len(found) > limit else None,
    }


def _activity_view(event: Event) -> dict:
    message = event.message or {}
    return {
        "event_id": event.id,
        "at": iso_utc(event.ts),
        "action": event.scope,
        "level": event.level,
        "operation_id": message.get("operation_id"),
        "change_id": message.get("change_id"),
    }


def _request_view(candidate: RequestCandidate) -> dict:
    return {
        "id": candidate.id,
        "tmdb_id": candidate.tmdb_id,
        "media": candidate.media_type,
        "title": candidate.title,
        "year": candidate.year,
        "status": candidate.status,
        "rating": candidate.rating,
        "vote_count": candidate.vote_count,
        "excluded": candidate.excluded,
    }


class MonitoringService:
    def __init__(self, state) -> None:
        self.state = state

    @staticmethod
    def _allowed(session, principal) -> set[str]:
        return set(
            session.scalars(
                restrict_to_ids(
                    select(Collection.slug),
                    Collection.id,
                    principal.constraints.row_ids,
                    principal.constraints.include_future_rows,
                )
            )
        )

    @staticmethod
    def _reports(session, runs: list[Run], rows: set[str]) -> list[dict]:
        """The reports this connection may see among ``runs``, in their order.

        Only the columns a report shows are read: a person's and a shared row's trace can be 100 KB each.
        """
        ids = [run.id for run in runs]
        people: defaultdict[int, list] = defaultdict(list)
        for result in session.execute(
            select(RunUser.run_id, RunUser.user_id, RunUser.status, RunUser.error, RunUser.rows_considered)
            .where(RunUser.run_id.in_(ids))
            .order_by(RunUser.user_id)
        ):
            people[result.run_id].append(result)
        shared: defaultdict[int, list] = defaultdict(list)
        for result in session.execute(
            select(
                RunSharedRow.run_id,
                RunSharedRow.collection_slug,
                RunSharedRow.status,
                RunSharedRow.error,
                RunSharedRow.reason,
                RunSharedRow.reason_code,
                func.json_array_length(RunSharedRow.picks).label("pick_count"),
            )
            .where(RunSharedRow.run_id.in_(ids), RunSharedRow.collection_slug.in_(rows))
            .order_by(RunSharedRow.collection_slug)
        ):
            shared[result.run_id].append(result)
        usages = run_usages(
            session,
            {
                run.id: (run.stats or {}).get("assistant_actor", {}).get("operation_id")
                for run in runs
                if run.trigger == "assistant"
            },
        )
        row_ids = dict(session.execute(select(Collection.slug, Collection.id).where(Collection.slug.in_(rows))).all())
        reports = []
        for run in runs:
            selected = [slug for slug in _run_row_slugs(run.stats or {}) if slug in rows]
            person_results = []
            for result in people[run.id]:
                considered = {slug: value for slug, value in (result.rows_considered or {}).items() if slug in rows}
                # Nothing recorded means the person failed or was cancelled before their rows were looked
                # at; that is shown when the run itself covers a permitted row.
                if not considered and (result.rows_considered or not selected):
                    continue
                person_results.append(
                    {
                        "person_id": result.user_id,
                        "status": result.status,
                        "rows_considered": considered or None,
                        "has_error": bool(result.error),
                    }
                )
            shared_results = [
                shared_outcome_view(result, row_ids.get(result.collection_slug), pick_count=result.pick_count or 0)
                for result in shared[run.id]
            ]
            if not person_results and not shared_results and not selected:
                continue
            reports.append(
                {
                    "run_id": run.id,
                    "status": run_outcome_status(run, usages[run.id]) if run.id in usages else run.status,
                    "dry_run": run.dry_run,
                    "queued_at": iso_utc(run.started_at),
                    "began_at": iso_utc(run.began_at),
                    "finished_at": iso_utc(run.finished_at),
                    "people": person_results,
                    "shared_rows": shared_results,
                    "expected_row_slugs": selected,
                    "scope": "Only outcomes for permitted rows are shown; people are not restricted per connection.",
                }
            )
        return reports

    def runs(self, principal, *, limit: int = 25, offset: int = 0) -> ToolResult:
        require_authorized(principal, [Capability.ACTIVITY_READ])
        with self.state.sessions() as session:
            rows = self._allowed(session, principal)
            reports: list[dict] = []
            # Which runs are visible is decided from their contents, so the offset counts reports: read
            # newest first until the page and one more are found.
            for start in range(0, _SCANNED_RUNS, _RUN_CHUNK):
                chunk = session.scalars(select(Run).order_by(Run.id.desc()).offset(start).limit(_RUN_CHUNK)).all()
                reports += self._reports(session, chunk, rows)
                if len(chunk) < _RUN_CHUNK or len(reports) > offset + limit:
                    break
        return ToolResult(
            summary="Recent run outcomes limited to permitted rows.",
            data=paginate(reports, limit, offset),
            warnings=[
                "At most the newest 1,000 runs are scanned. Raw logs, watched titles and history traces are omitted."
            ],
        )

    def run(self, principal, run_id: int) -> ToolResult:
        require_authorized(principal, [Capability.ACTIVITY_READ])
        with self.state.sessions() as session:
            rows = self._allowed(session, principal)
            run = session.get(Run, run_id)
            reports = self._reports(session, [run], rows) if run is not None else []
            if not reports:
                raise AuthorizationDenied("run report is not available to this connection")
        return ToolResult(
            summary="Run status and permitted outcome categories.",
            data=reports[0],
            warnings=[
                "Error details and personal traces remain in the owner's browser; no private title history is exported."
            ],
        )

    def activity(self, principal, *, limit: int = 25, offset: int = 0) -> ToolResult:
        require_authorized(principal, [Capability.ACTIVITY_READ])
        operation_ids = select(AssistantOperation.id).where(AssistantOperation.grant_id == principal.grant_id)
        change_ids = select(AssistantChange.id).where(AssistantChange.grant_id == principal.grant_id)
        query = (
            select(Event)
            .where(
                Event.scope.like("assistant.%"),
                or_(
                    Event.message["operation_id"].as_string().in_(operation_ids),
                    Event.message["change_id"].as_string().in_(change_ids),
                ),
            )
            .order_by(Event.id.desc())
        )
        with self.state.sessions() as session:
            page = _page(session, query, limit, offset, _activity_view)
        return ToolResult(summary="This connection's redacted plan and operation audit trail.", data=page)

    def requests(self, principal, *, limit: int = 25, offset: int = 0) -> ToolResult:
        require_authorized(principal, [Capability.REQUESTS_READ])
        with self.state.sessions() as session:
            permitted = RequestCandidate.row_slug.in_(self._allowed(session, principal))
            if principal.constraints.include_future_rows:
                permitted = or_(permitted, RequestCandidate.row_slug.is_(None))
            query = (
                select(RequestCandidate)
                .where(RequestCandidate.hidden.is_(False), permitted)
                .order_by(RequestCandidate.id.desc())
            )
            page = _page(session, query, limit, offset, _request_view)
        return ToolResult(
            summary="Permitted acquisition candidates and their recorded status.",
            data=page,
            warnings=[
                "Personal request provenance and watched titles are omitted. Recorded status may lag the service."
            ],
        )
