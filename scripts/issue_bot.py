"""Applies the triage model's choices to an issue, and keeps the reply labels current as people comment.

The model reads untrusted issue text, has no tools and never writes to GitHub, and none of its words get there
either. It returns choices: a kind, issue numbers, docs pages and the names of missing details. This script checks
each against what the repository holds, drops the rest, and writes the reply from the fixed sentences below. A
filter on free text can't tell bad advice from good, so there is no free text.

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
import subprocess
import sys
from collections.abc import Collection
from dataclasses import dataclass, field

# What kind of issue it is, and the label each kind gets.
KIND_LABELS = {"bug": "bug", "feature": "enhancement", "question": "question", "docs": "documentation"}
NEEDS_REPLY = "needs reply"
WAITING = "waiting response"
STALE = "stale"
MAX_DUPLICATES = 3
MAX_PAGES = 2

DOCS_SITE = "https://shortlistapp.dev"
# README.md is not published, and the front page answers nothing.
NOT_PAGES = ("docs/README.md", "docs/index.md")

# Every sentence the bot can write, with MISSING_ASKS. All that is filled in is docs pages and issue numbers.
FOOTER = "\n\n<sub>Automatic first look. The maintainer reads every issue and will follow up.</sub>\n"
ASK_DETAILS = "Thanks for reporting this. To look into it, please add:"
PAGES_INTRO = {
    "question": "The answer may be here:",
    "feature": "Shortlist may already do this:",
}
# In the sentence, not a list: GitHub shows a listed issue's title, which a stranger can change at any time.
DUPLICATES = (
    "This might be the same as {numbers}. If it is, add your details there so they're in one place. If it's"
    " different, say how."
)
MISSING_ASKS = {
    "version": "Your Shortlist version. It's at the bottom of the app's sidebar.",
    "plex_version": "Your Plex Media Server version.",
    "diagnostics": (
        "The diagnostics report: in Shortlist, open **Have an issue?** and select **Copy the summary** at the bottom."
        " If it isn't there, select **Switch on the checks** first. It includes Plex usernames, so check it before"
        " posting."
    ),
    "logs": (
        "The log from when it went wrong: open **Runs**, pick the run and select **Download log**. Tokens are removed,"
        " but check it before posting."
    ),
    "steps": "What you did, what you expected, and what happened instead.",
}


@dataclass
class Actions:
    """What to change on one issue."""

    add_labels: list[str] = field(default_factory=list)
    remove_labels: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)


def _bullets(intro: str, items: list[str]) -> str:
    return intro + "\n\n" + "\n".join(f"- {item}" for item in items)


def compose(parts: list[str]) -> str:
    """One comment from its parts, with the footer."""
    return "\n\n".join(parts) + FOOTER


def _strings(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _unique(items: list) -> list:
    return list(dict.fromkeys(items))


def docs_pages() -> dict[str, str]:
    """Each published docs page: its path on the site, and its source file."""
    # git's index also lists the files a sparse checkout left out.
    listed = subprocess.run(["git", "ls-files", "docs/*.md"], check=True, capture_output=True, text=True).stdout
    sources = [path for path in listed.splitlines() if path not in NOT_PAGES]
    return {path.removeprefix("docs").removesuffix(".md") + "/": path for path in sources}


def valid_duplicates(value: object, *, number: int) -> list[int]:
    """The issue numbers in the model's `duplicates`, without this issue, at most MAX_DUPLICATES."""
    candidates = value if isinstance(value, list) else []
    # bool is an int subclass; True would otherwise read as issue #1.
    return _unique([n for n in candidates if type(n) is int and n > 0 and n != number])[:MAX_DUPLICATES]


def plan_new_issue(
    result: dict,
    *,
    number: int,
    is_owner: bool,
    pages: Collection[str],
    vetted: set[int],
    is_closed: bool = False,
    owner_replied: bool = False,
    author_replied: bool = False,
) -> Actions:
    """Turn the model's choices for a new issue into label changes and at most one comment.

    Args:
        result: The model's structured output: `kind`, `missing`, `duplicates`, `pages` and `feature_exists`.
            Any may be malformed; whatever isn't on a list below is dropped.
        number: This issue's number.
        is_owner: The repository owner opened it. Owner issues get their kind's label only.
        pages: The docs pages a reply may link, as paths on the site.
        vetted: The issues a reply may link: ones the owner has taken part in.
        is_closed: The issue was closed while the model ran. The kind's label only.
        owner_replied: The owner has already commented. The kind's label only.
        author_replied: The author has commented since opening it, so they are not asked for details.

    Returns:
        The changes to make.
    """
    kind = result.get("kind")
    if not isinstance(kind, str) or kind not in KIND_LABELS:
        kind = None
    actions = Actions(add_labels=[KIND_LABELS[kind]] if kind else [])
    if is_owner or is_closed or owner_replied:
        return actions

    named = _strings(result.get("missing"))
    missing = [ask for key, ask in MISSING_ASKS.items() if key in named]
    asking = kind == "bug" and bool(missing) and not author_replied
    actions.add_labels.append(WAITING if asking else NEEDS_REPLY)

    parts: list[str] = []
    if asking:
        parts.append(_bullets(ASK_DETAILS, missing))
    links = [f"{DOCS_SITE}{page}" for page in _unique(_strings(result.get("pages"))) if page in pages][:MAX_PAGES]
    if links and (kind == "question" or (kind == "feature" and result.get("feature_exists") is True)):
        parts.append(_bullets(PAGES_INTRO[kind], links))

    duplicates = [n for n in valid_duplicates(result.get("duplicates"), number=number) if n in vetted]
    if duplicates:
        parts.append(DUPLICATES.format(numbers=", ".join(f"#{n}" for n in duplicates)))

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


def _owner_took_part(repo: str, number: int) -> bool:
    """The owner opened issue `number` or commented on it. False for a pull request or a number that isn't there."""
    try:
        issue = json.loads(_read("issue", "view", str(number), "-R", repo, "--json", "url,author,comments"))
    except subprocess.CalledProcessError as error:
        print(f"Not linking #{number}: {error.stderr}", file=sys.stderr)
        return False
    people = [issue["author"]["login"], *(c["author"]["login"] for c in issue["comments"])]
    # The repository belongs to a person, so its name starts with their login.
    return "/issues/" in issue["url"] and repo.split("/")[0] in people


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
        except ValueError:
            result = {}
        if not isinstance(result, dict):
            result = {}
        actions = plan_new_issue(
            result,
            number=number,
            is_owner=is_owner,
            pages=docs_pages(),
            # A stranger could plant bad advice in one issue and have the bot send people to it.
            vetted={n for n in valid_duplicates(result.get("duplicates"), number=number) if _owner_took_part(repo, n)},
            **_replies_so_far(repo, number),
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
