"""Runs API: list, detail with per-user diffs and picks, trigger a run."""

from __future__ import annotations

import functools
from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from loguru import logger
from sqlalchemy import JSON, ColumnElement, String, func
from sqlalchemy.orm import InstrumentedAttribute, Session, joinedload, undefer

from shortlist.engine.clients.http_retry import redact
from shortlist.server.api.schemas_runs import (
    RunCancelledOut,
    RunCreatedOut,
    RunDetailOut,
    RunLogLineOut,
    RunsDeletedOut,
    RunsSummaryOut,
    RunSummaryOut,
    RunUserTraceOut,
)
from shortlist.server.api.serializers import run_pick_dict, stored_pick_dict
from shortlist.server.auth import require_owner
from shortlist.server.db.models import (
    DEFAULT_SLUG,
    Collection,
    PickRow,
    RequestCandidate,
    Run,
    RunSharedRow,
    RunUser,
    iso_utc,
)
from shortlist.server.db.scopes import FULL_RUN
from shortlist.server.notifications import failed_summary, run_outcome, run_problem_alert, unresolved_run_problem
from shortlist.server.run_measurements import findings_by_username
from shortlist.server.schema_base import StrictRequestModel
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.services.redaction import known_identifiers, redact_all
from shortlist.server.services.report_cache import invalidate_report_cache
from shortlist.server.services.report_service import runs_that_built
from shortlist.server.services.retention import delete_runs
from shortlist.server.services.rows.empty_rows import empty_reason, recorded_in_run
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/runs", tags=["runs"], dependencies=[Depends(require_owner)])


class RunRequest(StrictRequestModel):
    user_ids: list[int] | None = None
    # Scope the run to specific rows (None = every row). Privacy is unaffected: build_only only narrows
    # the delivery loop; the sweep, share-filter merge, and promotion still see every row (plex-safety).
    collection_ids: list[int] | None = None
    dry_run: bool = False


def _sorted_names(names: Iterable[str]) -> list[str]:
    return sorted(names, key=str.casefold)


def _measured_names(stats: dict, key: str) -> list[str] | None:
    """The sorted names under `stats[key]`, or None when the run did not record that key at all."""
    found = stats.get(key)
    if found is None:
        return None
    return _sorted_names(findings_by_username(found) if isinstance(found, dict) else found)


def _run_privacy(run: Run) -> dict | None:
    """The privacy facts a run persisted, or None when it never reached the point of measuring them.

    `runs.persistence` writes `unhideable_rows` only when the run actually measured, so its absence
    means "not measured" — which must never read as an empty, all-clear finding. A dry run reaches
    the privacy loop and records the key, but it built no rows, so its finding is no all-clear either.
    """
    stats = run.stats or {}
    unhideable = stats.get("unhideable_rows")
    if unhideable is None or run.dry_run:
        return None
    return {
        # The engine records an account only when it sees somebody else's rows, but an empty list
        # is not a finding whoever wrote it.
        "can_see_others": _sorted_names(name for name, keys in findings_by_username(unhideable).items() if keys),
        # Each of these has its own measured flag: an absent key is "not checked", never [] — runs
        # recorded before `unreadable_filters` existed, and runs whose enforcement check could not
        # vouch for every account type (`filters_enforcement_measured`).
        "unreadable_filters": _measured_names(stats, "unreadable_filters"),
        "filters_not_enforced": _measured_names(stats, "filters_not_enforced"),
        # Accounts the run could not vouch for. None on a run recorded before these keys existed.
        "unchecked": _measured_names(stats, "privacy_unchecked"),
        "write_failed": _measured_names(stats, "privacy_write_failed"),
        "left_alone": _measured_names(stats, "privacy_left_alone"),
    }


def _has_privacy_warning(privacy: dict | None) -> bool:
    """Whether an `ok` run's `_run_privacy` flags somebody: what the web's `hasPrivacyWarning` calls
    "OK with warnings". `left_alone` is the owner's own choice, so it never counts."""
    if privacy is None:
        return False
    flagged = ("can_see_others", "unreadable_filters", "filters_not_enforced", "write_failed", "unchecked")
    return any(privacy[key] for key in flagged)


