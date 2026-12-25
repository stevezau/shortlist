"""Support Mode: a read-only diagnostics surface the OWNER switches on when someone asks them to.

The audience for this module is not the person operating it. A maintainer debugging a stranger's
server can only ever read what that stranger pastes back, so every endpoint here renders its own
findings as a fixed-width ``text`` block alongside the JSON. The UI's "Copy for support" button
copies that string verbatim — which means the wire format is decided (and unit-tested) here, not in
the browser, and cannot drift between the two.

Three rules shape everything below:

* **Read-only.** Nothing in here writes to Plex, plex.tv, or the settings that drive a run. The only
  mutations are the mode's own on/off switch and the audit rows it writes.
* **Gated by a mode, not by obscurity.** `require_support_mode` refuses every tool until the owner
  turns the mode on, and it expires on its own (`_SUPPORT_HOURS`). A hidden URL is not a boundary;
  an expiring, audited mode is one, and "turn on Support Mode" is an instruction a non-technical
  person can follow over chat.
* **Degrade, never blank.** These tools are wanted precisely when something is broken, so each check
  fails on its own and reports the failure as content. A dead PMS must not 500 the page that would
  have told you the PMS is dead.
"""

from __future__ import annotations

import platform
import re
import textwrap
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from datetime import UTC, datetime, time, timedelta
from functools import wraps
from types import MappingProxyType
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse
from loguru import logger
from sqlalchemy import func, or_
from sqlalchemy import text as sa_text
from sqlalchemy.orm import defer

import shortlist
from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plex_pms import watched_page_request
from shortlist.engine.curator import make_curator, provider_configured
from shortlist.engine.models import EngineConfig, RowSpec, is_shared_label
from shortlist.engine.rows import (
    effective_idle_hold_days,
    effective_refresh_days,
    follows_a_watch,
    is_refresh_night,
)
from shortlist.engine.timestamps import as_utc
from shortlist.server.api.offload import MAX_SEARCH_CHARS
from shortlist.server.auth import require_owner
from shortlist.server.db.models import (
    DEFAULT_SLUG,
    Collection,
    CollectionUserOverride,
    Event,
    Job,
    PickRow,
    Run,
    RunUser,
    User,
    WatchedTitle,
    WatchSyncState,
    iso_utc,
)
from shortlist.server.scheduler import crontab_trigger
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services import plex_reachability, privacy_status
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.services.context_builder import BUILT_FOR, curator_kwargs
from shortlist.server.services.redaction import known_identifiers, redact_all
from shortlist.server.services.run_persistence import live_pick_ids
from shortlist.server.settings_store import SettingsStore

#: How long a single "turn it on" lasts. Long enough to survive a slow chat exchange across
#: timezones, short enough that nobody leaves the surface open for ever after one bug report.
_SUPPORT_HOURS = 24

#: The settings key holding the expiry.
#:
#: It lives in `settings_store.DEFAULTS` for its default, and in `PRIVATE_KEYS` so it is NOT writable
#: through `PUT /api/settings`. That second half is the load-bearing one: while it was an ordinary
#: settings key, writing a far-future timestamp switched every tool on with no `support.enable` event
#: and no 24h lapse — which is both halves of the boundary this mode is supposed to be.
ENABLED_UNTIL_KEY = "support.enabled_until"

#: A short PMS timeout: this is a page, not a run. Past a few seconds the tab reads as broken and
#: the person retries, which is the worst thing to do to an already-slow server.
_PROBE_TIMEOUT_S = 8

#: Copy blocks are pasted into Discord, Reddit and GitHub, all of which mangle or truncate wide
#: text. Everything rendered here stays inside this many columns.
_WIDTH = 76

#: Row cap on a substring search. A one-character query against a deep watched cache would otherwise
#: materialise the whole table — on the page whose premise is that the server may already be
#: struggling. Reaching it is reported, never silent.
_MATCH_CAP = 2000

#: How many WARNING+ log lines ride along in a report. Enough to show a repeating failure, few enough
#: that the whole thing still pastes into a chat window. The full log zip is a separate download.
_ERROR_LINES = 40

# --------------------------------------------------------------------------------------------
# mode
# --------------------------------------------------------------------------------------------


def _expiry(session) -> datetime | None:
    """When support mode lapses, or None if it is off. A malformed stored value reads as off."""
    raw = SettingsStore(session).get(ENABLED_UNTIL_KEY)
    if not isinstance(raw, str) or not raw:
        return None
    try:
        when = as_utc(datetime.fromisoformat(raw))
    except ValueError:
        logger.warning("support mode: unparseable expiry {!r} — treating as off", raw)
        return None
    return when if when > datetime.now(UTC) else None


async def require_support_mode(request: Request) -> None:
    """Refuse a tool unless the owner has support mode switched on and unexpired.

    Deliberately a separate gate from `require_owner` rather than folded into it. The owner is
    already authenticated everywhere else in the app; this gate exists so the diagnostics surface is
    off by default even for them, and so switching it on is a deliberate, audited, self-reversing
    act rather than a permanent extra attack surface on every install.
    """
    with request.app.state.sessions() as session:
        if _expiry(session) is None:
            raise HTTPException(status_code=403, detail="Support mode is off. Turn it on to use the diagnostic tools.")
        # Set on the GATE, so every tool inherits it and none can forget. A tool added later gets the
        # literal redaction for free, which is the only way this stays true.
        #
        # `async def` is load-bearing: FastAPI runs a SYNC dependency in a threadpool, which copies
        # the context — so the value set there never reaches the endpoint, and every literal silently
        # went unredacted. Async runs it in the request's own task.
        _KNOWN.set(known_identifiers(session))


#: Owner-gated but NOT support-gated: the three endpoints that report and flip the mode itself.
#: Folding these behind `require_support_mode` would make the mode impossible to turn on.
_mode = APIRouter(dependencies=[Depends(require_owner)])
#: Owner-gated AND support-gated. Every diagnostic tool hangs off this one. As in `system.py`, the
#: exported `router` is assembled at the BOTTOM of the module, so a handler written against a
#: not-yet-existing `router` fails at import rather than shipping ungated.
_tool = APIRouter(dependencies=[Depends(require_owner), Depends(require_support_mode)])


class StatusOut(PassthroughModel):
    enabled: bool
    expires_at: str | None
    seconds_remaining: int


class SupportHealthCheckOut(PassthroughModel):
    name: str
    ok: bool
    detail: str


class SupportHealthOut(PassthroughModel):
    checks: list[SupportHealthCheckOut]
    text: str


class SupportTitleDeliveryOut(PassthroughModel):
    """One row the title is in right now, judged by that row's own cap."""

    row: str
    rank: int
    library: str
    counts_as_watched: bool
    cap_pct: float
    cap_source: str
    rewatch: bool
    watched_since_delivery: bool
    problem: bool


class SupportPastDeliveryOut(PassthroughModel):
    row: str
    until: str


class SupportTitleRowOut(PassthroughModel):
    """One person and one title: the watched record, the verdict and where it was delivered."""

    user: str
    title: str
    tmdb_id: int | None
    watched_record: bool
    media_type: str
    viewed_leaf_count: int | None
    leaf_count: int | None
    counts_as_watched: bool
    cap_pct: float
    cap_source: str
    rewatch: bool
    delivered: list[SupportTitleDeliveryOut]
    delivered_before: SupportPastDeliveryOut | None
    problem: bool


class SupportTitleLookupOut(PassthroughModel):
    query: str
    rows: list[SupportTitleRowOut]
    flagged: list[str]
    flagged_detail: list[str]
    capped: bool
    text: str


class SupportPersonLibraryOut(PassthroughModel):
    section_key: str
    library: str
    titles_known: int
    last_full_at: str | None
    last_incremental_at: str | None
    ever_read: bool


class SupportPersonOut(PassthroughModel):
    slug: str
    display_name: str
    user_type: str
    enabled: bool
    cold_start: bool
    restricted: bool
    restriction_profile: str
    watched_movies: int
    watched_shows: int
    libraries: list[SupportPersonLibraryOut]
    never_read: list[str]
    error: str | None
    muted_rows: list[int]
    text: str


class SupportLibraryOut(PassthroughModel):
    key: str
    title: str
    type: str
    items: int


class SupportLibrariesOut(PassthroughModel):
    libraries: list[SupportLibraryOut]
    error: str | None
    text: str


class SupportRowSettingOut(PassthroughModel):
    slug: str
    name: str
    enabled: bool
    media: str
    size: int
    watched_pct: float
    watched_pct_source: str
    refresh_days: int
    refresh_days_source: str
    idle_hold_days: int
    idle_hold_source: str
    rewatch: bool
    unstarted_only: bool


class SupportRowSettingsOut(PassthroughModel):
    rows: list[SupportRowSettingOut]
    global_watched_pct: float
    text: str


class SupportSuggestedPersonOut(PassthroughModel):
    slug: str
    display_name: str
    enabled: bool


class SupportSuggestionsOut(PassthroughModel):
    people: list[SupportSuggestedPersonOut]
    titles: list[str]


def _status_payload(session) -> dict:
    when = _expiry(session)
    if when is None:
        return {"enabled": False, "expires_at": None, "seconds_remaining": 0}
    return {
        "enabled": True,
        "expires_at": when.isoformat(),
        "seconds_remaining": int((when - datetime.now(UTC)).total_seconds()),
    }


@_mode.get("/support/status", response_model=StatusOut)
def status(request: Request) -> dict:
    """Whether the diagnostic tools are currently usable, and for how much longer."""
    with request.app.state.sessions() as session:
        return _status_payload(session)


