#!/usr/bin/env python3
"""Stop and SubagentStop: Claude, or a subagent, may not finish while the Python it edited fails ruff.

Checks only files the transcript shows Claude editing, so a chat-only session costs nothing. It runs no tests. A
failing stop is blocked (exit 2, output on stderr) at most MAX_BLOCKS times in a row, then the gate gives up for
that turn so a check Claude cannot fix never traps it.

Reviewers are not checked here: CI's required ai-review runs the ones a diff needs (rules in review_paths.py).

Opt out with SHORTLIST_STOP_GATE=0.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

from _hooklib import find_ruff, read_payload, relative_to_repo, repo_root, trim

MAX_BLOCKS = 3
EDIT_TOOLS = {"Edit", "Write", "MultiEdit"}


def tool_uses(transcript_path: str) -> Iterator[tuple[str, dict]]:
    """Every (tool name, input) the session's transcript shows, in order; nothing when it can't be read."""
    try:
        lines = Path(transcript_path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        message = entry.get("message") if isinstance(entry, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use" and isinstance(block.get("name"), str):
                tool_input = block.get("input")
                yield block["name"], tool_input if isinstance(tool_input, dict) else {}


def edited_python_files(transcript_path: str, repo: Path) -> list[Path]:
    """Existing .py files inside the repo that the session's Edit/Write/MultiEdit calls touched."""
    found: dict[Path, None] = {}
    for name, tool_input in tool_uses(transcript_path):
        file_path = tool_input.get("file_path")
        if name not in EDIT_TOOLS or not isinstance(file_path, str) or not file_path.endswith(".py"):
            continue
        if relative_to_repo(file_path, repo) is not None and Path(file_path).is_file():
            found[Path(file_path).resolve()] = None
    return list(found)


def run(command: list[str], repo: Path, timeout: int = 25) -> tuple[int, str]:
    try:
        done = subprocess.run(command, cwd=repo, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, f"timed out after {timeout}s"
    except OSError as error:
        return 1, str(error)
    return done.returncode, done.stdout + done.stderr


def ruff_failures(files: list[Path], repo: Path) -> list[str]:
    ruff = find_ruff(repo)
    if ruff is None or not files:
        return []  # ruff with no paths checks the whole repo
    names = [str(f) for f in files]
    failures = []
    for label, command in (
        ("ruff check", [ruff, "check", *names]),
        ("ruff format --check", [ruff, "format", "--check", *names]),
    ):
        code, output = run(command, repo)
        if code != 0:
            failures.append(f"{label} failed:\n{trim(output)}")
    return failures


def counter_path(session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id or "unknown")
    return Path(tempfile.gettempdir()) / f"shortlist-stop-gate-{safe}.count"


def read_count(path: Path) -> int:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return 0


def main() -> int:
    if os.environ.get("SHORTLIST_STOP_GATE") == "0":
        return 0
    payload = read_payload()
    repo = repo_root()
    # A subagent (the implementer, say) keeps its own transcript; its stop is gated on its own edits.
    is_subagent = payload.get("hook_event_name") == "SubagentStop"
    transcript = payload.get("agent_transcript_path" if is_subagent else "transcript_path") or ""
    files = edited_python_files(transcript, repo)
    if not files:
        return 0

    key = str(payload.get("session_id") or "")
    if is_subagent:
        key += "-" + str(payload.get("agent_id") or "agent")
    counter = counter_path(key)
    failures = ruff_failures(files, repo)

    if not failures:
        counter.unlink(missing_ok=True)
        return 0

    blocks = read_count(counter) + 1
    counter.write_text(str(blocks))
    if blocks > MAX_BLOCKS:
        counter.unlink(missing_ok=True)  # the next turn starts with a fresh allowance
        print(
            f"Stop gate gave up after {MAX_BLOCKS} blocks; checks still failing:\n" + "\n\n".join(failures),
            file=sys.stderr,
        )
        return 0
    print("\n\n".join(failures), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
