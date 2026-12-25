"""Throwaway git repositories for the tests of the scripts and hooks that read a branch's diff."""

from __future__ import annotations

import subprocess
from pathlib import Path


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def init_repo(repo: Path) -> None:
    """A repository on `dev` whose one commit, the base, holds `a.py`."""
    git(repo, "init", "-q", "-b", "dev")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "t")
    (repo / "a.py").write_text("one\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