@_mode.post("/support/enable", response_model=StatusOut)
def enable(request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Switch support mode on for 24 hours. Enabling again extends from now. It does not stack."""
    until = datetime.now(UTC) + timedelta(hours=_SUPPORT_HOURS)
    with request.app.state.sessions() as session:
        SettingsStore(session).set(ENABLED_UNTIL_KEY, until.isoformat())
        add_audit(session, "support.enable", "warning", until=until.isoformat(), actor=actor_of(auth, request))
        session.commit()
        return _status_payload(session)


@_mode.post("/support/disable", response_model=StatusOut)
def disable(request: Request, auth: Annotated[dict, Depends(require_owner)]) -> dict:
    """Switch support mode off immediately, without waiting for the expiry."""
    with request.app.state.sessions() as session:
        SettingsStore(session).set(ENABLED_UNTIL_KEY, "")
        add_audit(session, "support.disable", "info", actor=actor_of(auth, request))
        session.commit()
        return _status_payload(session)


def _scrub_payload(value: Any) -> Any:
    """`value` with every string in it scrubbed, however deeply it is nested."""
    if isinstance(value, str):
        return _scrub(value)
    if isinstance(value, dict):
        # `text` is the copy block, scrubbed line by line as it was built. A second pass over the joined
        # lines could match across a line break and eat the next line's first word.
        return {k: v if k == "text" else _scrub_payload(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_scrub_payload(v) for v in value]
    return value


def _diagnostic(path: str, response_model: type = dict) -> Callable:
    """Register a tool behind both gates, with everything it returns scrubbed.

    Handlers registered this way are plain `def`: they call Plex, plex.tv and the database, which block, so
    FastAPI has to run them in its thread pool. `require_support_mode` stays async, see there.
    """

    def register(handler: Callable[..., dict]) -> Callable[..., dict]:
        @wraps(handler)
        def scrubbed(*args: Any, **kwargs: Any) -> dict:
            return _scrub_payload(handler(*args, **kwargs))

        _tool.get(path, response_model=response_model)(scrubbed)
        return scrubbed

    return register


def _audit(session, tool: str, detail: dict[str, Any]) -> None:
    """Record that a diagnostic ran. Support mode is a privileged surface, so "who looked at what,
    when" stays answerable the same way every write path is. Volume is bounded by the mode's own
    expiry, and the events table already has retention."""
    add_audit(session, "support.read", "info", tool=tool, **detail)
    session.commit()


# --------------------------------------------------------------------------------------------
# plain-text rendering
# --------------------------------------------------------------------------------------------


def _scrub(s: str) -> str:
    """Strip anything credential-shaped out of a string before it reaches a client.

    Belt and braces for rule 9. No tool here renders a token deliberately — plexapi and PlexTvClient
    both send it as a header — but these responses quote EXCEPTION MESSAGES, and an HTTP client's
    error carries the URL and sometimes the headers it called with. One library that puts a
    credential in a query string, now or later, would leak it into a public GitHub issue.

    Applied in TWO places, which is the point: `_Block` (so every copy block is covered) and `_fail`
    (so every error string that reaches the JSON is too). The JSON matters as much as the block —
    `issue.tsx` prints `checks[].detail` and `error` on screen verbatim.
    """
    # `redact_all` owns the literals-then-patterns order; see its docstring for why it is not the
    # other way round. `redact` is the one credential list, so this cannot drift from the privacy status
    # endpoint, which renders the same error strings outside support mode.
    return redact_all(redact(s), _KNOWN.get())


#: Setting keys whose VALUE is a network location. Reported as a shape, never verbatim: a report is
#: destined for a public issue tracker, and a bare `http://192.168.1.10:32400` hands over someone's
#: LAN topology — while a `plex.direct` hostname embeds their server's machine id. The scheme and port
#: are the only parts with diagnostic value ("is it https", "is it the standard port").
#: The config tool lists only what an environment variable can fill (`ENV_SEEDS`), so only those need shaping.
_LOCATION_KEYS = {"plex.url", "tautulli.url"}


def _location_shape(value: str) -> str:
    """`http://192.168.1.10:32400` -> `http://<host>:32400`. Empty stays empty."""
    from urllib.parse import urlsplit

    if not value:
        return ""
    try:
        parts = urlsplit(value)
        if not parts.scheme or not parts.netloc:
            return "<set>"
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://<host>{port}"
    except ValueError:
        return "<set>"


#: Identifiers this instance is KNOWN to have, set per request from the database.
#:
#: Pattern-matching alone has now missed the same machine id three times — `\b` fails after the `F`
#: of a `%2F` escape, so a URL-encoded `uri=server%3A%2F%2F<id>%2F…` in a log line sailed through. The
#: exact values are not a guess, so they are redacted as literals and the patterns are only the net
#: for ids belonging to something else. A ContextVar rather than a global: two reports can be building
#: at once, and one must never scrub with the other's values.
_KNOWN: ContextVar[Mapping[str, str]] = ContextVar("_KNOWN", default=MappingProxyType({}))


def _fail(e: BaseException) -> str:
    """One exception-to-string conversion for the whole module, scrubbed.

    Every `except` here reports its failure as CONTENT rather than propagating it, so this is the
    single choke point every such string passes through. Formatting them inline is what let the JSON
    error fields bypass the scrubber that the copy blocks had.
    """
    return _scrub(f"{type(e).__name__}: {e}")


class _Block:
    """Accumulates the fixed-width report a tool hands to "Copy for support".

    Plain text rather than markdown on purpose: the destination is a Discord message or a Reddit
    comment, both of which mangle markdown tables and neither of which the reporter will think to
    wrap in a code fence.
    """

    def __init__(self, title: str) -> None:
        self._lines: list[str] = [f"=== Shortlist support · {title} ===".ljust(0)[:_WIDTH]]

    def kv(self, key: str, value: object) -> _Block:
        """A labelled value. Wrapped under its own label rather than cut — a truncated value reads
        as a shorter fact, not as a missing one (a caught case ended a URL at "for url 'http")."""
        return self.line(f"{key:<14}{_scrub(str(value))}")

    def line(self, s: str = "") -> _Block:
        """A prose line, WRAPPED at the width rather than truncated.

        Table cells are cut to keep columns aligned, but a sentence must never be: a caught
        truncation read "…it has not appl", which is worse than useless in the one place a
        maintainer is relying on the words. Continuations keep the original indent so an indented
        detail line still reads as subordinate.
        """
        s = _scrub(s)
        if len(s) <= _WIDTH:
            self._lines.append(s)
            return self
        indent = " " * (len(s) - len(s.lstrip()))
        self._lines.extend(textwrap.wrap(s, width=_WIDTH, subsequent_indent=indent, break_long_words=False) or [""])
        return self

    def rule(self) -> _Block:
        self._lines.append("-" * 46)
        return self

    def table(self, headers: list[str], rows: list[list[str]], widths: list[int]) -> _Block:
        """A space-aligned table. Values longer than their column are truncated rather than wrapped —
        a ragged column breaks the alignment that makes these readable at a glance in chat."""
        self._lines.append("".join(h[:w].ljust(w + 2) for h, w in zip(headers, widths, strict=True))[:_WIDTH])
        for row in rows:
            self._lines.append(
                "".join(_scrub(str(c))[:w].ljust(w + 2) for c, w in zip(row, widths, strict=True))[:_WIDTH].rstrip()
            )
        return self

    def render(self) -> str:
        return "\n".join([*self._lines, "=== end ==="])


def _stamp(block: _Block) -> _Block:
    """The provenance every block carries. Read without the screen that produced it, a block is
    useless unless it says which build, which database and when — so this is not optional."""
    return (
        block.kv("version", shortlist.__version__)
        .kv("generated", datetime.now(UTC).isoformat(timespec="seconds"))
        # `localhost` and the host's own addresses mean something different from inside one.
        .kv("container", "yes" if plex_reachability.in_container() else "no")
    )


# --------------------------------------------------------------------------------------------
# shared lookups
# --------------------------------------------------------------------------------------------


def _plex_client(store: SettingsStore):
    """A short-timeout PlexClient, or None when Plex isn't connected.

    The constructor connects to the server, so this raises when Plex is unreachable. Call it inside a `try`:
    a diagnostic has to report that failure rather than become it.
    """
    from shortlist.engine.clients.plex_pms import PlexClient

    url, token = store.get("plex.url"), store.get("plex.token")
    if not url or not token:
        return None
    return PlexClient(url, token, timeout=_PROBE_TIMEOUT_S)


def _counts_as_watched(
    viewed: int | None, total: int | None, media_type: str, *, cap: float, rewatch: bool = False
) -> bool:
    """Whether the row this title was delivered into treats it as already-watched.

    Delegates to the ENGINE's own predicates rather than restating them. But it must delegate to the
    RIGHT one, and since 1.2 there are two, split by the cap:

    * cap 0 (and not a rewatch row) — `zero_pct_exclusions`: anything TOUCHED, started included;
    * cap above 0 — `watched_titles`: only FINISHED, because a percentage of the row needs a
      definite line to mean anything;
    * a rewatch row — `rewatchable_titles`: the stricter bar for offering a series again.

    Answering with the finished rule at cap 0 was the pre-1.2 answer, and got the diagnosis exactly
    backwards: someone reports "I'm two episodes into Teacup and it's still in my row", the tool says
    `counts: no` at `cap 0%`, and a maintainer reads that as the bug 1.2 just fixed — instead of the
    real cause, which is that the row has not rebuilt since. It is also the only way to check the 1.2
    change took effect for a person, so it reporting the old rule made it useless for that too.
    """
    from shortlist.engine.models import MediaType
    from shortlist.engine.rows import rewatchable_titles, started_shows, watched_titles

    if media_type == "movie":
        return True  # a watched movie is finished by definition — there is no fraction to apply
    if viewed == 0:
        # A show record with no episode watched: Plex records it as played, but those episodes are gone
        # (`WatchedItem.only_played_earlier`, #173). Started, never finished — `RowPolicy.started`.
        return cap == 0 and not rewatch
    shows = {1: (viewed or 0, total)}
    if rewatch:
        return (1, MediaType.SHOW) in rewatchable_titles(set(), shows)
    finished = watched_titles(set(), shows)
    if cap == 0:
        finished = finished | started_shows(shows)
    return (1, MediaType.SHOW) in finished


def _title_contains(column: Any, needle: str) -> Any:
    """Case-insensitive "title contains", with a typed `%` or `_` matching only itself."""
    return func.py_lower(column).contains(needle.lower(), autoescape=True)


def _user_picks(session, user_id: int, title: str) -> tuple[list[PickRow], list[PickRow]]:
    """One person's picks whose title contains `title`, split into what is on Plex now and what is not.

    Returns:
        The picks in their rows now, and the newest past delivery per title and row for titles that are no
        longer in any of their rows.
    """
    live = live_pick_ids(session, user_id=user_id).get(user_id, set())
    matches = session.query(PickRow).filter(PickRow.user_id == user_id, _title_contains(PickRow.title, title))
    current = matches.filter(PickRow.id.in_(live)).order_by(PickRow.collection_slug, PickRow.rank).all()
    held = {(p.tmdb_id, p.media_type) for p in current}
    past: dict[tuple[int, str, str], PickRow] = {}
    for p in matches.filter(PickRow.id.not_in(live)).order_by(PickRow.id.desc()).limit(_MATCH_CAP):
        if (p.tmdb_id, p.media_type) not in held:
            past.setdefault((p.tmdb_id, p.media_type, p.collection_slug), p)
    return current, list(past.values())


def _until(pick: PickRow) -> str:
    """When a pick that has since left its row was last delivered."""
    return f"run #{pick.run_id}" if pick.run_id else f"{pick.created_at:%d %b}"


def _row_verdict(watched: WatchedTitle | None, collection: Collection | None, global_pct: float) -> dict:
    """Whether one row treats the title as watched, with the cap and rewatch rule it judged by."""
    cap, cap_from, rewatch = global_pct, "global", False
    if collection is not None:
        cap, cap_from = _effective_cap(collection, global_pct)
        rewatch = bool(collection.rewatch)
    counts = watched is not None and _counts_as_watched(
        watched.viewed_leaf_count, watched.leaf_count, watched.media_type, cap=cap, rewatch=rewatch
    )
    return {"counts_as_watched": counts, "cap_pct": cap, "cap_source": cap_from, "rewatch": rewatch}


def _in_row_cell(row: dict) -> str:
    """The title table's "in row" column: the delivery that decides the verdict, or when it left."""
    if row["delivered"]:
        shown = next((d for d in row["delivered"] if d["problem"]), row["delivered"][0])
        return f"{shown['row']} #{shown['rank']}"
    return f"until {row['delivered_before']['until']}" if row["delivered_before"] else "no"


def _effective_cap(collection: Collection, global_pct: float) -> tuple[float, str]:
    """This row's already-watched cap and where the winning value came from."""
    if collection.watched_pct is not None:
        return float(collection.watched_pct), "row"
    return float(global_pct), "global"


# --------------------------------------------------------------------------------------------
# health
# --------------------------------------------------------------------------------------------


def _check(name: str, fn) -> dict:
    """Run one health probe so that its failure is CONTENT, not an exception.

    Every cell is independent for a reason: the whole point of this page is to load when something
    is broken, and a single unreachable PMS must not take the panel that would have said so with it.
    """
    try:
        ok, detail = fn()
        return {"name": name, "ok": bool(ok), "detail": str(detail)}
    except Exception as e:
        # Scrub BEFORE logging, not just before responding. plexapi puts `X-Plex-Token` straight into
        # its error text (see the note in `pipeline.py`), and the rotating file sink under
        # /config/logs is always DEBUG regardless of the console level — so logging the raw exception
        # wrote a live Plex token to disk on every failed probe, and into any support bundle taken
        # afterwards. Rule 9: never logged, never in exception messages.
        detail = _fail(e)
        logger.debug("support health probe {} failed: {}", name, detail)
        return {"name": name, "ok": False, "detail": detail}


@_diagnostic("/support/health", SupportHealthOut)
def health(request: Request) -> dict:
    """The overview strip: is each moving part working, answered independently."""
    state = request.app.state
    checks: list[dict] = []

    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        # ONE handshake for the whole strip. `PlexClient` connects in its constructor, so building a
        # client per probe meant two handshakes here and roughly seven across the bundle — against a
        # server the page may already be reporting as slow. Timed around the CONSTRUCTION, because
        # that is the round trip; reading `version` afterwards is a cached attribute and
        # always measured ~0ms, so the strip claimed "0ms" on a PMS that took the full 8s timeout.
        started = datetime.now(UTC)
        plex, plex_error = None, None
        try:
            plex = _plex_client(store)
        except Exception as e:
            plex_error = _fail(e)
        elapsed_ms = int((datetime.now(UTC) - started).total_seconds() * 1000)

        address = plex_reachability.describe_address(str(store.get("plex.url") or ""))
        checks.append(_check("Plex server", lambda: _probe_plex(plex, plex_error, elapsed_ms, address)))
        checks.append(_check("Libraries", lambda: _probe_libraries(plex, plex_error)))
        checks.append(_check("Share tokens", lambda: _probe_tokens(session)))
        checks.append(_check("TMDB", lambda: _probe_tmdb(store)))
        checks.append(_check("AI curator", lambda: _probe_curator(store)))
        checks.append(_check("Database", lambda: _probe_db(session)))
        checks.append(_check("Clocks", _probe_clocks))
        checks.append(_check("Last run", lambda: _probe_last_run(session)))
        _audit(session, "health", {})

    block = _stamp(_Block("health"))
    block.rule()
    for c in checks:
        block.line(f"{'OK ' if c['ok'] else 'BAD'}  {c['name']:<16}{c['detail']}")
    return {"checks": checks, "text": block.render()}


def _probe_plex(client, error: str | None, elapsed_ms: int, address: str) -> tuple[bool, str]:
    """Version and the time the connection actually took. `elapsed_ms` is measured by the caller
    around the client CONSTRUCTION, which is where the round trip happens.

    `address` is the KIND of address saved (`plex_reachability.describe_address`): the host itself is
    scrubbed from every report, and the kind is what says why an address stopped answering.
    """
    if error is not None:
        return False, f"unreachable after {elapsed_ms}ms at {address}: {error}"
    if client is None:
        return False, "not connected"
    return True, f"{client.version} · {elapsed_ms}ms"


def _probe_libraries(client, error: str | None) -> tuple[bool, str]:
    if error is not None or client is None:
        return False, "not connected" if error is None else "server unreachable"
    sections = list(client.sections())
    return bool(sections), f"{len(sections)} readable"


def _probe_tokens(session) -> tuple[bool, str]:
    """How many enabled people have a usable watch read.

    Judged from the CACHE rather than by minting a live token per person: this runs on page load,
    and a live probe for every share would be a burst of plex.tv traffic every time someone opens
    the page. A person with no `watch_sync_state` row at all has never been read successfully.
    """
    enabled = session.query(User).filter(*BUILT_FOR).all()
    if not enabled:
        return True, "no enabled users"
    synced = {row.user_id for row in session.query(WatchSyncState).all()}
    good = sum(1 for u in enabled if u.id in synced)
    return good == len(enabled), f"{good} of {len(enabled)} reading"


def _probe_tmdb(store: SettingsStore) -> tuple[bool, str]:
    """Ask TMDB whether the saved key works: a revoked key looks the same as a good one in the settings."""
    from shortlist.engine.clients.tmdb import TmdbClient, TmdbError

    key = store.get("tmdb.apikey")
    if not key:
        return False, "not set"
    try:
        TmdbClient(key, timeout=_PROBE_TIMEOUT_S).ping()
    except TmdbError as e:
        return False, str(e)  # written for the owner, and never carries the key
    return True, "key works"


#: Providers that run on the owner's own server, where an API key is optional.
_KEYLESS_PROVIDERS = frozenset({"openai_compatible", "ollama"})


def _probe_curator(store: SettingsStore) -> tuple[bool, str]:
    """AI is optional, so no provider is healthy. A hosted provider with no saved key cannot be called."""
    provider = str(store.get("curator.provider") or "none")
    if not provider_configured(provider):
        return True, "built-in picker, no AI"
    if provider not in _KEYLESS_PROVIDERS and not store.get("curator.api_key"):
        return False, f"{provider}: no API key saved"
    try:
        # Listing models is free and is refused for a dead key. No retries: the page waits on this.
        make_curator(provider, **curator_kwargs(store.get), timeout=_PROBE_TIMEOUT_S, max_retries=0).list_models()
    except Exception as e:
        # The type only: an SDK's message can carry part of the key.
        return False, f"{provider}: the model list could not be read ({type(e).__name__})"
    return True, provider


def _probe_db(session) -> tuple[bool, str]:
    head = session.execute(sa_text("select version_num from alembic_version")).scalar()
    return bool(head), f"head {head}"


def _probe_clocks() -> tuple[bool, str]:
    """Local vs UTC, spelled out.

    Worth a cell of its own because every timestamp in the database is UTC while every line in the
    log is local — reading one as the other inverts the order of events, which has cost this project
    real debugging time before.
    """
    now = datetime.now().astimezone()
    offset = now.utcoffset() or timedelta(0)
    hours = offset.total_seconds() / 3600
    return True, f"local UTC{hours:+g} · db stores UTC"


def _probe_last_run(session) -> tuple[bool, str]:
    last = session.query(Run).filter(Run.status.in_(("ok", "error"))).order_by(Run.id.desc()).first()
    if last is None:
        return False, "never run"
    return (
        last.status == "ok",
        f"#{last.id} {last.status} at {last.finished_at:%d %b %H:%M}"
        if last.finished_at
        else f"#{last.id} {last.status}",
    )


# --------------------------------------------------------------------------------------------
# title lookup
# --------------------------------------------------------------------------------------------


@_diagnostic("/support/title", SupportTitleLookupOut)
def title_lookup(request: Request, q: str = Query(min_length=1, max_length=MAX_SEARCH_CHARS)) -> dict:
    """Where one title stands for every person: watched record, episodes, whether it counts, and delivery."""
    # A run log records how many titles a watch read returned but not which, so this fills that gap.
    needle = q.strip()
    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        global_pct = float(store.get("recommendations.watched_pct") or 0.0)

        # Capped, and the cap is reported. A one-character query against a deep watched cache would
        # otherwise materialise hundreds of thousands of ORM objects, on the page whose whole premise
        # is that the server may already be struggling.
        watched = (
            session.query(WatchedTitle).filter(_title_contains(WatchedTitle.title, needle)).limit(_MATCH_CAP).all()
        )
        # Newest first, so the cap drops history before it drops what is on Plex now.
        picks = (
            session.query(PickRow)
            .filter(_title_contains(PickRow.title, needle))
            .order_by(PickRow.id.desc())
            .limit(_MATCH_CAP)
            .all()
        )
        capped = len(watched) >= _MATCH_CAP or len(picks) >= _MATCH_CAP
        live = {pick_id for ids in live_pick_ids(session).values() for pick_id in ids}
        users = {u.id: u for u in session.query(User).all()}
        collections = {c.slug: c for c in session.query(Collection).all()}

        # Keyed per PERSON AND TITLE, never per person alone. A substring query matches whole
        # franchises ("Doctor Who", "Star Wars", "The Office"), and keying on the user kept only the
        # last watched record, then judged it against an unrelated delivered pick. That reported the
        # exact bug this tool was built for — delivered on a 0% row, never watched — as a green "all
        # clear", because some other title in the franchise happened to be finished.
        #
        # Identity is (tmdb_id, media_type), never the bare id: movie 1399 and show 1399 are
        # different titles.
        #
        # `WatchedTitle.tmdb_id` is nullable, so a bare `or 0` would collapse every un-identified
        # watched row for one person into a single group — the same merge-two-titles bug in miniature.
        # Falling back to the title keeps them apart. (Unreachable today: the watch cache only stores
        # rows that carried a `tmdb://` guid. Cheap to be right anyway.)
        Key = tuple[int, object, str]

        def key_of(user_id: int, tmdb_id: int | None, media_type: str, title: str) -> Key:
            return (user_id, tmdb_id if tmdb_id else f"title:{title.lower()}", media_type)

        grouped: dict[Key, dict] = {}
        for w in watched:
            entry = grouped.setdefault(
                key_of(w.user_id, w.tmdb_id, w.media_type, w.title or ""), {"watched": None, "picks": []}
            )
            # The furthest-watched copy, as the engine keeps (`RowPolicy.load_watched_breakdown`): a show
            # finished in one library and played earlier in another (#173) is finished.
            if entry["watched"] is None or (w.viewed_leaf_count or 0) > (entry["watched"].viewed_leaf_count or 0):
                entry["watched"] = w
        for p in picks:
            entry = grouped.setdefault(
                key_of(p.user_id, p.tmdb_id, p.media_type, p.title or ""), {"watched": None, "picks": []}
            )
            entry["picks"].append(p)

        rows: list[dict] = []
        for (user_id, identity, media_type), found in grouped.items():
            user = users.get(user_id)
            if user is None:
                continue
            # The id is only reported when it IS one — a title fallback is not a TMDB id.
            tmdb_id = identity if isinstance(identity, int) else None
            w = found["watched"]
            current = sorted(
                (p for p in found["picks"] if p.id in live), key=lambda p: (p.collection_slug, p.library, p.rank)
            )
            # Each row is judged by its OWN cap and rewatch rule, which decide what counts — see
            # `_counts_as_watched`.
            delivered: list[dict] = []
            for p in current:
                verdict = _row_verdict(w, collections.get(p.collection_slug), global_pct)
                # The pick is persisted again by every run that redelivers it, so `created_at` is the latest
                # delivery. Watching a pick afterwards is the point of it: it leaves at the next run.
                since = w is not None and as_utc(w.source_viewed_at or w.viewed_at) > as_utc(p.created_at)
                # A rewatch row is built from watched titles, so it is never at fault for delivering one.
                zero_row = verdict["cap_pct"] == 0.0 and not verdict["rewatch"]
                delivered.append(
                    {
                        "row": p.collection_slug,
                        "rank": p.rank,
                        "library": p.library,
                        **verdict,
                        "watched_since_delivery": since,
                        "problem": zero_row and verdict["counts_as_watched"] and not since,
                    }
                )
            # The row that breaks its rule speaks for the title, else the first one.
            shown = next((d for d in delivered if d["problem"]), delivered[0] if delivered else None)
            judged = shown or _row_verdict(w, None, global_pct)
            last = max(found["picks"], key=lambda p: p.id) if found["picks"] and not current else None
            rows.append(
                {
                    "user": user.slug,
                    # Named per row: with one row per title, the reader has to be able to tell which
                    # title each verdict is about.
                    "title": (w.title if w else found["picks"][0].title) or "",
                    "tmdb_id": tmdb_id,
                    "watched_record": bool(w),
                    "media_type": media_type,
                    "viewed_leaf_count": w.viewed_leaf_count if w else None,
                    "leaf_count": w.leaf_count if w else None,
                    "counts_as_watched": judged["counts_as_watched"],
                    "cap_pct": judged["cap_pct"],
                    "cap_source": judged["cap_source"],
                    "rewatch": judged["rewatch"],
                    "delivered": delivered,
                    "delivered_before": {"row": last.collection_slug, "until": _until(last)} if last else None,
                    # The finding, stated by the tool rather than left for the reader to infer from
                    # a table they cannot interpret.
                    "problem": bool(shown) and shown["problem"],
                }
            )
        rows.sort(key=lambda r: (not r["problem"], r["user"].lower(), r["title"].lower()))
        _audit(session, "title", {"q": needle, "matches": len(rows)})

    titles = {r["title"] for r in rows}
    block = _stamp(_Block("title lookup"))
    block.kv("query", f'"{needle}"')
    block.kv("matches", f"{len(rows)} row(s) · {len(titles)} title(s)")
    block.rule()
    if rows:
        # The title is a COLUMN, because a substring query can match several and a verdict without
        # its title is unreadable.
        block.table(
            ["person", "title", "watched", "eps", "counts", "cap", "in row"],
            [
                [
                    r["user"],
                    r["title"],
                    "yes" if r["watched_record"] else "none",
                    f"{r['viewed_leaf_count']}/{r['leaf_count']}" if r["watched_record"] and r["leaf_count"] else "-",
                    "yes" if r["counts_as_watched"] else "no",
                    f"{int(r['cap_pct'] * 100)}%",
                    _in_row_cell(r),
                ]
                for r in rows
            ],
            [12, 18, 7, 6, 6, 4, 12],
        )
    else:
        block.line("No watched record and no delivery for this title, for anyone.")
    flagged = sorted({f"{r['user']} ({r['title']})" for r in rows if r["problem"]})
    if flagged:
        block.rule()
        block.line(f"PROBLEM: watched before it was delivered to a 0% row: {', '.join(flagged)}")
    for heading, applies in (
        ("Watched since it was delivered, so it leaves at the next run", lambda r, d: d["watched_since_delivery"]),
        ("Plex has no record that they watched it", lambda r, d: not r["watched_record"]),
    ):
        named = sorted(
            {
                f"{r['user']} ({r['title']})"
                for r in rows
                if any(d["cap_pct"] == 0.0 and applies(r, d) for d in r["delivered"])
            }
        )
        if named:
            block.rule()
            block.line(f"{heading}: {', '.join(named)}")
    if capped:
        block.rule()
        block.line(f"NOTE: only the first {_MATCH_CAP} matches were read. Narrow the search.")
    return {
        "query": needle,
        "rows": rows,
        # Bare usernames, so a caller can still ask "who is affected" without parsing the labels.
        "flagged": sorted({r["user"] for r in rows if r["problem"]}),
        "flagged_detail": flagged,
        "capped": capped,
        "text": block.render(),
    }


# --------------------------------------------------------------------------------------------
# person
# --------------------------------------------------------------------------------------------


@_diagnostic("/support/person/{slug}", SupportPersonOut)
def person(request: Request, slug: str) -> dict:
    """One person's watch read, library by library. Separates a person who watches nothing from a library that
    refused their token.
    """
    state = request.app.state
    with state.sessions() as session:
        user = session.query(User).filter(User.slug == slug).one_or_none()
        if user is None:
            raise HTTPException(status_code=404, detail=f"No person with the username {slug!r}")

        store = SettingsStore(session, state.secrets)
        sync = session.query(WatchSyncState).filter(WatchSyncState.user_id == user.id).all()
        per_section = {s.section_key: s for s in sync}
        totals = dict(
            session.query(WatchedTitle.section_key, func.count(WatchedTitle.id))
            .filter(WatchedTitle.user_id == user.id)
            .group_by(WatchedTitle.section_key)
            .all()
        )
        movies = (
            session.query(func.count(WatchedTitle.id))
            .filter(WatchedTitle.user_id == user.id, WatchedTitle.media_type == "movie")
            .scalar()
        )
        shows = (
            session.query(func.count(WatchedTitle.id))
            .filter(WatchedTitle.user_id == user.id, WatchedTitle.media_type == "show")
            .scalar()
        )
        overrides = session.query(CollectionUserOverride).filter(CollectionUserOverride.user_id == user.id).all()

        # Enumerate from PLEX, not from this person's own rows.
        #
        # The whole point of the tool is to spot a library we have never managed to read for
        # someone — and such a library has, by definition, no watched titles and no sync state, so
        # building the list from their rows makes the very thing being looked for invisible. Live
        # check (2026-08-05): a user with a refused TV library rendered a one-row table showing only
        # the library that worked, and reported no problem.
        sections, plex_error = _listed_sections(store)
        names = dict(sections)
        # Falling back to the union means "never read" under-reports rather than lying: with no
        # section list we can only speak about libraries we have some trace of.
        section_keys = set(names) or (set(totals) | set(per_section))

        libraries: list[dict] = []
        for key in sorted(section_keys, key=lambda k: (len(k), k)):
            st = per_section.get(key)
            libraries.append(
                {
                    "section_key": key,
                    "library": names.get(key, ""),
                    "titles_known": int(totals.get(key, 0)),
                    "last_full_at": iso_utc(st.last_full_at) if st else None,
                    "last_incremental_at": iso_utc(st.last_incremental_at) if st else None,
                    # No sync row means the library has NEVER been read for this person — the
                    # signature of a refused token, not of someone who watches nothing.
                    "ever_read": st is not None,
                }
            )
        never_read = [lib["section_key"] for lib in libraries if not lib["ever_read"]]
        _audit(session, "person", {"slug": slug})

        payload = {
            "slug": user.slug,
            "display_name": user.display_name,
            "user_type": user.user_type,
            "enabled": user.enabled,
            "cold_start": user.cold_start,
            "restricted": user.restricted,
            "restriction_profile": user.restriction_profile,
            "watched_movies": int(movies or 0),
            "watched_shows": int(shows or 0),
            "libraries": libraries,
            "never_read": never_read,
            "error": plex_error,
            "muted_rows": [o.collection_id for o in overrides if o.muted],
        }

    block = _stamp(_Block("person"))
    block.kv("person", f"{payload['slug']} ({payload['user_type']})")
    block.kv("enabled", "yes" if payload["enabled"] else "no")
    block.kv("watched", f"{payload['watched_movies']} movies, {payload['watched_shows']} shows")
    if plex_error:
        block.kv("Plex", plex_error)
        block.line("Libraries never read may be missing from this list.")
    block.rule()
    block.table(
        ["library", "titles", "last full read", "ever read"],
        [
            [
                lib["library"] or f"section {lib['section_key']}",
                str(lib["titles_known"]),
                (lib["last_full_at"] or "-")[:16].replace("T", " "),
                "yes" if lib["ever_read"] else "NEVER",
            ]
            for lib in payload["libraries"]
        ],
        [20, 8, 18, 10],
    )
    if never_read:
        block.rule()
        # Named, not keyed: the reporter has to be able to match this against what they see in Plex.
        named = ", ".join(
            lib["library"] or f"section {lib['section_key']}" for lib in payload["libraries"] if not lib["ever_read"]
        )
        # Same caution as the connection check: never-read does not prove broken. A library that is
        # not shared with someone is never read, and that is correct configuration.
        block.line(f"NEVER READ for this person: {named}")
        block.line("Expected if those are not shared with them. If they are, reads are failing.")
        block.line("'What errors has it logged?' will name them in a warning.")
    payload["text"] = block.render()
    return payload


# --------------------------------------------------------------------------------------------
# libraries
# --------------------------------------------------------------------------------------------


@_diagnostic("/support/libraries", SupportLibrariesOut)
def libraries(request: Request) -> dict:
    """Every library with its key, type and TMDB id coverage."""
    # A library whose type is not what people assume, or that holds far fewer titles than expected, is invisible
    # in a log.
    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        rows: list[dict] = []
        error = None
        # The construction is INSIDE the try, not before it: `PlexClient` handshakes with the server
        # in its constructor, so an unreachable PMS raises here — and the tool whose job is to report
        # that Plex cannot be read must not be the thing that 500s when Plex cannot be read.
        try:
            client = _plex_client(store)
            if client is None:
                error = "Plex isn't connected."
            else:
                for section in client.sections():
                    rows.append(
                        {
                            "key": str(section.key),
                            "title": section.title,
                            "type": section.type,
                            "items": int(getattr(section, "totalSize", 0) or 0),
                        }
                    )
        except Exception as e:  # reported as content, see the module docstring
            error = _fail(e)
        _audit(session, "libraries", {"count": len(rows)})

    block = _stamp(_Block("libraries"))
    block.rule()
    if error:
        block.line(f"COULD NOT READ: {error}")
    else:
        block.table(
            ["key", "type", "title", "items"],
            [[r["key"], r["type"], r["title"], str(r["items"])] for r in rows],
            [6, 7, 30, 8],
        )
    return {"libraries": rows, "error": error, "text": block.render()}


# --------------------------------------------------------------------------------------------
# row settings
# --------------------------------------------------------------------------------------------


@_diagnostic("/support/rows", SupportRowSettingsOut)
def rows(request: Request) -> dict:
    """Every row's effective settings, with the source of each winning value (global default or per-row
    override).
    """
    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        global_pct = float(store.get("recommendations.watched_pct") or 0.0)
        global_days = int(store.get("recommendations.refresh_days") or 0)
        global_hold = int(store.get("recommendations.idle_hold_days") or 0)
        global_template = str(store.get("row.name_template") or "")
        out: list[dict] = []
        for c in session.query(Collection).order_by(Collection.sort_order, Collection.id).all():
            days, days_from = _effective_cadence(c, global_days, global_template)
            cap, cap_from = _effective_cap(c, global_pct)
            hold, hold_from = _effective_hold(c, global_hold)
            out.append(
                {
                    "slug": c.slug,
                    "name": c.name,
                    "enabled": c.enabled,
                    "media": c.media,
                    "size": c.size,
                    "watched_pct": cap,
                    "watched_pct_source": cap_from,
                    "refresh_days": days,
                    "refresh_days_source": days_from,
                    "idle_hold_days": hold,
                    "idle_hold_source": hold_from,
                    "rewatch": bool(c.rewatch),
                    "unstarted_only": bool(c.unstarted_only),
                }
            )
        _audit(session, "rows", {"count": len(out)})

    block = _stamp(_Block("row settings"))
    block.kv("global cap", f"{int(global_pct * 100)}% already-watched")
    block.rule()
    block.table(
        ["row", "media", "cap", "from", "rewatch", "unstarted"],
        [
            [
                r["slug"],
                r["media"],
                f"{int(r['watched_pct'] * 100)}%",
                r["watched_pct_source"],
                "yes" if r["rewatch"] else "no",
                "yes" if r["unstarted_only"] else "no",
            ]
            for r in out
        ],
        [16, 7, 5, 7, 9, 9],
    )
    return {"rows": out, "global_watched_pct": global_pct, "text": block.render()}


# --------------------------------------------------------------------------------------------
# everything, as one download
# --------------------------------------------------------------------------------------------


@_tool.get("/support/bundle.txt", response_class=PlainTextResponse)
def bundle(request: Request) -> str:
    """Every tool's block in one file, for when a paste would be truncated.

    Discord collapses long messages and Reddit truncates them, so past a certain size the right
    answer is an attachment rather than a paste. Deliberately over-collects: a second round trip
    with a non-technical reporter costs a day, and redundant text costs nothing.
    """
    parts: list[str] = []
    header = _stamp(_Block("full diagnostic"))
    header.kv("python", platform.python_version())
    parts.append(header.render())
    # Every server-wide tool, in the order a maintainer reads them: is it healthy, what is it
    # configured as, what is on Plex, what has been happening. The per-person tools follow, for the
    # people the checks above actually flagged — see `_people_worth_including`.
    #
    # Each is called INSIDE the loop so one failing tool costs its own section and not the file:
    # the bundle is most wanted when something is broken, which is exactly when a tool may raise.
    tools = {
        "health": health,
        "libraries": libraries,
        "row settings": rows,
        "row schedule": row_schedule,
        "connection": connection,
        "sharing": sharing,
        "surfaces": surfaces,
        "drift": drift,
        "jobs": jobs,
        "clocks": clocks,
        "database": database,
        "config": config,
        "settings history": settings_history,
        "timeline": timeline,
        # Last, and the two most often missing from a bug report: what actually went wrong, and which
        # people a run could not build.
        "recent runs": recent_runs,
        "recent warnings and errors": errors,
    }
    findings: dict[str, dict] = {}
    for name, tool in tools.items():
        try:
            result = tool(request)
            if isinstance(result, dict):
                findings[name] = result
                parts.append(result["text"])
            else:
                parts.append(str(result))
        except Exception as e:
            failed = _stamp(_Block(name))
            failed.line(f"THIS SECTION FAILED: {_fail(e)}")
            parts.append(failed.render())

    # Per-person detail, for the people the checks above flagged — nobody else.
    #
    # The per-person tools need a name, and a report that asked for one would stop being a single
    # button. But "here is the server, now go and ask me about each of 46 people" is a round trip, and
    # a round trip with a non-technical reporter costs a day. So the report answers the follow-up it
    # has just invited: whoever the connection check could not read, whoever a run failed on, whoever
    # can see a row that is not theirs.
    for slug in _people_worth_including(findings):
        try:
            parts.append(person(request, slug)["text"])
        except Exception as e:
            failed = _stamp(_Block(f"person {slug}"))
            failed.line(f"THIS SECTION FAILED: {_fail(e)}")
            parts.append(failed.render())

    return "\n\n".join(parts)


#: How many flagged people get their own section. A cap, because a server where every share token is
#: broken would otherwise append 46 of them and stop being pasteable — and by then the first three
#: have made the point.
_PEOPLE_IN_REPORT = 5


def _people_worth_including(findings: dict[str, dict]) -> list[str]:
    """Whose per-person detail belongs in the report, drawn from what the other checks flagged.

    Ordered so the cap drops the least serious first: a run that failed on someone names them outright,
    a missing share exclusion is a privacy fault, and a person with no token explains an empty watched
    set. De-duplicated, capped, and empty on a healthy server, so a clean report stays short.
    """
    ordered: list[str] = []
    for run in findings.get("recent runs", {}).get("runs", []) or []:
        ordered.extend(str(f["user"]) for f in run.get("failed", []) or [])
    # SLUGS, not the usernames the sharing block prints — see `sharing` for why they differ.
    ordered.extend(str(s) for s in findings.get("sharing", {}).get("missing_excludes_slugs", []) or [])
    ordered.extend(str(s) for s in findings.get("connection", {}).get("problems", []) or [])
    return list(dict.fromkeys(ordered))[:_PEOPLE_IN_REPORT]


# --------------------------------------------------------------------------------------------
# row schedule
# --------------------------------------------------------------------------------------------


def _effective_cadence(collection, global_days: int, global_template: str) -> tuple[int, str]:
    """How often this row rebuilds as the ENGINE will run it, in days, and where the answer came from.

    Calls the engine's `effective_refresh_days`, which FORCES 1 for a row that follows a watch — one
    named after its seed (`{top_seed}`) or one that cycles between several. The stored number is
    ignored for those, and the row editor hides the cadence control to match, so reporting it raw
    says "every 8d" about a row that runs nightly.

    That matters twice over now, because the hold is judged against this. A `{top_seed}` row with an
    8-day hold is a real 7-night hold precisely BECAUSE its cadence is forced to 1 — compared against
    the stored 8 it looks like a no-op, and the operator gets told to raise a setting already working.

    Template resolution mirrors `context_builder`, which is the thing that actually builds the spec:
    the DEFAULT row always renders the GLOBAL `row.name_template` (its own column is blank on purpose,
    and on older databases still carries a stale value the engine ignores — see `api/collections.py`);
    every other row uses `name_template or NAME`. The `or name` half is not optional: the Rows UI
    writes a typed title into `name` and leaves `name_template` empty, so reading the column alone
    misses every `{top_seed}` row made through the UI — which is most of them.

    It cannot see a PER-USER `row_name_template` override, and that cuts BOTH ways: a row named after
    a watch for one person only is reported at its stored cadence (the forcing missed), and a global
    `{top_seed}` template that one person has overridden away is reported as forced when for them it
    is not. The answer is per-person; this endpoint is per-row, so it reports the row's own.
    """
    template = (
        global_template if collection.slug == DEFAULT_SLUG else (collection.name_template or collection.name)
    ) or ""
    spec = RowSpec(
        slug=collection.slug,
        name_template=template,
        size=collection.size,
        seed_window=int(collection.seed_window or 1),
        refresh_days=collection.refresh_days,
    )
    days = max(0, effective_refresh_days(spec, template, EngineConfig(refresh_days=global_days)))
    if follows_a_watch(spec, template):
        return days, "forced"
    return days, "row" if collection.refresh_days is not None else "global"


def _effective_hold(collection, global_hold: int) -> tuple[int, str]:
    """This row's idle ceiling as the ENGINE will apply it, and where the answer came from.

    CALLS the engine's own resolver rather than restating its rule. `effective_max_seeds` records
    why: two "identical" fallbacks written out twice is exactly how they drift apart. Only the
    shared-row case and the source LABEL are decided here — neither is something the engine has an
    opinion about, because `_shared_row` is a separate builder the hold never reaches, and a row with
    no single owner has nobody whose watching could be idle.

    Resolved at all — rather than reported raw — because these two endpoints exist to answer "why did
    nothing happen". Naming a ceiling the engine ignores points the operator at the wrong setting,
    which is worse than saying nothing: the same bug shape as the row editor hiding a control the
    engine still applies (issue #57), one layer out.
    """
    if collection.build == "shared":
        return 0, "n/a"
    spec = RowSpec(
        slug=collection.slug,
        name_template="",
        size=collection.size,
        seed_window=int(collection.seed_window or 1),
        idle_hold_days=collection.idle_hold_days,
    )
    days = effective_idle_hold_days(spec, EngineConfig(idle_hold_days=global_hold))
    if days != (collection.idle_hold_days if collection.idle_hold_days is not None else global_hold):
        return days, "forced"  # the engine overrode what is stored (a cycling row)
    return days, "row" if collection.idle_hold_days is not None else "global"


def _last_built(session) -> dict[str, datetime]:
    """When each row's contents were last chosen, for the rows that have ever delivered."""
    # `built_at`, NOT `created_at`. A carried-forward row is re-persisted under every run, so
    # `created_at` means "last delivered" — on a nightly server it is always today, which made
    # every row report `days_since_built: 0, due: false`, the exact answer this exists to
    # replace. `created_at` stays as the fallback wherever there is no stamp: picks written
    # before 0086, and — permanently — SHARED rows (`_shared_row` builds its own picks and
    # stamps nothing) and cold-start rows (that branch returns before the stamp). Those keep
    # reporting `age 0d`, which for a shared row is honest enough, since `_shared_row` rebuilds
    # it every run regardless. A wrong-but-familiar number still beats reporting every row on
    # the server as never built on the night of the upgrade.
    built_at = func.max(func.coalesce(PickRow.built_at, PickRow.created_at))
    return dict(session.query(PickRow.collection_slug, built_at).group_by(PickRow.collection_slug).all())


#: How many of a row's run dates to walk for its next refresh. A cadence whose nights never fall on the
#: schedule's days (every 7 days on a weekly schedule, say) has none, so the walk has to stop somewhere.
_RUN_DATES_WALKED = 400


def _next_refresh(collection, period: int, owners: list[str], now: datetime) -> datetime | None:
    """The first scheduled run that re-selects someone's titles in this row, or None when no run will.

    A per-person copy refreshes on its own night, and only if the row runs that day. A shared, requests or
    watchlist row, and a row with no copy yet, is built on whichever run comes next.
    """
    if not collection.enabled or not (collection.schedule or "").strip():
        return None
    try:
        trigger = crontab_trigger(collection.schedule)
    except ValueError:
        return None
    every_run = collection.build == "shared" or collection.requests_row or collection.watchlist_row or not owners
    after = now.astimezone()
    for _ in range(_RUN_DATES_WALKED):
        fire = trigger.get_next_fire_time(None, after)
        if fire is None:
            return None
        day = fire.astimezone(UTC).date()  # the engine's `run_day` is the run's UTC date
        if every_run or any(is_refresh_night(collection.slug, owner, day.toordinal(), period) for owner in owners):
            return fire
        if not period:
            return None  # built once and never refreshed
        after = datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC).astimezone()
    return None


