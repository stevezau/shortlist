"""Transaction-owned request inbox actions and frozen acquisition payloads."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from sqlalchemy import ColumnElement, or_, select, text
from sqlalchemy.orm import Session

from shortlist.engine.clients.http_retry import without_url_credentials
from shortlist.engine.models import MediaType, MissingTitle, RequestConfig, TitleKey
from shortlist.engine.requests.config import resolve_request_config
from shortlist.engine.requests.missing import STANDING_REFUSALS, Refusal, SendSetup
from shortlist.server.db.models import Collection, Job, RequestCandidate, User
from shortlist.server.net_guard import is_plain_http_url
from shortlist.server.services.audit import add_audit
from shortlist.server.services.trailers.records import queue_removal

MAX_ASSISTANT_REQUESTS = 25

__all__ = [
    "MAX_ASSISTANT_REQUESTS",
    "UNDECIDED",
    "UNSETTLED_CLAIM_STATUSES",
    "AutomaticRequestGuard",
    "InboxOutcome",
    "SentService",
    "abandon_claim",
    "acquisition_review_token",
    "app_destination",
    "apply_inbox_action",
    "apply_request_action_in_session",
    "build_request_send_payload",
    "candidate_resources",
    "claim_acquisition",
    "config_for_row",
    "durable_handled_requests",
    "ensure_request_claims_available",
    "ensure_request_entries_available",
    "finish_candidate_in_session",
    "finish_request_dispatch",
    "inbox_outcome",
    "missing_title",
    "normalize_candidate_ids",
    "recently_refused_requests",
    "recover_abandoned_request_dispatches",
    "request_candidates_in_session",
    "request_configs_by_row",
    "request_entry_claim_statuses",
    "request_send_entry",
    "reserve_request_dispatches",
    "sent_services",
    "service_destination",
    "settle_unfinished_claims",
    "start_manual_request_dispatch",
    "target_snapshot",
    "title_body",
]


def normalize_candidate_ids(ids: list[int]) -> tuple[int, ...]:
    if not ids or len(ids) > MAX_ASSISTANT_REQUESTS or any(type(value) is not int or value <= 0 for value in ids):
        raise ValueError(f"choose 1 to {MAX_ASSISTANT_REQUESTS} positive request candidate IDs")
    if len(set(ids)) != len(ids):
        raise ValueError("request candidate IDs must not be repeated")
    return tuple(ids)


def request_candidates_in_session(session: Session, ids: list[int] | tuple[int, ...]) -> list[RequestCandidate]:
    wanted = normalize_candidate_ids(list(ids))
    rows = session.query(RequestCandidate).filter(RequestCandidate.id.in_(wanted)).all()
    by_id = {row.id: row for row in rows}
    missing = [candidate_id for candidate_id in wanted if candidate_id not in by_id]
    if missing:
        raise ValueError(f"unknown request candidate IDs: {missing}")
    return [by_id[candidate_id] for candidate_id in wanted]


#: Titles the owner can still send or reject: waiting, or shown to people as a suggestion.
UNDECIDED = ("pending", "suggested")

#: What an inbox action leaves of a row: its new status, hidden from the send log, or deleted.
InboxOutcome = Literal["pending", "rejected", "hidden", "deleted"]


def inbox_outcome(action: str, row: RequestCandidate) -> InboxOutcome | None:
    """The inbox's status rules: what ``action`` does to this row, or None when it leaves the row alone."""
    if action == "reject":
        # Not a sent title: rejecting it would lose the record that it was requested.
        return "rejected" if row.status in UNDECIDED else None
    if action == "restore":
        return "pending" if row.status == "rejected" else None
    if action == "delete":
        # Sent rows are kept: the record stops a title that is still downloading from being requested again. A
        # suggestion stays for as long as it is in someone's row or email.
        return "deleted" if row.status not in ("sent", "suggested") else None
    if action in ("clear", "archive"):
        return "hidden" if row.status == "sent" and not row.hidden else None
    raise ValueError(f"unknown request action {action!r}")


