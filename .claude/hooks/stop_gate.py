#!/usr/bin/env python3
"""Stop and SubagentStop: Claude, or a subagent, may not finish while the Python it edited fails ruff or its tests.

Checks only files the transcript shows Claude editing, so a chat-only session costs nothing. A failing
stop is blocked (exit 2, output on stderr) at most MAX_BLOCKS times in a row, then the gate gives up for that turn
so a check Claude cannot fix never traps it. Only one pytest may run on the host at a time, so while another
run is in flight the gate waits for it (up to BUSY_WAIT_S); if it is still running, the stop is blocked and
counts toward the same limit, so a run that never ends can't trap the session either.

.claude/settings.json (and the @claude workflow) sets SHORTLIST_REQUIRE_REVIEWERS=1: a session that edited a
file in this checkout, ran `git commit` or dispatched the implementer may not finish while the branch's diff from
SHORTLIST_STOP_GATE_BASE (origin/dev) needs a reviewer the transcript never dispatched. A chat-only or
review-only session is not gated. The rules for which reviewer a diff needs are in review_paths.py, shared with
CI's ai-review. A stale origin/dev widens the diff; fetch first. The settings env overrides the shell, so opt out
with .claude/settings.local.json (gitignored): {"env": {"SHORTLIST_REQUIRE_REVIEWERS": "0"}}.

Opt out with SHORTLIST_STOP_GATE=0. SHORTLIST_STOP_GATE_PYTEST_ARGS adds pytest arguments and
SHORTLIST_STOP_GATE_BUSY_WAIT_S overrides the wait (tests use both).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

from _hooklib import find_ruff, read_payload, relative_to_repo, repo_root, trim
from review_paths import diff_stats, reviewers_for

MAX_BLOCKS = 3
EDIT_TOOLS = {"Edit", "Write", "MultiEdit"}
CHANGE_TOOLS = EDIT_TOOLS | {"NotebookEdit"}
GIT_COMMIT = re.compile(r"\bgit\b[^;&|\n]*\scommit\b")
AGENT_TOOLS = {"Agent", "Task"}
PYTEST_TIMEOUT_S = 540
BUSY_WAIT_S = 240  # the test run gets what is left of PYTEST_TIMEOUT_S, so both fit the 600s hook timeout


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


def dispatched_agents(transcript_path: str) -> set[str]:
    """The subagent types the session's Agent (formerly Task) calls dispatched."""
    agents = (tool_input.get("subagent_type") for name, tool_input in tool_uses(transcript_path) if name in AGENT_TOOLS)
    return {agent for agent in agents if isinstance(agent, str)}


def other_worktrees(repo: Path) -> list[Path]:
    """The repo's other git worktrees, resolved; empty when git can't list them."""
    code, listing = run(["git", "-C", str(repo), "worktree", "list", "--porcelain"], repo, 5)
    if code != 0:
        return []  # no list means every edit and commit counts, the safe side
    paths = (
        Path(line.removeprefix("worktree ")).resolve() for line in listing.splitlines() if line.startswith("worktree ")
    )
    # A worktree that contains the repo (the main one, when the repo is nested in it) is never 'other'.
    return [path for path in paths if not repo.is_relative_to(path)]


def edits_this_checkout(file_path: str, repo: Path, others: list[Path]) -> bool:
    """True when the file is inside the repo and not inside one of its other worktrees (which may be nested in it)."""
    if relative_to_repo(file_path, repo) is None:
        return False
    return not any(relative_to_repo(file_path, other) is not None for other in others)


def names_a_path(text: str, paths: list[Path]) -> bool:
    return any(re.search(re.escape(str(path)) + r"(?![\w-]|\.\w)", text) for path in paths)


def session_changed_branch(transcript_path: str, repo: Path) -> bool:
    """True when the session edited a file, ran `git commit` or dispatched the implementer in this checkout.

    Work in another worktree of the repo doesn't count: an edit inside one, a `git commit` whose command names
    one, or an implementer dispatch whose prompt names one belongs to that worktree's branch. An edit outside the
    repo doesn't count either. A chat-only or review-only session isn't gated.
    """
    others = other_worktrees(repo)
    for name, tool_input in tool_uses(transcript_path):
        if name in CHANGE_TOOLS:
            file_path = tool_input.get("file_path") or tool_input.get("notebook_path")
            if isinstance(file_path, str) and edits_this_checkout(file_path, repo, others):
                return True
            continue
        command = tool_input.get("command")
        is_commit = name == "Bash" and isinstance(command, str) and GIT_COMMIT.search(command)
        if is_commit and not names_a_path(command, others):
            return True
        is_implementer = name in AGENT_TOOLS and tool_input.get("subagent_type") == "implementer"
        if is_implementer and not names_a_path(str(tool_input.get("prompt") or ""), others):
            return True
    return False


def missing_reviewers(transcript_path: str, repo: Path, base: str) -> list[str] | None:
    """The reviewers the diff from `base` needs that the session never dispatched; None when git can't diff."""
    stats = diff_stats(repo, base)
    if stats is None:
        return None
    dispatched = dispatched_agents(transcript_path)
    return [agent for agent in reviewers_for(stats) if agent not in dispatched]