def _copy_build_dates(session) -> dict[str, tuple[datetime, datetime, list[str]]]:
    """Per row, when the oldest and the newest copy now on Plex had its contents chosen, and whose they are.

    Each person's copy rebuilds on its own night, so the newest build alone hides a copy that is days older.
    Only enabled people's live picks count: a copy that left Plex will never rebuild. A row with none (shared
    rows have no personal picks) answers with its newest build for both.
    """
    enabled = {uid for (uid,) in session.query(User.id).filter(*BUILT_FOR)}
    live = [pick_id for uid, ids in live_pick_ids(session).items() if uid in enabled for pick_id in ids]
    built_at = func.max(func.coalesce(PickRow.built_at, PickRow.created_at))
    copies: dict[str, list[tuple[datetime, str]]] = {}
    for slug, owner, built in (
        session.query(PickRow.collection_slug, User.slug, built_at)
        .join(User, User.id == PickRow.user_id)
        .filter(PickRow.id.in_(live))
        .group_by(PickRow.collection_slug, User.slug)
    ):
        copies.setdefault(slug, []).append((built, owner))
    newest_anywhere = {slug: (built, built, []) for slug, built in _last_built(session).items()}
    return newest_anywhere | {
        slug: (min(built for built, _ in found), max(built for built, _ in found), [owner for _, owner in found])
        for slug, found in copies.items()
    }


