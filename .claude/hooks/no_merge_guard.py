#!/usr/bin/env python3
"""PreToolUse (Bash and GitHub MCP): agents don't merge, label past the review gate or push a protected branch.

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
    + r"(?![\w-])",
    re.IGNORECASE,  # GitHub label names ignore case, so any spelling applies the real label
)
# The GitHub MCP tools that merge, approve or write files. settings.json denies them for the `github` server; this
# catches them under any other server name (a plugin's `mcp__plugin_github_github__`, `GitHub`, `gh`). The merge and
# review names are GitHub's alone, so any server; the file-write names are common, so only a server named for GitHub.
MCP_MERGE_OR_REVIEW = {"merge_pull_request", "pull_request_review_write"}
GITHUB_MCP_FILE_WRITES = {"push_files", "create_or_update_file", "delete_file"}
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


def _label_values(value: object, under_label: bool = False) -> list[str]:
    """Every string held under a key containing "label", at any depth."""
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in _label_values(v, under_label or "label" in str(k).lower())]
    if isinstance(value, list):
        return [s for item in value for s in _label_values(item, under_label)]
    return [value] if under_label and isinstance(value, str) else []


def mcp_denial(tool: str, tool_input: object) -> str | None:
    """Why an MCP call is refused, or None. A label is matched only as a label value, never in a body."""
    name = tool.rsplit("__", 1)[-1]
    if name in MCP_MERGE_OR_REVIEW or (name in GITHUB_MCP_FILE_WRITES and "github" in tool.casefold()):
        return f"{tool} is blocked: the owner merges and approves in the GitHub UI, and agents push with git."
    labels = (part.strip().casefold() for value in _label_values(tool_input) for part in value.split(","))
    if OVERRIDE_LABEL in labels:
        return f"The {OVERRIDE_LABEL} label is the owner's to add."
    return None


def main() -> int:
    payload = read_payload()
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input") or {}
    if isinstance(tool, str) and tool.startswith("mcp__"):
        reason = mcp_denial(tool, tool_input)
        if reason:
            print(reason, file=sys.stderr)
            return 2
        return 0
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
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