def is_test_file(relative: Path) -> bool:
    return relative.parts[:1] == ("tests",) and (
        relative.name.startswith("test_") or relative.name.endswith("_test.py")
    )


def tests_for(files: list[Path], repo: Path) -> list[Path]:
    """Edited test files, plus the unit tests named after each edited shortlist module."""
    tests: dict[Path, None] = {}
    for file in files:
        relative = file.relative_to(repo)
        if is_test_file(relative):
            tests[file] = None
        elif relative.parts[:1] == ("shortlist",):
            unit = repo / "tests" / "unit"
            for candidate in [unit / f"test_{file.stem}.py", *sorted(unit.glob(f"test_{file.stem}_*.py"))]:
                if candidate.is_file():
                    tests[candidate.resolve()] = None
    return list(tests)


def ancestors(pid: int) -> set[int]:
    chain = set()
    while pid > 1:
        chain.add(pid)
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            pid = int(stat.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return chain


def other_pytest_running(repo: Path) -> int | None:
    """The pid of a pytest controller running inside the repo, else None (same idea as pytest-serialize.sh)."""
    try:
        listing = subprocess.run(["pgrep", "-af", "[p]ytest"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    mine = ancestors(os.getpid())
    for row in listing.splitlines():
        pid_text, _, args = row.partition(" ")
        if not pid_text.isdigit() or int(pid_text) in mine or "execnet" in args:
            continue
        # Only a Python process is a test run; a CLI or shell loop can name pytest in its argv without running it.
        try:
            if not Path(f"/proc/{pid_text}/comm").read_text().startswith(("python", "pytest")):
                continue
        except OSError:
            continue
        try:
            cwd = Path(f"/proc/{pid_text}/cwd").resolve()
        except OSError:
            continue
        if cwd == repo or repo in cwd.parents:
            return int(pid_text)
    return None


def wait_for_other_pytest(repo: Path, seconds: float) -> int | None:
    """Wait up to `seconds` for another pytest in the repo to finish; the pid still running, else None."""
    deadline = time.monotonic() + seconds
    while (busy := other_pytest_running(repo)) is not None and time.monotonic() < deadline:
        time.sleep(2)
    return busy


def run(command: list[str], repo: Path, timeout: int = 120) -> tuple[int, str]:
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


def pytest_command(repo: Path, tests: list[Path]) -> list[str]:
    venv_python = repo / ".venv" / "bin" / "python"
    python = str(venv_python) if venv_python.exists() else sys.executable
    extra = shlex.split(os.environ.get("SHORTLIST_STOP_GATE_PYTEST_ARGS", ""))
    # --no-cov: pyproject measures coverage on every run and fails one under 80%, which a scoped run never
    # reaches, so every stop was blocked with all of its tests passing.
    command = [python, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "--no-cov", "-m", "not e2e"]
    return [*command, *extra, *map(str, tests)]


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
    failures = []
    reviewers_required = (
        os.environ.get("SHORTLIST_REQUIRE_REVIEWERS") == "1"
        and not is_subagent
        and session_changed_branch(transcript, repo)
    )
    if reviewers_required:
        base = os.environ.get("SHORTLIST_STOP_GATE_BASE", "origin/dev")
        missing = missing_reviewers(transcript, repo, base)
        if missing is None:
            failures.append(
                f"Can't diff against {base}, so the reviewers this branch needs are unknown: run `git fetch origin` "
                "(or set SHORTLIST_STOP_GATE_BASE to a branch that exists), then stop again."
            )
        elif missing:
            failures.append(
                f"Reviewers not run: {', '.join(missing)}. This branch's changes need them (deliver-issue, stage 6): "
                f"dispatch them in parallel on this branch's diff from {base}, act on their findings, then stop."
            )
    if not files and not failures:
        return 0

    key = str(payload.get("session_id") or "")
    if is_subagent:
        key += "-" + str(payload.get("agent_id") or "agent")
    counter = counter_path(key)
    failures += ruff_failures(files, repo)
    tests = tests_for(files, repo)
    if tests:
        wait_s = float(os.environ.get("SHORTLIST_STOP_GATE_BUSY_WAIT_S", BUSY_WAIT_S))
        started = time.monotonic()
        busy = wait_for_other_pytest(repo, wait_s)
        if busy is not None:
            failures.append(
                f"Another pytest is running in this repo (pid {busy}); only one may run at a time, so the "
                "edited files' tests did not run. Stop again once it has finished."
            )
        else:
            # The hook has 600s in all; whatever the wait used comes off the test run.
            budget = max(60, int(PYTEST_TIMEOUT_S - (time.monotonic() - started)))
            code, output = run(pytest_command(repo, tests), repo, budget)
            if code not in (0, 5):  # 5: every test deselected, nothing failed
                failures.append(f"pytest failed:\n{trim(output)}")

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