@_diagnostic("/support/row-schedule")
def row_schedule(request: Request) -> dict:
    """When each row last rebuilt, and when it is next due.

    A row re-selects its titles on its refresh cadence (8 days by default) and redelivers the same picks on
    the nights between.
    """
    # The engine logs no rebuild decision, so this is the only place a changed setting that has not yet taken
    # effect can be explained.
    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        global_days = int(store.get("recommendations.refresh_days") or 0)
        global_hold = int(store.get("recommendations.idle_hold_days") or 0)
        global_template = str(store.get("row.name_template") or "")
        build_dates = _copy_build_dates(session)
        out: list[dict] = []
        for c in session.query(Collection).order_by(Collection.sort_order, Collection.id).all():
            # 0 is "never refresh once built" — a frozen, pinned row, not a broken one.
            period, period_from = _effective_cadence(c, global_days, global_template)
            hold, hold_from = _effective_hold(c, global_hold)
            oldest, newest, owners = build_dates.get(c.slug, (None, None, []))
            # CALENDAR days, the unit `_held_for_idle` and `is_refresh_night` both count in.
            # `(now - built).days` floors on elapsed 24h periods instead, so a row built later in the
            # UTC day than the moment this is read prints one day younger than the engine believes —
            # a row showing `age 27d` against `hold 28d` reads as "still held" on the night it in
            # fact rebuilds, in the one readout whose job is explaining why nothing happened.
            days_since = (datetime.now(UTC).date() - as_utc(oldest).date()).days if oldest else None
            out.append(
                {
                    "slug": c.slug,
                    "enabled": c.enabled,
                    "refresh_days_source": period_from,
                    "rebuild_every_days": period,
                    # Due says the CADENCE has come round. With a hold set it is necessary, not
                    # sufficient: a due row whose owner has watched nothing waits until they do, or
                    # until it is this many days old. Reported so "due but nothing happened" has an
                    # answer here rather than only in that user's run trace.
                    "idle_hold_days": hold,
                    "idle_hold_source": hold_from,
                    "last_built_at": iso_utc(newest),
                    "oldest_built_at": iso_utc(oldest),
                    "days_since_built": days_since,
                    # Judged on the oldest copy: its owner is the one waiting longest.
                    "due": bool(period and days_since is not None and days_since >= period),
                    "never_built": newest is None,
                    "next_refresh_at": iso_utc(_next_refresh(c, period, owners, datetime.now(UTC))),
                }
            )
        _audit(session, "row-schedule", {"rows": len(out)})

    block = _stamp(_Block("row schedule"))
    block.rule()
    block.table(
        ["row", "rebuilds", "hold", "oldest", "newest", "age", "due", "next"],
        [
            [
                r["slug"],
                "never (frozen)" if not r["rebuild_every_days"] else f"every {r['rebuild_every_days']}d",
                # The column exists so "due but nothing happened" is answerable from the pasted
                # block, not only from that one person's run trace.
                "-" if not r["idle_hold_days"] else f"{r['idle_hold_days']}d",
                (r["oldest_built_at"] or "never")[:10],
                (r["last_built_at"] or "never")[:10],
                "-" if r["days_since_built"] is None else f"{r['days_since_built']}d",
                "YES" if r["due"] else "no",
                (r["next_refresh_at"] or "none")[:10],
            ]
            for r in out
        ],
        [14, 14, 4, 10, 10, 4, 3, 10],
    )
    stale = [r["slug"] for r in out if r["rebuild_every_days"] and not r["due"] and r["days_since_built"] is not None]
    if stale:
        block.rule()
        block.line("NOTE: each person's copy rebuilds on its own night. Some changes to a row's")
        block.line("settings rebuild it on its next run; the rest wait for that night.")
    # A row is rebuilt on its due night, so at its NEXT due night its age is exactly its cadence —
    # and the ceiling releases at >=. A hold therefore only ever bites when it is strictly GREATER
    # than the cadence, and `hold == cadence` is a plausible thing to configure (both controls offer
    # 14 and 30 as presets) that does nothing at all. Saying "this row stays put" about one of those
    # is the confidently-wrong explanation this endpoint exists to prevent.
    live_hold = [r for r in out if r["idle_hold_days"] > r["rebuild_every_days"] > 0]
    # Both ways a hold can be inert: the cadence already beats it, or the row never comes due at all
    # (frozen). The second fell between the two branches and was reported nowhere.
    dead_hold = [
        r
        for r in out
        if r["idle_hold_days"] > 0 and (r["rebuild_every_days"] == 0 or r["idle_hold_days"] <= r["rebuild_every_days"])
    ]
    if live_hold:
        block.rule()
        block.line("NOTE: a row with a hold stays put while its owner has watched nothing since it")
        block.line("was built, even on a night it is due, until the hold's day count is reached.")
    if dead_hold:
        block.rule()
        for r in dead_hold:
            block.line(
                f"NOTE: {r['slug']} hold {r['idle_hold_days']}d has NO EFFECT. This row never "
                f"rebuilds (frozen), so there is no rebuild to hold."
                if not r["rebuild_every_days"]
                else f"NOTE: {r['slug']} hold {r['idle_hold_days']}d has NO EFFECT. The row already "
                f"rebuilds every {r['rebuild_every_days']}d, so it never reaches that age. "
                f"Raise the hold above {r['rebuild_every_days']}d to use it."
            )
    return {"rows": out, "text": block.render()}


