"""`PLEX_WRITE_SCOPES` names only scopes the code really writes, so the "Changes on Plex" filter cannot rot.

A scope renamed at its writer and not here would silently drop that change from the filtered feed, with
every test that seeds the constant's own strings still passing.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from shortlist.server.services.audit import PLEX_WRITE_SCOPES, RESTRICTION_RESTORED_SCOPE

SHORTLIST = Path(__file__).resolve().parents[4] / "shortlist"


class TestPlexWriteScopes:
    def test_the_restored_restriction_scope_is_a_plex_write(self):
        assert RESTRICTION_RESTORED_SCOPE in PLEX_WRITE_SCOPES

    def test_unpausing_a_person_is_a_plex_write(self):
        """`promote_user_rows` puts the person's rows back on Home — as much a visibility change as the
        pause that hid them."""
        assert "user.unpause.restore" in PLEX_WRITE_SCOPES


#: Audit scopes that record nothing written to Plex or plex.tv: settings, sign-in, the request inbox
#: (which files with Radarr, Sonarr or Overseerr), background bookkeeping and support reads.
NOT_PLEX_WRITES = frozenset(
    (
        "api_token.create",
        "api_token.revoke",
        # Where AI assistants reach this server.
        "assistant.address",
        "assistant.applied",
        "assistant.approved",
        "assistant.grant.removed",
        "assistant.grant.revoked",
        "assistant.prepared",
        "assistant.requests.send",
        "assistant.run_cancelled",
        "backup.restore_cancelled",
        "backup.restore_requested",
        "agent.list",
        "collection.agent_changes",
        "collection.ai_instructions",
        "collection.ai_pause",
        "collection.up_next",
        # A message to a person; nothing on Plex or plex.tv changes.
        "email.connect",
        "email.disconnect",
        "email.image",
        "email.requests",
        "email.send",
        "email.stopped",
        "email.test",
        "job.attempt_failed",
        "job.failed",
        # Saved here; its run writes the row, and its removal is the ordinary row delete.
        "movie_night.create",
        "movie_night.ends",
        # One refresh's outcome; what it wrote is in that run's `run.user` and `run.shared` entries.
        "row.refresh",
        "report.clear_deleted_rows",
        "requests.claim_release",
        "requests.clear",
        "requests.delete",
        "requests.failed",
        "requests.incomplete_config",
        "requests.landed",
        "requests.none_qualified",
        "requests.rate_limited",
        "requests.ratings_unavailable",
        "requests.reject",
        "requests.request_again",
        "requests.restore",
        "requests.send",
        "row.exclusions_skipped",
        "run",
        "run.converge_incomplete",
        "runs.cleared",
        "schedule.failed",
        "schedule.missed",
        "settings.change",
        "sso.connect",
        "sso.disconnect",
        "sso.settings",
        "support.disable",
        "support.enable",
        "support.read",
        # The owner's answer; a row edit it saves is audited by the edit itself.
        "suggestion.accepted",
        "suggestion.declined",
        # Writes only our database; the next run builds the rows on the new server.
        "system.server_replaced",
        "theme.build",
        "theme.rotate",
        "theme.topped_up",
        "user.departed",
        "user.departed.refused",
        "user.group_code",
        "user.removed",
        "users.update",
    )
)

#: The position of the scope argument in each helper that writes an audit event.
_WRITERS = {
    "add_audit": 1,
    "write_audit": 1,
    "add_event": 1,
    "_WriteAudit": 1,
    "_audit": 1,
    "audit": 1,
    "_audited_writes": 1,
    "on_record": 1,
}
#: Callers that only pass a scope on to one of the writers, by keyword.
_SCOPE_CARRIERS = {
    "Event",
    "run_reconcile",
    "run_poster_reset",
    "run_row_rename_from_plex",
    "reconcile_step",
    "row_rename_step",
}
#: `PlannedWork` kinds whose scope becomes an audit scope; the other kinds carry a sentence for the log.
_AUDITED_KINDS = {"RECONCILE", "RENAME", "POSTER_RESET"}


def _constants() -> dict[str, str]:
    """Every module-level `NAME = "text"` under `shortlist/`, to resolve a scope passed by name."""
    found = {}
    for path in SHORTLIST.rglob("*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                found.update({t.id: node.value.value for t in node.targets if isinstance(t, ast.Name)})
    return found


def _written_scopes() -> set[str]:
    """Every scope spelled out at an audit write. One built at run time (`work.scope`) is caught where
    its literal is first given."""
    constants = _constants()
    scopes: set[str] = set()
    for path in SHORTLIST.rglob("*.py"):
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(call, ast.Call):
                continue
            name = getattr(call.func, "id", None) or getattr(call.func, "attr", "")
            if name == "_audit" and path.name == "support.py":
                continue  # its second argument names the support tool; the scope is always `support.read`
            keywords = {k.arg: k.value for k in call.keywords}
            value = keywords.get("scope")
            if name in _WRITERS and value is None and len(call.args) > _WRITERS[name]:
                value = call.args[_WRITERS[name]]
            elif name == "PlannedWork":
                if getattr(keywords.get("kind"), "id", "") not in _AUDITED_KINDS:
                    continue
            elif name not in _WRITERS and name not in _SCOPE_CARRIERS:
                continue
            # `"x.unplaced" if unplaced else "x.order"` writes either.
            for spelled in (value.body, value.orelse) if isinstance(value, ast.IfExp) else (value,):
                if isinstance(spelled, ast.Constant) and isinstance(spelled.value, str):
                    scopes.add(spelled.value)
                elif isinstance(spelled, ast.Name) and spelled.id in constants:
                    scopes.add(constants[spelled.id])
    return scopes


class TestEveryListedScopeIsStillWritten:
    def test_no_listed_scope_has_lost_its_writer(self):
        """Read off the writers, not searched for as text: a reader spelling the same scope (the bell reads
        `run.hub_order` and `shelf.order`) would otherwise hide a renamed writer."""
        assert PLEX_WRITE_SCOPES - _written_scopes() == set()


class TestEveryWrittenScopeIsClassified:
    def test_every_scope_written_is_either_a_plex_write_or_named_as_not_one(self):
        """The other direction: a new writer left out of both lists is missing from "Changes on Plex"
        without anything else failing."""
        unclassified = _written_scopes() - PLEX_WRITE_SCOPES - NOT_PLEX_WRITES

        assert unclassified == set()

    def test_no_scope_is_in_both_lists(self):
        assert PLEX_WRITE_SCOPES.isdisjoint(NOT_PLEX_WRITES)

    @pytest.mark.parametrize(
        "scope",
        ["rows.visibility", "watching_account.transfer", "watching_account.undo", "user.row_override.mute"],
    )
    def test_schedule_history_copy_and_mute_writes_are_listed(self, scope: str):
        assert scope in PLEX_WRITE_SCOPES