def _run_summary(run: Run) -> dict:
    return {
        "id": run.id,
        "trigger": run.trigger,
        "started_at": iso_utc(run.started_at),
        # When the engine actually began. NULL on a run that never got out of the queue — the page
        # needs to tell "waited nine minutes then cancelled" apart from "worked for nine minutes".
        "began_at": iso_utc(run.began_at),
        "finished_at": iso_utc(run.finished_at),
        "status": run.status,
        "dry_run": run.dry_run,
        "stats": run.stats or {},
        # Why a run failed. A run-level failure (a refused share filter, a sweep that could not run) has no
        # person to carry it, so the page needs it here.
        "error": (run.stats or {}).get("error"),
        "promotion_blockers": (run.stats or {}).get("promotion_blockers") or [],
        "privacy": _run_privacy(run),
    }


@router.get("", response_model=list[RunSummaryOut])
def list_runs(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    collection: str | None = None,
    before_id: int | None = None,
    watch: bool = False,
) -> list[dict]:
    """Recent runs, newest first.

    `collection` (a row slug) narrows to runs that built that row. `before_id` is a cursor: pass the id of
    the oldest run you already have to get the next older page. `watch` includes the short refreshes made
    after someone finished something, which are left out otherwise.
    """
    # A cursor rather than an offset because runs are inserted while the caller reads.
    with request.app.state.sessions() as session:
        query = session.query(Run).order_by(Run.id.desc())
        if not watch:
            query = query.filter(FULL_RUN)
        if collection:
            query = query.filter(Run.id.in_(runs_that_built(collection)))
        if before_id is not None:
            query = query.filter(Run.id < before_id)
        runs = query.limit(limit).all()
        return [_run_summary(r) for r in runs]


@router.get("/summary", response_model=RunsSummaryOut)
def runs_summary(request: Request) -> dict:
    """Totals for the Runs page header: how many runs, how many succeeded/failed, and the last one."""
    with request.app.state.sessions() as session:
        counted = FULL_RUN
        total = session.query(func.count(Run.id)).filter(counted).scalar() or 0
        ok = session.query(func.count(Run.id)).filter(counted, Run.status == "ok").scalar() or 0
        error = session.query(func.count(Run.id)).filter(counted, Run.status == "error").scalar() or 0
        last = session.query(Run).filter(counted, Run.status.in_(("ok", "error"))).order_by(Run.id.desc()).first()
        warned, newest_warned = 0, None
        # Only the columns `_run_privacy` reads: the whole history is walked here.
        measured = (
            session.query(Run.id, Run.stats, Run.dry_run).filter(counted, Run.status == "ok").order_by(Run.id.desc())
        )
        for run in measured:
            privacy = _run_privacy(run)
            if _has_privacy_warning(privacy):
                warned += 1
                newest_warned = newest_warned or {"id": run.id, "privacy": privacy}
        return {
            "total": total,
            "ok": ok,
            "error": error,
            "last_finished": iso_utc(last.finished_at) if last else None,
            "last_status": last.status if last else None,
            "warned": warned,
            "newest_warned": newest_warned,
            "unresolved": _unresolved_run(session),
        }


def _unresolved_run(session: Session) -> dict | None:
    """The failed run the bell reports, dismissed or not, or None when every failure has been made good."""
    run = unresolved_run_problem(session)
    if run is None:
        return None
    return {
        "id": run.id,
        "started_at": iso_utc(run.started_at),
        "failed": "" if run_outcome(run.status, run.stats) == "failed" else failed_summary(run.stats),
        "alert_id": run_problem_alert(run)["id"],
    }