# --------------------------------------------------------------------------------------------
# jobs, clocks, database, config
# --------------------------------------------------------------------------------------------


@_diagnostic("/support/jobs")
def jobs(request: Request) -> dict:
    """The durable queue: what is stuck, what failed, and with what error."""
    with request.app.state.sessions() as session:
        # Counted over the whole table: a failure falls out of the newest rows within a day, the privacy
        # sync alone queuing dozens.
        by_status = dict(session.query(Job.status, func.count(Job.id)).group_by(Job.status).all())
        newest = session.query(Job).order_by(Job.id.desc())
        rows = [_job_entry(job) for job in newest.limit(40)]
        failures = [_job_entry(job) for job in newest.filter(Job.status == "failed").limit(5)]
        _audit(session, "jobs", {"count": len(rows)})

    failed = by_status.get("failed", 0)
    block = _stamp(_Block("jobs"))
    block.kv("counts", ", ".join(f"{k}={v}" for k, v in sorted(by_status.items())) or "none")
    block.rule()
    if rows:
        block.table(
            ["id", "kind", "status", "tries", "detail"],
            [[str(r["id"]), r["kind"], r["status"], str(r["attempts"]), r["detail"]] for r in rows[:15]],
            [5, 20, 9, 6, 26],
        )
    else:
        # An empty table with only a header reads as a broken tool rather than as good news.
        block.line("No background work has run yet. Nothing queued, nothing failed.")
    for job in failures:
        # Failed jobs stay until they are pruned, so the time says whether this is still happening.
        when = (job["finished_at"] or job["created_at"] or "")[:16].replace("T", " ")
        block.line(f"FAILED #{job['id']} {job['kind']} {when} UTC: {job['error']}")
    return {"jobs": rows, "failures": failures, "counts": by_status, "failed": failed, "text": block.render()}


def _job_entry(job: Job) -> dict:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "attempts": job.attempts,
        "detail": job.detail,
        # Truncated so one stack trace cannot swallow the whole paste, and scrubbed BEFORE the cut: half a
        # machine id no longer matches the pattern that removes it.
        "error": _scrub(job.error or "")[:200],
        "created_at": iso_utc(job.created_at),
        "finished_at": iso_utc(job.finished_at),
    }


@_diagnostic("/support/clocks")
def clocks(request: Request) -> dict:
    """Timezones and the next scheduled fire times.

    Database timestamps are UTC and log lines are local time. The offset is stated here.
    """
    import os

    now_local = datetime.now().astimezone()
    offset_h = (now_local.utcoffset() or timedelta(0)).total_seconds() / 3600
    scheduler = getattr(request.app.state, "scheduler", None)
    fires: list[dict] = []
    if scheduler is not None:
        for job in scheduler.get_jobs():
            fires.append({"id": job.id, "next_run": job.next_run_time.isoformat() if job.next_run_time else None})
    with request.app.state.sessions() as session:
        _audit(session, "clocks", {})

    block = _stamp(_Block("clocks and schedule"))
    block.kv("TZ env", os.environ.get("TZ", "(unset)"))
    block.kv("local now", now_local.isoformat(timespec="seconds"))
    block.kv("utc now", datetime.now(UTC).isoformat(timespec="seconds"))
    block.kv("offset", f"UTC{offset_h:+g} (db stores UTC, logs print local)")
    block.rule()
    block.table(
        ["scheduled job", "next run"],
        [[f["id"], (f["next_run"] or "never")[:19].replace("T", " ")] for f in fires],
        [26, 22],
    )
    return {
        "tz": os.environ.get("TZ", ""),
        "local_now": now_local.isoformat(),
        "utc_now": datetime.now(UTC).isoformat(),
        "offset_hours": offset_h,
        "scheduled": fires,
        "text": block.render(),
    }


@_diagnostic("/support/database")
def database(request: Request) -> dict:
    """Migration head, plus a check that the schema has the expected tables and indexes."""
    # Head alone is not health: a migration that does nothing on a real database still stamps its version, so
    # tables and indexes are counted.
    from shortlist.server.db.models import Base

    state = request.app.state
    with state.sessions() as session:
        head = session.execute(sa_text("select version_num from alembic_version")).scalar()
        present = {
            row[0] for row in session.execute(sa_text("select name from sqlite_master where type='table'")).all()
        }
        expected = set(Base.metadata.tables)
        missing = sorted(expected - present)
        indexes = session.execute(sa_text("select count(*) from sqlite_master where type='index'")).scalar()
        page_count = session.execute(sa_text("pragma page_count")).scalar() or 0
        page_size = session.execute(sa_text("pragma page_size")).scalar() or 0
        journal = session.execute(sa_text("pragma journal_mode")).scalar()
        _audit(session, "database", {"head": head})

    size_mb = (int(page_count) * int(page_size)) / (1024 * 1024)
    block = _stamp(_Block("database"))
    block.kv("head", str(head))
    block.kv("tables", f"all {len(expected)} the code needs are present" if not missing else f"{len(missing)} MISSING")
    block.kv("indexes", str(indexes))
    block.kv("size", f"{size_mb:.1f} MB (journal {journal})")
    if missing:
        block.rule()
        block.line(f"PROBLEM: tables the code expects but the database lacks: {', '.join(missing)}")
    return {
        "head": head,
        "tables_present": len(present),
        "tables_expected": len(expected),
        "missing_tables": missing,
        "indexes": int(indexes or 0),
        "size_mb": round(size_mb, 2),
        "journal_mode": journal,
        "text": block.render(),
    }


@_diagnostic("/support/config")
def config(request: Request) -> dict:
    """Where each setting's value came from: an environment variable or the database.

    Environment variables seed the database on first boot and are ignored afterwards. Secret values are
    never shown, only whether one is set.
    """
    import os

    from shortlist.server.settings_store import ENV_SEEDS, SECRET_KEYS

    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        rows: list[dict] = []
        # `all_public` never decrypts: a secret comes back as a placeholder when set and "" when cleared.
        public = store.all_public()
        for env_name, key in sorted(ENV_SEEDS.items()):
            stored = str(public.get(key) or "")
            secret = key in SECRET_KEYS
            rows.append(
                {
                    "env": env_name,
                    "key": key,
                    "env_set": env_name in os.environ,
                    "secret": secret,
                    # Secrets are reported as set/not-set and never read out (rule 9).
                    "value": "" if secret else _location_shape(stored) if key in _LOCATION_KEYS else stored,
                    "has_value": bool(stored),
                }
            )
        _audit(session, "config", {})

    block = _stamp(_Block("config source"))
    block.line("Environment variables are read once to fill the database, then ignored. The database wins after that.")
    block.rule()
    block.table(
        ["env var", "setting", "in env", "stored"],
        [
            [
                r["env"],
                r["key"],
                "yes" if r["env_set"] else "no",
                ("(secret set)" if r["has_value"] else "(unset)") if r["secret"] else (r["value"] or "(empty)"),
            ]
            for r in rows
        ],
        [16, 18, 7, 20],
    )
    return {"settings": rows, "text": block.render()}


# --------------------------------------------------------------------------------------------
# explainers: why is this here / missing, the funnel, the AI's call
# --------------------------------------------------------------------------------------------


def _event_summary(event) -> str:
    """One readable line for an audited event.

    `str(message)` is a Python dict repr — `{'tool': 'config'}` — which is noise in a timeline meant
    to be skim-read by someone who has never seen this app's internals. Pulls out the keys that
    actually say what happened and falls back to the repr for a shape not seen before.
    """
    payload = event.message if isinstance(event.message, dict) else {}
    interesting = [f"{k}={payload[k]}" for k in ("user", "slug", "row", "collection", "kind") if payload.get(k)]
    # The actor is nested under `actor`, so the flat lookup above would never surface it and the
    # summary line would fall back to a 48-char repr that cuts it off.
    actor = payload.get("actor") if isinstance(payload.get("actor"), dict) else None
    if actor:
        interesting.append("by=" + "/".join(str(actor[k]) for k in ("via", "account_id") if actor.get(k)))
    # Scrubbed before the cut, so a cut identifier cannot slip past the pattern.
    detail = " ".join(interesting) or _scrub(str(payload))[:48]
    return f"{event.scope} {detail}".rstrip()


def _user_or_404(session, slug: str) -> User:
    user = session.query(User).filter(User.slug == slug).one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail=f"No person with the username {slug!r}")
    return user


def _latest_trace(session, user_id: int) -> tuple[int | None, dict]:
    """The most recent run trace for one person, or (None, {}) if they have never been built.

    Ordered by run id, not by date: a re-run of an older run keeps its id ordering, and two runs in
    the same second would otherwise come back in an arbitrary order.
    """
    row = session.query(RunUser).filter(RunUser.user_id == user_id).order_by(RunUser.run_id.desc()).first()
    if row is None:
        return None, {}
    return row.run_id, dict(row.trace or {})


@_diagnostic("/support/pick")
def why_here(
    request: Request, user: str = Query(min_length=1), title: str = Query(min_length=1, max_length=MAX_SEARCH_CHARS)
) -> dict:
    """Why a delivered title is in someone's row: the seed it came from, the source, its strength."""
    with request.app.state.sessions() as session:
        profile = _user_or_404(session, user)
        current, past = _user_picks(session, profile.id, title.strip())
        rows = [
            {
                "title": p.title,
                "row": p.collection_slug,
                "library": p.library,
                "rank": p.rank,
                "reason": p.reason,
                "sources": p.sources,
                "affinity": p.affinity,
                "seed_title": p.seed_title,
                "delivered_at": iso_utc(p.created_at),
            }
            for p in current[:20]
        ]
        before = [{"title": p.title, "row": p.collection_slug, "until": _until(p)} for p in past[:20]]
        _audit(session, "pick", {"user": user, "title": title})

    block = _stamp(_Block("why is this here"))
    block.kv("person", user)
    block.kv("title", f'"{title}"')
    block.rule()
    for r in rows[:6]:
        block.line(f"{r['title']}: {r['row']} #{r['rank']} in {r['library']}")
        block.line(f"  seed: {r['seed_title'] or 'none (discover)'}")
        block.line(f"  source: {r['sources'] or 'unknown'} · strength {r['affinity']:.2f}")
        if r["reason"]:
            block.line(f"  shown as: {r['reason']}")
    for p in before[:6]:
        block.line(f"{p['title']}: was in {p['row']} until {p['until']}. Not in their rows now.")
    if not rows and not before:
        block.line("Not in any of this person's rows. Try the 'why is this missing' check instead.")
    return {"user": user, "title": title, "picks": rows, "past": before, "text": block.render()}


def _recorded_candidates(gather: dict) -> Iterator[dict]:
    """The titles one gather's trace recorded: each source's returns, then the AI's web proposals.

    A sample, not the pool: the engine keeps a bounded number of seeds per source and titles per seed
    (`candidates._record_query`).
    """
    for source in gather.get("sources", []):
        for query in source.get("queries", []):
            for item in query.get("returned", []):
                yield {**item, "source": source["source"], "media": query["media"]}
    for proposal in gather.get("web", {}).get("proposals", []):
        yield {**proposal, "source": "llm_web"}


def _sample_is_partial(gather: dict) -> bool:
    """Whether a source returned more than the trace kept."""
    for source in gather.get("sources", []):
        queries = source.get("queries", [])
        if any(query.get("total", 0) > len(query.get("returned", [])) for query in queries):
            return True
        if queries and sum(source.get("searched", {}).values()) > len(queries):
            return True
    return False


def _missing_verdict(current: list[PickRow], past: list[PickRow], hits: list[dict]) -> str:
    """What happened to ONE title: in a row now, in one before, or where the last run dropped it."""
    if current:
        return f"It IS in their row ({current[0].collection_slug} #{current[0].rank}). Nothing to explain."
    said = [f"It was in their row ({p.collection_slug}) until {_until(p)}." for p in past[:1]]
    fates = {str(h.get("fate") or "unknown") for h in hits}
    if "kept" in fates:
        said.append("Suggested and shortlisted, but not picked for a row.")
    elif fates:
        said.append(f"Suggested, then dropped: {', '.join(sorted(fates))}.")
    return " ".join(said)


