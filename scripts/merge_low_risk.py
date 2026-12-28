"""Merge your own pull request into `dev` when it is low risk, or say why the owner has to.

    python3 scripts/merge_low_risk.py NUMBER [--check]     # --check only says; it merges nothing

This is the one way an agent merges (AGENTS.md). It uses the owner's `gh` login, because CI publishes only the owner's
pushes. Anything it can't confirm waits for the owner. The rule is a list of what may go in, so a new folder, a
dependency or any Python in the app waits until someone adds it here. A green merge is live within a day.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT / ".claude" / "hooks")]
from _hooklib import OVERRIDE_LABEL  # noqa: E402
from ai_review import (  # noqa: E402
    CHECK,
    COMMENT_MARKER,
    GENERATED_FILES,
    NOTHING_HIGH,
    UNFINISHED,
    _is_generated,
    review_files,
    reviewed_line,
)
from review_paths import diff_stats  # noqa: E402

REPO = "stevezau/shortlist"
OWNER = REPO.split("/")[0]
MAX_LINES = 800
FIELDS = "state,isDraft,isCrossRepository,baseRefName,headRefOid,author,mergeStateStatus,labels,comments"

LOW_RISK = re.compile(r"(?:web/src|tests)/.+|docs/(?:.+/)?[^/]+\.(?:md|png|jpe?g|webp)|[^/]+\.md")
# Screens for signing in, permissions, accounts, setup and removal: the owner looks at these.
SENSITIVE_SCREEN = re.compile(
    r"web/src/(?!test/).*(?:auth|login|sign-|privacy|exposure|account|assistant|connect|plex-pin|setup|danger|uninstall)"
)


def risks(stats: dict[str, int]) -> list[str]:
    """Why this diff waits for the owner; empty when it is low risk.

    Args:
        stats: Changed lines per path, as `diff_stats` returns them.
    """
    if not stats:
        return ["the diff is empty"]
    yours = set(review_files(list(stats)))
    waiting = [
        path
        for path in stats
        if path in yours or SENSITIVE_SCREEN.match(path) or not (LOW_RISK.fullmatch(path) or path in GENERATED_FILES)
    ]
    reasons = []
    if waiting:
        more = f" and {len(waiting) - 3} more" if len(waiting) > 3 else ""
        reasons.append(f"it changes {', '.join(waiting[:3])}{more}")
    lines = sum(count for path, count in stats.items() if not _is_generated(path))
    if lines > MAX_LINES:
        reasons.append(f"it changes {lines} lines, over {MAX_LINES}")
    return reasons


def review_problems(comments: list[dict], commit: str) -> list[str]:
    """What stops a merge in the AI review of `commit`; empty when every reviewer finished with nothing above LOW."""
    bodies = [
        comment["body"]
        for comment in comments
        if comment["author"]["login"] == "github-actions" and comment["body"].startswith(COMMENT_MARKER)
    ]
    lines = bodies[-1].splitlines() if bodies else []
    if reviewed_line(commit) not in lines:
        return [f"{CHECK} has no result for the latest push"]
    verdict = next((line for line in lines if line.startswith(f"**{CHECK} passed.**")), "")
    if NOTHING_HIGH not in verdict:
        return [f"{CHECK} did not pass"]
    problems = [f"a reviewer did not finish ({verdict.split(UNFINISHED)[1].strip()})"] if UNFINISHED in verdict else []
    found = sum(line.startswith(("- HIGH ", "- MED ")) for line in lines)
    return problems + ([f"{found} HIGH or MED finding(s) are open"] if found else [])


def pull_problems(pull: dict) -> list[str]:
    """What stops a merge in the pull request itself. `CLEAN` is GitHub's word for no conflict and every check green."""
    labels = {label["name"].casefold() for label in pull["labels"]}
    checks = {
        "it is not open": pull["state"] != "OPEN",
        "it is a draft": pull["isDraft"],
        "it does not go into dev": pull["baseRefName"] != "dev",
        "it is not from the owner's account": pull["isCrossRepository"] or pull["author"]["login"] != OWNER,
        f"it carries {OVERRIDE_LABEL}": OVERRIDE_LABEL in labels,
        f"GitHub says {pull['mergeStateStatus']}, not CLEAN": pull["mergeStateStatus"] != "CLEAN",
    }
    return [reason for reason, stops in checks.items() if stops]


def _run(*command: str) -> str:
    return subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True, timeout=120).stdout


def main(argv: list[str] | None = None) -> int:
    """Merge the pull request (exit 0), or print why it waits for the owner (exit 1)."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("number", type=int)
    parser.add_argument("--check", action="store_true", help="say what would happen and merge nothing")
    args = parser.parse_args(argv)
    number = str(args.number)
    try:
        pull = json.loads(_run("gh", "pr", "view", number, "-R", REPO, "--json", FIELDS))
        commit = pull["headRefOid"]
        _run("git", "fetch", "-q", "origin", "+refs/heads/dev:refs/remotes/origin/dev", commit)
        stats = diff_stats(ROOT, "origin/dev", commit)
        reasons = pull_problems(pull) + review_problems(pull["comments"], commit)
        reasons += ["the diff can't be read"] if stats is None else risks(stats)
        if reasons:
            print(f"#{number} waits for the owner: {'; '.join(reasons)}.")
            return 1
        if args.check:
            print(f"#{number} is low risk and ready to merge.")
            return 0
        # The commit is named so that a push since the checks above can't be merged in its place.
        _run("gh", "pr", "merge", number, "-R", REPO, "--merge", "--match-head-commit", commit)
    except subprocess.CalledProcessError as error:
        print(f"#{number} waits for the owner: {error.cmd[0]} failed: {(error.stderr or '').strip()[:300]}")
        return 1
    print(f"#{number} merged into dev at {commit[:8]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
