"""One way to write an audit Event (plex-safety rule 10).

Every write to Plex or plex.tv — real or dry-run — leaves a structured `events` row carrying its
diff, so "what changed on whose share at 03:31" is answerable from the UI. That was previously
hand-rolled in five places, which is why some writers stamped a `"at"` field into the message and
others didn't: the same question was answered from a different field depending on who wrote the row.

There is no timestamp in the message. `Event.ts` is the column the API sorts and filters on, and a
second copy inside the JSON could only ever drift from it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from loguru import logger
from sqlalchemy import ColumnElement, and_, func
from sqlalchemy.orm import Session

from shortlist.server.db.models import Event

# The SAME three words the notification severities use, because both reach the UI and a reader
# cannot tell which vocabulary a given string came from. A writer saying "warn" while every
# reader matches "warning" would make a level filter silently drop the warnings it was asked for.
Level = Literal["info", "warning", "error"]
LEVELS: frozenset[str] = frozenset(("info", "warning", "error"))


# How much of a User-Agent to keep. Enough to tell a desktop browser from a phone, and no more —
# these rows are immutable and the support bundle exports them, so a full UA string is a long, noisy,
# fingerprintable value in an artifact people paste into public issues.
_MAX_CLIENT_CHARS = 80


def actor_of(auth: dict | None, request) -> dict:
    """Who made this change, in a form safe to store forever in an immutable audit row.

    `settings.change` recorded WHAT changed and WHEN but never WHO, so a value that moved without
    anyone owning up to it was simply unanswerable — observed on a live server (2026-08-26): a
    request threshold changed by 0.2 between two runs and no record could say what did it. Rule 10
    exists so "what changed on whose share at 03:31" is always answerable; this is the same principle
    one level up, for the settings that decide what the runs then do.

    Deliberately NOT the client IP. It would narrow "which device" further, but these rows are
    exported by the support bundle, and a LAN address is exactly the environment-specific detail this
    project keeps out of anything shareable. `via` plus a short UA answers the real question — an API
    token versus a browser, and which kind of browser.

    Args:
        auth: What ``require_owner`` returned — the browser session, or ``{"via": "api_token", ...}``.
        request: For the User-Agent header only.

    Never raises: an audit row that cannot be written is worse than one missing a field, and this is
    called on the write path of every settings change.
    """
    try:
        session = auth if isinstance(auth, dict) else {}
        ua = str(request.headers.get("user-agent") or "").strip()
        actor: dict[str, object] = {"via": session.get("via", "browser")}
        if session.get("account_id") is not None:
            actor["account_id"] = session["account_id"]
        if ua:
            actor["client"] = ua[:_MAX_CLIENT_CHARS]
        return actor
    except Exception as e:  # an audit field must never break the write it describes
        # Say so. A feature built because "there was no record" must not fail by leaving no record of
        # why. Type only, never the message — rule 9.
        logger.warning("could not identify the actor for an audit row ({})", type(e).__name__)
        return {"via": "unknown"}


#: One event per account whose OWN Plex restriction a privacy pass switched back on (#116). Written by the
#: run persister and by every job that runs the privacy pass without persisting a run; read by the bell.
RESTRICTION_RESTORED_SCOPE = "privacy.restriction_restored"

UNINSTALL_SCOPES = ("uninstall.user", "system.uninstall")

#: Every audit scope that records a write to Plex or plex.tv — what `GET /api/events/log?plex_writes=true`
#: returns for the Activity page's "Changes on Plex". Literals rather than imports from their writers:
#: most are inline strings at the write site, and `tests/unit/server/services/test_plex_write_scopes.py` fails if any
#: of these stops being written anywhere in `shortlist/`.
#:
#: The `collection.*`, `settings.rename`, `settings.language` and `user.nickname` entries are the scopes callers
#: pass into `collection_reconcile`'s three audited writes and the `row.reconcile` job: poster reset
#: (`collection.poster`), row removal (`build`/`audience`/`disable`/`libraries`/`delete`/`cleanup`) and
#: rename (`collection.rename`, `settings.rename`, `settings.language`, `user.nickname`). `collection.poster` is
#: ALSO written when a row's poster setting changes without touching Plex; its message has `mode`, not
#: `poster_reset`.
PLEX_WRITE_SCOPES: frozenset[str] = frozenset(
    (
        "run.user",
        "run.shared",
        "run.sweep",
        "run.orphan_delete",
        "run.privacy_sync",
        "run.group_labels",
        "run.privacy_check",
        "run.demote",
        "run.hub_order",
        "run.hub_unplaced",
        "run.requests",
        # Rows a restart left hidden, put on Home by the `run.promote` job.
        "run.promote_after_restart",
        "collection.poster",
        "collection.build",
        "collection.audience",
        "collection.disable",
        "collection.libraries",
        "collection.delete",
        "collection.cleanup",
        "collection.rename",
        "settings.rename",
        "settings.language",
        "user.nickname",
        "user.disable.cleanup",
        "user.pause.hide",
        "user.unpause.restore",
        # Muting a row for one person deletes their collections of it.
        "user.row_override.mute",
        # A day or season schedule putting a row on Home or taking it off.
        "rows.visibility",
        # Watch history copied to another Plex account, and that copy undone.
        "watching_account.transfer",
        "watching_account.undo",
        # Trailer stand-ins: the row turned on and off, files written and deleted, their items dated and labelled, their
        # folder added to a library, and the marks of one taken off when another file of the title is in its item.
        "trailers.turn_on",
        "trailers.turn_off",
        "trailers.add",
        "trailers.remove",
        "trailers.reword",
        "trailers.folder",
        "trailers.release",
        # A played stand-in marked unwatched again for the person who played it.
        "trailers.unwatch",
        # A film Overseerr took a stand-in clip for, set back to not available there; the clip is why.
        "trailers.overseerr",
        # Shelf placement a job does outside a run (jobs.py, `_audit_hub_orderings`).
        "shelf.order",
        "shelf.unplaced",
        *UNINSTALL_SCOPES,
        RESTRICTION_RESTORED_SCOPE,
    )
)


def plex_write_filters() -> tuple[ColumnElement[bool], ...]:
    """The events "Changes on Plex" lists. An uninstall preview is recorded (rule 10) but left out: the
    Uninstall page asks for one every time it opens."""
    # `IS true`, so a message with no `dry_run` stays listed rather than comparing as NULL.
    preview = and_(Event.scope.in_(UNINSTALL_SCOPES), Event.message["dry_run"].as_boolean().is_(True))
    return (Event.scope.in_(PLEX_WRITE_SCOPES), ~preview)


#: Error events another alert already reports: the failed-job alert covers these, and drops a repaired one.
_ERRORS_ALERTED_ELSEWHERE = ("job.failed",)


def service_error_filters(session: Session, *, include_cleared: bool = False) -> tuple[ColumnElement[bool], ...]:
    """The errors recorded outside a run that no other alert covers, and that the owner hasn't cleared.

    The one definition behind the bell's error count and the Activity page's Errors tab (`errors=true` on the
    event log), so the alert and the list it links to cannot disagree. A run's errors are on the Runs page.
    `include_cleared` is the tab's "Show cleared errors"; the bell never passes it.
    """
    # Imported here, as below: `db.models` reaches this module (through `assistant_auth`) and `settings_store`
    # imports `db.models`.
    from shortlist.server.settings_store import ERRORS_CLEARED_KEY, SettingsStore

    mark = 0 if include_cleared else int(SettingsStore(session).get(ERRORS_CLEARED_KEY) or 0)
    return (
        Event.id > mark,
        Event.level == "error",
        ~Event.scope.startswith("run"),
        Event.scope.not_in(_ERRORS_ALERTED_ELSEWHERE),
    )


def clear_errors_through(session: Session, through_id: int) -> int:
    """Move the errors-cleared mark up to `through_id`, commit it and return where it now stands.

    The mark only moves up, and never past the newest event. Needs a session with no transaction begun.
    """
    from shortlist.server.settings_store import ERRORS_CLEARED_KEY, SettingsStore

    # Read and write under one write lock, or two clears could leave the lower mark.
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    store = SettingsStore(session)
    current = int(store.get(ERRORS_CLEARED_KEY) or 0)
    newest = session.query(func.max(Event.id)).scalar() or 0
    cleared = max(current, min(through_id, newest))
    if cleared != current:
        store.set(ERRORS_CLEARED_KEY, cleared)
    return cleared


def reset_cleared_mark(session: Session) -> None:
    """Forget the errors-cleared mark, in the caller's transaction."""
    from shortlist.server.settings_store import ERRORS_CLEARED_KEY, SettingsStore

    SettingsStore(session).set_in_transaction(ERRORS_CLEARED_KEY, 0)