@_diagnostic("/support/missing")
def why_missing(
    request: Request, user: str = Query(min_length=1), title: str = Query(min_length=1, max_length=MAX_SEARCH_CHARS)
) -> dict:
    """Why a title never appeared.

    Walks the last run's trace for this person and reports the first stage that rejected the title: it was
    never pooled, the library does not hold it, it counted as already watched, a genre filter dropped it, or
    it lost the ranking cut.
    """
    needle = title.strip().lower()
    with request.app.state.sessions() as session:
        profile = _user_or_404(session, user)
        run_id, trace = _latest_trace(session, profile.id)
        current, past = _user_picks(session, profile.id, needle)
        gathers = trace.get("gathers", [])
        hits = [
            {"pool": gather.get("pool", ""), **item}
            for gather in gathers
            for item in _recorded_candidates(gather)
            if needle in str(item.get("title", "")).lower()
        ]
        _audit(session, "missing", {"user": user, "title": title})

    # One verdict per TITLE: a search matches a film and its sequel, and they have different answers.
    matched: dict[tuple[int, str], tuple[str, list[PickRow], list[PickRow], list[dict]]] = {}
    for bucket, picks in ((1, current), (2, past)):
        for p in picks:
            matched.setdefault((p.tmdb_id, p.media_type), (p.title, [], [], []))[bucket].append(p)
    for hit in hits:
        matched.setdefault((hit["tmdb_id"], hit["media"]), (hit["title"], [], [], []))[3].append(hit)
    verdicts = [(name, _missing_verdict(now, before, found)) for name, now, before, found in matched.values()]

    if len(verdicts) == 1:
        verdict = verdicts[0][1]
    elif verdicts:
        verdict = " ".join(f"{name}: {said}" for name, said in verdicts)
    elif run_id is None:
        verdict = "This person has never been built, so nothing was considered for them at all."
    elif any(_sample_is_partial(gather) for gather in gathers):
        verdict = (
            "Not among the suggestions recorded for their last run. Only a sample of what each source "
            "returned is kept, so it may still have been suggested."
        )
    else:
        verdict = (
            "Never even suggested: no candidate source proposed this title, so no filter rejected "
            "it. Widen the sources, or it may not be related to anything they watch."
        )

    block = _stamp(_Block("why is this missing"))
    block.kv("person", user)
    block.kv("title", f'"{title}"')
    block.kv("from run", f"#{run_id}" if run_id else "never built for this person")
    block.rule()
    if len(verdicts) > 1:
        for name, said in verdicts[:8]:
            block.line(f"{name}: {said}")
    else:
        block.line(verdict)
    for hit in hits[:8]:
        block.line(f"  {hit.get('title', '')} · {hit['source']} → {hit.get('fate', 'unknown')}")
    return {"user": user, "title": title, "run_id": run_id, "verdict": verdict, "hits": hits, "text": block.render()}


@_diagnostic("/support/funnel")
def funnel(request: Request, user: str = Query(min_length=1)) -> dict:
    """Counts at each stage from the TMDB pool to the delivered row, showing why a row is short."""
    # A short row has one cause per stage (a thin library, a tight watched cap, a genre filter, the AI declining),
    # and only the counts tell them apart.
    with request.app.state.sessions() as session:
        profile = _user_or_404(session, user)
        run_id, trace = _latest_trace(session, profile.id)
        delivered = (
            session.query(func.count(PickRow.id))
            .filter(PickRow.user_id == profile.id, PickRow.run_id == run_id)
            .scalar()
            if run_id
            else 0
        )
        stages: list[dict] = []
        for gather in trace.get("gathers", []):
            # Once per title: two sources often return the same one.
            fates = {
                (item["tmdb_id"], item["media"]): str(item.get("fate") or "unknown")
                for item in _recorded_candidates(gather)
            }
            stages.append(
                {
                    "pool": gather.get("pool", ""),
                    "pooled": len(fates),
                    "partial": _sample_is_partial(gather),
                    # Every fate selection recorded, so a stage that ate the row names itself rather
                    # than being inferred from a drop between two totals.
                    "disposition": dict(Counter(fates.values())),
                }
            )
        _audit(session, "funnel", {"user": user})

    block = _stamp(_Block("candidate funnel"))
    block.kv("person", user)
    block.kv("from run", f"#{run_id}" if run_id else "never built")
    block.kv("delivered", str(delivered))
    block.rule()
    if not stages:
        block.line("No candidate trace recorded for this person's last run.")
    for stage in stages:
        sample = " (a sample, sources returned more)" if stage["partial"] else ""
        block.line(f"pool {stage['pool'] or '(default)'}: {stage['pooled']} titles recorded{sample}")
        for fate, count in sorted(stage["disposition"].items(), key=lambda kv: -kv[1]):
            block.line(f"    {fate:<30}{count}")
    return {"user": user, "run_id": run_id, "delivered": int(delivered or 0), "stages": stages, "text": block.render()}


@_diagnostic("/support/ai")
def ai_decisions(request: Request, user: str = Query(min_length=1)) -> dict:
    """What the AI curator did for this person: tokens spent per step, and any error."""
    with request.app.state.sessions() as session:
        profile = _user_or_404(session, user)
        row = session.query(RunUser).filter(RunUser.user_id == profile.id).order_by(RunUser.run_id.desc()).first()
        store = SettingsStore(session, request.app.state.secrets)
        provider = str(store.get("curator.provider") or "none")
        model = str(store.get("curator.model") or "")
        payload = {
            "user": user,
            "provider": provider,
            "model": model,
            "run_id": row.run_id if row else None,
            "llm_tokens": row.llm_tokens if row else 0,
            "by_step": dict(row.llm_tokens_by_step or {}) if row else {},
            "exa_searches": row.exa_searches if row else 0,
            "status": row.status if row else "",
            "error": _scrub(row.error or "")[:300] if row else "",
        }
        _audit(session, "ai", {"user": user})

    block = _stamp(_Block("AI decisions"))
    block.kv("person", user)
    block.kv("provider", f"{provider} {model}".strip())
    block.kv("from run", f"#{payload['run_id']}" if payload["run_id"] else "never built")
    block.kv("tokens", str(payload["llm_tokens"]))
    block.rule()
    for step, tokens in sorted(payload["by_step"].items(), key=lambda kv: -kv[1]):
        block.line(f"  {step:<26}{tokens}")
    if not provider_configured(provider):
        block.line("No AI curator configured. Picks are chosen by ranking alone.")
    if payload["error"]:
        block.line(f"ERROR: {payload['error']}")
    payload["text"] = block.render()
    return payload


# --------------------------------------------------------------------------------------------
# history: timeline, settings changes
# --------------------------------------------------------------------------------------------


@_diagnostic("/support/timeline")
def timeline(request: Request, user: str = "") -> dict:
    """Runs, jobs and audited events on one timeline, newest first, with times in both local time and UTC."""
    # `user` is a plain default, not Query(default=""): the bundle endpoint calls these handlers directly, which
    # bypasses FastAPI dependency injection, so a Query default would arrive as a Query object (truthy) and break
    # `in`. FastAPI still parses ?user= for a plain str parameter.
    with request.app.state.sessions() as session:
        # Filtered in the queries, before each limit: otherwise one person's older history is cut off by
        # everyone else's newer history.
        runs = session.query(Run)
        # `support.read` EXCLUDED. Every check writes one, so within a single support session they
        # outnumber everything else and the tool that answers "what has been happening" showed
        # nothing but the fact that someone had been looking. The audit rows still exist in `events`
        # — they are just not what this question is asking. `support.enable`/`disable` stay: those
        # are state changes, and rare.
        events = session.query(Event).filter(Event.scope != "support.read")
        if user:
            theirs = session.query(RunUser.run_id).join(User, User.id == RunUser.user_id).filter(User.slug == user)
            runs = runs.filter(Run.id.in_(theirs))
            events = events.filter(
                or_(
                    func.json_extract(Event.message, "$.user") == user,
                    func.json_extract(Event.message, "$.slug") == user,
                )
            )
        entries: list[dict] = []
        for run in runs.order_by(Run.id.desc()).limit(15):
            entries.append(
                {
                    "at": run.started_at,
                    "kind": "run",
                    "what": f"run #{run.id} {run.status}" + (" (dry-run)" if run.dry_run else ""),
                }
            )
        # A background job is about the server, not a person, so a filtered timeline has none.
        if not user:
            for job in session.query(Job).order_by(Job.id.desc()).limit(15):
                entries.append({"at": job.created_at, "kind": "job", "what": f"{job.kind} {job.status}"})
        for event in events.order_by(Event.id.desc()).limit(40):
            entries.append({"at": event.ts, "kind": "event", "what": _event_summary(event)})
        _audit(session, "timeline", {"user": user})

    # SQLite hands the times back without a zone; they are UTC.
    entries = [{**e, "at": as_utc(e["at"])} for e in entries if e["at"] is not None]
    entries.sort(key=lambda e: e["at"], reverse=True)
    entries = entries[:40]

    block = _stamp(_Block("timeline"))
    if user:
        block.kv("filtered to", user)
        block.line("Background jobs cover the whole server, so they are not listed here.")
    block.line("times shown LOCAL (db stores UTC)")
    block.rule()
    for entry in entries:
        block.line(f"{entry['at'].astimezone():%d %b %H:%M}  {entry['kind']:<6}{entry['what']}")
    return {
        "entries": [
            {
                "at_utc": e["at"].isoformat(),
                "at_local": e["at"].astimezone().isoformat(),
                "kind": e["kind"],
                "what": e["what"],
            }
            for e in entries
        ],
        "text": block.render(),
    }


#: Settings `rows.row_recipe` fingerprints, plus the default row's name: a row picks them up on its next
#: run. A change to any other row setting waits for the row's next rebuild.
_NEXT_RUN_SETTINGS = frozenset(
    {
        "candidates.sources",
        "llm_web.instructions",
        "recommendations.cold_start",
        "recommendations.max_seeds",
        "recommendations.recency",
        "recommendations.watched_pct",
        "row.name_template",
    }
)

#: The setting groups that decide what a row holds. The rest (backups, notifications, connections) never
#: has to "reach" a row.
_ROW_SETTING_PREFIXES = ("candidates.", "curator.", "exa.search_type", "llm_web.", "recommendations.", "row.")


def _changed_keys(message: object) -> set[str]:
    """The setting keys one settings event changed."""
    if not isinstance(message, dict):
        return set()
    changed = message.get("changed", message)
    return set(changed) - {"actor"} if isinstance(changed, dict) else set()


def _change_pending(keys: set[str], at: datetime, built: list[datetime], last_run: datetime | None) -> bool:
    """Whether a settings change made at `at` has still to reach some row.

    Args:
        keys: The settings that changed.
        at: When they changed.
        built: When each enabled row's contents were last chosen.
        last_run: When the newest finished run that really delivered started.
    """
    if not built:
        return False
    if keys & _NEXT_RUN_SETTINGS and (last_run is None or last_run < at):
        return True
    later = {k for k in keys - _NEXT_RUN_SETTINGS if k.startswith(_ROW_SETTING_PREFIXES)}
    return bool(later) and min(built) < at


@_diagnostic("/support/settings-history")
def settings_history(request: Request) -> dict:
    """Settings changes, newest first. A change made after a row's last rebuild has not reached that row yet."""
    with request.app.state.sessions() as session:
        events = session.query(Event).filter(Event.scope.like("settings%")).order_by(Event.id.desc()).limit(30).all()
        # `change` and `who` are rendered SEPARATELY. Truncating the whole message at 160 chars put
        # the actor — appended last by `add_audit` — past the cut whenever more than a couple of
        # settings moved in one save, so the attribution existed in the database and vanished from
        # the export. This is the tool someone reaches for when a setting moved on its own, which is
        # the one moment the "who" is the entire point.
        rows = [
            {
                "at": iso_utc(e.ts),
                "scope": e.scope,
                # Scrubbed before the cut, so a cut identifier cannot slip past the pattern.
                "change": _scrub(str((e.message or {}).get("changed", e.message)))[:160]
                if isinstance(e.message, dict)
                else _scrub(str(e.message))[:160],
                "who": (e.message or {}).get("actor") if isinstance(e.message, dict) else None,
            }
            for e in events
        ]
        enabled = {slug for (slug,) in session.query(Collection.slug).filter(Collection.enabled.is_(True))}
        builds = {slug: as_utc(at) for slug, at in _last_built(session).items()}
        built = [at for slug, at in builds.items() if slug in enabled]
        last_run = (
            session.query(func.max(Run.started_at))
            .filter(Run.dry_run.is_(False), Run.status.in_(("ok", "error")))
            .scalar()
        )
        if last_run is not None:
            last_run = as_utc(last_run)
        # A flag, not just a sentence in the block: the page needs to render this as a warning, and
        # asserting on prose breaks the moment the line wraps (it did).
        pending = any(
            _change_pending(_changed_keys(e.message), as_utc(e.ts), built, last_run) for e in events if e.ts is not None
        )
        _audit(session, "settings-history", {"count": len(rows)})

    last_build = max(builds.values(), default=None)
    block = _stamp(_Block("settings history"))
    block.kv("last build", iso_utc(last_build) or "never")
    block.rule()
    if not rows:
        block.line("No settings changes recorded. (Only changes made since this version are kept.)")
    for row in rows[:12]:
        block.line(f"{(row['at'] or '')[:16].replace('T', ' ')}  {row['change']}")
    if pending:
        block.rule()
        block.line("NOTE: a change listed here has not reached every row yet.")
    return {
        "changes": rows,
        "last_build_at": iso_utc(last_build),
        "change_after_last_build": pending,
        "text": block.render(),
    }


# --------------------------------------------------------------------------------------------
# live Plex / plex.tv
# --------------------------------------------------------------------------------------------

#: What "read as a user" is allowed to fetch, as a fixed menu.
#:
#: An allowlist and never a free URL field. This container sits on someone's home network, so an
#: arbitrary-URL fetcher behind owner auth is a port scanner with extra steps — the same mistake as a
#: raw SQL console, wearing a better disguise. Every entry is a GET.
_READ_AS_PATHS = {"libraries": "/library/sections", "home-rows": "/hubs"}

#: The checks that read one library's watched titles, by Plex's `type` number. The request itself comes from
#: `watched_page_request`, so it is the one a run makes; its section key is only ever one the PMS just reported.
_READ_AS_WATCHED = {"watched-movies": 1, "watched-shows": 2}

#: Titles asked for by a watched read. The block shows 20 lines; Plex reports the total only when paged.
_READ_AS_PAGE = 20

#: Filesystem locations in a PMS response, which `read-as` echoes verbatim behind a Copy button.
#:
#: `/library/sections` returns a `<Location path="/data_16tb/Movies">` per library and an item listing
#: returns `<Part file="…">` per file, so a paste hands over the owner's storage layout — and a layout
#: is routinely named after a person (`/Users/johnsmith/Media`, `/home/dave/tv`). None of it answers
#: what this tool asks, which is whose token can read which library.
_MEDIA_PATH_ATTR = re.compile(r"\b(path|file)=\"[^\"]*\"", re.IGNORECASE)


def _plextv_client(store: SettingsStore, machine_id: str):
    """A plex.tv client, or None when Plex isn't linked. Building it makes no request."""
    from shortlist.engine.clients.plextv import PlexTvClient

    token = store.get("plex.token")
    if not token or not machine_id:
        return None
    return PlexTvClient(str(token), machine_id)


def _machine_id(session) -> str:
    from shortlist.server.db.models import Server

    server = session.query(Server).first()
    return server.machine_id if server else ""


def _listed_sections(store: SettingsStore) -> tuple[list[tuple[str, str]], str | None]:
    """The PMS's libraries as ``(key, title)``, or why they could not be listed."""
    try:
        plex = _plex_client(store)
        if plex is None:
            return [], "Plex isn't connected."
        return [(str(s.key), s.title) for s in plex.sections()], None
    except Exception as e:  # a listing failure degrades the tool, never 500s it
        return [], _fail(e)


