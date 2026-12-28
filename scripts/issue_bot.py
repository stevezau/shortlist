"""Applies the triage model's answer to an issue, and keeps the reply labels current as people comment.

The model reads untrusted issue text, has no tools and never writes to GitHub. This script does. Labels and
duplicate numbers come from allow-lists. The model's reply is posted only if `clean_reply` accepts all of it, and
that check allows rather than blocks: plain text, bare links to the docs site or this repo's issues, and inline
code that is a single path or name. A reply that fails is dropped whole. A bug report that is missing details gets
the fixed request for them after the reply, or on its own.

Labels:
    needs reply       someone other than the owner is waiting on the owner. The owner's next comment, or closing
                      the issue, clears it.
    waiting response  the bot asked the issue's author for details. The author's next comment swaps it for
                      needs reply; `.github/workflows/stale.yml` closes the issue if they never answer.

The workflow's jobs can overlap for one issue, and a newer comment cancels a waiting run, so each run reads the
issue as it is now and makes good what an earlier run missed.

Usage (from .github/workflows/triage.yml):
    issue_bot.py new      env RESULT (the model's JSON), NUMBER, REPO, AUTHOR_ASSOCIATION
    issue_bot.py comment  env NUMBER, REPO, AUTHOR_ASSOCIATION (the comment author's), ISSUE_AUTHOR,
                          COMMENT_AUTHOR (logins)
    issue_bot.py closed   env NUMBER, REPO
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field

TOPIC_LABELS = ("bug", "enhancement", "question", "documentation")
NEEDS_REPLY = "needs reply"
WAITING = "waiting response"
STALE = "stale"
MAX_TOPIC_LABELS = 2
MAX_DUPLICATES = 3

FOOTER = "\n\n<sub>Automatic first look. The maintainer reads every issue and will follow up.</sub>\n"
MAX_REPLY_CHARS = 800
# Whitespace-separated words that look like a link must be one of these, exactly.
ALLOWED_LINK = re.compile(
    r"https://shortlistapp\.dev(?:/[a-z0-9-]+)*/?(?:#[a-z0-9-]+)?"
    r"|https://github\.com/stevezau/shortlist/(?:issues|pull|discussions)/\d+"
)
LINK_MARKERS = ("://", "//", "www.", "\\", "%")
# Inline code may only be a bare identifier, or a repo path (optionally at a line) under the app or docs.
ALLOWED_CODE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|(?:shortlist|web|docs)/[A-Za-z0-9_./-]+(?::\d+(?:-\d+)?)?")
# Outside inline code and allowed links, nothing may look like a domain or file name (a download source).
DOMAIN_LIKE = re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")
# An indented line is a code block in Markdown.
INDENTED_LINE = re.compile(r"^(?:\t| {4,})\S", re.MULTILINE)
# Anything here drops the reply. Markdown links, images and HTML need [ ] < >; mentions and entities need @ and &.
REJECT_REPLY = re.compile(
    r"[\[\]<>@&]|```|~~~"
    r"|sk-ant-|gh[pousr]_|github_pat_|xox[abp]-|AKIA|javascript:|data:|vbscript:"
    r"|\b(?:curl|wget|sudo|bash|zsh|powershell|iex|chmod|npx|pipx|uvx|podman|ghcr\.io|docker\.io)\b"
    # A package or image to fetch: install/pull/clone followed by a name with - _ . or / in it.
    r"|\b(?:install|pull|clone)\s+[\w.-]*[-_./][\w./-]*|\|\s*sh\b|\bsh\s+-c\b|\brm\s+-"
    r"|\bdocker\s+(?:run|pull|exec|compose|load)\b|\bpip3?\s+install\b|\b(?:npm|pnpm|yarn)\s+(?:i|install|add|dlx)\b"
    r"|\bpython3?\s+-|\bnode\s+-e\b|\bgit\s+clone\b|\b(?:apt|apt-get|brew)\s+install\b"
    r"|[\w.-]+/[\w.-]+#\d"
    # A commit hash: GitHub links it under this repo, and a fork's commit shows there too.
    r"|\b[0-9a-f]{7,40}\b"
    # An IP address, or a dot lookalike that would dodge DOMAIN_LIKE.
    r"|\b\d{1,3}(?:\.\d{1,3}){3}\b|[\uff0e\u3002\uff61\u2024]",
    re.IGNORECASE,
)

# Advice that can cost someone their rows and history. On #323 the bot said to start with an empty config folder.
_NEAR = r"(?:[^.\n]|\.(?=\S)){0,40}"  # the rest of the sentence; the dot in v1.2 doesn't end it
LOSES_DATA = re.compile(
    rf"\b(?:empty|fresh|blank|clean|new|different)\b{_NEAR}\b(?:config|database|volume|folder|directory|install\w*)\b"
    rf"|\b(?:delet|wip|eras|reset|re-?creat|re-?install|uninstall|downgrad)\w*{_NEAR}"
    r"\b(?:config|database|db|volume|folder|directory|library|libraries|shortlist|plex|collections?)\b"
    rf"|\b(?:remov(?:e|ing)|mov(?:e|ing)|clear(?:ing)?|drop(?:ping)?|renam(?:e|ing)){_NEAR}"
    r"\b(?:config|database|db|volume|folder|directory)\b"
    r"|\b(?:roll(?:ing)? back|start(?:ing)? (?:over|again|from scratch))\b",
    re.IGNORECASE,
)

MISSING_ASKS = {
    "version": "Your Shortlist version. It's at the bottom of the app's sidebar.",
    "plex_version": "Your Plex Media Server version.",
    "diagnostics": "The diagnostics report: in Shortlist, open **Have an issue?** and copy the full report.",
    "logs": (
        "The log lines from when it went wrong: open **Runs**, pick the run and use its copy button. Tokens are"
        " removed, but check before posting."
    ),
    "steps": "What you did, what you expected, and what happened instead.",
}


@dataclass
class Actions:
    """What to change on one issue."""

    add_labels: list[str] = field(default_factory=list)
    remove_labels: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)


def missing_details_text(missing: list[str]) -> str:
    """The fixed request for details, one bullet per key in `missing` (all must be MISSING_ASKS keys)."""
    asks = "\n".join(f"- {MISSING_ASKS[key]}" for key in missing)
    return f"Thanks for reporting this. To look into it, please add:\n\n{asks}"


def duplicate_text(numbers: list[int]) -> str:
    """The fixed possible-duplicate note. GitHub shows each linked issue's title and state."""
    links = "".join(f"- #{n}\n" for n in numbers)
    return (
        f"This might be the same as:\n\n{links}\n"
        "If it is, add your details there so they're in one place. If it's different, say how."
    )


