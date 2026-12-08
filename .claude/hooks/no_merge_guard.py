#!/usr/bin/env python3
"""PreToolUse (Bash): refuse a command that merges a pull request or pushes to a protected branch.

This is a speed bump, not a security boundary. A determined command (an alias, a script file, a different
binary) gets past it, and it is deliberately over-broad on strings: `echo "git push origin main"` is denied too.
The boundary is server-side: the GitHub ruleset and the required `ai-review` check. The owner merges in the
GitHub UI.

The command is searched with regexes, not parsed, so `sh -c '...'`, `bash -lc "..."`, `$(...)`, `;`, `&&` and `|`
forms are all caught. It denies (exit 2, one line on stderr) a command that holds:

- `gh pr merge` as shell words, with any flags between them (`gh -R o/r pr merge 5`), also inside `sh -c '...'`;
  `gh pr create --title "merge fix"` is allowed. A segment that will not split into words is matched as raw text;
- `gh api` with a path ending in `/merge` or `/merges`, or a GraphQL `mergePullRequest` or
  `enablePullRequestAutoMerge`, even over a backslash-newline continuation;
- `ai-review-override` together with `label` (applying that label is the owner's call);
- `git push` that forces, mirrors, pushes all refs, sends a `+` refspec, targets dev, main or master, or
  names no refspec while the current branch is one of those, or does either after a `cd` or `pushd` (the branch
  is then unknown). `--repo=X` supplies the remote. `--tags` alone pushes tags only and is allowed.

Anything it cannot work out is allowed.
"""

from __future__ import annotations

import contextlib
import re
import shlex
import subprocess
import sys

from _hooklib import read_payload

PROTECTED = {"dev", "main", "master"}
FORCE_OPTIONS = {"-f", "--force", "--force-if-includes", "--mirror", "--all"}
VALUE_OPTIONS = {"-o", "--push-option", "--receive-pack", "--exec"}
GH_VALUE_OPTIONS = {"-R", "--repo", "--hostname"}
MOVES_DIRECTORY = re.compile(r"(?<![\w.-])(?:cd|pushd)\s")

SEGMENT_END = re.compile(r"[;&|\n()`]")
GH_PR_MERGE = re.compile(r"\bgh\b.*\bpr\b.*\bmerge\b")  # the fallback when a segment will not shlex-split
GH_API_MERGE = re.compile(r"\bgh\b.*\bapi\b.*/merges?(?![\w.-])")
GH_GRAPHQL_MERGE = re.compile(r"\bgh\b[\s\S]*\bapi\b[\s\S]*(?:mergePullRequest|enablePullRequestAutoMerge)")
OVERRIDE_LABEL = "ai-review-override"

_VALUE = r"""(?:"[^"]*"|'[^']*'|[^\s;&|)`"']+)"""
# Options between `git` and the verb: `-C dir`, `-c k=v`, `--git-dir=..`, `--no-pager`, `-P`, `--bare`.
_GIT_OPTION = (
    rf"\s+(?:(?:-C|-c|--git-dir|--work-tree|--namespace|--exec-path)(?:\s+|=){_VALUE}|-{{1,2}}[\w-]+(?:=\S*)?)"
)
GIT_PUSH = re.compile(
    rf"(?<![\w.-])(?:\\|(?:[\w.-]*/)+)?git(?P<options>(?:{_GIT_OPTION})*)\s+push(?![\w-])(?P<args>[^;&|\n)`]*)"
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


def argument_lists(raw: str) -> list[list[str]]:
    """The push arguments read two ways, so a closing quote of a wrapping `sh -c "..."` can't hide a branch name:
    shell-split (quotes removed around each word) and split with every quote character dropped."""
    lists = [raw.replace('"', "").replace("'", "").split()]
    with contextlib.suppress(ValueError):
        lists.append(shlex.split(raw))
    return lists


def words_merge(words: list[str]) -> bool:
    """True when the words hold `gh [options] pr [options] merge`, the options being `-R x`, `--repo x`, `--flag`."""
    for index, word in enumerate(words):
        if word.rsplit("/", 1)[-1] != "gh":
            continue
        stage = 0  # 0: looking for `pr`, 1: looking for `merge`
        skip = False
        for token in words[index + 1 :]:
            if skip:
                skip = False
            elif token in GH_VALUE_OPTIONS:
                skip = True
            elif token.startswith("-"):
                continue
            elif stage == 0 and token == "pr":
                stage = 1
            elif stage == 1 and token == "merge":
                return True
            else:
                break
    return False


def gh_merge(text: str) -> bool:
    """True when `text` runs `gh pr merge`, also inside a quoted `sh -c '...'` word.

    The check is on shell words, so `gh pr create --title "merge fix"` passes. A segment that will not split into
    words falls back to the raw-text match, which denies.
    """
    for segment in SEGMENT_END.split(text):
        try:
            words = shlex.split(segment)
        except ValueError:
            if GH_PR_MERGE.search(segment):
                return True
            continue
        if words_merge(words) or any(" " in word and gh_merge(word) for word in words):
            return True
    return False


def push_problem(tokens: list[str], options: str, payload_cwd: str | None, moved: bool = False) -> str | None:
    """Why a `git push` with these arguments is refused, else None.

    `moved` is True when a `cd` or `pushd` came before the push: the branch it would push is then unknown.
    """
    refspecs: list[str] = []
    seen_remote = False
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
        elif token == "--repo":  # the remote is its value, so a following word is a refspec
            seen_remote = True
            skip_next = True
        elif token.startswith("--repo="):
            seen_remote = True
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
    dir_option = GIT_DIR_OPTION.findall(options)
    directory = dir_option[-1].strip("\"'") if dir_option else payload_cwd
    if moved and not dir_option and "--tags" not in tokens:
        if not refspecs:
            return "git push after cd, with no branch named"
        if any(destination(refspec) in ("HEAD", "@") and ":" not in refspec for refspec in refspecs):
            return "git push of HEAD after cd"
    for refspec in refspecs:
        dest = destination(refspec)
        if dest in ("HEAD", "@") and ":" not in refspec:
            dest = current_branch(directory) or dest
        if dest in PROTECTED:
            return f"git push to {dest}"
    if not refspecs and "--tags" not in tokens:
        branch = current_branch(directory)
        if branch in PROTECTED:
            return f"git push from {branch}"
    return None


def blocked(command: str, payload_cwd: str | None) -> str | None:
    """What the command does that is refused, else None."""
    command = re.sub(r"\\\r?\n", " ", command)
    if gh_merge(command):
        return "gh pr merge"
    for segment in SEGMENT_END.split(command):
        if GH_API_MERGE.search(segment):
            return "a gh api merge call"
    if GH_GRAPHQL_MERGE.search(command):
        return "a gh api merge call"
    if OVERRIDE_LABEL in command and "label" in command:
        return f"the {OVERRIDE_LABEL} label"
    for match in GIT_PUSH.finditer(command):
        moved = bool(MOVES_DIRECTORY.search(command[: match.start()]))
        for tokens in argument_lists(match["args"]):
            if problem := push_problem(tokens, match["options"], payload_cwd, moved):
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
    print(
        f"Blocked {what}. Merging, force pushes, pushes to dev or master, and the {OVERRIDE_LABEL} label are the "
        "owner's. Push a branch and open a PR.",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
