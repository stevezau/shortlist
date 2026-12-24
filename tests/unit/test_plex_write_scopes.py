"""`PLEX_WRITE_SCOPES` names only scopes the code really writes, so the "Changes on Plex" filter cannot rot.

A scope renamed at its writer and not here would silently drop that change from the filtered feed, with
every test that seeds the constant's own strings still passing.
"""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path

import pytest

from shortlist.server.services import audit
from shortlist.server.services.audit import PLEX_WRITE_SCOPES, RESTRICTION_RESTORED_SCOPE

SHORTLIST = Path(__file__).resolve().parents[2] / "shortlist"
AUDIT = Path(audit.__file__).resolve()


@cache
def _source_outside_the_constant() -> str:
    """Every `.py` under `shortlist/`, minus the lines that define `PLEX_WRITE_SCOPES` itself."""
    texts = []
    for path in sorted(SHORTLIST.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if path.resolve() == AUDIT:
            node = next(
                n
                for n in ast.parse(text).body
                if isinstance(n, ast.AnnAssign | ast.Assign)
                and "PLEX_WRITE_SCOPES" in {t.id for t in ast.walk(n) if isinstance(t, ast.Name)}
            )
            lines = text.splitlines()
            text = "\n".join(lines[: node.lineno - 1] + lines[node.end_lineno :])
        texts.append(text)
    return "\n".join(texts)


class TestPlexWriteScopes:
    @pytest.mark.parametrize("scope", sorted(PLEX_WRITE_SCOPES))
    def test_every_scope_is_written_somewhere_in_shortlist(self, scope: str):
        source = _source_outside_the_constant()

        assert f'"{scope}"' in source or f"'{scope}'" in source, f"nothing in shortlist/ writes {scope!r}"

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
        "assistant.applied",
        "assistant.approved",
        "assistant.grant.removed",
        "assistant.grant.revoked",
        "assistant.prepared",
        "assistant.requests.send",
        "assistant.run_cancelled",
        "backup.restore_cancelled",
        "backup.restore_requested",
        "collection.ai_instructions",
        "collection.ai_pause",
        "collection.up_next",
        "job.attempt_failed",
        "job.failed",
        "report.clear_deleted_rows",
        "requests.claim_release",
        "requests.clear",
        "requests.delete",
        "requests.incomplete_config",
        "requests.landed",
        "requests.none_qualified",
        "requests.rate_limited",
        "requests.reject",
        "requests.request_again",
        "requests.restore",
        "requests.send",
        "row.exclusions_skipped",
        "run",
        "schedule.missed",
        "settings.change",
        "sso.connect",
        "sso.disconnect",
        "sso.settings",
        "support.disable",
        "support.enable",
        "support.read",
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
_WRITERS = {"add_audit": 1, "write_audit": 1, "_add_event": 1, "_audit": 1}
#: Callers that only pass a scope on to one of the writers, by keyword.
_SCOPE_CARRIERS = {"Event", "run_reconcile", "run_poster_reset", "run_row_rename_from_plex", "reconcile_step"}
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
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                scopes.add(value.value)
            elif isinstance(value, ast.Name) and value.id in constants:
                scopes.add(constants[value.id])
    return scopes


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
