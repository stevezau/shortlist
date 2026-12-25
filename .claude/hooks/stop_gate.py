#!/usr/bin/env python3
"""Stop and SubagentStop: Claude, or a subagent, may not finish while the Python it edited fails ruff or its tests.

Checks only files the transcript shows Claude editing, so a chat-only session costs nothing. A failing
stop is blocked (exit 2, output on stderr) at most MAX_BLOCKS times in a row, then the gate gives up for that turn
so a check Claude cannot fix never traps it. Only one pytest may run on the host at a time, so while another
run is in flight the gate waits for it (up to BUSY_WAIT_S); if it is still running, the stop is blocked and
counts toward the same limit, so a run that never ends can't trap the session either. What it could not test (no
matching test file, no pytest to run one) is reported as a system message.

Reviewers are not checked here: CI's required ai-review runs the ones a diff needs (rules in review_paths.py).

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

from _hooklib import find_ruff, other_pytest_running, read_payload, relative_to_repo, repo_root, trim

MAX_BLOCKS = 3
EDIT_TOOLS = {"Edit", "Write", "MultiEdit"}
PYTEST_TIMEOUT_S = 540
BUSY_WAIT_S = 240  # the test run gets what is left of PYTEST_TIMEOUT_S, so both fit the 600s hook timeout
# Folders of standalone scripts, whose tests are found by the script's name in their text.
SCRIPT_FOLDERS = (("scripts",), (".claude", "hooks"))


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


def is_test_file(relative: Path) -> bool:
    return relative.parts[:1] == ("tests",) and (
        relative.name.startswith("test_") or relative.name.endswith("_test.py")
    )


def unit_tests_of(relative: Path, repo: Path) -> list[Path]:
    """The unit test files that cover a module or script, found by name.

    A shortlist module: files named after it or its package (`test_<module>`, `test_<package>`,
    `test_<package>_<module>`, each with their split `_<topic>` files). A script or hook: every test file whose
    text names it.
    """
    unit = repo / "tests" / "unit"
    stem = relative.stem
    if relative.parts[:1] == ("shortlist",):
        package = relative.parent.name
        patterns = (
            f"test_{stem}.py",
            f"test_{stem}_*.py",
            f"test_{package}.py",
            f"test_{package}_{stem}.py",
            f"test_{package}_{stem}_*.py",
        )
        return sorted({test.resolve() for pattern in patterns for test in unit.glob(pattern)})
    word = re.compile(rf"\b{re.escape(stem)}\b")
    return [t.resolve() for t in sorted(unit.glob("test_*.py")) if word.search(t.read_text(errors="replace"))]


def tests_for(files: list[Path], repo: Path) -> tuple[list[Path], list[str]]:
    """The test files to run for the edited files, and the edited modules and scripts that have none."""
    tests: dict[Path, None] = {}
    unmatched = []
    for file in files:
        relative = file.relative_to(repo)
        if is_test_file(relative):
            tests[file] = None
        elif relative.parts[:1] == ("shortlist",) or relative.parts[:-1] in SCRIPT_FOLDERS:
            found = unit_tests_of(relative, repo)
            tests.update(dict.fromkeys(found))
            if not found:
                unmatched.append(relative.as_posix())
    return list(tests), unmatched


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


def test_python(repo: Path) -> str:
    venv_python = repo / ".venv" / "bin" / "python"
    return str(venv_python) if venv_python.exists() else sys.executable


def pytest_command(python: str, tests: list[Path]) -> list[str]:
    extra = shlex.split(os.environ.get("SHORTLIST_STOP_GATE_PYTEST_ARGS", ""))
    # --no-cov: a branch whose addopts still measure coverage fails a run under 80%, which a scoped run never
    # reaches, so every stop would be blocked with all of its tests passing.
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
    failures: list[str] = []
    if not files:
        return 0

    key = str(payload.get("session_id") or "")
    if is_subagent:
        key += "-" + str(payload.get("agent_id") or "agent")
    counter = counter_path(key)
    failures += ruff_failures(files, repo)
    tests, unmatched = tests_for(files, repo)
    notes = [f"Stop gate: no test file matches {', '.join(unmatched)}, so no tests ran for it."] if unmatched else []
    python = test_python(repo)
    if tests and run([python, "-c", "import pytest"], repo)[0] != 0:
        notes.append(f"Stop gate: pytest is not installed for {python}, so the edited files' tests did not run.")
    elif tests:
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
            code, output = run(pytest_command(python, tests), repo, budget)
            if code not in (0, 5):  # 5: every test deselected, nothing failed
                failures.append(f"pytest failed:\n{trim(output)}")

    if not failures:
        counter.unlink(missing_ok=True)
        if notes:
            print(json.dumps({"systemMessage": "\n".join(notes)}))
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
    print("\n\n".join([*failures, *notes]), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
