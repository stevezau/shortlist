"""Sending the request inbox to Sonarr, Radarr or Overseerr, reading where the sent titles got to, and checking
that the "Your requests" row can read its sources. The routes in `api/requests.py` parse and respond.

A request asks a download app for a file: it touches no Plex object. The clients are sync, so callers run these in
a worker thread.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Literal

import httpx
from loguru import logger
from sqlalchemy import text
from starlette.datastructures import State

from shortlist.engine.clients.arr import RadarrClient, SonarrClient
from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.seerr import SeerrClient
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.models import MediaType, RequestConfig, RequestOutcome, RequestStatus, TitleKey
from shortlist.engine.requests.missing import RequestBatch, request_titles_by_row
from shortlist.engine.rows.requested import RequestLedger, collect_requests
from shortlist.server.db.assistant_models import AssistantRequestDispatch
from shortlist.server.db.models import Collection, RequestCandidate
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services.audit import add_audit
from shortlist.server.services.requests.actions import (
    UNDECIDED,
    config_for_row,
    finish_request_dispatch,
    missing_title,
    request_configs_by_row,
    request_entry_claim_statuses,
    request_send_entry,
    reserve_request_dispatches,
    settle_unfinished_claims,
    start_manual_request_dispatch,
)
from shortlist.server.services.trailers import overseerr

#: Whether an Arr answered this fetch. "off" means it isn't configured at all — a distinct thing
#: from a configured app that could not be reached, and the UI has to say which.
ArrReach = Literal["ok", "unreachable", "off"]


#: "off" = no URL + key for it; "unreachable" = configured, but the read failed; else "connected".
RowSourceState = Literal["connected", "unreachable", "off"]


_CLAIMED_DETAIL = {
    "outcome_unknown": (
        "A previous send of this title needs checking. Check the app you sent it to, "
        "then use Allow retry under \u201cSends we couldn\u2019t confirm\u201d."
    ),
    "succeeded": "This title was already sent.",
    "reserved": "A send of this title is still running.",
    "external_started": "A send of this title is still running.",
}


class SendRefused(Exception):
    """The send cannot start; the message says why and is safe to show."""


def fetch_request_statuses(state: State) -> dict:
    """Download status of every waiting or sent title, keyed by request id, plus whether each app answered."""
    svc = state.run_service
    cfg, tmdb = svc.build_requests_context()
    if cfg is None:
        return {"statuses": {}, "radarr": "off", "sonarr": "off"}

    with state.sessions() as session:
        rows = session.query(RequestCandidate).filter(RequestCandidate.status.in_(("pending", "sent"))).all()

    if cfg.overseerr:
        # One walk of Overseerr's media table answers every row at once, movies and shows alike,
        # because it keys both by TMDB id — so none of the Sonarr v3 TVDB fallback below applies.

        try:
            state_by_key = SeerrClient(cfg.overseerr).media_state()
            reach: ArrReach = "ok"
        except Exception as e:
            state_by_key, reach = {}, "unreachable"
            logger.warning("request status: Overseerr lookup failed ({})", e)
        return {
            "statuses": {r.id: state_by_key.get(TitleKey(r.tmdb_id, MediaType(r.media_type))) for r in rows},
            "radarr": "off",
            "sonarr": "off",
            "overseerr": reach,
        }

    # One fetch per app up front. A failure here is not fatal: the inbox simply shows no status
    # rather than erroring, which is what it did before this endpoint existed — but it is now
    # REPORTED, so "no badges" can be told apart from "nothing to badge".

    movies: dict[int, str] = {}
    shows_by_tvdb: dict[int, str] = {}
    shows_by_tmdb: dict[int, str] = {}
    radarr_reach: ArrReach = "off"
    sonarr_reach: ArrReach = "off"

    # Each read is a whole-library dump that takes seconds, and the two apps are independent
    # servers, so both start now: the wait is the slower read, not the sum. Results are applied
    # in the old order (Radarr, then Sonarr), and a failure is caught inside its own thread.
    def _guarded(read):
        try:
            return read(), None
        except Exception as e:
            return None, e

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="requests-status") as pool:
        radarr_read = pool.submit(_guarded, lambda: RadarrClient(cfg.radarr).status_by_tmdb()) if cfg.radarr else None
        sonarr_read = pool.submit(_guarded, lambda: SonarrClient(cfg.sonarr).status_by_ids()) if cfg.sonarr else None
        if radarr_read:
            radarr_reach = "ok"
            result, error = radarr_read.result()
            if error is not None:
                radarr_reach = "unreachable"
                logger.warning("request status: Radarr lookup failed ({})", error)
            else:
                movies = result
        if sonarr_read:
            sonarr_reach = "ok"
            result, error = sonarr_read.result()
            if error is not None:
                sonarr_reach = "unreachable"
                logger.warning("request status: Sonarr lookup failed ({})", error)
            else:
                shows_by_tvdb, shows_by_tmdb = result

    statuses: dict[int, str | None] = {}
    for row in rows:
        if row.media_type == "movie":
            statuses[row.id] = movies.get(row.tmdb_id)
            continue
        # Sonarr v4 carries tmdbId on every series, so the map answers directly. On v3 it doesn't,
        # and only then is a per-title TMDB→TVDB lookup worth paying for (cached in the client).
        status = shows_by_tmdb.get(row.tmdb_id)
        if status is None and shows_by_tvdb and not shows_by_tmdb:
            try:
                tvdb_id = tmdb.external_ids(row.tmdb_id, MediaType.SHOW).get("tvdb_id")
            # Deliberately NOT a bare `except Exception`: a wrong enum name here would raise AttributeError,
            # be swallowed to a debug line, and the fallback would silently no-op for ever on Sonarr
            # v3, leaving every show with a blank status. Only
            # a transport failure or the TMDB client's own HTTP error is tolerable here; anything
            # else is a bug and must be loud.
            except (httpx.HTTPError, RuntimeError) as e:
                logger.debug("request status: tvdb lookup for {!r} failed ({})", row.title, e)
                tvdb_id = None
            status = shows_by_tvdb.get(tvdb_id) if tvdb_id else None
        statuses[row.id] = status

    return {"statuses": statuses, "radarr": radarr_reach, "sonarr": sonarr_reach}


def check_request_sources(state: State, pattern: str, row_id: int | None) -> dict:
    """Read every request source once and report whether a "Your requests" row can be built from it."""
    svc = state.run_service

    sources, profiles, db_ids = svc.build_request_sources_only()
    patterns = {pattern} if pattern else set()
    with state.sessions() as session:
        saved = session.query(Collection.requests_tag_pattern).filter(Collection.requests_row, Collection.enabled)
        # Without a row_id nothing is being edited, so every enabled row's pattern counts, as in a run.
        others = saved if row_id is None else saved.filter(Collection.id != row_id)
        patterns |= {p.strip() for (p,) in others if p and p.strip()}
    if sources is None:
        ledger = RequestLedger(titles=[], complete=True)
    else:
        try:
            ledger = collect_requests(sources, profiles, patterns=frozenset(patterns))
        except Exception as e:
            # collect_requests swallows per-source failures itself; this is for anything that
            # goes wrong before a read starts (a client refusing its URL, say).
            logger.warning("requests row check: sources could not be read ({})", redact(str(e)))
            ledger = RequestLedger(
                titles=[], complete=False, problems=[f"Request sources could not be read: {redact(str(e))}"]
            )
            ledger.unreadable = {
                app
                for app, target in (
                    ("Overseerr", sources.overseerr),
                    ("Radarr", sources.radarr),
                    ("Sonarr", sources.sonarr),
                )
                if target
            }

    def state(target: object, app: str) -> RowSourceState:
        # Tracks the READ, not the wording of `problems`: advice ("requester tags were found ...
        # but Overseerr isn't connected") and degradations (media dates) name an app without
        # that app being down.
        if target is None:
            return "off"
        return "unreachable" if app in ledger.unreadable else "connected"

    by_plex = {p.plex_account_id: p for p in profiles}
    tagged = [t for t in ledger.titles if "tag" in t.found_in]
    return {
        "overseerr": state(sources and sources.overseerr, "Overseerr"),
        "radarr": state(sources and sources.radarr, "Radarr"),
        "sonarr": state(sources and sources.sonarr, "Sonarr"),
        "complete": ledger.complete,
        "problems": ledger.problems,
        "seerr_requests": ledger.seerr_requests,
        "seerr_requesters": ledger.seerr_requesters,
        "seerr_linked": ledger.seerr_linked,
        "servers": ledger.seerr_servers,
        "tagged_movies": sum(1 for t in tagged if t.media_type is MediaType.MOVIE),
        "tagged_shows": sum(1 for t in tagged if t.media_type is MediaType.SHOW),
        "people": [
            {
                "user_id": db_ids[p.plex_account_id],
                "display_name": p.display_name,
                "linked": p.plex_account_id in ledger.seerr_plex_ids,
                "ready": sum(1 for t in ledger.for_person(p.plex_account_id) if t.on_disk),
            }
            for p in profiles
        ],
        "tags": [
            {
                "label": m.label,
                "source": m.source,
                "user_id": db_ids.get(m.plex_account_id) if m.plex_account_id is not None else None,
                "display_name": by_plex[m.plex_account_id].display_name if m.plex_account_id in by_plex else "",
                "titles": m.titles,
                "ambiguous": m.ambiguous,
            }
            for m in ledger.tag_matches
        ],
    }


def send_entry(
    configs: dict[str, RequestConfig],
    tmdb: TmdbClient | None,
    entry: dict,
    *,
    dry_run: bool,
    batch: RequestBatch | None,
) -> RequestOutcome:
    """Ask the app for one claimed title and answer with what it said. The inbox and the assistant both send here.

    A real send is refused while safe mode is on. An unexpected failure is logged and answered as an `error`
    carrying none of the app's own text, which `finish_request_dispatch` records as an outcome to check.
    """
    title = missing_title(entry["title"])

    def answer(status: RequestStatus, detail: str) -> RequestOutcome:
        return RequestOutcome(title.tmdb_id, title.title, title.media_type, status, detail)

    if not dry_run and force_dry_run():
        return answer("skipped_not_sent", "Safe mode is on, so nothing was sent.")
    slug = entry["row_slug"] if entry["row_slug"] in configs else ""
    try:
        report = request_titles_by_row(configs, tmdb, [(slug, title)], dry_run=dry_run, batch=batch)
        if not report.outcomes:
            raise RuntimeError("The acquisition service returned no outcome")
        return report.outcomes[0]
    except Exception as e:
        logger.warning(
            "request send: title {} (TMDB {}) failed ({}: {})",
            entry["candidate_id"],
            title.tmdb_id,
            type(e).__name__,
            redact(str(e)),
        )
        detail = (
            "The preview failed; nothing was sent."
            if dry_run
            else "The acquisition outcome is uncertain; check the destination before retrying."
        )
        return answer("error", detail)


def send_inbox_requests(
    state: State, ids: list[int], *, dry_run: bool, actor: str, claim_notes: dict[int, dict] | None = None
) -> dict:
    """Send the chosen pending titles, claiming each one first, and audit what every app answered.

    ``claim_notes`` adds keys, by candidate id, to what that title's claim records.

    Raises:
        SendRefused: requests are off, or a title cannot be claimed.
    """
    svc = state.run_service
    requested_dry_run = dry_run
    safe_mode = force_dry_run()
    dry_run = safe_mode or requested_dry_run
    cfg, tmdb = svc.build_requests_context()
    if cfg is None:
        # Names no app: `cfg` is None precisely because requests are off, so which route the
        # owner would have used is not knowable here — and guessing named the wrong one half
        # the time.
        raise SendRefused("Turn on Find missing titles under Settings, Requests, Basics first.")

    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        rows = (
            session.query(RequestCandidate)
            .filter(RequestCandidate.id.in_(ids), RequestCandidate.status.in_(UNDECIDED))
            .all()
        )
        cfg_by_row = request_configs_by_row(session, cfg)
        entries = [request_send_entry(row, config_for_row(cfg_by_row, row.row_slug)) for row in rows]
        for entry in entries:
            entry.update((claim_notes or {}).get(entry["candidate_id"], {}))
        # One claimed title must not stall the batch: report it and send the rest.
        claimed = {entry["candidate_id"]: status for entry, status in request_entry_claim_statuses(session, entries)}
        skipped = [
            {
                "id": entry["candidate_id"],
                "title": entry["title"]["title"],
                "status": "skipped_claimed",
                "detail": _CLAIMED_DETAIL[claimed[entry["candidate_id"]]],
            }
            for entry in entries
            if entry["candidate_id"] in claimed
        ]
        rows = [row for row in rows if row.id not in claimed]
        entries = [entry for entry in entries if entry["candidate_id"] not in claimed]
        claims = []
        if not dry_run:
            try:
                claims = reserve_request_dispatches(session, rows, entries, origin="manual")
            except ValueError as error:
                raise SendRefused(str(error)) from None
        dispatch_ids = {claim.candidate_id: claim.id for claim in claims}
        session.commit()

    keys = {entry["candidate_id"]: (entry["title"]["media_type"], entry["title"]["tmdb_id"]) for entry in entries}
    if not dry_run:
        overseerr.put_right(state, only=keys.values())
    # Individual durable checkpoints share one invocation-local client cache and server clock.
    # No database transaction remains open during metadata reads or acquisition calls.
    batch = RequestBatch()
    outcomes = list(skipped)
    try:
        for entry in entries:
            title = {"id": entry["candidate_id"], "title": entry["title"]["title"]}
            dispatch_id = dispatch_ids.get(entry["candidate_id"])
            if dispatch_id is not None:
                with state.sessions() as session:
                    session.execute(text("BEGIN IMMEDIATE"))
                    current = start_manual_request_dispatch(session, dispatch_id)
                    session.commit()
                if current is None:
                    detail = "The selected candidate is no longer pending."
                    outcomes.append({**title, "status": "skipped_changed", "detail": detail})
                    continue
            outcome = send_entry(cfg_by_row, tmdb, entry, dry_run=dry_run, batch=batch)
            # Listed before the claim is settled, so the audit keeps what the app answered even if that fails.
            outcomes.append({**title, "status": outcome.status, "detail": outcome.detail})
            # A dry run has no claim, and writes nothing to the inbox row.
            if dispatch_id is not None:
                with state.sessions() as session:
                    finish_request_dispatch(session, dispatch_id, outcome)
                    session.commit()
    finally:
        failed_statuses = ("error", "skipped_not_sent", "skipped_refused")
        failed = any(outcome["status"] in failed_statuses for outcome in outcomes)
        with state.sessions() as session:
            settle_unfinished_claims(
                session,
                AssistantRequestDispatch.id.in_(list(dispatch_ids.values())),
                detail="The send stopped before a final outcome was recorded.",
            )
            add_audit(
                session,
                "requests.send",
                "warning" if failed else "info",
                dry_run=dry_run,
                outcomes=outcomes,
                actor=actor,
            )
            session.commit()
    overseerr.drop_clips(state, [keys[o["id"]] for o in outcomes if o["status"] == "requested"])
    # A dry run the caller asked for counts what it would send. Safe mode was not asked for, and the inbox
    # adds `sent` up as titles asked for.
    counted = () if safe_mode else ("requested", "would_request")
    sent = sum(1 for outcome in outcomes if outcome["status"] in counted)
    return {"sent": sent, "dry_run": dry_run, "outcomes": outcomes}
