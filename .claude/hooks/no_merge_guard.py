#!/usr/bin/env python3
"""PreToolUse (Bash): agents don't merge, don't label past the review gate, and don't push a protected branch.

The owner merges pull requests in the GitHub UI, and a `dev` push is a production deploy. A denial exits 2 with
one line on stderr. This is a guard against the usual command forms, not a security boundary: a shell variable, an
alias or a script can get past a regex, and a command that only mentions a forbidden one in a string (an echo, a
commit message) is refused too. The real limit is the repository ruleset, which has no bypass for `dev`.

Stdlib only, Python 3.9+.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from _hooklib import OVERRIDE_LABEL, read_payload, repo_root

PROTECTED = {"dev", "main", "master"}

# gh takes global flags (-R owner/repo) between its words. The subcommand must be the first non-flag word after `pr`,
# so a title, body or search that merely says "review" or "merge" passes. The one false positive left is a single
# unquoted word right after a flag, as in `gh pr create --title review`.
FLAGS = r"(?:\s+(?:-R|--repo)(?:\s+|=)\S+|\s+--?[\w-]+(?:=\S+)?)*"
GH_MERGE_OR_REVIEW = re.compile(r"\bgh" + FLAGS + r"\s+pr" + FLAGS + r"\s+(?:merge|review)\b")
# The label must be a whole value of --add-label (alone or in a comma list), not any text after the flag.
GH_ADD_OVERRIDE_LABEL = re.compile(
    r"\bgh"
    + FLAGS
    + r"\s+(?:pr|issue)\s+edit\b[^;&|\n]*?--add-label(?:\s+|=)[\"']?(?:[^\s,\"']*,)*"
    + re.escape(OVERRIDE_LABEL)
    + r"(?![\w-])"
)
GH_API = re.compile(r"\bgh\s+api\b")
# `git`, then global options (-C dir, -c k=v, --flag), then `push` and its arguments up to the next command.
GIT_PUSH = re.compile(r"\bgit\b((?:\s+(?:-[Cc]\s+\S+|--[\w-]+(?:=\S+)?))*)\s+push\b([^;&|\n]*)")
FORCE_OR_BULK_FLAG = re.compile(r"^(--force\S*|--delete|--mirror|--all|-[A-Za-z]*[fd][A-Za-z]*)$")
OPTIONS_WITH_A_VALUE = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}


def current_branch(directory: Path) -> str:
    """The branch checked out in `directory`; empty when git can't say (the guard then fails open)."""
    try:
        done = subprocess.run(
            ["git", "-C", str(directory), "branch", "--show-current"], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def push_directory(global_options: str, cwd: Path) -> Path:
    match = re.search(r"-C\s+(\S+)", global_options)
    return cwd / match.group(1) if match else cwd


def push_denial(global_options: str, arguments: str, cwd: Path) -> str | None:
    tokens = arguments.replace("'", " ").replace('"', " ").split()
    positional = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
        elif token in OPTIONS_WITH_A_VALUE:
            skip_next = True
        elif FORCE_OR_BULK_FLAG.match(token):
            return f"git push {token} is blocked: agents do not force-push, delete or push every branch."
        elif not token.startswith("-"):
            positional.append(token)
    refspecs = positional[1:]  # the first positional is the remote
    for refspec in refspecs:
        if refspec.startswith("+"):
            return "A forced push (+ref) is blocked: agents do not rewrite remote branches."
        target = refspec.split(":", 1)[1] if ":" in refspec else refspec
        target = target.removeprefix("refs/heads/")
        if target in PROTECTED or refspec.startswith(":"):
            return f"Pushing or deleting {target or refspec} is blocked: the owner merges pull requests into it."
    if not refspecs or "HEAD" in refspecs:
        branch = current_branch(push_directory(global_options, cwd))
        if branch in PROTECTED:
            return f"A push from {branch} is blocked: agents work on an agent/ branch and the owner merges."
    return None


def denial(command: str, cwd: Path) -> str | None:
    """One line saying why `command` is refused, or None when it may run."""
    if GH_MERGE_OR_REVIEW.search(command):
        return "gh pr merge and gh pr review are blocked: the owner merges in the GitHub UI."
    if GH_API.search(command):
        return "gh api is blocked: it can merge, relabel or edit rulesets. Use a named gh command."
    if GH_ADD_OVERRIDE_LABEL.search(command):
        return f"The {OVERRIDE_LABEL} label is the owner's to add."
    for match in GIT_PUSH.finditer(command):
        if reason := push_denial(match.group(1), match.group(2), cwd):
            return reason
    return None


def main() -> int:
    payload = read_payload()
    command = (payload.get("tool_input") or {}).get("command")
    if not isinstance(command, str):
        return 0
    cwd = Path(payload["cwd"]) if isinstance(payload.get("cwd"), str) else repo_root()
    reason = denial(command, cwd)
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