def apply_inbox_action(
    session: Session, action: str, rows: list[RequestCandidate], *, dry_run: bool = False
) -> list[int]:
    """Do ``action`` to the rows it owns and return their ids. A dry run returns them and changes nothing."""
    outcomes = [(row, outcome) for row in rows if (outcome := inbox_outcome(action, row)) is not None]
    changed = [row.id for row, _ in outcomes]
    if dry_run:
        return changed
    for row, outcome in outcomes:
        if outcome == "deleted":
            session.delete(row)
        elif outcome == "hidden":
            row.hidden = True
        else:
            row.status = outcome
    rejected = [(row.media_type, row.tmdb_id) for row, outcome in outcomes if outcome == "rejected"]
    queue_removal(session, rejected, because="rejected")
    return changed


def apply_request_action_in_session(session: Session, action: str, ids: list[int]) -> dict:
    """Apply a local inbox decision without committing."""
    rows = request_candidates_in_session(session, ids)
    changed_ids = apply_inbox_action(session, action, rows)
    changed = len(changed_ids)
    add_audit(session, f"requests.{action}", "info", ids=changed_ids, count=changed)
    session.flush()
    return {"action": action, "changed": changed, "candidate_ids": list(ids)}


def target_snapshot(cfg: RequestConfig, media_type: str) -> dict:
    setup = SendSetup.of(cfg, media_type)
    # A film's snapshot has no season keys, so a film send approved before they existed still matches.
    scope = {"monitor": setup.monitor, "season_count": setup.season_count} if media_type == "show" else {}
    common = {
        "service": setup.service,
        "destination": service_destination(setup.destination) if setup.destination is not None else "",
        "configured": setup.destination is not None,
    }
    if setup.service == "overseerr":
        return {**common, "request_as_user_id": setup.request_as_user_id or 0, **scope}
    target = cfg.radarr if media_type == "movie" else cfg.sonarr
    return {
        **common,
        "quality_profile_id": setup.quality_profile_id,
        "root_folder": setup.root_folder,
        "tag": target.tag if target else "",
        "monitor": None,  # a film keeps this key; `scope` sets it for a show
        **scope,
    }


def service_destination(url: str) -> str:
    if not is_plain_http_url(url):
        raise ValueError("Request destinations must be configured as credential-free HTTP service URLs.")
    return url.rstrip("/")


def app_destination(url: str) -> str:
    """What a send to a Sonarr, Radarr or Overseerr address is recorded as: the address without any password.

    The send itself uses the address as configured, login included (rule 9 keeps it out of the record).

    Raises:
        ValueError: not an HTTP address, or one with a query or fragment.
    """
    return service_destination(without_url_credentials(url))


def candidate_resources(session: Session, rows: list[RequestCandidate]) -> dict:
    """Resolve every contributor and row; never silently drop unknown historical provenance."""
    people_by_slug = {user.slug: user.id for user in session.query(User).all()}
    rows_by_slug = {row.slug: row for row in session.query(Collection).all()}
    people, selected_rows, libraries = set(), set(), set()
    unresolved = False
    dynamic_libraries = False
    for candidate in rows:
        row = rows_by_slug.get(candidate.row_slug)
        if row is None:
            unresolved = True
        else:
            selected_rows.add(row.id)
            libraries.update(str(key) for key in row.library_keys or [])
            dynamic_libraries |= not row.library_keys
        for slug in candidate.wanters or []:
            if slug not in people_by_slug:
                unresolved = True
            else:
                people.add(people_by_slug[slug])
    return {
        "row_ids": tuple(sorted(selected_rows)),
        "person_ids": tuple(sorted(people)),
        "library_keys": tuple(sorted(libraries)),
        "dynamic_libraries": dynamic_libraries,
        "unresolved_provenance": unresolved,
        "destination_ids": (),
    }


def ensure_request_claims_available(session: Session, rows: list[RequestCandidate]) -> None:
    """A fresh operation cannot replay an outstanding or uncertain title acquisition."""
    entries = [
        {"candidate_id": row.id, "title": {"tmdb_id": row.tmdb_id, "media_type": row.media_type}} for row in rows
    ]
    ensure_request_entries_available(session, entries)


