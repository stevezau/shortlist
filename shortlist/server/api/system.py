"""System API: the operator's toolbox.

Health (the one unauthenticated endpoint, for Docker's HEALTHCHECK), version and update check, the
sync/backup schedule summary, the owner API token, the log viewer and its zip export, the diagnostics
bundle, the Plex library/collection reads the Rows editor offers, backups, the background-job queue,
and the full uninstall.

**Auth is declared once, at router construction**, exactly like every sibling router: ``_authed``
carries ``require_owner`` and everything hangs off it. ``/health`` is the sole exception — Docker's
HEALTHCHECK has no session — and FastAPI has no way to *drop* a router-level dependency for a single
route, so it lives on ``_public``, a bare router with nothing else on it.

Both are mounted onto the exported ``router`` at the BOTTOM of this module, which is deliberate:
``router`` does not exist while the handlers below are being defined, so a ``@router.get(...)``
written among them fails at import instead of quietly shipping an unauthenticated endpoint. This is
the router with ``POST /system/uninstall``, ``GET /system/debug`` and ``GET /system/api-token`` on it
— a forgotten gate here is the worst one in the app. Add new endpoints to ``_authed``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import platform
import secrets as pysecrets
from datetime import UTC, datetime
from functools import partial
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse
from loguru import logger
from pydantic import BaseModel, Field

import shortlist
from shortlist.engine.clients.http_retry import redact
from shortlist.logging_config import normalize_level
from shortlist.server.auth import API_TOKEN_KEY, API_TOKEN_PREFIX, require_owner
from shortlist.server.db.models import Collection, RestrictionSnapshotRow, User, iso_utc
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.scheduler import rebuild_schedule
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services import jobs, log_reader
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.services.connection_choices import (
    INTERACTIVE_TIMEOUT_S as _CONNECTION_INTERACTIVE_TIMEOUT_S,
)
from shortlist.server.services.connection_choices import (
    PLEX_READ_TTL_S as _CONNECTION_PLEX_READ_TTL_S,
)
from shortlist.server.services.connection_choices import (
    read_libraries,
    read_library_anchor_choices,
)
from shortlist.server.settings_store import SettingsStore

_TOKEN_CREATED_KEY = "api.token_created_at"

# Kept as module names for owner API regression compatibility; shared reads own their behavior.
INTERACTIVE_TIMEOUT_S = _CONNECTION_INTERACTIVE_TIMEOUT_S
PLEX_READ_TTL_S = _CONNECTION_PLEX_READ_TTL_S

#: Owner-gated. Everything except `/health` goes here — see the module docstring.
_authed = APIRouter(dependencies=[Depends(require_owner)])
#: Unauthenticated, and it holds exactly one route. Nothing else may be added to it.
_public = APIRouter()


class VersionOut(PassthroughModel):
    """The running version."""

    # extra="allow" is on every response model in this file, nested ones included: a strict Pydantic response
    # model drops any key the handler returned but the model does not declare, so a missed field would vanish and
    # blank out a page.

    current_version: str
    latest_version: str | None
    update_available: bool
    install_type: str
    #: Commit and ref this build came from — empty on a source checkout. A `:dev` image reports the
    #: same version number for every push between two releases, so these are the only fields that
    #: identify WHICH build is running.
    git_sha: str
    git_branch: str


@_authed.get("/version", response_model=VersionOut)
async def version(request: Request) -> dict:
    """Current + latest version and whether an update is available."""
    from shortlist.server.version_check import version_info

    return version_info()


class HealthOut(PassthroughModel):
    status: str


@_public.get("/health", response_model=HealthOut)
async def health() -> dict:
    """Liveness check. This is the one unauthenticated endpoint and it carries no version. The UI reads the
    version from `/system/version`, which requires the owner.
    """
    # Docker's HEALTHCHECK is the consumer. No version, so an unauthenticated caller cannot look up advisories for
    # the build.
    return {"status": "ok"}


class ApiTokenStatusOut(PassthroughModel):
    """Status of the owner API token."""

    # No example or default is declared on `token`: a schema ships to the browser and a credential does not belong
    # in one (plex-safety rule 9).

    enabled: bool
    created_at: str | None
    token: str | None


@_authed.get("/api-token", response_model=ApiTokenStatusOut)
async def api_token_status(request: Request) -> dict:
    """The owner API token itself (decrypted, so the owner can reveal and copy it), plus whether one exists and
    when it was made. Owner only. Never returned by `GET /api/settings`.
    """
    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        # One this secret.key cannot read no longer works, so the card offers a new one.
        token = store.readable_secret(API_TOKEN_KEY)
        return {
            "enabled": bool(token),
            "created_at": store.get(_TOKEN_CREATED_KEY) or None,
            "token": token or None,
        }


class ApiTokenCreatedOut(PassthroughModel):
    token: str
    created_at: str


@_authed.post("/api-token", response_model=ApiTokenCreatedOut)
async def create_api_token(request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Generate (or replace) the owner API token. Stored encrypted at rest; regenerating invalidates
    the previous token immediately."""
    token = API_TOKEN_PREFIX + pysecrets.token_urlsafe(32)
    created = datetime.now(UTC).isoformat()
    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        store.set(API_TOKEN_KEY, token)  # encrypted at rest via SECRET_KEYS
        store.set(_TOKEN_CREATED_KEY, created)
        # Audit the mint of an owner-level, CSRF-exempt credential — never the token
        # (plex-safety rule 10).
        add_audit(session, "api_token.create", "info", actor=actor_of(auth, request))
        session.commit()
    logger.info("owner API token (re)generated")  # NEVER log the token itself
    return {"token": token, "created_at": created}


class ApiTokenRevokedOut(PassthroughModel):
    enabled: bool