@router.delete("", response_model=RunsDeletedOut)
def clear_runs(request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Delete all run history (the Runs list and per-person detail and traces). Picks are kept, so the
    dashboard's lifetime metrics and watch tracking keep working. Nothing changes on Plex.
    """
    with request.app.state.sessions() as session:
        runs = session.query(Run.id, Run.status).all()
        if any(run.status in ("queued", "running") for run in runs):
            raise HTTPException(
                status_code=409, detail="Wait for queued or running runs to finish before clearing history."
            )
        # Only the runs just listed: one that starts meanwhile keeps its record.
        deleted = delete_runs(session, [run.id for run in runs])
        add_audit(session, "runs.cleared", "info", deleted=deleted, actor=actor_of(auth, request))
        session.commit()
    invalidate_report_cache()
    logger.info("run history cleared: {} run(s) deleted", deleted)
    return {"deleted": deleted}


def _web_share(users: list[dict]) -> dict | None:
    """The share of this run's delivered picks that the AI web search found, for the default row and for all rows.

    None when nothing in the run shows the AI search ran: no AI tokens, no Exa searches and no pick it found.
    Counted per delivered pick, so a row spanning two libraries counts each library's copy.
    """
    delivered = [
        (entry.get("row_slug"), pick.get("sources") or [])
        for user in users
        for entry in user["breakdown"]
        for pick in entry.get("picks") or []
    ]
    ran = any(user["llm_tokens_by_step"].get("llm_web") or user["exa_searches"] for user in users) or any(
        "llm_web" in sources for _, sources in delivered
    )
    if not ran:
        return None

    def share(sources: list[list[str]]) -> float | None:
        return sum("llm_web" in s for s in sources) / len(sources) if sources else None

    return {
        "picked": share([sources for slug, sources in delivered if slug == DEFAULT_SLUG]),
        "all": share([sources for _, sources in delivered]),
    }


def _with_provenance(breakdown: list[dict], picks: list[PickRow]) -> list[dict]:
    """Fill in `sources`/`affinity`/`year`/`rating`/`rating_key` on breakdown picks from the picks table.

    A stored breakdown from an older run can lack any of these while its `picks` rows have them, so the page
    explains the run without waiting for a rebuild. The join is on row, library and title, because one title
    can sit in two rows or libraries with different provenance and a different Plex item.

    Each field is filled independently, and a value already in the blob wins: the blob is what the engine
    delivered.
    """
    placed: dict[tuple, PickRow] = {}
    # Picks recorded without a row or library can only be matched by title, as can a breakdown entry that
    # names neither.
    unplaced: dict[tuple, PickRow] = {}
    by_title: dict[tuple, PickRow] = {}
    for p in picks:
        title = (p.tmdb_id, p.media_type)
        by_title[title] = p
        if p.collection_slug and p.section_key:
            placed[(p.collection_slug, p.section_key, *title)] = p
        else:
            unplaced[title] = p
    out = []
    for entry in breakdown:
        slug, library = entry.get("row_slug"), entry.get("library_key")
        enriched = []
        for pick in entry.get("picks") or []:
            title = (pick.get("tmdb_id"), pick.get("media_type"))
            row = (
                placed.get((slug, library, *title)) or unplaced.get(title) if slug and library else by_title.get(title)
            )
            if row is None:
                enriched.append(pick)
                continue
            filled = dict(pick)
            if not filled.get("sources"):
                filled["sources"] = row.source_list
            if "affinity" not in filled:
                filled["affinity"] = row.affinity
            # `year` is legitimately None (a cold-start pick has no TMDB year), so presence of the
            # KEY decides, not truthiness — otherwise every such pick is re-looked-up for ever.
            if "year" not in filled:
                filled["year"] = row.year
            if "rating" not in filled:
                filled["rating"] = row.rating
            if not filled.get("rating_key"):
                filled["rating_key"] = row.rating_key
            enriched.append(filled)
        out.append({**entry, "picks": enriched})
    return out


def _tmdb_ids_in(blob: object) -> set[int]:
    """Every ``tmdb_id`` mentioned anywhere in a trace/breakdown blob.

    Walked generically rather than by reaching into named stages: the trace's shape is the engine's,
    it has gained stages several times, and the page looks an outcome up for any candidate it renders.
    A structural walk cannot fall behind that; a hand-written list of paths silently would.
    """
    found: set[int] = set()
    stack: list[object] = [blob]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            value = node.get("tmdb_id")
            if isinstance(value, int):
                found.add(value)
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return found


#: `.in_()` binds one parameter per id and SQLite's compiled ceiling is 999 on older builds, so a
#: long trace is queried in chunks rather than in one statement that would raise.
_ID_CHUNK = 500


def _request_outcomes(session, tmdb_ids: set[int]) -> dict[str, dict]:
    """What became of every wanted-but-missing title, keyed ``"<tmdb_id>:<media_type>"``.

    The trace's "not in your libraries" drops are the titles the curator wanted that no delivery
    library held; some of those become Sonarr/Radarr requests. This joins the request inbox back so
    the trace can say WHICH — "requested from Radarr" vs "queued for your approval". Request state is
    run-WIDE (one row per title, whoever wanted it), so the key is title-only.

    Scoped to the ids this trace mentions: ``request_candidates`` grows every night, for ever.

    `hidden` rows are kept: they're still `status="sent"` — the request DID happen, and the trace
    records what happened, not what's currently in the inbox.
    """
    if not tmdb_ids:
        return {}
    ids = sorted(tmdb_ids)
    rows = []
    for start in range(0, len(ids), _ID_CHUNK):
        rows.extend(
            session.query(RequestCandidate)
            # No run put a suggestion on file.
            .filter(
                RequestCandidate.tmdb_id.in_(ids[start : start + _ID_CHUNK]), RequestCandidate.status != "suggested"
            )
            .all()
        )
    return {
        f"{r.tmdb_id}:{r.media_type}": {
            "status": r.status,  # pending | sent | rejected
            "detail": r.detail or "",
            "arr_slug": r.arr_slug,
            "excluded": r.excluded,  # on the arr's import-exclusion list — approving is a no-op
        }
        for r in rows
    }


def _run_user_picks(run: Run, run_user: RunUser, picks: list) -> list[dict]:
    """A person's picks for the run page: the picks table, or for a dry run (which writes none) the copy
    kept on the run's trace."""
    if run.dry_run:
        return [stored_pick_dict(p) for p in (run_user.trace or {}).get("picks") or []]
    return [run_pick_dict(p) for p in picks]


def _has_trace(column: InstrumentedAttribute) -> ColumnElement[bool]:
    """SQL for "a trace was recorded", so the run page never loads the trace itself (about 100 KB each).

    The `picks` key does not count: a dry run stores its picks there, including an empty list for a skipped
    person who has no trace at all.
    """
    return func.coalesce(func.json_remove(column, "$.picks"), "{}", type_=String).notin_(("{}", "null"))


def _shareable_errors(session: Session, secrets: SecretBox) -> Callable[[str | None], str | None]:
    """Masks a stored failure for a public report, the way the support page and log download do.

    This server's identifiers are read once, and only when there is a failure to mask.
    """
    known = functools.cache(lambda: known_identifiers(session, secrets))

    def shareable(error: str | None) -> str | None:
        return None if error is None else redact_all(redact(error), known())

    return shareable


def _empty_reasons(session: Session, run_id: int, users: list[tuple[RunUser, dict]]) -> None:
    """Say on each person's payload why a row this run tried for them got nothing."""
    unbuilt: list[tuple[RunUser, dict, list[str]]] = []
    for run_user, payload in users:
        if run_user.status not in ("ok", "cold_start"):
            continue
        held = {entry.get("row_slug") for entry in run_user.breakdown or []}
        slugs = [s for s, decision in (run_user.rows_considered or {}).items() if decision == "due" and s not in held]
        if slugs:
            unbuilt.append((run_user, payload, slugs))
    if not unbuilt:
        return
    rows = {row.slug: row for row in session.query(Collection)}
    recorded = recorded_in_run(session, run_id, [run_user.user_id for run_user, _, _ in unbuilt])
    for run_user, payload, slugs in unbuilt:
        payload["empty_reasons"] = {
            slug: empty_reason(rows[slug], recorded[run_user.user_id]) for slug in slugs if slug in rows
        }


@router.get("/{run_id}", response_model=RunDetailOut)
def get_run(run_id: int, request: Request) -> dict:
    with request.app.state.sessions() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        # Read in SQL for the same reason as `_has_trace`: the run page never loads the trace.
        skipped_rules = func.json_extract(RunUser.trace, "$.exclusions_skipped", type_=JSON)
        run_users = (
            session.query(RunUser, _has_trace(RunUser.trace), skipped_rules)
            .options(joinedload(RunUser.user))
            .filter(RunUser.run_id == run_id)
            .order_by(RunUser.user_id)
        )
        if run.dry_run:  # its picks are read from the trace, so load every one here rather than one query each
            run_users = run_users.options(undefer(RunUser.trace))
        picks_by_user: defaultdict[int, list[PickRow]] = defaultdict(list)
        for pick in session.query(PickRow).filter_by(run_id=run_id).order_by(PickRow.rank):
            picks_by_user[pick.user_id].append(pick)
        shareable = _shareable_errors(session, request.app.state.secrets)
        users = []
        reported: list[tuple[RunUser, dict]] = []
        completed_slugs = set()
        for run_user, has_trace, exclusions_skipped in run_users:
            picks = picks_by_user[run_user.user_id]
            completed_slugs.add(run_user.user.slug)
            users.append(
                {
                    "username": run_user.user.username,
                    # nickname → Tautulli friendly name → username; the runs view shows this so a
                    # person reads the same in runs as on the Users page (see User.display_name).
                    "display_name": run_user.user.display_name,
                    "slug": run_user.user.slug,
                    "status": run_user.status,
                    "error": run_user.error,
                    "shareable_error": shareable(run_user.error),
                    # Why a `skipped` result happened — an explanation, not a failure (NULL on
                    # legacy rows and on every non-skipped result).
                    "reason": run_user.reason,
                    "duration_ms": run_user.duration_ms,
                    "llm_tokens": run_user.llm_tokens,
                    # Where this user's AI tokens went ({} on legacy rows), and Exa searches (billed
                    # per search, not per token — kept apart from the token totals).
                    "llm_tokens_by_step": run_user.llm_tokens_by_step or {},
                    "exa_searches": run_user.exa_searches,
                    "diff": run_user.diff or {},
                    "picks": _run_user_picks(run, run_user, picks),
                    # Per-(row, library) breakdown; [] on legacy runs -> UI falls back to diff + picks.
                    "breakdown": _with_provenance(run_user.breakdown or [], picks),
                    # Whether a full pipeline trace was recorded for this user (fetched on demand from
                    # the trace endpoint — the blob is large, so it stays out of the detail payload).
                    "has_trace": bool(has_trace),
                    # Which per-person rows this run considered for them, and what it decided. `{}` on
                    # a legacy run — "not recorded", which the UI must not render as "none".
                    "rows_considered": run_user.rows_considered or {},
                    # What each row cost this person. `None` on a legacy run — "not recorded", which
                    # the UI must not render as 0s.
                    "cost": run_user.cost,
                    "exclusions_skipped": exclusions_skipped or [],
                }
            )
            reported.append((run_user, users[-1]))
        if run.finished_at is not None:
            _empty_reasons(session, run_id, reported)
        # Users who haven't finished yet show as "pending" so the UI can pre-populate the list
        # during a live run instead of only showing people after they complete.
        expected = (run.stats or {}).get("expected_users", [])
        pending = [
            {
                "username": u["username"],
                "display_name": u.get("display_name", u["username"]),
                "slug": u["slug"],
                "status": "pending",
                "error": None,
                "shareable_error": None,
                "reason": None,
                "duration_ms": None,
                "llm_tokens": 0,
                "llm_tokens_by_step": {},
                "exa_searches": 0,
                "diff": {},
                "picks": [],
                "breakdown": [],
                "has_trace": False,
                "rows_considered": {},
                # Same shape as a finished user's: null means "not recorded", never 0s — and a
                # pending user has no cost to report either way.
                "cost": None,
                "exclusions_skipped": [],
            }
            for u in expected
            if u["slug"] not in completed_slugs
        ]
        stored_rows = (
            session.query(RunSharedRow, _has_trace(RunSharedRow.trace))
            .filter(RunSharedRow.run_id == run_id)
            .order_by(RunSharedRow.collection_slug)
        )
        shared_rows = [
            {
                "collection_slug": row.collection_slug,
                "row_title": row.row_title or row.collection_slug,
                "status": row.status,
                "error": row.error,
                "shareable_error": shareable(row.error),
                "reason": row.reason,
                "duration_ms": row.duration_ms,
                "llm_tokens": row.llm_tokens,
                "llm_tokens_by_step": row.llm_tokens_by_step or {},
                "exa_searches": row.exa_searches,
                "diff": row.diff or {},
                "picks": [stored_pick_dict(p) for p in (row.picks or [])],
                # A shared row's picks live on the row itself, not in `picks`, so there is nothing to
                # join provenance from — the breakdown already carries its own per-library picks.
                "breakdown": row.breakdown or [],
                "has_trace": bool(has_trace),
            }
            for row, has_trace in stored_rows
        ]
        return {
            **_run_summary(run),
            "users": users + pending,
            "shared_rows": shared_rows,
            "web_share": _web_share(users),
        }


@router.get("/{run_id}/users/{user_id}/trace", response_model=RunUserTraceOut)
def get_run_user_trace(run_id: int, user_id: int, request: Request) -> dict:
    """The full pipeline trace for one person in one run: the seeds, each candidate source's queries and
    results, the web search and RAG prompts, and the titles proposed.

    Fetched on demand because it is large. The body is `{}` for a run that recorded no trace, or for a
    skipped person.
    """
    with request.app.state.sessions() as session:
        run_user = session.get(RunUser, (run_id, user_id))
        if run_user is None:
            raise HTTPException(status_code=404, detail="no such user in this run")
        # The delivered ending of the flow — what each library's row ended up with, and why — lives on
        # the picks table + breakdown blob, not in the trace dict. Join it here so the trace page can
        # show "what we built per library" as the last stage without a second fetch.
        picks = session.query(PickRow).filter_by(run_id=run_id, user_id=run_user.user_id).order_by(PickRow.rank).all()
        # A dry run's picks ride on the stored trace; they are not part of the trace.
        trace = {key: value for key, value in (run_user.trace or {}).items() if key != "picks"}
        breakdown = _in_rank_order(_with_provenance(run_user.breakdown or [], picks))
        return {
            "username": run_user.user.username,
            "display_name": run_user.user.display_name,
            "status": run_user.status,
            # Surfaced so the trace page can explain a failed/skipped person, not just show partial
            # stages: `error` for a failure, `reason` for a (non-failing) skip.
            "error": run_user.error,
            "reason": run_user.reason,
            "trace": trace,
            "breakdown": breakdown,
            # What became of the titles the curator wanted but no library held. The trace marks those
            # "not in your libraries"; this says whether the request subsystem then asked Sonarr/Radarr
            # for them (or queued them for the owner), keyed by "<tmdb_id>:<media_type>" so the UI can
            # overlay the outcome onto that fate. Run-WIDE state (a title is requested once for the
            # whole server, whoever wanted it) — the overlay is scoped by only matching this user's
            # missing titles. Empty on a deployment with requests off.
            "requests": _request_outcomes(session, _tmdb_ids_in(trace) | _tmdb_ids_in(breakdown)),
        }


def _in_rank_order(breakdown: list[dict]) -> list[dict]:
    """The trace lists picks by rank. The stored blob holds them in the order written to Plex, which a row's
    pick order (shuffle, rotate, newest) rearranges."""
    return [
        {**entry, "picks": sorted(entry.get("picks") or [], key=lambda pick: pick.get("rank") or 0)}
        for entry in breakdown
    ]


@router.get("/{run_id}/rows/{collection_slug}/trace", response_model=RunUserTraceOut)
def get_run_shared_row_trace(run_id: int, collection_slug: str, request: Request) -> dict:
    """The full pipeline trace for one shared row in one run.

    Same response model as the person trace. A shared row is a tally of pooled watching: it has `history`
    (the most watched titles, each with an empty `library`) and a filled `breakdown`, and no `gathers`, since
    nothing is searched. The row's title is returned as `username` and `display_name`. The body is `{}` for a
    run recorded before shared rows were traced.
    """
    with request.app.state.sessions() as session:
        row = session.get(RunSharedRow, (run_id, collection_slug))
        if row is None:
            raise HTTPException(status_code=404, detail="no such shared row in this run")
        trace = row.trace or {}
        breakdown = _in_rank_order(row.breakdown or [])
        title = row.row_title or row.collection_slug
        return {
            "username": title,
            "display_name": title,
            "status": row.status,
            "error": row.error,
            "reason": row.reason,
            "trace": trace,
            "breakdown": breakdown,
            "requests": _request_outcomes(session, _tmdb_ids_in(trace) | _tmdb_ids_in(breakdown)),
        }


@router.get("/{run_id}/log", response_model=list[RunLogLineOut])
def get_run_log(
    run_id: int,
    request: Request,
    after_seq: int | None = None,
    format: Literal["json", "text"] = "json",
) -> list[dict] | PlainTextResponse:
    """The run's activity log: per-person stages, then the server-wide phases after them.

    Served live while the run is in flight and from stored lines afterwards. `after_seq` returns only lines
    past that sequence number. `format=text` returns plain text for download. The schema describes the JSON
    form.
    """
    # The text branch returns a Response directly, which FastAPI passes through untouched.
    lines = request.app.state.run_service.run_log(run_id, after_seq=after_seq)
    if format == "text":
        return PlainTextResponse(
            _log_as_text(lines), headers={"Content-Disposition": f'inline; filename="run-{run_id}.log"'}
        )
    return lines


def _log_as_text(lines: list[dict]) -> str:
    """One line per entry: timestamp, subject, stage, then counts and reason. Deliberately plain —
    this is what someone pastes into a bug report."""
    out = []
    for entry in lines:
        counts = " ".join(f"{k}={v}" for k, v in (entry.get("counts") or {}).items())
        parts = [entry.get("ts", ""), entry.get("user", ""), entry.get("stage", ""), counts, entry.get("reason", "")]
        out.append("  ".join(p for p in parts if p))
    return "\n".join(out) + ("\n" if out else "")


@router.post("", status_code=202, response_model=RunCreatedOut)
async def trigger_run(body: RunRequest, request: Request) -> dict:
    """Start a run. With everyone paused, one that names rows or people is refused; one that names neither still
    checks every account's privacy."""
    if body.collection_ids or body.user_ids:
        with request.app.state.sessions() as session:
            if SettingsStore(session).get("paused_all"):
                raise HTTPException(
                    status_code=409,
                    detail="Everyone is paused, so nothing was built. Press Resume all under Settings, System first.",
                )
    run_id = await request.app.state.run_service.start_run(
        trigger="manual",
        dry_run=body.dry_run,
        user_ids=body.user_ids,
        collection_ids=body.collection_ids,
    )
    return {"run_id": run_id}


@router.post("/{run_id}/cancel", response_model=RunCancelledOut)
async def cancel_run(run_id: int, request: Request) -> dict:
    """Ask the in-flight run to stop. It finishes the person it is on, then stops, and still merges the share
    filters and promotes every row delivered so far. It sends no requests to Radarr, Sonarr or Overseerr
    from then on.

    Asking twice succeeds. A queued run is cancelled at once. Answers 409 only when the run is neither queued
    nor executing on this server.
    """
    if not await request.app.state.run_service.cancel_run_off_loop(run_id):
        raise HTTPException(status_code=409, detail="This run isn't currently running.")
    return {"cancelling": True}
