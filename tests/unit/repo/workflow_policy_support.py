"""Reads the GitHub workflows and runs their shell steps."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]


def _load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text())
    # YAML 1.1 reads the bare key `on` as True.
    data["on"] = data.pop(True, data.get("on"))
    return data


def _claude_job() -> dict:
    return _load(ROOT / ".github" / "workflows" / "claude.yml")["jobs"]["claude"]


def _mode_outputs(body: str, tmp_path: Path, fork: str | None = None, sha: str | None = None) -> dict[str, str]:
    """Run claude.yml's mode step for a comment body and return what it writes (deny, and note when set).

    `fork` sets FORK as the fork step's output would; None leaves it unset."""
    (step,) = [s for s in _claude_job()["steps"] if s.get("id") == "mode"]
    out = tmp_path / "out"
    env = {k: v for k, v in os.environ.items() if k not in ("FORK", "SHA")}
    if fork is not None:
        env["FORK"] = fork
    if sha is not None:
        env["SHA"] = sha
    subprocess.run(
        ["bash", "-c", step["run"]],
        env={**env, "BODY": body, "GITHUB_OUTPUT": str(out)},
        check=True,
        capture_output=True,
    )
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


READ_ONLY = {
    "Edit",
    "Write",
    "MultiEdit",
    "NotebookEdit",
    "mcp__github_file_ops__commit_files",
    "mcp__github_file_ops__delete_files",
    "Bash(git commit *)",
    "Bash(git push *)",
    "Bash(pytest *)",
    "Bash(pnpm *)",
    "Bash(python *)",
    "Bash(ruff *)",
    "Bash(git *--output*)",
    "Bash(git *.git/*)",
    "Bash(git */dev/*)",
    "Read(./.git/config)",
    "Grep(./.git/config)",
    "Glob(./.git/config)",
    # The action allows its own scripts by full path, which `Bash(git commit *)` does not match.
    "Bash(*/scripts/git-commit.sh*)",
    "Bash(*/scripts/git-push.sh*)",
    "Bash(*/scripts/git-add.sh*)",
    "Bash(*/scripts/git-rm.sh*)",
}


def _fork_step() -> dict:
    steps = _claude_job()["steps"]
    (step,) = [s for s in steps if s.get("name") == "Fork pull requests get review only"]
    return step


GOOD_SHA = "0123456789abcdef0123456789abcdef01234567"


def _run_fork_step(
    head, event, body, files, exit_code, fork_output, tmp_path, sha=GOOD_SHA, changed=None, diff=""
) -> subprocess.CompletedProcess:
    """Run the fork step with a fake `gh` that answers the head lookup, the sha and count, the files listing and the
    diff."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    listing = tmp_path / "files.txt"
    listing.write_text(files + "\n")
    patch = tmp_path / "diff.txt"
    patch.write_text(diff)
    gh = fake_bin / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *--paginate*) cat "$FAKE_FILES_PATH" ;;\n'
        '  *.head.repo.full_name*) echo "$FAKE_HEAD" ;;\n'
        '  *changed_files*) echo "$FAKE_SHA $FAKE_CHANGED" ;;\n'
        '  "pr diff 7 --repo owner/repo") cat "$FAKE_DIFF_PATH" ;;\n'
        '  *) echo "unexpected gh call: $*" >&2; exit 2 ;;\n'
        "esac\n"
    )
    gh.chmod(0o755)
    out = tmp_path / "out"
    out.touch()

    result = subprocess.run(
        ["bash", "-c", _fork_step()["run"]],
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "FAKE_HEAD": head,
            "FAKE_FILES_PATH": str(listing),
            "FAKE_DIFF_PATH": str(patch),
            "FAKE_SHA": sha,
            "FAKE_CHANGED": str(len(files.splitlines()) if changed is None else changed),
            "REPO": "owner/repo",
            "NUMBER": "7",
            "EVENT": event,
            "BODY": body,
            "GITHUB_OUTPUT": str(out),
        },
        capture_output=True,
    )

    assert result.returncode == exit_code, result.stderr
    assert ("fork=true" in out.read_text().splitlines()) is fork_output
    if fork_output:
        assert f"sha={sha}" in out.read_text().splitlines()
    return result