@_authed.delete("/api-token", response_model=ApiTokenRevokedOut)
async def revoke_api_token(request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Revoke the API token. Any script still using it gets 401 on its next call."""
    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        store.set(API_TOKEN_KEY, "")
        store.set(_TOKEN_CREATED_KEY, "")
        add_audit(session, "api_token.revoke", "warning", actor=actor_of(auth, request))
        session.commit()
    logger.info("owner API token revoked")
    return {"enabled": False}


class ImageProviderOut(PassthroughModel):
    capable: bool
    provider: str
    reason: str  # plain-English, user-facing; "" when capable


@_authed.get("/image-provider", response_model=ImageProviderOut)
async def image_provider(request: Request) -> dict:
    """Whether the configured AI provider can generate poster images, with a plain-English reason if not. The
    row editor uses it to enable the "Generate" poster option.
    """
    from shortlist.server.services.poster_service import image_provider_status

    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        return image_provider_status(store)


class LogLineOut(PassthroughModel):
    """One parsed log entry. `ts` is null for a line that could not be dated (a raw traceback)."""

    ts: str | None
    level: str
    source: str
    message: str


class LogsOut(PassthroughModel):
    lines: list[LogLineOut]
    total_matched: int
    truncated: bool
    file: str | None  # None when there is no log file yet


@_authed.get("/logs", response_model=LogsOut)
async def logs(request: Request, level: str = "DEBUG", q: str = "", limit: int = 1000) -> dict:
    """The rotating log file, parsed and filtered, so a problem can be diagnosed without `docker logs`.

    Every line is redacted before it leaves the server.
    """
    return await asyncio.get_running_loop().run_in_executor(
        None,
        lambda: log_reader.read_lines(
            request.app.state.config_dir,
            level=normalize_level(level),
            query=q,
            limit=max(1, min(limit, 5000)),
        ),
    )


@_authed.get("/logs/download")
async def logs_download(request: Request) -> Response:
    """Every log file as a redacted zip, for attaching to a bug report."""
    from shortlist.server.services.redaction import known_identifiers

    # Read here and passed in: `build_zip` redacts this server's own machine id and address by exact
    # match — the only pass a novel escaping cannot slip past — and it has no session to look them up
    # with. A comment rather than docstring prose: FastAPI publishes the docstring as this endpoint's
    # OpenAPI description, and internal plumbing does not belong in the API contract.
    with request.app.state.sessions() as session:
        literals = known_identifiers(session)
    payload = await asyncio.get_running_loop().run_in_executor(
        None, lambda: log_reader.build_zip(request.app.state.config_dir, literals)
    )
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="shortlist-logs-{stamp}.zip"'},
    )


@_authed.get("/debug", response_class=PlainTextResponse)
async def debug_bundle(request: Request) -> str:
    """A pasteable diagnostics bundle for bug reports: version, database migration head, scheduler jobs,
    connection status and record counts.

    Plain text with no secrets. Each connection is reported as yes or no, never a token or key.
    """
    from sqlalchemy import func, text

    from shortlist.server.db.models import PickRow, RequestCandidate, Run
    from shortlist.server.version_check import build_provenance

    lines: list[str] = ["=== Shortlist debug bundle ===", f"version: {shortlist.__version__}"]
    # The FIRST question on any `:dev` bug report — the version number is identical for every push
    # between two releases, so without the commit there is no way to know which code is running.
    git_sha, git_branch = build_provenance()
    lines.append(f"build: {git_branch or '(source checkout)'} {git_sha or ''}".rstrip())
    lines.append(f"python: {platform.python_version()} on {platform.system()} {platform.machine()}")
    lines.append(f"time: {datetime.now(UTC).isoformat()}  TZ={os.environ.get('TZ', '(unset)')}")

    with request.app.state.sessions() as session:
        # With the secret box: `tmdb.apikey` below is a SECRET_KEY, and a boxless store now refuses
        # those outright rather than silently handing back ciphertext. The value is only ever
        # `bool()`-ed here — it is never rendered into the bundle (rule 9).
        store = SettingsStore(session, request.app.state.secrets)
        head = session.execute(text("select version_num from alembic_version")).scalar()
        lines.append(f"db migration head: {head}")

        counts = {
            "users": session.query(func.count(User.id)).scalar(),
            "rows": session.query(func.count(Collection.id)).scalar(),
            "runs": session.query(func.count(Run.id)).scalar(),
            "picks": session.query(func.count(PickRow.id)).scalar(),
            "requests": session.query(func.count(RequestCandidate.id)).scalar(),
            "restriction snapshots": session.query(func.count(RestrictionSnapshotRow.user_id)).scalar(),
        }
        lines.append("counts: " + ", ".join(f"{k}={v}" for k, v in counts.items()))

        # Connections — configured yes/no ONLY, never the value; the sole exception is the curator
        # PROVIDER NAME ("anthropic"/"openai"/…), which is non-secret and useful in a bug report (the
        # curator API key is never read here).
        conns = {
            "plex": bool(store.get("plex.url")),
            "tautulli": bool(store.get("tautulli.url")),
            "tmdb": store.has_secret("tmdb.apikey"),
            "curator": store.get("curator.provider"),
            "requests": bool(store.get("requests.enabled")),
            "request_target": store.get("requests.target"),
            "overseerr": bool(store.get("requests.overseerr.url")),
            "radarr": bool(store.get("requests.radarr.url")),
            "sonarr": bool(store.get("requests.sonarr.url")),
        }
        lines.append("connections: " + ", ".join(f"{k}={v}" for k, v in conns.items()))
        lines.append(f"paused: {bool(store.get('paused_all'))}  log level: {store.get('log.level')}")

        last = session.query(Run).filter(Run.status.in_(("ok", "error"))).order_by(Run.id.desc()).first()
        if last:
            lines.append(f"last run: #{last.id} {last.status} at {iso_utc(last.finished_at)} ({last.stats or {}})")

    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is not None:
        scheduled = [f"{j.id}→{iso_utc(j.next_run_time)}" for j in scheduler.get_jobs()]
        lines.append("scheduled jobs: " + (", ".join(scheduled) if scheduled else "(none)"))

    lines.append("=== end ===")
    return "\n".join(lines)


class LibraryOut(PassthroughModel):
    key: str
    title: str
    #: Closed by the READ, not by Plex: `PlexClient.sections()` defaults to `("movie", "show")` and
    #: filters everything else out, so a music or photo library never reaches this response.
    type: Literal["movie", "show"]


@_authed.get("/libraries", response_model=list[LibraryOut])
async def libraries(request: Request) -> list[dict]:
    """The server's movie/show libraries, so the Rows editor can offer them as delivery targets."""
    return await asyncio.get_running_loop().run_in_executor(None, read_libraries, request.app.state)


class LibraryCollectionOut(PassthroughModel):
    """A candidate anchor: its title, and whether it has a position on a Plex shelf, which decides whether it
    can anchor anything.
    """

    # Title, because the shelf is ordered by title, not by rating key.

    title: str
    #: False for ANY hub Plex reports as promoted nowhere, built-in or collection — it occupies no
    #: position a viewer can see, so there is nothing to sit beside. The engine refuses a
    #: built-in like any other, because accepting one would place nothing and say nothing. Both sides
    #: read `can_anchor`, so this can only drift if that does.
    on_shelf: bool


@_authed.get("/libraries/{key}/collections", response_model=list[LibraryCollectionOut])
async def library_collections(key: str, request: Request) -> list[dict]:
    """Collections in a library that Shortlist does not own and Plex can order: the candidate anchors for
    placing Shortlist rows on the Recommended shelf.

    Shortlist's own collections are excluded. To anchor to another Shortlist row, use its row slug
    (`hub_anchor[library].row`) instead.
    """
    # A Shortlist row is never anchored by title: a per-person row is one collection per person, so a title names
    # one account's copy and places the row for that account only (issue #81). Our collections are excluded by the
    # invisible title marker, never by reading labels: collection.labels makes plexapi re-read each collection,
    # and a read that returns no Label looks like an unlabelled row (plex-safety rule 4), which once made every
    # Shortlist row appear here.
    return await asyncio.get_running_loop().run_in_executor(
        None, lambda: read_library_anchor_choices(request.app.state, key)
    )


class OwnedCollectionOut(PassthroughModel):
    library: str
    title: str
    label: str
    rating_key: int
    kind: Literal["user", "shared"]  # a per-person row's label, or a shared row's own slug
    slug: str
    orphan: bool  # its user or shared row is gone from the app — safe to remove


class OwnedCollectionsOut(PassthroughModel):
    collections: list[OwnedCollectionOut]
    total: int
    orphans: int


@_authed.get("/owned-collections", response_model=OwnedCollectionsOut)
async def owned_collections_audit(request: Request) -> dict:
    """Read-only cleanup audit: every Shortlist-labelled collection currently on Plex, one entry each.

    An entry is flagged `orphan` when the owner of its label is gone from the app: the person for a
    per-person row, or the shared row for a shared collection. It does not use the database, so it shows
    what a cleanup or uninstall would find and remove.
    """
    # Per-person rows share one label per user, so orphaning is user-level. Shared collections are 1:1 with their
    # slug (rule 10).
    from shortlist.engine.clients.plex_pms import PlexClient
    from shortlist.engine.delivery import strip_marker
    from shortlist.engine.models import SHARED_LABEL_PREFIX

    state = request.app.state

    def read() -> dict:
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            url, token = store.get("plex.url"), store.get("plex.token")
            user_slugs = {u.slug for u in session.query(User).all()}
            coll_slugs = {c.slug for c in session.query(Collection).all()}
        if not url or not token:
            raise HTTPException(status_code=409, detail="Plex isn't connected yet")

        shared_prefix = SHARED_LABEL_PREFIX.lower()
        out: list[dict] = []
        for row in PlexClient(url, token).list_owned_collections("shortlist"):
            label = row["label"].lower()
            if label.startswith(shared_prefix):
                slug, kind, known = label[len(shared_prefix) :], "shared", label[len(shared_prefix) :] in coll_slugs
            else:
                slug = label[len("shortlist_") :]
                kind, known = "user", slug in user_slugs
            out.append(
                {
                    "library": row["library"],
                    "title": strip_marker(row["title"]),
                    "label": row["label"],
                    "rating_key": row["rating_key"],
                    "kind": kind,
                    "slug": slug,
                    "orphan": not known,  # its user (per-person) or shared row is gone from the app — safe to remove
                }
            )
        # Orphans first (the ones worth a look), then by library and title.
        out.sort(key=lambda x: (not x["orphan"], x["library"], x["title"]))
        return {"collections": out, "total": len(out), "orphans": sum(1 for x in out if x["orphan"])}

    return await asyncio.get_running_loop().run_in_executor(None, read)


class UninstallRequest(BaseModel):
    confirm: str = ""
    dry_run: bool = False  # preview: report what WOULD be restored/deleted (rule 8)


class UninstallSkippedOut(PassthroughModel):
    """An account that has left this Plex server, so its snapshot can never be restored."""

    user: str
    plex_account_id: int
    reason: str


class UninstallFailedOut(PassthroughModel):
    """An account plex.tv refused. The rest of the uninstall still ran."""

    # Issue #96.

    user: str
    error: str


class UninstallUnreachableOut(PassthroughModel):
    """An account that plex.tv's roster did not list but that Shortlist's records say is on this server."""

    # A separate field from filters_failed because the two need different handling: a refused write is worth
    # retrying, while an absent roster entry means plex.tv gave an answer we do not believe. A consumer should not
    # have to match on an error string to tell them apart.

    user: str
    plex_account_id: int
    reason: str


class UninstallCollectionOut(PassthroughModel):
    """One Shortlist collection the uninstall deletes, by where it lives and whose it is."""

    library: str
    # The owner's name when we know them, otherwise the label's slug, or "account <id>" for a row with no label.
    person: str
    title: str


class UninstallOut(PassthroughModel):
    filters_restored: int
    filters_skipped: list[UninstallSkippedOut]  # gone for good — named so the report is honest
    filters_unreachable: list[UninstallUnreachableOut]  # roster disagreed with us — worth retrying
    filters_failed: list[UninstallFailedOut]
    collections_deleted: list[str]  # titles, so the preview names what would go
    # The same collections, each with its library and person.
    collections_detail: list[UninstallCollectionOut] = Field(default_factory=list)
    rows_disabled: int
    dry_run: bool
    message: str


def _uninstall_message(result: dict, *, dry_run: bool) -> str:
    """The one line the Uninstall page shows, and the only one an API consumer gets.

    "Your server is as we found it" is the whole claim the operator is trusting, so it is said only
    when it is TRUE. Every caveat composes rather than short-circuits, so failures never hide departed accounts.
    """
    skipped = len(result["filters_skipped"])
    unreachable = len(result["filters_unreachable"])
    failed = len(result["filters_failed"])

    def accounts(n: int) -> str:
        return f"{n} account{'' if n == 1 else 's'}"

    # plex.tv listed NONE of the accounts on file. Two readings, and nothing here can tell them
    # apart: the owner really has stopped sharing with everybody, or the roster read failed. Saying
    # "run it again to retry" sends an owner in the first case round a loop that can never close —
    # `user_sync` never stamps `departed_at` from an empty roster, so their last account can never
    # become corroborated and would report this on every attempt, for ever.
    #
    # Gated on how many accounts the ROSTER carried, never on how many were restored. `restored`
    # counts accounts that NEEDED a write, so an account already matching its snapshot doesn't
    # increment it — and a second uninstall run (the retry the page instructs) has everyone matching
    # already. Keyed on `restored`, that run told an operator whose roster was perfectly healthy that
    # they might have unshared everybody, which is the opposite of the truth and stops them retrying
    # the one account that still carries our labels.
    if unreachable and not result["accounts_listed"]:
        lead = "Preview only, nothing was changed. " if dry_run else ""
        on_file = accounts(unreachable + skipped)
        return (
            f"{lead}plex.tv listed none of the {on_file} on file. If you have already stopped sharing "
            "this server with those people, there is nothing left to put back. Otherwise this looks "
            "like a failed read, so try again."
        )

    parts = []
    if not result["filters_flushed"]:
        parts.append("plex.tv has the restored share filters, but Plex Media Server may not have applied them yet.")
    if failed:
        parts.append(f"{failed} share filter{'' if failed == 1 else 's'} could not be restored. See the event log.")
    if unreachable:
        says = "is" if unreachable == 1 else "are"
        parts.append(f"plex.tv did not list {accounts(unreachable)} our records say {says} on this server.")
    if skipped:
        parts.append(f"{accounts(skipped)} {'has' if skipped == 1 else 'have'} since left this server.")

    if dry_run:
        # The preview is the rehearsal the FAQ tells people to trust (rule 8). Swallowing "plex.tv
        # could not see N of your accounts" here hides the one signal that should make an operator
        # wait before typing UNINSTALL.
        return " ".join(["Preview only, nothing was changed.", *parts])
    if not parts:
        return "Your server is as we found it."
    if failed or unreachable or not result["filters_flushed"]:
        return " ".join(["Finished, with some accounts left over:", *parts])
    return " ".join(["Your server is as we found it, apart from this:", *parts])


@_authed.post("/uninstall", response_model=UninstallOut)
async def uninstall(body: UninstallRequest, request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Restore every share filter snapshot, delete every Shortlist collection, disable every row and clear its
    schedule so nothing rebuilds, and report.

    `dry_run=true` previews the plan. The real run requires the confirmation string `UNINSTALL`.
    """
    if force_dry_run():
        # Safe mode (a demo/test instance pointed at a real server): uninstall only ever previews —
        # never restores share filters or deletes collections on the real server.
        body.dry_run = True
    if not body.dry_run and body.confirm != "UNINSTALL":
        raise HTTPException(status_code=422, detail='type "UNINSTALL" to confirm')
    state = request.app.state
    # An ALREADY-RUNNING engine run is the one case row-disable-first cannot cover: clearing the
    # schedule does not cancel a run in flight, and that run holds a pre-loaded roster and row list
    # it will keep merging `label!=shortlist_*` from — into accounts this uninstall has just
    # restored.
    #
    # The policy is: 409 for a RUN, the writer lock (below) for everything else. A run can last many
    # minutes — one TV-library write alone costs ~16s on a real server — so waiting on the lock would
    # leave the request hanging with nothing on screen to say why. A writer JOB is short enough to
    # wait for, and the lock covers it.
    if not body.dry_run and state.run_service.is_running():
        raise HTTPException(
            status_code=409,
            detail="A run is in progress. Wait for it to finish or cancel it, then uninstall.",
        )
    loop = asyncio.get_running_loop()

    def emit(label: str, **extra: object) -> None:
        # Stream one live step to the SSE bus from the executor thread, so the Uninstall page shows
        # exactly what's happening (like the run activity log). Real uninstall only — the dry-run
        # preview is instant and needs no stream.
        if not body.dry_run:
            loop.call_soon_threadsafe(state.bus.publish, "uninstall.progress", {"label": label, **extra})

    # PHASE 1, before anything reaches Plex: switch every row off and clear its schedule.
    #
    # First, not last, and that ordering is load-bearing. It is a local DB write — the cheapest and
    # most reversible step in the whole flow — and doing it first means every failure below lands on
    # a Shortlist that is genuinely switched off. Run it last (as this did) and a crash anywhere in
    # the Plex phases leaves `rows_disabled == 0` with the schedule still armed, so the nightly run
    # rebuilds the collections and re-merges the excludes the operator just paid to remove. The 500
    # says "run it again to finish the rest"; the scheduler could get there first.
    with state.sessions() as session:
        enabled_rows = session.query(Collection).filter_by(enabled=True).all()
        rows_disabled = len(enabled_rows)
        if not body.dry_run:
            for row in enabled_rows:
                row.enabled = False
            session.commit()
    if not body.dry_run:
        rebuild_schedule(request.app)
        emit(f"Switched off {rows_disabled} row{'' if rows_disabled == 1 else 's'} and cleared their schedules")

    def do_uninstall() -> tuple[dict, list[dict], Exception | None]:
        from shortlist.engine import filter_flush
        from shortlist.engine.delivery import has_marker, marker_account
        from shortlist.engine.models import SHARED_LABEL_PREFIX, FilterSnapshot, RunReport, UserProfile, UserType
        from shortlist.engine.privacy import (
            RESTRICTED_FILTER_FIELDS,
            RestoreVerificationError,
            resolve_restore_targets,
            restore_user_restrictions,
        )

        per_user_events: list[dict] = []
        restored = 0
        skipped: list[dict] = []
        unreachable_out: list[dict] = []
        failed: list[dict] = []
        accounts_listed = 0
        flushed = True
        deleted: list[str] = []
        deleted_detail: list[dict] = []
        unconfirmed: list[dict] = []

        def report() -> dict:
            # Built from whatever has actually happened so far, so a run that dies partway still
            # returns a truthful report to be audited (rule 10) instead of losing it with the frame.
            return {
                "filters_restored": restored,
                "filters_skipped": skipped,
                "filters_unreachable": unreachable_out,
                "filters_failed": failed,
                "collections_deleted": deleted,
                "collections_detail": deleted_detail,
                # A delete that raised may still have reached Plex. Audit only, like `accounts_listed`.
                "collections_unconfirmed": unconfirmed,
                "rows_disabled": rows_disabled,
                "dry_run": body.dry_run,
                # How many of our snapshotted accounts plex.tv's roster carried. Stripped from the
                # API response, but KEPT in the audit event on purpose: it is what distinguishes a
                # failed roster read from a no-op run after the fact. It exists because the summary
                # line has to tell "the roster listed nobody" apart from "nobody needed a write",
                # which produce the same number of restores.
                "accounts_listed": accounts_listed,
                # False when Plex may not have applied the restored filters; the message says so.
                "filters_flushed": flushed,
            }

        # Built here, inside the guard, rather than at the top: Phase 1 has ALREADY switched every
        # row off by this point, so a failure to build a Plex client (no server row, a token that
        # will not decrypt) must still reach the audit log and the "your rows are switched off"
        # message — not escape the executor as a bare 500 that says nothing about what it left behind.
        try:
            ctx = state.run_service.build_context(dry_run=body.dry_run)
        except Exception as e:
            return report(), per_user_events, e

        def delete(delete_it, collection, library: str, person: str) -> None:
            # Listed as deleted only once Plex answered: `delete_owned_collection` hides the row first, and a
            # timeout may or may not have landed.
            entry = {"library": library, "person": person, "title": collection.title}
            if not body.dry_run:
                try:
                    delete_it()
                except Exception:
                    unconfirmed.append(entry)
                    raise
            deleted.append(collection.title)
            deleted_detail.append(entry)

        # PHASE 2: delete the rows BEFORE restoring the filters that hide them.
        #
        # Rule 1 in reverse. Restoring first strips each account's `label!=shortlist_*` while the rows
        # still exist and are still promoted to Shared Home — issue #88's exact state, for as long as
        # a full section+collection walk takes. Deleting first cannot leak: a failure here leaves the
        # excludes in place, which is an omission, not exposure. There is no failure mode where
        # restore-first wins.
        try:
            emit("Reading your Plex libraries to find Shortlist collections…")
            with state.sessions() as session:
                users = session.query(User).all()
                names_by_slug = {u.slug: u.username for u in users}
                names_by_account = {u.plex_account_id: u.username for u in users}
            for section in ctx.plex.sections():
                for collection in section.collections():
                    label = next(
                        (lb.tag.lower() for lb in collection.labels if lb.tag.lower().startswith("shortlist_")), None
                    )
                    # The title marker alone proves a collection is ours. A label read can come back empty, and a
                    # row skipped here would be left with nothing hiding it once the filters are restored.
                    if label is None and not has_marker(collection.title):
                        continue
                    if label is None:
                        account = marker_account(collection.title)
                        # A shared row's marker carries account 0.
                        person = names_by_account.get(account, f"account {account}") if account else "Shared row"
                    elif label.startswith(SHARED_LABEL_PREFIX.lower()):
                        # A shared row's label is `shortlist__shared_<slug>`; slicing off "shortlist_" would name
                        # a person "_shared_<slug>".
                        person = "Shared row"
                    else:
                        slug = label[len("shortlist_") :]
                        person = names_by_slug.get(slug, slug)
                    if not body.dry_run:
                        emit(f"Deleting collection “{collection.title}” from Plex…")
                    delete(
                        partial(ctx.plex.delete_owned_collection, collection, "shortlist"),
                        collection,
                        section.title,
                        person,
                    )
            # Privacy-check collections an interrupted run left behind carry no `shortlist_` label, so the walk
            # above never matched them. `delete_privacy_sentinel` accepts nothing else.
            for sentinel in ctx.plex.privacy_sentinels():
                if not body.dry_run:
                    emit(f"Deleting privacy check collection “{sentinel.title}” from Plex…")
                delete(partial(ctx.plex.delete_privacy_sentinel, sentinel), sentinel, "Privacy check", "Shortlist")
            if not body.dry_run:
                # Read again before any filter is touched: a row still on the server needs the excludes hiding it.
                ctx.plex.invalidate_collections_cache()
                left = [f"{row['library']}: {row['title']}" for row in ctx.plex.owned_row_surfaces(flags=False)]
                if left:
                    raise RuntimeError(
                        f"{len(left)} Shortlist row(s) are still on Plex, so their share filters were left in "
                        f"place ({', '.join(left)})"
                    )
        except Exception as e:
            return report(), per_user_events, e

        # PHASE 3: put every account's share filters back.
        with state.sessions() as session:
            users = {u.id: u for u in session.query(User).all()}
            snapshots = [
                FilterSnapshot(
                    plex_account_id=user.plex_account_id,
                    username=user.username,
                    taken_at=row.taken_at,
                    filters=row.filters_before,
                )
                for row in session.query(RestrictionSnapshotRow).filter_by(reason="initial").all()
                # A snapshot whose users row has gone: nothing left to name it by (migration 0064).
                if (user := users.get(row.user_id)) is not None
            ]
            # What our OWN records say about who has left, so "the roster omits them" can be
            # corroborated rather than guessed at. See `resolve_restore_targets`.
            believed_departed = frozenset(
                u.plex_account_id
                for u in session.query(User).filter((User.departed_at.isnot(None)) | (User.removed_at.isnot(None)))
            )

        if snapshots:
            # Narrated BEFORE the read, not after: this is a plex.tv round-trip. Resolving first left
            # the page silent through it — on the scariest button in the product a wordless pause
            # reads as a hang.
            emit("Checking which of these accounts are still on your Plex server…")
        try:
            targets, departed, unreachable = resolve_restore_targets(
                ctx.plextv, snapshots, believed_departed=believed_departed
            )
        except Exception as e:
            return report(), per_user_events, e
        # Set the moment `targets` exists, so nothing between here and the summary line can leave it
        # reading a stale 0 — which would report "plex.tv listed nobody" over a healthy roster.
        accounts_listed = len(targets)

        for snapshot in departed:
            logger.info("uninstall: {} is no longer on this Plex server — nothing to restore", snapshot.username)
            skipped.append(
                {
                    "user": snapshot.username,
                    "plex_account_id": snapshot.plex_account_id,
                    "reason": "no longer on this Plex server",
                }
            )
        for snapshot in unreachable:
            # Distinct from departed on purpose: our records say this account IS here, so a roster
            # that omits it is a disagreement, not a departure. Their filters keep Shortlist's
            # entries, and saying so is the only thing that makes a partial read actionable.
            logger.warning("uninstall: plex.tv did not list {}, who our records say is here", snapshot.username)
            unreachable_out.append(
                {
                    "user": snapshot.username,
                    "plex_account_id": snapshot.plex_account_id,
                    "reason": "plex.tv did not list this account, but our records say it is on this server",
                }
            )

        written = RunReport(started_at=datetime.now(UTC), dry_run=body.dry_run)

        def to_flush(snapshot: FilterSnapshot, remote) -> None:
            # Both fields the flush can re-send, changed or not: the re-send is what makes Plex read them all again.
            user = UserProfile(snapshot.username, snapshot.plex_account_id, UserType.SHARED)
            fields = {
                name: (remote.filters.get(name, ""), snapshot.filters.get(name, ""))
                for name in RESTRICTED_FILTER_FIELDS
            }
            filter_flush.record_filter_write(ctx, written, user, fields)

        total = len(targets)
        if total:
            emit(
                f"Restoring share filters for {total} {'person' if total == 1 else 'people'} via plex.tv "
                f"(it slows down if plex.tv rate-limits)…"
            )
        if skipped:
            emit(
                f"Skipping {len(skipped)} account{'' if len(skipped) == 1 else 's'} no longer on your server, "
                "so their settings can't be reached to restore"
            )
        if unreachable_out:
            # Narrated too, not only reported at the end. The live log is what the operator watches;
            # without this, accounts in this bucket are simply missing from it — "restoring 38 users"
            # on a 40-account server, with nothing saying where the other two went.
            emit(
                f"plex.tv did not list {len(unreachable_out)} account"
                f"{'' if len(unreachable_out) == 1 else 's'} our records say are on this server. "
                "Their filters keep Shortlist's entries until a retry"
            )
        for i, (snapshot, remote) in enumerate(targets, 1):
            emit(f"[{i}/{total}] Restoring {snapshot.username}'s share filter on plex.tv…")
            try:
                if restore_user_restrictions(ctx.plextv, snapshot, remote, dry_run=body.dry_run):
                    restored += 1
                    to_flush(snapshot, remote)
                    per_user_events.append(
                        {"user": snapshot.username, "restored_to": snapshot.filters, "dry_run": body.dry_run}
                    )
                    emit(f"    ✓ {snapshot.username} restored", done=restored, total=total)
            except Exception as e:
                # One account must never abort the rest. The operator has already typed UNINSTALL, and
                # every account the loop does not reach keeps Shortlist's excludes for ever (#96).
                detail = redact(f"{type(e).__name__}: {e}")
                logger.error("uninstall: {} could not be restored — {}", snapshot.username, detail)
                failed.append({"user": snapshot.username, "error": detail})
                # A write that plex.tv ACCEPTED and we then failed to verify still changed that
                # account, so it is audited as a write we could not confirm rather than dropped
                # (rule 10). Only RestoreVerificationError means the write may have reached plex.tv;
                # a failure before the PUT changed nothing and has nothing to record.
                if isinstance(e, RestoreVerificationError):
                    to_flush(snapshot, remote)
                    per_user_events.append(
                        {
                            "user": snapshot.username,
                            "attempted": e.attempted,
                            "verified": False,
                            "error": detail,
                            "dry_run": body.dry_run,
                        }
                    )
                emit(f"    ✗ {snapshot.username} could not be restored: {detail}")

        # Plex drops the notice for a filter write made seconds after another one (plex-safety rule 3), and no
        # later run follows an uninstall to catch up.
        if written.unflushed_filter_writes and not body.dry_run:
            emit("Waiting a moment, then making Plex apply the restored share filters…")
        flushed = filter_flush.flush_filters(ctx, written)

        return report(), per_user_events, None

    # The one-writer lock for Plex/plex.tv, the same one engine runs and writer jobs take. A real
    # uninstall deletes collections and merges share filters, so it is a writer like any other —
    # without this a privacy sync firing mid-uninstall re-merges the `label!=shortlist_*` excludes
    # onto accounts the restore loop has already put back, silently, with nothing to catch it since
    # the Privacy Check was removed (2026-07-16). Held across the whole Plex phase, not per user.
    #
    # A PREVIEW never takes it. It writes nothing, so it has no business holding the one-writer lock
    # — and taking it would quietly undo the `not body.dry_run` gate on the 409 above, leaving the
    # preview to spin for the length of a run with nothing on screen to explain why.
    writer = jobs.plex_writer_lock() if not body.dry_run else contextlib.nullcontext()
    async with writer:
        result, per_user, fatal = await asyncio.get_running_loop().run_in_executor(None, do_uninstall)
    actor = actor_of(auth, request)
    with state.sessions() as session:
        for entry in per_user:
            add_audit(session, "uninstall.user", "warning", **entry, actor=actor)
        summary = dict(result)
        if fatal is not None:
            # Without this the audit row asserts a clean uninstall that actually died partway.
            summary["stopped_by"] = redact(f"{type(fatal).__name__}: {fatal}")
        add_audit(session, "system.uninstall", "warning", **summary, actor=actor)
        session.commit()
    if fatal is not None:
        detail = redact(f"{type(fatal).__name__}: {fatal}")
        logger.error("UNINSTALL stopped partway: {} — partial result {}", detail, result)
        done = result["filters_restored"]
        raise HTTPException(
            status_code=500,
            detail=(
                f"Uninstall stopped after restoring {done} share filter{'' if done == 1 else 's'}: {detail}. "
                "Your rows are switched off. The event log shows what changed. "
                "Run it again to finish the rest."
            ),
        ) from fatal
    logger.warning("UNINSTALL {}: {}", "preview" if body.dry_run else "executed", result)
    message = _uninstall_message(result, dry_run=body.dry_run)
    # The `internal` keys are for the message above and the audit event, not part of the contract. Response
    # models here are `extra="allow"` on purpose (an undeclared key must never be silently dropped),
    # which means an internal key would ship as a public field unless it is taken out by hand.
    internal = ("accounts_listed", "collections_unconfirmed", "filters_flushed")
    return {**{k: v for k, v in result.items() if k not in internal}, "message": message}


# -- Backups -----------------------------------------------------------------------------------


class BackupOut(PassthroughModel):
    name: str  # the filename, and the id `POST /backups/restore` takes
    size_bytes: int
    created_at: str


@_authed.get("/backups", response_model=list[BackupOut])
async def get_backups(request: Request) -> list[dict]:
    """List available DB backups, newest first."""
    from shortlist.server.services.backup import list_backups

    return list_backups(request.app.state.config_dir)


class BackupCreatedOut(PassthroughModel):
    """A manual backup. It carries no `created_at` because it was just taken."""

    name: str
    size_bytes: int


@_authed.post("/backups", response_model=BackupCreatedOut)
async def create_backup(request: Request) -> dict:
    """Take a manual backup now."""
    from shortlist.server.services.backup import take_backup

    state = request.app.state
    max_keep = _backup_limit(state)
    path = await asyncio.get_running_loop().run_in_executor(
        None, lambda: take_backup(state.config_dir, label="manual", max_keep=max_keep)
    )
    if path is None:
        raise HTTPException(status_code=500, detail="backup failed")
    return {"name": path.name, "size_bytes": path.stat().st_size}


class RestoreRequest(BaseModel):
    name: str


class BackupRestoredOut(PassthroughModel):
    restored: str
    message: str
    # Named apart from `message` so the UI renders it as a warning rather than a receipt — a restore
    # also restores who could see which rows (see the handler).
    privacy_note: str


@_authed.post("/backups/restore", response_model=BackupRestoredOut)
async def restore_backup_endpoint(
    body: RestoreRequest, request: Request, auth: Annotated[dict, Depends(require_owner)]
) -> dict:
    """Queue a restore from a named backup. It is applied when the app next starts, and can be seen and
    cancelled (`GET` and `DELETE` below) until then. A restore left waiting for over a day is not applied.

    A restore changes who may see what. Restoring a copy taken before a shared row's audience was narrowed
    brings the wider audience back, and the next privacy pass then removes the excludes that were hiding
    that row. The response and the audit trail say so.
    """
    # Not applied here: the running app has the database open, and swapping the file under its pooled connections
    # let the shutdown checkpoint write the old database back over the restored one. backups.apply_pending_restore
    # swaps it in at boot, takes the pre-restore copy there, and audits it in the restored database. The shared-
    # exclude prune is the only un-hiding path Shortlist has (rule 10).
    from shortlist.server.services.backup import request_restore

    state = request.app.state
    max_keep = _backup_limit(state)
    ok = await asyncio.get_running_loop().run_in_executor(
        None, lambda: request_restore(state.config_dir, body.name, max_keep=max_keep)
    )
    if not ok:
        raise HTTPException(status_code=404, detail="backup not found")
    with state.sessions() as session:
        add_audit(session, "backup.restore_requested", "warning", backup=body.name, actor=actor_of(auth, request))
        session.commit()
    return {
        "restored": body.name,
        "message": (
            "Ready to restore. Restart the container to swap this backup in; a copy of the current "
            "database is saved first."
        ),
        # Named separately from `message` so the UI can render it as a warning rather than a receipt.
        "privacy_note": (
            "This also restores who could see which rows at the time of the backup. If you have "
            "narrowed a shared row's audience since then, those people can see it again after the "
            "next run. Check Rows before restarting."
        ),
    }


class PendingRestore(PassthroughModel):
    backup: str
    requested_at: str


class PendingRestoreOut(PassthroughModel):
    """The restore waiting for a restart, if any."""

    pending: PendingRestore | None


@_authed.get("/backups/restore", response_model=PendingRestoreOut)
async def pending_restore_endpoint(request: Request) -> dict:
    """The restore waiting for the next start, so the owner can see it is still to come, or cancel it."""
    from shortlist.server.services.backup import pending_restore

    return {"pending": pending_restore(request.app.state.config_dir)}


@_authed.delete("/backups/restore", response_model=PendingRestoreOut)
async def cancel_restore_endpoint(request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Cancel the restore waiting for the next start. Nothing has been changed yet, so nothing is undone."""
    from shortlist.server.services.backup import cancel_restore

    state = request.app.state
    cancelled = cancel_restore(state.config_dir)
    if cancelled is not None:
        with state.sessions() as session:
            add_audit(
                session, "backup.restore_cancelled", "info", backup=cancelled["backup"], actor=actor_of(auth, request)
            )
            session.commit()
    return {"pending": None}


def _backup_limit(state) -> int:
    """The owner's backup limit, as the scheduled backup reads it, for the rotation a backup or restore triggers."""
    from shortlist.server.services.backup import backup_limit

    with state.sessions() as session:
        return backup_limit(SettingsStore(session).get("backup.max_keep"))


#: A job's whole lifecycle: queued -> running -> done | failed, plus the boot recovery that puts a
#: `running` row left by a dead process back to `queued`. `services/jobs.py` writes all four and
#: nothing else, so both job shapes below share this one declaration.
JobStatus = Literal["queued", "running", "done", "failed"]


class JobOut(PassthroughModel):
    """One background job. The same shape on `/jobs` and `/jobs/catalog`."""

    # Built by _job_dict.

    id: int
    kind: str
    status: JobStatus
    attempts: int
    max_attempts: int
    detail: str
    error: str | None
    payload: dict  # data by design (a slug, a row), never a secret — see `_job_dict`
    result: dict
    created_at: str
    started_at: str | None
    finished_at: str | None


def _job_dict(job) -> dict:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "detail": job.detail,
        "error": job.error,
        # What it was asked to do and what came back — the two things an operator needs to judge a
        # failure without going to the container log. `payload` is data by design (a slug, a row),
        # never a secret: job kinds that touch tokens read them from the settings store at run time.
        "payload": job.payload or {},
        "result": job.result or {},
        "created_at": iso_utc(job.created_at),
        "started_at": iso_utc(job.started_at),
        "finished_at": iso_utc(job.finished_at),
    }


@_authed.get("/jobs", response_model=list[JobOut])
async def list_jobs(
    request: Request,
    limit: int = Query(25, ge=1, le=200),
    kind: str | None = None,
    before_id: int | None = None,
    status: JobStatus | None = None,
    exclude_routine: bool = False,
) -> list[dict]:
    """Recent background jobs, newest first. Runs have their own page; this is everything else.

    `kind` narrows to one job type. `before_id` is a cursor: pass the id of the oldest job you already have
    to get the next older page. `status` narrows to one outcome across the whole table. `exclude_routine`
    drops finished jobs whose result was `quiet` (a scheduled privacy sync that found nothing to change) and
    the high-volume automatic kinds, unless they failed. A failure is never dropped.
    """
    # status and exclude_routine exist because a client-side filter over a fetched page cannot work when noise
    # outnumbers news. Measured on a real server: 8 failed privacy.sync jobs sat behind the newest hundred, and on
    # a 46-user server watch.reconcile was 165 of 197 jobs queued in a day. The Jobs page does not pass
    # exclude_routine. A failed reconcile is the only signal that a partial watch went uncredited, so failures are
    # kept.
    from sqlalchemy import and_, func, or_

    from shortlist.server.db.models import Job

    with request.app.state.sessions() as session:
        query = session.query(Job)
        if kind:
            query = query.filter(Job.kind == kind)
        if status:
            query = query.filter(Job.status == status)
        if exclude_routine:
            if noisy := jobs.routine_kinds():
                query = query.filter(or_(Job.kind.notin_(noisy), Job.status == "failed"))
            # A finished job that says it was quiet (a scheduled privacy sync that changed nothing).
            quiet = func.coalesce(func.json_extract(Job.result, "$.quiet"), 0) == 1
            query = query.filter(~and_(Job.status == "done", quiet))
        if before_id is not None:
            query = query.filter(Job.id < before_id)
        rows = query.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit).all()
        return [_job_dict(job) for job in rows]


