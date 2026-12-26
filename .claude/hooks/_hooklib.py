"""Shared helpers for the Python Claude Code hooks in this directory (stdlib only, Python 3.9+)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MAX_OUTPUT_LINES = 40
OVERRIDE_LABEL = "ai-review-override"
# `pytest` as a command: a whole word or the end of a path, so `.venv/bin/pytest` counts and `pytest-x.py` does not.
PYTEST_COMMAND = re.compile(r"(^|[\s;&|(/])pytest($|[\s;&|)])")


def read_payload() -> dict:
    """The hook JSON from stdin; an empty dict when it is missing or malformed (hooks fail open)."""
    try:
        payload = json.load(sys.stdin)
    except (ValueError, OSError):
        return {}
    return payload if isinstance(payload, dict) else {}


def repo_root() -> Path:
    """`$CLAUDE_PROJECT_DIR`, else the git toplevel, else the current directory."""
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    if env:
        return Path(env).resolve()
    try:
        top = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10, check=True
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return Path.cwd().resolve()
    return Path(top).resolve()


def relative_to_repo(path: str, repo: Path) -> Path | None:
    """`path` relative to the repo, or None when it lies outside it."""
    try:
        return Path(path).resolve().relative_to(repo)
    except (ValueError, OSError):
        return None


def find_ruff(repo: Path) -> str | None:
    """ruff on PATH, else the repo's virtualenv; None when neither exists."""
    found = shutil.which("ruff")
    if found:
        return found
    venv_ruff = repo / ".venv" / "bin" / "ruff"
    return str(venv_ruff) if venv_ruff.exists() else None


def trim(text: str, limit: int = MAX_OUTPUT_LINES) -> str:
    """The first `limit` lines of `text`, with a note when lines were cut."""
    lines = text.strip().splitlines()
    if len(lines) <= limit:
        return "\n".join(lines)
    return "\n".join([*lines[:limit], f"... ({len(lines) - limit} more lines)"])


def ancestors(pid: int) -> set[int]:
    """`pid` and every process above it (Linux; only `pid` where /proc is absent)."""
    chain = set()
    while pid > 1:
        chain.add(pid)
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return chain


def project_name(folder: Path) -> str | None:
    """The `name` in the nearest pyproject.toml at or above `folder`; None without one."""
    for candidate in (folder, *folder.parents):
        try:
            text = (candidate / "pyproject.toml").read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except (OSError, UnicodeDecodeError):
            return None
        found = re.search(r"""(?m)^name\s*=\s*["']([^"']+)["']""", text)
        return found.group(1) if found else None
    return None


def same_project(folder: Path, repo: Path) -> bool:
    """Whether `folder` is inside `repo`, or in another checkout (worktree, clone) of the same project."""
    if folder == repo or repo in folder.parents:
        return True
    name = project_name(repo)
    return name is not None and project_name(folder) == name


def other_pytest_running(repo: Path) -> int | None:
    """The pid of another pytest controller working on this project anywhere on the machine, else None."""
    try:
        listing = subprocess.run(["pgrep", "-af", "[p]ytest"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    mine = ancestors(os.getpid())
    for row in listing.splitlines():
        pid_text, _, args = row.partition(" ")
        # xdist workers are children of the controller; report the controller only.
        if not pid_text.isdigit() or int(pid_text) in mine or "execnet" in args:
            continue
        # Another session's guard is Python with "pytest" in its argv, and runs no tests.
        if "hooks/pytest_serialize.py" in args:
            continue
        # Only a Python process is a test run. A CLI or shell loop can name pytest in its argv without running it:
        # the Claude CLI on GitHub carries `--allowedTools "Bash(pytest *)"`.
        try:
            if not Path(f"/proc/{pid_text}/comm").read_text().startswith(("python", "pytest")):
                continue
            cwd = Path(f"/proc/{pid_text}/cwd").resolve()
        except OSError:
            continue
        if same_project(cwd, repo):
            return int(pid_text)
    return None
