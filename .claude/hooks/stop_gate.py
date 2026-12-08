#!/usr/bin/env python3
"""Stop and SubagentStop: Claude, or a subagent, may not finish while the Python it edited fails ruff or its tests.

Checks only files the transcript shows Claude editing, so a chat-only session costs nothing. A failing
stop is blocked (exit 2, output on stderr) at most MAX_BLOCKS times in a row, then the gate gives up for that turn
so a check Claude cannot fix never traps it. Only one pytest may run on the host at a time, so while another
run is in flight the gate waits for it (up to BUSY_WAIT_S); if it is still running, the stop is blocked and
counts toward the same limit, so a run that never ends can't trap the session either.

.claude/settings.json (and the @claude workflow) sets SHORTLIST_REQUIRE_REVIEWERS=1: a session that edited a
file, ran `git commit` or dispatched the implementer may not finish while the branch's diff from
SHORTLIST_STOP_GATE_BASE needs a reviewer the transcript never dispatched. A chat-only or review-only
session is not gated. The base is origin/dev, so a stale fork origin/dev widens the diff; fetch first.
The skill asks for the reviewers; this makes it a check (#213's builds skipped them twice). Opt out with
.claude/settings.local.json (gitignored), which turns it off: {"env": {"SHORTLIST_REQUIRE_REVIEWERS": "0"}}.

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
from pathlib import Path

from _hooklib import find_ruff, read_payload, relative_to_repo, repo_root, trim

MAX_BLOCKS = 3
EDIT_TOOLS = {"Edit", "Write", "MultiEdit"}
CHANGE_TOOLS = EDIT_TOOLS | {"NotebookEdit"}
GIT_COMMIT = re.compile(r"\bgit\b[^;&|\n]*\scommit\b")
AGENT_TOOLS = {"Agent", "Task"}
PACKAGE = "shortlist"
# Per-file reviewers miss what spans modules: logic written twice, keys two places spell differently. About 400
# lines is where one reviewer reading file by file stops seeing the whole change.
ARCH_MAX_LINES = 400
PYTEST_TIMEOUT_S = 540
BUSY_WAIT_S = 240  # the test run gets what is left of PYTEST_TIMEOUT_S, so both fit the 600s hook timeout


def edited_python_files(transcript_path: str, repo: Path) -> list[Path]:
    """Existing .py files inside the repo that the session's Edit/Write/MultiEdit calls touched."""
    found: dict[Path, None] = {}
    try:
        lines = Path(transcript_path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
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
            if not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") not in EDIT_TOOLS:
                continue
            file_path = (block.get("input") or {}).get("file_path")
            if not isinstance(file_path, str) or not file_path.endswith(".py"):
                continue
            if relative_to_repo(file_path, repo) is not None and Path(file_path).is_file():
                found[Path(file_path).resolve()] = None
    return list(found)


def session_changed_branch(transcript_path: str) -> bool:
    """True when the session edited a file, ran `git commit` or dispatched the implementer.

    A chat-only or review-only session isn't gated.
    """
    try:
        lines = Path(transcript_path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return False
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
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            if block.get("name") in CHANGE_TOOLS:
                return True
            tool_input = block.get("input") or {}
            command = tool_input.get("command")
            if block.get("name") == "Bash" and isinstance(command, str) and GIT_COMMIT.search(command):
                return True
            if block.get("name") in AGENT_TOOLS and tool_input.get("subagent_type") == "implementer":
                return True
    return False


def dispatched_agents(transcript_path: str) -> set[str]:
    """The subagent types the session's Agent (formerly Task) calls dispatched."""
    found: set[str] = set()
    try:
        lines = Path(transcript_path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return found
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
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") in AGENT_TOOLS:
                agent = (block.get("input") or {}).get("subagent_type")
                if isinstance(agent, str):
                    found.add(agent)
    return found


def change_area(path: str) -> str | None:
    """The area of the package a path belongs to (`shortlist/engine/x.py` -> `engine`), else None."""
    parts = path.split("/")
    if parts[0] == PACKAGE and len(parts) > 1:
        area = Path(parts[1]).stem
        return None if area in ("__init__", "__main__") else area
    if path.startswith("web/src/"):
        return "web"
    return None


def reviewers_for(changes: list[tuple[str, int, int]]) -> list[str]:
    """The reviewers deliver-issue requires for `changes`, each (repo-relative path, lines added, lines deleted)."""
    paths = [path for path, _, _ in changes]
    needed = []
    if any(path.endswith(".py") or path.startswith("web/src/") for path in paths):
        needed.append("code-review")
    if any(path.startswith(("shortlist/engine/", "shortlist/server/")) for path in paths):
        needed.append("safety-review")
    if any(path.startswith(("docs/", "web/src/")) or path in ("CHANGELOG.md", "README.md") for path in paths):
        needed.append("docs-review")
    areas = {area for path in paths if (area := change_area(path))}
    # Only code counts toward the size: not docs, lockfiles, the changelog or tests.
    lines = sum(added + deleted for path, added, deleted in changes if path.startswith((f"{PACKAGE}/", "web/src/")))
    if len(areas) > 1 or lines > ARCH_MAX_LINES:
        needed.append("architecture-review")
    return needed


def parse_numstat(listing: str) -> list[tuple[str, int, int]]:
    """(path, added, deleted) for each record of `git diff --numstat -z --no-renames`; a binary file counts as 0.

    `-z` ends each record with NUL and leaves the path unquoted, so a name with non-ASCII characters is read whole.
    """
    changes = []
    for record in listing.split("\0"):
        added, _, rest = record.partition("\t")
        deleted, _, path = rest.partition("\t")
        if not path:
            continue
        changes.append((path, int(added) if added.isdigit() else 0, int(deleted) if deleted.isdigit() else 0))
    return changes


def untracked_changes(repo: Path) -> list[tuple[str, int, int]]:
    """Each untracked, not-ignored file as (path, its line count, 0); 0 lines when it is binary or unreadable.

    `git diff <merge base>` leaves new files out until they are added, so a session that creates a file and
    stops without committing would otherwise go ungated.
    """
    code, listing = run(["git", "ls-files", "--others", "--exclude-standard", "-z"], repo)
    if code != 0:
        return []
    changes = []
    for path in filter(None, listing.split("\0")):
        try:
            data = (repo / path).read_bytes()
        except OSError:
            data = b""
        lines = 0 if b"\0" in data else data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)
        changes.append((path, lines, 0))
    return changes


def required_reviewers(repo: Path, base: str) -> list[str]:
    """The reviewers deliver-issue requires for the branch's diff from `base`; none when git can't say."""
    code, merge_base = run(["git", "merge-base", "HEAD", base], repo)
    if code != 0:
        return []
    code, listing = run(["git", "diff", "--numstat", "-z", "--no-renames", merge_base.strip()], repo)
    if code != 0:
        return []
    return reviewers_for([*parse_numstat(listing), *untracked_changes(repo)])


def missing_reviewers(transcript_path: str, repo: Path) -> list[str]:
    base = os.environ.get("SHORTLIST_STOP_GATE_BASE", "origin/dev")
    dispatched = dispatched_agents(transcript_path)
    return [agent for agent in required_reviewers(repo, base) if agent not in dispatched]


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
        done = subprocess.run(
            command, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return 1, f"timed out after {timeout}s"
    except OSError as error:
        return 1, str(error)
    return done.returncode, done.stdout + done.stderr


def ruff_failures(files: list[Path], repo: Path) -> list[str]:
    ruff = find_ruff(repo)
    if ruff is None:
        return []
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
        os.environ.get("SHORTLIST_REQUIRE_REVIEWERS") == "1" and not is_subagent and session_changed_branch(transcript)
    )
    base = os.environ.get("SHORTLIST_STOP_GATE_BASE", "origin/dev")
    if reviewers_required and (missing := missing_reviewers(transcript, repo)):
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
