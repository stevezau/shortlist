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


def two_merge_bases(repo: Path) -> None:
    """Leave `repo` on a branch `hidden` that shares two commits with `dev` and undoes dev's change to `a.py`."""
    git(repo, "checkout", "-q", "dev")
    git(repo, "branch", "side")
    (repo / "a.py").write_text("changed on dev\n")
    git(repo, "commit", "-qam", "change")
    git(repo, "branch", "changed")
    git(repo, "checkout", "-q", "side")
    (repo / "side.py").write_text("side\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "side")
    git(repo, "checkout", "-q", "dev")
    git(repo, "merge", "-q", "--no-ff", "-m", "side into dev", "side")
    git(repo, "checkout", "-q", "-b", "hidden", "side")
    git(repo, "merge", "-q", "-s", "ours", "-m", "keep the old a.py", "changed")