def _token_states(client, users: list[User]) -> dict[int, str]:
    """How a run would get each person's token, by user id: "yes", "switch" (profile switch) or "NO".

    The same order `ShareTokenWatchSource` tries. The tokens themselves are never rendered, stored or
    logged (rule 9).
    """
    shared = client.shared_server_tokens()
    switchable: set[int] = set()
    if any(u.user_type == "managed" and u.plex_account_id not in shared for u in users):
        # A managed Home profile with no invite of its own is read by switching to it, unless it has a PIN.
        switchable = {int(h.get("id", 0)) for h in client.home_users() if not h.get("protected")}

    def state(user: User) -> str:
        if user.user_type == "owner" or user.plex_account_id in shared:
            return "yes"
        return "switch" if user.user_type == "managed" and user.plex_account_id in switchable else "NO"

    return {u.id: state(u) for u in users}


@_diagnostic("/support/connection")
def connection(request: Request) -> dict:
    """Per person: whether Shortlist holds a working share token, and which libraries it has read.

    A library that refuses someone's token looks the same as a person who watches nothing, since both give
    an empty watched set. This pairing separates them.
    """
    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        users = session.query(User).filter(*BUILT_FOR).order_by(User.slug).all()
        synced: dict[int, set[str]] = {}
        for row in session.query(WatchSyncState).all():
            synced.setdefault(row.user_id, set()).add(row.section_key)

        states: dict[int, str] = {}
        token_error = None
        client = _plextv_client(store, _machine_id(session))
        if client is None:
            token_error = "Plex isn't linked."
        else:
            try:
                states = _token_states(client, users)
            except Exception as e:  # a probe reports its failure rather than becoming one
                token_error = _fail(e)

        listed, plex_error = _listed_sections(store)
        sections = [key for key, _title in listed]

        rows: list[dict] = []
        for user in users:
            read = synced.get(user.id, set())
            never = sorted(set(sections) - read) if sections else []
            state_of = states.get(user.id)
            rows.append(
                {
                    "user": user.slug,
                    "user_type": user.user_type,
                    # None when plex.tv could not be asked. The owner reads with the admin token.
                    "has_token": True if user.user_type == "owner" else None if state_of is None else state_of != "NO",
                    "read_by_switch": state_of == "switch",
                    "libraries_read": sorted(read),
                    "never_read": never,
                }
            )
        _audit(session, "connection", {"users": len(rows)})

    no_token = [r["user"] for r in rows if r["has_token"] is False]
    unread = [r["user"] for r in rows if r["never_read"]]
    shown = [r for r in rows if r["has_token"] is False or r["never_read"]]
    block = _stamp(_Block("connection check"))
    if token_error:
        block.kv("plex.tv", token_error)
        block.line("Share tokens could not be checked.")
    if plex_error:
        block.kv("Plex", plex_error)
        block.line("The library list could not be read, so unread libraries could not be checked.")
    block.rule()
    # Same reasoning as `sharing`: only the people with something to report get a row. On a healthy 50-user
    # server the table was fifty lines of "yes, yes, yes", which buries the one line that matters.
    if not token_error and not plex_error:
        block.line(f"{len(rows) - len(shown)} of {len(rows)} people can be read in full.")
    if shown:
        block.rule()
        cells = {True: "yes", False: "NO", None: "?"}
        block.table(
            ["person", "type", "token", "libraries read", "never read"],
            [
                [
                    r["user"],
                    r["user_type"],
                    "switch" if r["read_by_switch"] else cells[r["has_token"]],
                    ",".join(r["libraries_read"]) or "-",
                    ",".join(r["never_read"]) or "-",
                ]
                for r in shown
            ],
            [14, 8, 6, 16, 12],
        )
    if no_token:
        block.rule()
        block.line(f"{len(no_token)} person/people have no token, so nothing they watch can be read:")
        block.line(f"  {', '.join(no_token)}")
    if unread:
        block.rule()
        # NOT stated as a fault, because it may not be one — and this ran on a real
        # healthy server and flagged two people whose only "problem" was a Sports library never
        # shared with them. An unshared library and a failing one are indistinguishable from here:
        # `watch_sync` records nothing for a 403 or for a failed read, so neither leaves a trace. The check that
        # CAN tell them apart is the log — a real failure warns, an unshared library does not — so it points there.
        block.line(f"{len(unread)} person/people have a library we have never read:")
        block.line(f"  {', '.join(unread)}")
        block.line("That is expected if the library is not shared with them. If it IS shared,")
        block.line("reads are failing. Check 'What errors has it logged?' for a warning naming them.")
    return {
        "users": rows,
        "problems": no_token,
        "unread": unread,
        "error": " ".join(e for e in (token_error, plex_error) if e) or None,
        "text": block.render(),
    }


@_diagnostic("/support/read-as")
def read_as(
    request: Request,
    user: str = Query(min_length=1),
    endpoint: str = Query(default="libraries"),
    section: str = Query(default=""),
) -> dict:
    """Read the Plex server as one person, using their own share token, and show the raw response.

    This answers whether a title is marked watched for that person, which the owner's own view cannot.
    """
    choices = sorted([*_READ_AS_PATHS, *_READ_AS_WATCHED])
    if endpoint not in choices:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown check {endpoint!r}. Choose one of: {', '.join(choices)}",
        )
    plex_type = _READ_AS_WATCHED.get(endpoint)

    state = request.app.state
    with state.sessions() as session:
        profile = _user_or_404(session, user)
        store = SettingsStore(session, state.secrets)
        plex_url = str(store.get("plex.url") or "")
        owner_token = str(store.get("plex.token") or "")
        client = _plextv_client(store, _machine_id(session))
        token = ""
        token_failure = None
        if profile.user_type == "owner":
            token = owner_token
        elif client is not None:
            try:
                token = client.shared_server_tokens().get(profile.plex_account_id, "")
                if not token and profile.user_type == "managed":
                    token = client.home_user_server_token(profile.plex_account_id)
            except Exception as e:
                token_failure = _fail(e)
        sections, sections_error = _listed_sections(store)
        _audit(session, "read-as", {"user": user, "endpoint": endpoint, "section": section})

    if not plex_url:
        raise HTTPException(status_code=409, detail="Plex isn't connected yet.")
    if token_failure:
        raise HTTPException(status_code=502, detail=f"Couldn't get a token for {user}: {token_failure}")
    if not token:
        raise HTTPException(
            status_code=409,
            detail=f"No share token for {user}. Plex has not issued one. See the connection check.",
        )
    headers = {"X-Plex-Token": token, "Accept": "application/xml"}
    query = ""
    if plex_type is None:
        path = _READ_AS_PATHS[endpoint]
    else:
        # Only ever a key the PMS itself just listed, so the path can't be steered.
        valid = {key for key, _title in sections}
        if sections_error:
            raise HTTPException(status_code=502, detail=f"Couldn't list the libraries: {sections_error}")
        if section not in valid:
            raise HTTPException(
                status_code=400,
                detail=f"Pick a library. This server has: {', '.join(sorted(valid)) or '(none readable)'}",
            )
        path, query, paging = watched_page_request(section, plex_type, start=0, size=_READ_AS_PAGE)
        headers |= paging

    import httpx

    try:
        response = httpx.get(
            f"{plex_url.rstrip('/')}{path}" + (f"?{query}" if query else ""),
            headers=headers,
            timeout=_PROBE_TIMEOUT_S,
        )
        status_code, body = response.status_code, response.text
    except Exception as e:
        status_code, body = 0, _fail(e)

    # Never echo the token back, even though we sent it — this text is destined for a chat window.
    # Two passes: the token we KNOW we sent, plus anything else credential-shaped the server echoed
    # back. This text is destined for a chat window.
    body = _scrub(body.replace(token, "<redacted>") if token else body)
    body = _MEDIA_PATH_ATTR.sub(r'\1="<path>"', body)
    total = ""
    if 'totalSize="' in body:
        total = body.split('totalSize="', 1)[1].split('"', 1)[0]

    block = _stamp(_Block("read as a user"))
    block.kv("person", user)
    block.kv("check", endpoint + (f" · library {section}" if section else ""))
    block.kv("status", f"HTTP {status_code}")
    if total:
        block.kv("titles", total)
    block.rule()
    for line in body.splitlines()[:20]:
        block.line(line.strip())
    return {
        "user": user,
        "endpoint": endpoint,
        "section": section,
        "status_code": status_code,
        "total_size": total,
        "body": body[:20000],
        "sections": [{"key": k, "title": t} for k, t in sections],
        "choices": choices,
        "text": block.render(),
    }


@_diagnostic("/support/sharing")
def sharing(request: Request) -> dict:
    """Every account's live share filters, with Shortlist's own excludes separated from everything else.

    Rows are hidden by merging `label!=shortlist_<user>` into each other account's filters. This shows what
    is true now, so a filter that was never written or was overwritten by another tool is visible.
    """
    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        # ONE computation, shared with `GET /api/privacy/status`. The screen and this text block must
        # never be able to disagree about whether a row is hidden.
        status = privacy_status.read_sharing_status(
            session,
            store,
            _machine_id(session),
            fail=_fail,
            # This module's own client builders, so the tools' existing stubs stay one seam.
            plex_factory=_plex_client,
            plextv_factory=_plextv_client,
        )
        _audit(session, "sharing", {"accounts": len(status.accounts)})
    rows, error = status.accounts, status.error
    all_labels, rows_error = set(status.rows_on_plex), status.rows_error

    # A left-alone account is expected to hide nothing, so it is never "a person who can see a row
    # that is not theirs" — it is listed separately, by name, so the state stays visible.
    short = [r["user"] for r in rows if r["missing"] and r["manage_sharing"]]
    left_alone = [r["user"] for r in rows if not r["manage_sharing"]]
    # Slugs for the machine-readable field, usernames for the human-readable block. `person()` takes
    # a slug; an account plex.tv knows but our roster does not has none, and is dropped rather than
    # sent on to 404.
    short_slugs = [r["slug"] for r in rows if r["missing"] and r["manage_sharing"] and r["slug"]]

    # Only the accounts with something WRONG get detail; the rest are a count.
    #
    # Measured on a real 50-user server: printing every account made this section 446 lines of a
    # 779-line report — 57% of the whole thing, saying "fine" fifty times. That is not a formatting
    # preference: it pushed the report past what a chat message holds and buried the two lines that
    # mattered. A healthy server should produce a short report.
    block = _stamp(_Block("sharing and privacy"))
    block.rule()
    if error:
        block.line(f"COULD NOT READ: {error}")
    elif not rows:
        block.line("No accounts came back from plex.tv.")
    elif rows_error:
        # The filters below are still worth printing, but nothing can be CHECKED against them: with
        # no list of rows, every account trivially hides all zero of them. Saying so beats printing
        # "19 of 19 accounts hide every row" off a failed read.
        block.line(f"COULD NOT READ THE ROWS ON PLEX: {rows_error}")
        block.line("The filters below are real, but there is nothing to check them against.")
    elif not all_labels:
        block.line("No per-person rows exist on Plex yet, so there is nothing for anyone to hide.")
    else:
        healthy = len(rows) - len(short) - len(left_alone)
        managed_total = len(rows) - len(left_alone)
        # "managed accounts" only once some account is NOT managed. On the overwhelming majority of
        # servers nothing is left alone, and qualifying the count there would make every reader ask
        # what the qualifier excludes.
        counted = "managed accounts" if left_alone else "accounts"
        block.line(f"{healthy} of {managed_total} {counted} hide every row that is not theirs.")
        block.line(f"({len(all_labels)} per-person row(s) exist on Plex right now.)")
        if left_alone:
            # Split on what the FILTER actually says, not on the setting. The setting is the owner's
            # intent; whether our excludes really came off is a fact about plex.tv, and they are not
            # the same thing while a write is owed or permanently refused (a parental profile makes
            # plex.tv reject the removal for ever). Reporting intent as fact here would re-create
            # exactly what the comment at the top of this function exists to prevent.
            # PER-PERSON excludes only, matching what the writer actually removes. A restricted
            # shared row's exclude is KEPT on purpose (`privacy.clear_our_excludes`), so counting it
            # here reports a correct state as a permanent failure — and worse, makes the genuinely
            # stuck case (a 422'd removal) indistinguishable from the normal one.
            cleared = [r["user"] for r in rows if not r["manage_sharing"] and not privacy_status.per_person_excludes(r)]
            still_held = [r for r in rows if not r["manage_sharing"] and privacy_status.per_person_excludes(r)]
            if cleared:
                block.line(
                    f"Left alone by choice, so they hide nothing and can see other people's rows: "
                    f"{', '.join(cleared[:8])}"
                )
                if len(cleared) > 8:
                    block.line(f"  …and {len(cleared) - 8} more")
            for row in still_held[:8]:
                held = ", ".join(privacy_status.per_person_excludes(row)[:6])
                block.line(f"{row['user']} (#{row['account_id']}) is set to be left alone, but our exclusions are")
                block.line(f"  STILL on this account. The removal has not gone through: {held}")
            if len(still_held) > 8:
                block.line(f"  …and {len(still_held) - 8} more account(s) in the same state")
        for row in (r for r in rows if r["missing"] and r["manage_sharing"]):
            block.line(f"{row['user']} (#{row['account_id']})")
            block.line(f"  hides {len(row['hidden_rows'])} of {len(row['should_hide'])} other rows")
            # Named, not counted: "which row can this person see" is the actual question.
            block.line(f"  NOT HIDDEN: {', '.join(row['missing'][:6])}")
            if len(row["missing"]) > 6:
                block.line(f"    …and {len(row['missing']) - 6} more")
    if short and not error:
        block.rule()
        block.line(f"PROBLEM: these people can see a row that is not theirs: {', '.join(short[:8])}")
    return {
        "accounts": rows,
        # Usernames — what the block shows, and what a human reads.
        "missing_excludes_for": short if not error else [],
        # Slugs — what `_people_worth_including` feeds to `person()`.
        "missing_excludes_slugs": short_slugs if not error else [],
        # What the verdict was measured AGAINST, so a caller can tell "everyone is covered" from
        # "there was nothing to cover" — they are different answers.
        "rows_on_plex": sorted(all_labels),
        "rows_error": rows_error,
        "error": error,
        "text": block.render(),
    }