#: Claims of a send that is in flight or whose outcome nobody has confirmed.
SentService = Literal["radarr", "sonarr", "overseerr"]
UNSETTLED_CLAIM_STATUSES = ("outcome_unknown", "reserved", "external_started")
# The statuses that block a fresh send. When one title has several claims, the one the owner can act on comes first.
_CLAIM_STATUS_PRIORITY = (*UNSETTLED_CLAIM_STATUSES, "succeeded")


def request_entry_claim_statuses(session: Session, entries: list[dict]) -> list[tuple[dict, str]]:
    """Each entry whose candidate or title identity has an outstanding, uncertain or completed acquisition,
    with the status of the claim that blocks it.

    Compares immutable title identities, so a claim still matches after the inbox candidate was archived.
    """
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    if not entries:
        return []
    # Flat IN lists, not one OR branch per title: SQLite refuses an expression more than 1,000 deep. The query
    # may return another media type's claim on the same TMDB id; the pass below compares the pair.
    conditions = [
        AssistantRequestDispatch.request_body["title"]["tmdb_id"]
        .as_integer()
        .in_([entry["title"]["tmdb_id"] for entry in entries])
    ]
    ids = [entry["candidate_id"] for entry in entries if entry.get("candidate_id") is not None]
    if ids:
        conditions.append(AssistantRequestDispatch.candidate_id.in_(ids))
    claims = session.execute(
        select(
            AssistantRequestDispatch.candidate_id,
            AssistantRequestDispatch.request_body["title"]["tmdb_id"].as_integer(),
            AssistantRequestDispatch.request_body["title"]["media_type"].as_string(),
            AssistantRequestDispatch.status,
        ).where(AssistantRequestDispatch.status.in_(_CLAIM_STATUS_PRIORITY), or_(*conditions))
    ).all()
    blocked = []
    for entry in entries:
        title = (entry["title"]["tmdb_id"], entry["title"]["media_type"])
        statuses = {
            status
            for candidate_id, tmdb_id, media_type, status in claims
            if (candidate_id is not None and candidate_id == entry.get("candidate_id"))
            or (tmdb_id, media_type) == title
        }
        if statuses:
            blocked.append((entry, min(statuses, key=_CLAIM_STATUS_PRIORITY.index)))
    return blocked


def ensure_request_entries_available(session: Session, entries: list[dict]) -> None:
    """Refuse the whole operation when any entry already has a blocking acquisition claim."""
    if request_entry_claim_statuses(session, entries):
        raise ValueError(
            "A selected title already has a reserved, completed or uncertain acquisition. "
            "Review its operation before retrying."
        )


def request_configs_by_row(session: Session, base: RequestConfig) -> dict[str, RequestConfig]:
    """Each row's effective request config by slug. ``""``, and any slug with no row left, is ``base``."""
    from shortlist.server.services.runs.context_builder import row_request_overrides

    configs = {row.slug: resolve_request_config(base, row_request_overrides(row)) for row in session.query(Collection)}
    return {"": base} | configs


def config_for_row(configs: dict[str, RequestConfig], row_slug: str | None) -> RequestConfig:
    """The config a title queued by ``row_slug`` is sent under."""
    return configs.get(row_slug or "", configs[""])


def build_request_send_payload(session: Session, ids: list[int], base: RequestConfig) -> tuple[dict, dict]:
    """Freeze title bodies and non-secret destinations for one reviewed send."""
    if not base.enabled:
        raise ValueError("requests are disabled")
    rows = request_candidates_in_session(session, ids)
    decided = [row.id for row in rows if row.status not in UNDECIDED]
    if decided:
        raise ValueError(f"only pending or suggested candidates may be sent: {decided}")
    resources = candidate_resources(session, rows)
    configs = request_configs_by_row(session, base)
    entries = []
    destinations: set[str] = set()
    for row in rows:
        entry = request_send_entry(row, config_for_row(configs, row.row_slug))
        target = entry["target"]
        if not target["configured"]:
            raise ValueError(f"request candidate {row.id} has no configured {target['service']} destination")
        destinations.add(target["destination"])
        entries.append(entry)
    payload = {"entries": entries, "count": len(entries), "destinations": sorted(destinations)}
    resources["destination_ids"] = tuple(sorted(destinations))
    return payload, resources


