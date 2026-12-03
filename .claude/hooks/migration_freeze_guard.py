#!/usr/bin/env python3
"""PreToolUse (Edit|Write|MultiEdit): refuse to change a frozen Alembic migration's executable content.

A migration that already ran on real databases is never replayed there, so editing it changes fresh
installs only. The fingerprint comes from scripts/check_migration_freeze.py, so docstring, comment and
format edits pass. Anything this hook cannot work out is allowed: CI's freeze check is the backstop.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from _hooklib import read_payload, relative_to_repo, repo_root

VERSIONS = Path("shortlist/server/db/alembic/versions")


def load_freeze_script(repo: Path):
    script = repo / "scripts" / "check_migration_freeze.py"
    if not script.exists():
        return None
    spec = importlib.util.spec_from_file_location("check_migration_freeze", script)
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_migration_freeze"] = module
    spec.loader.exec_module(module)
    return module


def apply_edit(content: str, edit: dict) -> str | None:
    """`content` after one Edit, or None when old_string is missing or ambiguous (the tool will fail)."""
    old, new = edit.get("old_string"), edit.get("new_string")
    if not isinstance(old, str) or not isinstance(new, str) or old not in content:
        return None
    if edit.get("replace_all"):
        return content.replace(old, new)
    if content.count(old) > 1:
        return None
    return content.replace(old, new, 1)


def proposed_content(tool_name: str, tool_input: dict, current: str) -> str | None:
    if tool_name == "Write":
        content = tool_input.get("content")
        return content if isinstance(content, str) else None
    if tool_name == "Edit":
        return apply_edit(current, tool_input)
    if tool_name == "MultiEdit":
        content: str | None = current
        for edit in tool_input.get("edits") or []:
            content = apply_edit(content, edit)
            if content is None:
                return None
        return content
    return None


def deny(revision: str, name: str) -> None:
    reason = (
        f"{name}: migration {revision} is frozen and this edit changes its executable content. "
        f"It has already run on real databases, which never replay it, so the edit would change fresh "
        f"installs only. Write a new migration that brings existing databases forward instead. If the "
        f"change is truly needed, stop and tell the owner why: they make the edit themselves and then run "
        f"python scripts/check_migration_freeze.py --amend {revision} "
        f'--reason "why every database already stamped {revision} is fine without this"'
    )
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }
        )
    )


def main() -> int:
    payload = read_payload()
    tool_input = payload.get("tool_input") or {}
    file_path = tool_input.get("file_path")
    if not isinstance(file_path, str) or not file_path.endswith(".py"):
        return 0
    repo = repo_root()
    relative = relative_to_repo(file_path, repo)
    if relative is None or relative.parent != VERSIONS:
        return 0
    target = repo / relative
    if not target.exists():
        return 0

    try:
        freeze = load_freeze_script(repo)
        if freeze is None:
            return 0
        current = target.read_text(encoding="utf-8")
        proposed = proposed_content(payload.get("tool_name", ""), tool_input, current)
        if proposed is None:
            return 0
        revision = freeze.revision_of(current, target.stem[:4])
        if revision not in freeze.read_manifest():
            return 0
        changed = freeze.fingerprint(current) != freeze.fingerprint(proposed)
    except (SyntaxError, SystemExit, OSError, UnicodeDecodeError):
        return 0
    if changed:
        deny(revision, target.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