class JobCatalogEntryOut(PassthroughModel):
    """One card on the Jobs page: what the kind does, when it next runs, and how it went last time."""

    kind: str
    label: str
    description: str
    manual: bool  # may the UI trigger it from a button?
    trigger: str  # what causes it, for the kinds no button can start
    scheduled: bool  # "can run on a timer", NOT "currently does" — `next_run` answers that
    schedule_optional: bool
    schedule_setting: str  # the settings key holding this kind's cron; "" when it has none
    next_run: str | None
    last: JobOut | None
    total: int
    queued: int
    running: int
    failed: int


@_authed.get("/jobs/catalog", response_model=list[JobCatalogEntryOut])
async def jobs_catalog(request: Request) -> list[dict]:
    """Every job Shortlist can run: what it does, when it next runs, and how it went last time.

    Each entry has enough to render a card without a second request per kind.
    """
    from sqlalchemy import func

    from shortlist.server.db.models import Job
    from shortlist.server.services.jobs import CATALOG

    scheduler = getattr(request.app.state, "scheduler", None)

    def next_run(job_id: str | None) -> str | None:
        if not (scheduler and job_id):
            return None
        scheduled = scheduler.get_job(job_id)
        return iso_utc(scheduled.next_run_time) if scheduled and scheduled.next_run_time else None

    with request.app.state.sessions() as session:
        # One grouped scan for the counts, rather than a query per kind per status.
        tallies: dict[tuple[str, str], int] = {
            (kind, status): n
            for kind, status, n in session.query(Job.kind, Job.status, func.count(Job.id)).group_by(
                Job.kind, Job.status
            )
        }
        latest = {
            job.kind: job
            for job in session.query(Job).filter(Job.id.in_(session.query(func.max(Job.id)).group_by(Job.kind))).all()
        }
        out = []
        for entry in CATALOG:
            counts = {status: n for (kind, status), n in tallies.items() if kind == entry.kind}
            last = latest.get(entry.kind)
            out.append(
                {
                    "kind": entry.kind,
                    "label": entry.label,
                    "description": entry.description,
                    "manual": entry.manual,
                    "trigger": entry.trigger,
                    # "can run on a timer", NOT "currently does" — `next_run` answers that. A job with
                    # an optional schedule left blank has a job_id but no trigger.
                    "scheduled": bool(entry.schedule_job_id),
                    "schedule_optional": entry.schedule_optional,
                    # The settings key holding this job's cron, so the UI can offer an editor for any
                    # schedulable job rather than each being wired by hand — which is how privacy sync
                    # and the drift check ended up with no way to set a schedule at all.
                    "schedule_setting": entry.schedule_setting or "",
                    "next_run": next_run(entry.schedule_job_id),
                    "last": _job_dict(last) if last else None,
                    "total": sum(counts.values()),
                    "queued": counts.get("queued", 0),
                    "running": counts.get("running", 0),
                    "failed": counts.get("failed", 0),
                }
            )
        return out