def title_body(title: MissingTitle | RequestCandidate) -> dict:
    """A title as an acquisition claim records it; :func:`missing_title` reads it back."""
    return {
        "tmdb_id": title.tmdb_id,
        "title": title.title,
        "media_type": str(title.media_type),
        "year": title.year,
        "rating": title.rating,
        "vote_count": title.vote_count,
        "language": title.language or "",
        "demand": title.demand,
        "tags": sorted(title.tags or []),
    }


def request_send_entry(row: RequestCandidate, cfg: RequestConfig) -> dict:
    """Freeze the non-secret request body for either owner or assistant dispatch.

    ``cfg`` is the queuing row's effective config (:func:`config_for_row`).
    """
    return {
        "candidate_id": row.id,
        "row_slug": row.row_slug,
        "title": title_body(row),
        "target": target_snapshot(cfg, row.media_type),
    }


def reserve_request_dispatches(
    session: Session,
    rows: list[RequestCandidate],
    entries: list[dict],
    *,
    operation_id: str | None = None,
    origin: str = "assistant",
) -> list:
    """Claim a whole explicit batch under the caller's BEGIN IMMEDIATE transaction.

    Explicit inbox send entry points use this lock and ledger before I/O. NULL operation IDs retain
    manual claims, and SET NULL on operation deletion preserves uncertain external outcomes.
    """
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    if origin not in {"assistant", "manual"} or (origin == "assistant" and not operation_id):
        raise ValueError("Invalid acquisition origin")
    if {row.id for row in rows} != {entry["candidate_id"] for entry in entries}:
        raise ValueError("Acquisition entries do not match selected candidates")
    ensure_request_claims_available(session, rows)
    claims = [
        AssistantRequestDispatch(
            operation_id=operation_id,
            origin=origin,
            candidate_id=entry["candidate_id"],
            destination=entry["target"]["destination"],
            request_body=entry,
            status="reserved",
        )
        for entry in entries
    ]
    session.add_all(claims)
    session.flush()
    return claims


def start_manual_request_dispatch(session: Session, dispatch_id: int) -> dict | None:
    """Persist before-call uncertainty; the caller commits before contacting a vendor."""
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    claim = session.get(AssistantRequestDispatch, dispatch_id)
    if claim is None or claim.origin != "manual" or claim.status != "reserved":
        raise ValueError("Manual acquisition claim is not available")
    row = session.get(RequestCandidate, claim.candidate_id)
    title = claim.request_body["title"]
    if (
        row is None
        or row.status not in UNDECIDED
        or (row.tmdb_id, row.media_type) != (title["tmdb_id"], title["media_type"])
    ):
        claim.status = "refused"
        claim.finished_at = datetime.now(UTC)
        claim.result = {"detail": "The selected candidate is no longer pending."}
        return None
    claim.status = "external_started"
    claim.external_started_at = datetime.now(UTC)
    return claim.request_body


def finish_request_dispatch(session: Session, dispatch_id: int, outcome) -> None:
    """Finish a manual or automatic claim conservatively; uncertain errors never permit another send."""
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    claim = session.get(AssistantRequestDispatch, dispatch_id)
    if claim is None:
        raise ValueError("Acquisition claim disappeared")
    claim.status = (
        "succeeded"
        if outcome.status == "requested"
        else "refused"
        if outcome.status.startswith("skipped_")
        else "outcome_unknown"
    )
    claim.finished_at = datetime.now(UTC)
    claim.result = {"status": claim.status, "outcome": outcome.status, "detail": outcome.detail}
    finish_candidate_in_session(session, claim.candidate_id, outcome)


def claim_acquisition(
    session: Session,
    row_slug: str,
    title: MissingTitle,
    target: dict,
    *,
    origin: str,
    operation_id: str | None = None,
    check: Callable[[], None] | None = None,
):
    """Claim one title for an immediate send, under the caller's BEGIN IMMEDIATE transaction.

    Returns the claim, or None when the title may not be sent: it already has a blocking claim, or the inbox
    has it sent or rejected. ``check`` runs only for a title that may be sent, before its claim is written,
    and raises to refuse it.
    """
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    body = {"candidate_id": None, "row_slug": row_slug, "title": title_body(title), "target": target}
    if request_entry_claim_statuses(session, [body]):
        return None
    row = session.scalar(
        select(RequestCandidate).where(
            RequestCandidate.tmdb_id == title.tmdb_id, RequestCandidate.media_type == title.media_type.value
        )
    )
    if row is not None and row.status in {"sent", "rejected"}:
        return None
    if check is not None:
        check()
    body["candidate_id"] = row.id if row is not None else None
    claim = AssistantRequestDispatch(
        operation_id=operation_id,
        origin=origin,
        candidate_id=body["candidate_id"],
        destination=target["destination"],
        request_body=body,
        status="external_started",
        external_started_at=datetime.now(UTC),
    )
    session.add(claim)
    session.flush()
    return claim


