#!/usr/bin/env python3
"""PreToolUse/Bash: refuse a pytest run while another one of this project is already in flight.

Each run fans out to several xdist workers, so runs from several sessions that overlap multiply them and can
swamp the machine. It denies rather than waits: a hook that blocks holds the whole session, and the agent
retrying a moment later is the cheaper failure.
"""

from __future__ import annotations

import json
import subprocess
import sys

from _hooklib import PYTEST_COMMAND, other_pytest_running, read_payload, repo_root


def main() -> int:
    tool_input = read_payload().get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not PYTEST_COMMAND.search(command):
        return 0
    pid = other_pytest_running(repo_root())
    if pid is None:
        return 0
    try:
        started = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=5
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        started = "unknown"
    reason = (
        f"Another shortlist pytest is already running (pid {pid}, started {started}). "
        "Parallel runs oversubscribe the machine. Wait for it to finish and retry."
    )
    decision = {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}
    print(json.dumps({"hookSpecificOutput": decision}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