class RunJobRequest(BaseModel):
    kind: str
    payload: dict = {}
    # Return as soon as the job is queued instead of waiting out the drain. The Jobs page sets this
    # and polls: `sync.history` on a large server takes minutes, and holding an HTTP request open
    # that long only ever ends in a proxy timeout — which reads to the operator as a failed job when
    # the job is in fact still running fine. The default stays False so the Tools page's Sync Check
    # card keeps getting its `fixed`/`orphans` preview inline.
    background: bool = False


class JobRunOut(PassthroughModel):
    """The receipt for `POST /jobs`: a subset of `JobOut` plus the sync-check preview lists."""

    id: int
    kind: str
    status: JobStatus
    detail: str
    error: str | None
    fixed: list[str]  # labels the check corrected (or, on a dry run, would correct)
    orphans: list[str]  # labels it would DELETE — kept apart from `fixed`, it cannot be undone


@_authed.post("/jobs", response_model=JobRunOut)
async def run_job(body: RunJobRequest, request: Request) -> dict:
    """Queue a maintenance job and run it immediately. If the attempt fails, the job stays queued and the
    worker retries it with backoff.
    """
    from shortlist.server.services.jobs import KINDS, enqueue, run_pending

    if body.kind not in KINDS:
        raise HTTPException(status_code=422, detail=f"unknown job kind; valid: {sorted(KINDS)}")
    state = request.app.state
    job_id = enqueue(state.sessions, body.kind, body.payload)
    if body.background:
        jobs.drain_in_background(state, f"{body.kind} was started by hand")
    else:
        await run_pending(state)
    from shortlist.server.db.models import Job

    with state.sessions() as session:
        job = session.get(Job, job_id)
        return {
            "id": job.id,
            "kind": job.kind,
            "status": job.status,
            "detail": job.detail,
            "error": job.error,
            # What it actually changed (or, on a dry run, would change) — the preview an operator
            # reads before authorising the live pass. `orphans` is kept apart from `fixed` because
            # deleting a collection is the one thing here that cannot be undone.
            "fixed": (job.result or {}).get("fixed", []),
            "orphans": (job.result or {}).get("orphans", []),
        }


# The exported router, assembled LAST on purpose: see the module docstring. `_public` carries only
# `/health`; `_authed` carries its `require_owner` dependency with it through include_router, so
# every route below /api/system except the health check is owner-gated by construction.
router = APIRouter(prefix="/system", tags=["system"])
router.include_router(_public)
router.include_router(_authed)