def compose(parts: list[str]) -> str:
    """One comment from its parts, with the footer."""
    return "\n\n".join(parts) + FOOTER


def _bad_character(text: str) -> bool:
    # Zero-width, bidi and other invisible format characters can hide a word from REJECT_REPLY.
    return any(unicodedata.category(ch) == "Cf" or (unicodedata.category(ch) == "Cc" and ch != "\n") for ch in text)


def _links_allowed(text: str) -> bool:
    for word in text.split():
        core = word.strip(".,;:!?()'\"*_`")
        if any(marker in word.lower() for marker in LINK_MARKERS) and not ALLOWED_LINK.fullmatch(core):
            return False
    return True


def _code_allowed(text: str) -> bool:
    if text.count("`") % 2:
        return False
    spans = text.split("`")[1::2]
    return all(ALLOWED_CODE.fullmatch(span) and ".." not in span for span in spans)


def _prose_allowed(text: str) -> bool:
    prose = ALLOWED_LINK.sub(" ", "".join(text.split("`")[0::2]))
    return not INDENTED_LINE.search(text) and not DOMAIN_LIKE.search(prose)


def clean_reply(reply: object) -> str | None:
    """The model's reply if it is safe to post as-is, else None. Never edits it: a reply is posted whole or not.

    Args:
        reply: The model's `reply` value, possibly malformed.

    Returns:
        The stripped reply, or None unless it is non-empty, within MAX_REPLY_CHARS, free of invisible characters
        and of everything in REJECT_REPLY and LOSES_DATA, its links all match ALLOWED_LINK, its inline code all matches
        ALLOWED_CODE, no line is indented as code, and nothing else looks like a domain or file name.
    """
    if not isinstance(reply, str):
        return None
    text = reply.strip()
    if not text or len(text) > MAX_REPLY_CHARS or _bad_character(text) or REJECT_REPLY.search(text):
        return None
    if LOSES_DATA.search(text) or not _links_allowed(text) or not _code_allowed(text) or not _prose_allowed(text):
        return None
    return text


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _unique(items: list) -> list:
    return list(dict.fromkeys(items))