@_diagnostic("/support/surfaces")
def surfaces(request: Request) -> dict:
    """Where every Shortlist row is showing on the server, compared with where it should be.

    Two things are checked. An invariant: a per-person row that is not the owner's must never be on the
    owner's Home screen, and a violation is a bug. A consequence: the Recommended shelf is one flag per
    collection and the owner has no share filter, so a row set to show on other people's library shelves
    also appears on the owner's. That is reported as an explanation, and the fix is a settings change.
    """
    # The owner has no share filter (plex-safety rule 5), so the row's own promotedToOwnHome flag is all that
    # keeps another person's row off the owner's Home. See RowSpec.show_friends_library. Issue #75.
    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        owner = session.query(User).filter(User.user_type == "owner").one_or_none()
        owner_label = f"{privacy_status.PER_PERSON_LABEL_PREFIX}{owner.slug}".lower() if owner else None
        placements = {
            c.slug: (c.name, c.placement or "both", c.placement_friends or c.placement or "both")
            for c in session.query(Collection).filter(Collection.enabled.is_(True)).all()
        }
        rows: list[dict] = []
        error = None
        try:
            plex = _plex_client(store)
            if plex is None:
                error = "Plex isn't connected."
            else:
                rows = plex.owned_row_surfaces()
        except Exception as e:
            error = _fail(e)
        _audit(session, "surfaces", {"rows": len(rows)})

    def is_someone_elses(row: dict) -> bool:
        """A per-person row belonging to anyone but the owner. A SHARED row is public and may sit on
        the owner's Home legitimately, so it is not a violation."""
        label = (row.get("label") or "").lower()
        if owner_label is None or not label or is_shared_label(label):
            return False
        return label != owner_label

    on_owner_home = [r for r in rows if r.get("own_home") and is_someone_elses(r)]
    unlabelled = [r for r in rows if not r.get("label") and r.get("marked")]
    on_owner_shelf = [r for r in rows if r.get("recommended") and is_someone_elses(r)]

    block = _stamp(_Block("where each row is showing"))
    block.rule()
    if error:
        block.line(f"COULD NOT READ: {error}")
    elif not rows:
        block.line("No Shortlist collections on the server.")
    else:
        if owner_label is None:
            block.line("No owner recorded, so 'whose row is this' cannot be judged.")
        block.line("R = library Recommended, H = owner's Home, S = friends' Home")
        block.table(
            ["row", "library", "flags"],
            [
                [
                    # `.get`, not `[]`: this is a diagnostic, and a row missing a field must cost
                    # that cell, never the whole section of the bundle someone is trying to send us.
                    r.get("title", "?"),
                    r.get("library", "?"),
                    "".join(
                        (
                            "R" if r.get("recommended") else ".",
                            "H" if r.get("own_home") else ".",
                            "S" if r.get("shared_home") else ".",
                        )
                    )
                    if "error" not in r
                    else "?",
                ]
                for r in rows
            ],
            [34, 16, 5],
        )
        block.rule()
        block.line("configured placement, per row:")
        for slug, (name, own, friends) in sorted(placements.items()):
            block.line(f"  {name or slug}: you={own}, everyone else={friends}")
    if on_owner_home:
        block.rule()
        block.line(f"BUG: {len(on_owner_home)} row(s) that are not yours sit on YOUR Home screen.")
        block.line("Nothing can hide these from you. No share filter applies to the owner.")
        for r in on_owner_home[:8]:
            block.line(f"  {r.get('title', '?')} ({r.get('library', '?')})")
    if on_owner_shelf:
        block.rule()
        block.line(f"{len(on_owner_shelf)} row(s) that are not yours are on a Recommended shelf.")
        block.line(
            "Expected if a row is set to show on everyone else's library shelf: Plex has one "
            "Recommended flag per collection and you have no filter, so you see them all. Set that "
            "row's placement for everyone else to Home only."
        )
    if unlabelled:
        block.rule()
        block.line(f"BUG: {len(unlabelled)} collection(s) are ours but carry NO label.")
        block.line("No share filter can hide an unlabelled row, so everyone can see it.")
        for r in unlabelled[:8]:
            block.line(f"  {r.get('title', '?')} ({r.get('library', '?')})")
    if not error and owner_label is None and rows and not unlabelled:
        # Empty lists alone read as "every row is where it should be". Not set earlier: the block above
        # did read Plex, and an unlabelled collection is a finding whoever the owner is.
        error = (
            "No owner is recorded yet, so this cannot say whose row is on your Home screen. "
            "Press Add people on the Users page, then check again."
        )
    return {
        "rows": rows,
        "owner_label": owner_label,
        "on_owner_home": on_owner_home,
        "on_owner_shelf": on_owner_shelf,
        "unlabelled": unlabelled,
        "error": error,
        "text": block.render(),
    }


@_diagnostic("/support/drift")
def drift(request: Request) -> dict:
    """Does Plex match the ledger? The register of a bug class with fifteen recorded instances.

    The database records that a row was delivered; the server is where it either exists or does not.
    Nothing today compares the two, so a write that silently failed looks identical to one that
    worked. Read-only by design: this reports drift and never repairs it, because repair belongs to a
    run, where snapshots and dry-run already live.
    """
    from shortlist.server.db.models import Delivery

    state = request.app.state
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        ledger = session.query(Delivery).all()
        on_plex: list[dict] = []
        # Collections that are ours by TITLE MARKER, whatever their label says. `on_plex` keeps the labelled
        # ones alone: by label, "the rows were deleted" and "we could not read their labels" both come back as
        # zero and are indistinguishable — which is exactly the ambiguity a reporter hit (issue #76:
        # `in ledger 14 / on Plex 0`). The marker is independent of the label, so the two counts disagreeing
        # says which of the two happened.
        marked = 0
        error = None
        try:
            plex = _plex_client(store)
            if plex is None:
                error = "Plex isn't connected."
            else:
                on_plex = [row for row in plex.list_owned_collections() if row["label"]]
                # `flags=False`: this only needs the count, and the surface flags cost a round-trip
                # per collection — 91 of them on a real server, for a number nothing here reads.
                marked = sum(1 for r in plex.owned_row_surfaces(flags=False) if r.get("marked"))
        except Exception as e:
            error = _fail(e)

        live_keys = {int(c["rating_key"]) for c in on_plex}
        ledger_keys = {int(d.rating_key) for d in ledger}
        # Only meaningful when the read SUCCEEDED: an empty list from a failed read would otherwise
        # report every row on the server as missing, which is the most alarming possible false alarm.
        missing = (
            [
                {"row": d.collection_slug, "user": d.user_slug, "library": d.library_key, "rating_key": d.rating_key}
                for d in ledger
                if int(d.rating_key) not in live_keys
            ]
            if not error
            else []
        )
        orphans = [c for c in on_plex if int(c["rating_key"]) not in ledger_keys] if not error else []
        _audit(session, "drift", {"ledger": len(ledger), "on_plex": len(on_plex)})

    block = _stamp(_Block("drift check"))
    block.kv("in ledger", str(len(ledger)))
    block.kv("on plex", "unknown" if error else str(len(on_plex)))
    block.kv("ours by marker", "unknown" if error else str(marked))
    block.rule()
    if error:
        block.line(f"COULD NOT READ PLEX: {error}")
        block.line("No comparison made, because Plex could not be read.")
    elif marked > len(on_plex):
        # The two counts are read the same way except for what identifies a row, so this can only
        # mean the labels went missing — not the rows. Worth saying loudly: an unlabelled row is one
        # no share filter can hide, AND one the next run's sweep deletes as an orphan.
        block.line(f"WARNING: {marked - len(on_plex)} collection(s) are ours but have lost their label.")
        block.line("The rows are still there. Shortlist can no longer see them by label.")
        block.line("Nothing can hide an unlabelled row, and the next run will delete it.")
    elif not missing and not orphans:
        block.line("Every delivered row exists on the server, and nothing extra is labelled ours.")
    for item in missing[:8]:
        block.line(f"MISSING on Plex: {item['row']} for {item['user']} (library {item['library']})")
    for item in orphans[:8]:
        block.line(f"ORPHAN on Plex: {item.get('title', '?')} [{item.get('label', '?')}]")
    return {
        "ledger_count": len(ledger),
        "plex_count": len(on_plex),
        "marked_count": marked,
        "missing_on_plex": missing,
        "orphans_on_plex": orphans,
        "error": error,
        "text": block.render(),
    }


@_tool.get("/support/suggestions", response_model=SupportSuggestionsOut)
def suggestions(request: Request) -> dict:
    """People and titles to offer as you type, for the checks that take a name.

    Reads the database only, with no Plex call, so it still works when the server is unreachable.
    """
    # Plex usernames are not display names, and a mistyped name gives an empty result that looks like nothing is
    # wrong.
    with request.app.state.sessions() as session:
        people = [
            {"slug": u.slug, "display_name": u.display_name, "enabled": bool(u.enabled)}
            for u in session.query(User).order_by(User.enabled.desc(), User.slug).all()
        ]
        # Titles worth asking about: what has been recommended, plus what has been watched. Delivered
        # first — a question is far more often about something that turned up than about something in
        # a watch history — then capped, because a datalist of 13,000 entries helps nobody.
        delivered = [t for (t,) in session.query(PickRow.title).filter(PickRow.title != "").distinct().limit(400).all()]
        watched = [
            t for (t,) in session.query(WatchedTitle.title).filter(WatchedTitle.title != "").distinct().limit(600).all()
        ]
        titles = sorted(dict.fromkeys([*delivered, *watched]))
    return {"people": people, "titles": titles}


@_diagnostic("/support/errors")
def errors(request: Request) -> dict:
    """Recent WARNING and ERROR log lines, redacted, capped in length.

    The full redacted log zip is a separate download at `/api/system/logs/download`.
    """
    # Lines arrive with credentials masked (`log_reader`). Capped because it rides along in a report pasted
    # into chat.
    from shortlist.server.services import log_reader

    config_dir = request.app.state.config_dir
    try:
        found = log_reader.read_lines(config_dir, level="WARNING", limit=_ERROR_LINES)
    except Exception as e:
        found = {"lines": [], "total_matched": 0, "truncated": False, "file": None, "error": _fail(e)}
    # `read_lines` strips credentials but not addresses — it serves the live Logs view, which renders
    # on the owner's own screen. Here the same lines are bound for a bug report, so they get the full
    # pass BEFORE the block is built, which also covers the raw `lines` in the JSON below. Nothing
    # renders that field today; leaving it as the one unshaped thing in the response is how it
    # becomes a leak the day something does.
    lines = [
        {**entry, "source": _scrub(str(entry.get("source", ""))), "message": _scrub(str(entry.get("message", "")))}
        for entry in found.get("lines", [])
    ]
    with request.app.state.sessions() as session:
        _audit(session, "errors", {"lines": len(lines)})

    block = _stamp(_Block("recent warnings and errors"))
    block.kv("log file", str(found.get("file") or "none found"))
    block.kv("matched", f"{found.get('total_matched', 0)} at WARNING or above")
    block.rule()
    if found.get("error"):
        block.line(f"COULD NOT READ THE LOG: {found['error']}")
    elif not lines:
        block.line("No warnings or errors in the current log file.")
    for entry in lines:
        stamp = (entry.get("ts") or "")[:19].replace("T", " ")
        block.line(f"{stamp} {entry.get('level', '')[:4]:<5}{entry.get('source', '')}")
        block.line(f"    {entry.get('message', '')}")
    if found.get("total_matched", 0) > len(lines):
        block.rule()
        block.line(f"Only the newest {len(lines)} are here. For the rest, attach the log zip from Logs.")
    return {
        "lines": lines,
        "total_matched": found.get("total_matched", 0),
        "log_file": found.get("file"),
        "text": block.render(),
    }


@_diagnostic("/support/runs")
def recent_runs(request: Request) -> dict:
    """The last few runs, and which people failed in each, with the reason."""
    with request.app.state.sessions() as session:
        users = {u.id: u.slug for u in session.query(User).all()}
        out: list[dict] = []
        for run in session.query(Run).order_by(Run.id.desc()).limit(5).all():
            per_user = session.query(RunUser).options(defer(RunUser.trace)).filter(RunUser.run_id == run.id).all()
            failed = [
                {"user": users.get(ru.user_id, str(ru.user_id)), "error": _scrub(ru.error or "")[:200]}
                for ru in per_user
                if ru.status not in ("ok", "skipped", "cold_start")
            ]
            out.append(
                {
                    "id": run.id,
                    "status": run.status,
                    "trigger": run.trigger,
                    "dry_run": bool(run.dry_run),
                    "started_at": iso_utc(run.started_at),
                    "finished_at": iso_utc(run.finished_at),
                    "stats": dict(run.stats or {}),
                    "people": len(per_user),
                    "failed": failed,
                }
            )
        _audit(session, "runs", {"runs": len(out)})

    block = _stamp(_Block("recent runs"))
    block.rule()
    if not out:
        block.line("No runs yet. Nothing has been built for anyone.")
    for run in out:
        when = (run["started_at"] or "")[:16].replace("T", " ")
        block.line(f"#{run['id']} {run['status']} ({run['trigger']}) {when}, {run['people']} people")
        stats = run["stats"]
        if stats:
            block.line(f"    {', '.join(f'{k}={v}' for k, v in list(stats.items())[:6])}")
            # The 6-key truncation above is a readability cap on ordinary counters, but two keys
            # report a privacy FAULT — and both sort late enough to fall outside it. A bundle that
            # silently dropped them is exactly the artifact someone attaches when reporting the leak.
            for key in ("filters_not_enforced", "left_alone_failures", "unreadable_filters"):
                if stats.get(key):
                    block.line(f"    !! {key}={stats[key]}")
        for failure in run["failed"][:5]:
            block.line(f"    FAILED {failure['user']}: {failure['error'] or '(no message)'}")
    return {"runs": out, "text": block.render()}


@_tool.get("/support/report.zip")
def report_zip(request: Request) -> Response:
    """The whole report and every redacted log file, as one zip attachment.

    The text report is capped so it can be pasted into chat (newest 40 warnings, five runs). Log files are
    redacted file by file, by log_reader.build_zip.
    """
    import io
    import zipfile

    from shortlist.server.services import log_reader

    text = bundle(request)
    config_dir = request.app.state.config_dir
    # `require_support_mode` already read these from the same DB for this request; querying again
    # would be a second source of truth for one value, which is the drift this module exists to end.
    literals = _KNOWN.get()

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("shortlist-report.txt", text)
        # Nested rather than merged: `build_zip` owns ALL of the redaction — credentials,
        # addresses and known literals — and the vanished-under-rotation handling. Nothing is
        # rewritten here: a second copy of the shaping would lack the literal pass `_scrub` has
        # and could not match a URL-encoded machine id, so it would drift.
        try:
            with zipfile.ZipFile(io.BytesIO(log_reader.build_zip(config_dir, literals))) as logs:
                for name in logs.namelist():
                    archive.writestr(name, logs.read(name))
        except Exception as e:
            archive.writestr("logs/UNAVAILABLE.txt", f"Logs could not be read: {_fail(e)}")
    content = buffer.getvalue()
    with request.app.state.sessions() as session:
        _audit(session, "report.zip", {})
    return Response(
        content=content,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="shortlist-report.zip"'},
    )


#: Assembled last, on purpose — see the module docstring. `_mode` carries owner auth only; `_tool`
#: carries owner auth AND the support-mode gate.
router = APIRouter(tags=["support"])
router.include_router(_mode)
router.include_router(_tool)