def abandon_claim(session: Session, claim_id: int) -> None:
    """Close a started claim whose outcome was never recorded: it may have been sent."""
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    settle_unfinished_claims(
        session,
        AssistantRequestDispatch.id == claim_id,
        detail="The acquisition outcome is uncertain; it will not be repeated.",
    )


class AutomaticRequestGuard:
    """A live durable acquisition gate injected into engine contexts by the server.

    The engine supplies its already-resolved target. The database transaction ends before yielding;
    failure or interruption after this checkpoint remains uncertain and cannot be sent again.
    """

    def __init__(self, sessions):
        self.sessions = sessions

    def __call__(self, row_slug: str, title: MissingTitle, cfg: RequestConfig):
        @contextmanager
        def claim():
            target = target_snapshot(cfg, title.media_type.value)
            with self.sessions() as session:
                session.execute(text("BEGIN IMMEDIATE"))
                dispatch = claim_acquisition(session, row_slug, title, target, origin="automatic")
                dispatch_id = None if dispatch is None else dispatch.id
                session.commit()
            if dispatch_id is None:
                yield None
                return
            recorded = False

            def record(outcome):
                nonlocal recorded
                if recorded:
                    raise ValueError("An acquisition outcome can only be recorded once")
                with self.sessions() as session:
                    finish_request_dispatch(session, dispatch_id, outcome)
                    session.commit()
                recorded = True

            try:
                yield record
            finally:
                if not recorded:
                    with self.sessions() as session:
                        abandon_claim(session, dispatch_id)
                        session.commit()

        return claim()


def sent_services(session: Session, titles: list[TitleKey]) -> dict[TitleKey, SentService]:
    """The service the newest succeeded send of each title went to.

    A title with no recorded send has no entry. Keyed on the title, not the candidate id, which SQLite reuses.
    """
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    if not titles:
        return {}
    body = AssistantRequestDispatch.request_body
    tmdb_id = body["title"]["tmdb_id"].as_integer()
    sends = session.execute(
        select(tmdb_id, body["title"]["media_type"].as_string(), body["target"]["service"].as_string())
        .where(AssistantRequestDispatch.status == "succeeded", tmdb_id.in_([title.tmdb_id for title in titles]))
        .order_by(AssistantRequestDispatch.finished_at, AssistantRequestDispatch.id)
    )
    wanted = set(titles)
    return {
        key: cast(SentService, service)  # written from `SendSetup.service`, which is one of these
        for found_id, media_type, service in sends
        if service and (key := TitleKey(found_id, MediaType(media_type))) in wanted
    }


def durable_handled_requests(session: Session) -> set[TitleKey]:
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    titles = session.execute(
        select(
            AssistantRequestDispatch.request_body["title"]["tmdb_id"].as_integer(),
            AssistantRequestDispatch.request_body["title"]["media_type"].as_string(),
        ).where(AssistantRequestDispatch.status.in_(_CLAIM_STATUS_PRIORITY))
    )
    return {TitleKey(tmdb_id, MediaType(media_type)) for tmdb_id, media_type in titles}


REFUSAL_HOLD = timedelta(days=7)