def plan_new_issue(
    result: dict,
    *,
    number: int,
    is_owner: bool,
    known_issues: set[int],
    is_closed: bool = False,
    owner_replied: bool = False,
    author_replied: bool = False,
) -> Actions:
    """Turn the model's answer for a new issue into label changes and at most one comment.

    Args:
        result: The model's structured output: `labels`, `missing`, `duplicates` and `reply`. Any may be malformed.
        number: This issue's number.
        is_owner: The repository owner opened it. Owner issues get topic labels only.
        known_issues: Every issue number in the repository (pull requests excluded).
        is_closed: The issue was closed while the model ran. Topic labels only.
        owner_replied: The owner has already commented. Topic labels only.
        author_replied: The author has commented since opening it, so they are not asked for details.

    Returns:
        The changes to make.
    """
    labels = _unique([name for name in _strings(result.get("labels")) if name in TOPIC_LABELS])[:MAX_TOPIC_LABELS]
    actions = Actions(add_labels=list(labels))
    if is_owner or is_closed or owner_replied:
        return actions

    missing = _unique([key for key in _strings(result.get("missing")) if key in MISSING_ASKS])
    asking = "bug" in labels and bool(missing) and not author_replied
    actions.add_labels.append(WAITING if asking else NEEDS_REPLY)

    parts: list[str] = []
    reply = clean_reply(result.get("reply"))
    if reply:
        parts.append(reply)
    # Never left to the model: `waiting response` closes the issue if the author doesn't answer.
    if asking:
        parts.append(missing_details_text(missing))

    raw = result.get("duplicates")
    candidates = raw if isinstance(raw, list) else []
    # bool is an int subclass; True would otherwise read as issue #1.
    duplicates = _unique([n for n in candidates if type(n) is int and n != number and n in known_issues])
    if duplicates[:MAX_DUPLICATES]:
        parts.append(duplicate_text(duplicates[:MAX_DUPLICATES]))

    if parts:
        actions.comments.append(compose(parts))
    return actions


def plan_comment(*, is_owner: bool, is_issue_author: bool, labels: set[str], author_replied: bool = False) -> Actions:
    """Move the reply labels when a person comments on an open issue.

    Args:
        is_owner: The repository owner wrote the comment.
        is_issue_author: The comment's author opened the issue.
        labels: The issue's current label names.
        author_replied: The issue's author has commented since the bot started waiting on them.

    Returns:
        The changes to make. Never a comment.
    """
    answered = [name for name in (WAITING, STALE) if name in labels] if is_issue_author or author_replied else []
    if is_owner:
        return Actions(remove_labels=([NEEDS_REPLY] if NEEDS_REPLY in labels else []) + answered)
    return Actions(add_labels=[] if NEEDS_REPLY in labels else [NEEDS_REPLY], remove_labels=answered)


def plan_closed(*, labels: set[str]) -> Actions:
    """Clear the alert when an issue closes, so `needs reply` lists only open work.

    The comment job skips closed issues, so closing with a comment would otherwise leave the label behind.

    Args:
        labels: The issue's current label names.

    Returns:
        The changes to make. Never a comment.
    """
    return Actions(remove_labels=[NEEDS_REPLY] if NEEDS_REPLY in labels else [])