def audit_restored_restrictions(state, report) -> None:
    """Record each account a run-less privacy pass repaired, so the bell hears about it (#116)."""
    for account_id, username in report.restrictions_restored.items():
        write_audit(state, RESTRICTION_RESTORED_SCOPE, "info", account_id=account_id, username=username)


def add_audit(
    session: Session, scope: str, level: Level, *, ts: datetime | None = None, actor: dict | None = None, **message
) -> Event:
    """Add one audit Event to an OPEN session — the caller owns the commit.

    Use this from code that is already inside a transaction it wants the event to share. ``ts`` is for an
    event that must carry the same instant as the change it records; left out, it is stamped on insert.
    ``actor`` is what `actor_of` says about the person who did it; left out where no person did.
    """
    if level not in LEVELS:
        raise ValueError(f"audit level must be one of {sorted(LEVELS)}, got {level!r}")
    if actor is not None:
        message["actor"] = actor
    event = Event(ts=ts, scope=scope, level=level, message=message)
    session.add(event)
    return event


def write_audit(state, scope: str, level: Level, **message) -> None:
    """Write one audit Event in its own session and commit it.

    Use this from code with no transaction of its own (job handlers, the on-demand reconciles): the
    audit is the record that the write was ATTEMPTED, so it must not be lost with whatever the caller
    does next.
    """
    with state.sessions() as session:
        add_audit(session, scope, level, **message)
        session.commit()
