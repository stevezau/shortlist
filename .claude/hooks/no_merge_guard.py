#!/usr/bin/env python3
"""PreToolUse (Bash and GitHub MCP): agents merge into `dev` only, and never label past the review gate or push a
protected branch.

Agents may delete any remote branch except `dev`, `main` and `master`, to clean up after a merge; deleting a tag
or `HEAD` is refused.

The command is normalised before matching: a backslash-newline becomes a space, and quotes and backslash escapes
vanish, so `g''h pr merge`, `git "push"` and a push continued over two lines are read as the shell reads them. A
push is refused when it forces, deletes a tag or `HEAD`, mirrors, prunes, uses a wildcard
refspec, names a protected branch as its destination, or names no branch (or `HEAD`) while the current branch is
protected. `--repo` supplies the remote, so with it every positional is a refspec. After a `cd`, `pushd`,
`checkout` or `switch` in the same command the branch can't be known from the cwd, so a bare push or a
`HEAD` push is refused there. A keyword such as `then` or `time`, or `env`, may precede the move, and `env -C`
counts; quoted text and heredoc bodies don't; a switch to or creation of an `agent/` branch, and a path
checkout (`--`), aren't moves. Any one-letter git option may precede
`push`. The MCP check refuses the merge and review tools on any server, and the file-write tools and
`delete_repository` on a server named for GitHub (or `gh`).

A merge passes only as `gh pr merge <number>` on its own, for a pull request into `dev`; GitHub still refuses one
whose checks aren't green. `gh api` reads pass, and so do writes, except a merge, a review, a ruleset or branch
protection, a file or ref write, the override label, and any GraphQL mutation.

A `dev` push is a production deploy. A denial exits 2 with one line on stderr. This is a guard against the usual
command forms, not a security boundary: a shell variable, an alias or a script can get past a regex, and a command that
only mentions a forbidden one in a string (an echo, a commit message) is refused too. The real limit is the repository
ruleset, which has no bypass for `dev`.

Stdlib only, Python 3.9+.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from _hooklib import OVERRIDE_LABEL, read_payload, repo_root

PROTECTED = {"dev", "main", "master"}

# In every repeated group below, each word can match only one alternative (the lookaheads see to that). With two, a
# command that repeats a flag 30 times takes seconds to match, and a hook that hits its time limit blocks nothing.

# gh takes global flags (-R owner/repo) between its words. The subcommand must be the first non-flag word after `pr`,
# so a title, body or search that merely says "review" or "merge" passes. The one false positive left is a single
# unquoted word right after a flag, as in `gh pr create --title review`.
FLAGS = r"(?:\s+(?:-R|--repo)(?:\s+\S+|=\S*)|\s+(?!(?:-R|--repo)[\s=])-[\w-]+(?:=\S*)?)*"
GH_MERGE_OR_REVIEW = re.compile(r"\bgh" + FLAGS + r"\s+pr" + FLAGS + r"\s+(merge|review)\b")
# The one merge agents may run. It must be the whole command, so nothing beside it can change the repository or the
# pull request's base after the base is read.
GH_MERGE_BY_NUMBER = re.compile(r"\s*gh\s+pr\s+merge\s+(\d+)(?:\s+--(?:merge|squash|auto|delete-branch))*\s*")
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
# review names are GitHub's alone, so any server; the file-write and delete names are common, so only a server
# named for GitHub (or `gh`).
MCP_MERGE_OR_REVIEW = {"merge_pull_request", "pull_request_review_write"}
GITHUB_MCP_FILE_WRITES = {"push_files", "create_or_update_file", "delete_file", "delete_repository"}
# `gh api` and its arguments up to the next command.
GH_API_CALL = re.compile(r"\bgh\s+api\b([^;&|\n()`]*)")
GH_API_METHOD = re.compile(r"\s(?:-X|--method)[\s=]*([A-Za-z]+)")
# A field or a body makes the call a POST unless a method is given.
GH_API_FIELD = re.compile(r"\s(?:-[fF]|--(?:raw-)?field|--input)")
GH_API_OWNER_ONLY = re.compile(r"/(?:merges?|reviews|rulesets|protection|contents|git/refs)\b")
SUBSTITUTION = re.compile(r"\$\([^()]*\)|`[^`]*`")
# A flag and its value, dropped so that a comment naming a path isn't read as the endpoint.
GH_API_VALUE = re.compile(r"\s(?:-[fFHq]|--(?:field|raw-field|header|jq))[\s=]*\S+")
# git's global options: -C dir, -c k=v, any other one-letter flag, --git-dir dir, --flag.
GIT_OPTIONS = (
    r"(?:\s+(?:-[Cc]\s+\S+|-[ABD-Zabd-z]\b|--(?:git-dir|work-tree|namespace)\s+\S+"
    r"|--(?!(?:git-dir|work-tree|namespace)\s)[\w-]+(?:=\S*)?))*"
)
# `git`, its global options, then `push` and its arguments up to the next command.
GIT_PUSH = re.compile(r"\bgit\b(" + GIT_OPTIONS + r")\s+push\b([^;&|\n()`]*)")
# `cd x && git push origin HEAD` pushes whatever branch x has, which the cwd can't tell; so does a checkout or switch
# earlier in the command, or `env -C x`. Matched only where a command starts (the start, after
# `; & | ( { newline` or `sh -c`, and after a keyword or wrapper such as `then`, `time` or `env`), so a commit message
# that says "cd x" doesn't count. A switch to or creation of an agent/ branch, or a path
# checkout (`--`), isn't a move; a reset never changes the branch.
PREFIX_WORD = r"(?:then|do|else|elif|time|!|exec|command|builtin|env)"
COMMAND_PREFIX = r"(?:" + PREFIX_WORD + r"(?:\s+-\S+(?:\s+(?!-|" + PREFIX_WORD + r"\s)\S+)?)*\s+)*"
NEW_AGENT_BRANCH = r"(?!\s+(?:-\S+\s+)*(?:agent/|--(?:\s|$)))"
BRANCH_MOVE = re.compile(
    r"(?:^|[;&|({\n]|\s-\w*c\s)\s*" + COMMAND_PREFIX + r"(?:(?:cd|pushd)(?![\w./-])"
    r"|env\s+(?:-\S+\s+(?:(?!-|env\s)\S+\s+)?)*?-C(?:\s|=)"
    r"|git" + GIT_OPTIONS + r"\s+(?:checkout|switch)\b" + NEW_AGENT_BRANCH + r")"
)
# Text that only quotes: heredoc bodies and quoted strings with a space in them. A `sh -c "..."` payload runs, so
# it stays.
HEREDOC = re.compile(r"(<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n).*?(\n[ \t]*\2(?=\s|$))", re.DOTALL)
QUOTED = re.compile(r"(\s-\w*c\s+)?(?:\"(?:\\.|[^\"\\])*\"|'[^']*')", re.DOTALL)
# What the shell does to a word: a backslash before any character is dropped, and so are quotes.
EMPTY_WORD = re.compile(r"(?<!\S)(?:(\\*[\"'])\1)+(?!\S)")  # also \"\", as inside `sh -c "..."`
SHELL_ESCAPES = re.compile(r"\\(.)", re.DOTALL)
QUOTES = re.compile(r"[\"']")
FORCE_OR_BULK_FLAG = re.compile(r"^(--force\S*|--delete|--mirror|--all|--prune|-[A-Za-z]*[fd][A-Za-z]*)$")
# A delete passes only when it names unprotected branches; anything combined with it (-fd) stays refused.
DELETE_FLAGS = {"--delete", "-d"}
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


def is_tag(directory: Path, name: str) -> bool:
    """Whether `name` is a tag here, so a delete by short name can't take a release tag."""
    try:
        done = subprocess.run(
            ["git", "-C", str(directory), "rev-parse", "--verify", "-q", f"refs/tags/{name}"],
            capture_output=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return True  # can't tell, so refuse
    return done.returncode == 0


def push_directory(global_options: str, cwd: Path) -> Path:
    match = re.search(r"-C\s+(\S+)", global_options)
    return cwd / match.group(1) if match else cwd


def push_denial(global_options: str, arguments: str, cwd: Path, moved: bool = False) -> str | None:
    tokens = arguments.replace("'", " ").replace('"', " ").split()
    positional = []
    skip_next = False
    deleting = False
    remote_given = False
    for token in tokens:
        if skip_next:
            skip_next = False
        elif token == "--repo" or token.startswith("--repo="):
            remote_given = True  # --repo supplies the remote, so every positional is a refspec
            skip_next = token == "--repo"
        elif token in OPTIONS_WITH_A_VALUE:
            skip_next = True
        elif token in DELETE_FLAGS:
            deleting = True
        elif FORCE_OR_BULK_FLAG.match(token):
            return f"git push {token} is blocked: agents do not force-push, delete or push every branch."
        elif not token.startswith("-"):
            positional.append(token)
    refspecs = positional if remote_given else positional[1:]  # else the first positional is the remote
    if deleting and not refspecs:
        return "A delete with no remote and branch named is blocked: name both, as in `origin agent/x`."
    for refspec in refspecs:
        if refspec.startswith("+"):
            return "A forced push (+ref) is blocked: agents do not rewrite remote branches."
        if "*" in refspec:
            return "A wildcard refspec is blocked: it can push or delete branches nobody named."
        target = refspec.split(":", 1)[1] if ":" in refspec else refspec
        # git resolves a short `heads/dev` destination to refs/heads/dev too.
        target = target.removeprefix("refs/").removeprefix("heads/")
        if target in PROTECTED:
            return f"Pushing or deleting {target} is blocked: changes reach it by pull request."
        if (deleting or refspec.startswith(":")) and (
            target in ("", "HEAD") or target.startswith("tags/") or is_tag(push_directory(global_options, cwd), target)
        ):
            return f"Deleting {target or refspec} is blocked: agents delete branches by name, never a tag or HEAD."
    if moved and (not refspecs or "HEAD" in refspecs):
        return "A push of the current branch after cd, checkout or switch is blocked: name the branch."
    if not refspecs or "HEAD" in refspecs:
        branch = current_branch(push_directory(global_options, cwd))
        if branch in PROTECTED:
            return f"A push from {branch} is blocked: agents work on their own branch and open a pull request."
    return None


def unquote(text: str) -> str:
    """The words the shell builds: backslash escapes and quotes removed, and `.` for an empty word.

    An empty word dropped outright would leave the flag before it to take the next word, as in `git -C "" push`.
    """
    return QUOTES.sub("", SHELL_ESCAPES.sub(r"\1", EMPTY_WORD.sub(".", text)))


def drop_quoted_text(text: str) -> str:
    """`text` with `.` for each quoted string that has a space in it, so a flag before it still has a value."""
    return QUOTED.sub(lambda m: m.group(0) if m.group(1) or not re.search(r"\s", m.group(0)) else ".", text)


def base_branch(number: str, cwd: Path) -> str:
    """The branch pull request `number` merges into; empty when GitHub can't say (the guard then refuses)."""
    try:
        done = subprocess.run(
            ["gh", "pr", "view", number, "--json", "baseRefName", "--jq", ".baseRefName"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=6,  # under the hook's own limit: a hook that runs out of time blocks nothing
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def merge_denial(command: str, cwd: Path) -> str | None:
    """Why a merge is refused, or None for `gh pr merge <number>` on its own into `dev`."""
    match = GH_MERGE_BY_NUMBER.fullmatch(command)
    if not match:
        return "Merge with `gh pr merge <number> --merge` as the whole command, once the owner has asked for it."
    base = base_branch(match.group(1), cwd)
    if base != "dev":
        return f"#{match.group(1)} merges into {base or 'an unknown branch'}: agents merge into dev only."
    return None


def api_calls(shell_text: str) -> list[str]:
    """The arguments of each API call. A quoted string stays one word, so a `|` in a `--jq` filter ends nothing."""
    one_word = QUOTED.sub(lambda m: m.group(0) if m.group(1) else re.sub(r"[\s;&|()]", ",", m.group(0)), shell_text)
    text = unquote(one_word)
    # Read twice: a call can sit inside a substitution, or have one in the middle of its endpoint.
    return GH_API_CALL.findall(text) + GH_API_CALL.findall(SUBSTITUTION.sub("x", text))


def api_denial(command: str, shell_text: str) -> str | None:
    """Why a `gh api` call is refused, or None. `shell_text` is `command` without its heredoc bodies."""
    # Looked for in the whole command, because a query or a body can arrive on stdin.
    mutates = re.search(r"\bmutation\b", command)
    labels_override = OVERRIDE_LABEL in command.lower()
    for call in api_calls(shell_text):
        if re.search(r"\bgraphql\b", call):
            if mutates:
                return "A GraphQL mutation through gh api is blocked: use a named gh command or a REST endpoint."
            continue
        method = GH_API_METHOD.search(call)
        if method.group(1).upper() == "GET" if method else not GH_API_FIELD.search(call):
            continue
        if labels_override:
            return f"The {OVERRIDE_LABEL} label is the owner's to add."
        if GH_API_OWNER_ONLY.search(GH_API_VALUE.sub(" ", call)):
            return "gh api can't merge, review, write files or refs, or change branch rules: those are the owner's."
    return None


def denial(command: str, cwd: Path) -> str | None:
    """One line saying why `command` is refused, or None when it may run."""
    command = command.replace("\\\n", " ")
    shell_text = HEREDOC.sub(r"\1\3", command)
    moved = bool(BRANCH_MOVE.search(unquote(drop_quoted_text(shell_text))))
    command = unquote(command)
    pr_verbs = GH_MERGE_OR_REVIEW.findall(command)
    if "review" in pr_verbs:
        return "gh pr review is blocked: the owner approves pull requests."
    if pr_verbs and (reason := merge_denial(command, cwd)):
        return reason
    if reason := api_denial(command, shell_text):
        return reason
    if GH_ADD_OVERRIDE_LABEL.search(command):
        return f"The {OVERRIDE_LABEL} label is the owner's to add."
    for match in GIT_PUSH.finditer(command):
        if reason := push_denial(match.group(1), match.group(2), cwd, moved):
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
    server = tool.split("__")[1].casefold() if tool.count("__") >= 2 else ""
    github = "github" in tool.casefold() or server == "gh"
    if name in MCP_MERGE_OR_REVIEW or (name in GITHUB_MCP_FILE_WRITES and github):
        return f"{tool} is blocked: merge with gh pr merge, push with git, and leave approving to the owner."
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