def gh_commands(actions: Actions, *, repo: str, number: int) -> list[tuple[list[str], str | None]]:
    """The gh invocations for a plan, each with the text to send on stdin, if any."""
    commands: list[tuple[list[str], str | None]] = []
    edit = ["gh", "issue", "edit", str(number), "-R", repo]
    if actions.add_labels:
        edit += ["--add-label", ",".join(actions.add_labels)]
    if actions.remove_labels:
        edit += ["--remove-label", ",".join(actions.remove_labels)]
    if actions.add_labels or actions.remove_labels:
        commands.append((edit, None))
    for body in actions.comments:
        commands.append((["gh", "issue", "comment", str(number), "-R", repo, "--body-file", "-"], body))
    return commands


def _read(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def _known_issues(repo: str) -> set[int]:
    out = _read("issue", "list", "-R", repo, "--state", "all", "--limit", "5000", "--json", "number")
    return {item["number"] for item in json.loads(out)}


def _current_labels(repo: str, number: int) -> set[str]:
    # Read now, not from the event: a queued run's payload can predate the run that just moved the labels.
    out = _read("issue", "view", str(number), "-R", repo, "--json", "labels", "--jq", "[.labels[].name]")
    return set(json.loads(out))


def _replies_so_far(repo: str, number: int) -> dict[str, bool]:
    """What has happened to a new issue while the model ran, as plan_new_issue's keyword arguments."""
    issue = json.loads(_read("issue", "view", str(number), "-R", repo, "--json", "state,author,comments"))
    return {
        "is_closed": issue["state"] == "CLOSED",
        "owner_replied": any(c["authorAssociation"] == "OWNER" for c in issue["comments"]),
        "author_replied": any(c["author"]["login"] == issue["author"]["login"] for c in issue["comments"]),
    }


def _author_replied_since_waiting(repo: str, number: int, author: str) -> bool:
    issue = f"repos/{repo}/issues/{number}"
    waited = f'.[] | select(.event == "labeled" and .label.name == "{WAITING}") | .created_at'
    since = max(_read("api", "--paginate", f"{issue}/events", "--jq", waited).split(), default=None)
    if since is None:
        return False
    rows = _read("api", "--paginate", f"{issue}/comments", "--jq", ".[] | [.created_at, .user.login] | @tsv")
    # Both timestamps are GitHub's UTC form (2020-01-02T10:00:00Z), which sorts as text.
    return any(login == author and at > since for at, login in (row.split("\t") for row in rows.splitlines()))


def main(argv: list[str]) -> int:
    """Run one subcommand against the issue named in the environment."""
    if len(argv) != 2 or argv[1] not in ("new", "comment", "closed"):
        print(__doc__, file=sys.stderr)
        return 2
    repo = os.environ["REPO"]
    number = int(os.environ["NUMBER"])
    is_owner = os.environ.get("AUTHOR_ASSOCIATION") == "OWNER"

    if argv[1] == "new":
        try:
            result = json.loads(os.environ.get("RESULT") or "{}")
        except json.JSONDecodeError:
            result = {}
        if not isinstance(result, dict):
            result = {}
        actions = plan_new_issue(
            result, number=number, is_owner=is_owner, known_issues=_known_issues(repo), **_replies_so_far(repo, number)
        )
    elif argv[1] == "closed":
        actions = plan_closed(labels=_current_labels(repo, number))
    else:
        author = os.environ.get("ISSUE_AUTHOR", "")
        labels = _current_labels(repo, number)
        actions = plan_comment(
            is_owner=is_owner,
            is_issue_author=author == os.environ.get("COMMENT_AUTHOR", "-"),
            labels=labels,
            author_replied=WAITING in labels and _author_replied_since_waiting(repo, number, author),
        )

    print(f"#{number}: add {actions.add_labels}, remove {actions.remove_labels}, {len(actions.comments)} comment(s)")
    for command, stdin in gh_commands(actions, repo=repo, number=number):
        subprocess.run(command, input=stdin, check=True, text=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
