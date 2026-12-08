#!/usr/bin/env python3
"""PreToolUse (Bash): refuse a command that merges a pull request or pushes to a protected branch.

This is a speed bump, not a security boundary. A determined command (an alias, a script file, a different
binary) gets past it, and it is deliberately over-broad on strings: `echo "git push origin main"` is denied too.
The boundary is server-side: the GitHub ruleset and the required `ai-review` check. The owner merges in the
GitHub UI.

The whole command string is searched with regexes, not split on quotes, so `sh -c '...'`, `bash -lc "..."`,
`$(...)`, `;`, `&&` and `|` forms are all caught. It denies (exit 2, one line on stderr) a command that holds:

- `gh pr merge`;
- `gh api` with a path ending in `/merge` or `/merges`;
- `ai-review-override` (applying that label is the owner's call);
- `git push` that forces, mirrors, pushes all refs, sends a `+` refspec, targets dev, main or master, or
  names no refspec while the current branch is one of those.

Anything it cannot work out is allowed.
"""

from __future__ import annotations

import re
import subprocess
import sys

from _hooklib import read_payload

PROTECTED = {"dev", "main", "master"}
FORCE_OPTIONS = {"-f", "--force", "--force-if-includes", "--mirror", "--all"}
VALUE_OPTIONS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}

GH_PR_MERGE = re.compile(r"\bgh\s+pr\s+merge\b")
GH_API_MERGE = re.compile(r"\bgh\s+api\b[^\n]*?/merges?(?![\w/.-])")
OVERRIDE_LABEL = "ai-review-override"

_VALUE = r"""(?:"[^"]*"|'[^']*'|[^\s;&|)`"']+)"""
# Options between `git` and the verb: `-C dir`, `-c k=v`, `--git-dir=..`, `--no-pager`, `-P`, `--bare`.
_GIT_OPTION = (
    rf"\s+(?:(?:-C|-c|--git-dir|--work-tree|--namespace|--exec-path)(?:\s+|=){_VALUE}|-{{1,2}}[\w-]+(?:=\S*)?)"
)
GIT_PUSH = re.compile(
    rf"(?<![\w.-])(?:\\|(?:[\w.-]*/)+)?git(?P<options>(?:{_GIT_OPTION})*)\s+push(?![\w-])(?P<args>[^;&|\n)`'\"]*)"
)
GIT_DIR_OPTION = re.compile(rf"(?:^|\s)-C\s+(?P<dir>{_VALUE})")


def destination(refspec: str) -> str:
    """The branch a refspec pushes to: the part after `:` if any, without `+` and `refs/heads/`."""
    dest = refspec.rpartition(":")[2] if ":" in refspec else refspec
    return dest.removeprefix("+").removeprefix("refs/heads/")


def current_branch(directory: str | None) -> str | None:
    """The checked-out branch in `directory` (the process cwd when None); None when git can't say."""
    command = ["git", *(["-C", directory] if directory else []), "rev-parse", "--abbrev-ref", "HEAD"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def push_problem(match: re.Match[str], payload_cwd: str | None) -> str | None:
    """Why this `git push` is refused, else None."""
    tokens = match["args"].split()
    refspecs: list[str] = []
    seen_remote = False
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
        elif token in VALUE_OPTIONS:
            skip_next = True
        elif (
            token in FORCE_OPTIONS
            or token.startswith("--force-with-lease")
            or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", token)
        ):
            return f"git push {token}"
        elif token.startswith("-"):
            continue
        elif not seen_remote:
            seen_remote = True
        elif token.startswith("+"):
            return f"git push of {token}"
        else:
            refspecs.append(token)
    for refspec in refspecs:
        if destination(refspec) in PROTECTED:
            return f"git push to {destination(refspec)}"
    if not refspecs:
        dir_option = GIT_DIR_OPTION.findall(match["options"])
        directory = dir_option[-1].strip("\"'") if dir_option else payload_cwd
        branch = current_branch(directory)
        if branch in PROTECTED:
            return f"git push from {branch}"
    return None


def blocked(command: str, payload_cwd: str | None) -> str | None:
    """What the command does that is refused, else None."""
    if GH_PR_MERGE.search(command):
        return "gh pr merge"
    if GH_API_MERGE.search(command):
        return "a gh api merge call"
    if OVERRIDE_LABEL in command:
        return f"the {OVERRIDE_LABEL} label"
    for match in GIT_PUSH.finditer(command):
        if problem := push_problem(match, payload_cwd):
            return problem
    return None


def main() -> int:
    payload = read_payload()
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return 0
    cwd = payload.get("cwd")
    what = blocked(command, cwd if isinstance(cwd, str) else None)
    if what is None:
        return 0
    print(f"Blocked {what}: the owner merges in the GitHub UI; push a branch and open a PR.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