def recently_refused_requests(session: Session) -> dict[TitleKey, Refusal]:
    """Titles whose latest send in the last week was refused in a way that will repeat, with the reason.

    A refused claim releases the title, which is right for a blip; but a refusal that will say the same
    tomorrow (Sonarr/Radarr "could not find this title", a mode Overseerr cannot take, no seasons yet) would
    win an auto-send slot every night and starve every title below it. These sit out auto-send until a week
    has passed, and stay in the inbox for the owner to send by hand.

    A claim refused before it reached the app (it records no ``outcome``) says nothing about the title, so it
    neither sets nor lifts a hold.
    """
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    cutoff = datetime.now(UTC) - REFUSAL_HOLD
    claims = session.scalars(
        select(AssistantRequestDispatch)
        .where(AssistantRequestDispatch.finished_at >= cutoff)
        .order_by(AssistantRequestDispatch.finished_at)
    )
    latest: dict[TitleKey, AssistantRequestDispatch] = {}
    for claim in claims:
        never_sent = claim.status == "refused" and "outcome" not in (claim.result or {})
        if not never_sent:
            title = claim.request_body["title"]
            latest[TitleKey(title["tmdb_id"], MediaType(title["media_type"]))] = claim
    return {
        key: Refusal(
            (claim.result or {}).get("detail") or "",
            SendSetup.from_snapshot(claim.request_body.get("target") or {}),
        )
        for key, claim in latest.items()
        if claim.status == "refused" and (claim.result or {}).get("outcome") in STANDING_REFUSALS
    }


def missing_title(body: dict) -> MissingTitle:
    return MissingTitle(
        tmdb_id=body["tmdb_id"],
        title=body["title"],
        media_type=MediaType(body["media_type"]),
        year=body["year"],
        rating=body["rating"],
        vote_count=body["vote_count"],
        language=body["language"],
        demand=body["demand"],
        tags=set(body["tags"]),
    )


def finish_candidate_in_session(session: Session, candidate_id: int, outcome) -> None:
    row = session.get(RequestCandidate, candidate_id) if candidate_id is not None else None
    if row is None:
        return
    row.detail, row.send_failed = outcome.detail, outcome.send_failed
    if outcome.arr_slug:
        row.arr_slug = outcome.arr_slug
    if outcome.status == "requested":
        row.status = "sent"
        row.sent_at = datetime.now(UTC)
    elif row.status == "suggested":
        # The owner wants it, so it waits for them with the reason, whoever is shown it from here on.
        row.status = "pending"


def settle_unfinished_claims(session: Session, *conditions: ColumnElement[bool], detail: str) -> int:
    """Close the matching claims that have no final outcome, so they stop blocking their titles. Returns how many.

    A claim never started was not sent. One that started may have been, so only the owner can clear it.
    """
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    claims = session.scalars(
        select(AssistantRequestDispatch).where(
            AssistantRequestDispatch.status.in_(("reserved", "external_started")), *conditions
        )
    ).all()
    for claim in claims:
        claim.status = "outcome_unknown" if claim.status == "external_started" else "refused"
        claim.finished_at = datetime.now(UTC)
        claim.result = {"detail": detail}
    return len(claims)


def recover_abandoned_request_dispatches(sessions) -> int:
    """Run once during startup, before workers: an old process cannot still finish these calls.

    A claim whose send job is still queued or running is left alone, because that job comes back to it.
    Run this after the stale jobs were requeued or failed, so their state is final.
    """
    from shortlist.server.db.assistant_models import AssistantRequestDispatch

    with sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        open_jobs = select(Job.operation_id).where(
            Job.kind == "assistant.request_send",
            Job.status.in_(("queued", "running")),
            Job.operation_id.is_not(None),
        )
        operation = AssistantRequestDispatch.operation_id
        changed = settle_unfinished_claims(
            session,
            # `NOT IN` is neither true nor false for a NULL, and manual and automatic claims have no operation.
            or_(operation.is_(None), operation.not_in(open_jobs)),
            detail="The previous server stopped before a final acquisition outcome was recorded.",
        )
        session.commit()
    return changed


def acquisition_review_token(claim) -> str:
    """Bind the browser decision to exact title, destination, status and outcome facts."""
    facts = {
        "id": claim.id,
        "origin": claim.origin,
        "request_body": claim.request_body,
        "destination": claim.destination,
        "status": claim.status,
        "result": claim.result,
        "created_at": str(claim.created_at),
        "external_started_at": str(claim.external_started_at),
        "finished_at": str(claim.finished_at),
    }
    return hashlib.sha256(json.dumps(facts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
