"""Which reviewers a diff needs: one set of rules for CI and local use (stdlib only, Python 3.9+).

Run `python3 .claude/hooks/review_paths.py [BASE]` to list what the current branch needs, or
`python3 .claude/hooks/review_paths.py BASE...HEAD` for a commit that isn't checked out.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

MODULES = ("shortlist/engine/", "shortlist/server/", "web/", "scripts/", ".github/")
ARCHITECTURE_LINES = 500
ARCHITECTURE_MODULES = 3
UNTRACKED_CHUNK = 1 << 16
UNTRACKED_MAX_BYTES = 1 << 26  # past 64 MiB an untracked file is counted by what was read

# Not counted toward the architecture review: tests, prose and files a tool generates.
UNCOUNTED_PREFIXES = ("tests/", "docs/")
UNCOUNTED_FILES = ("web/src/lib/api-schema.d.ts", "web/openapi.snapshot.json")
UNCOUNTED_SUFFIXES = (".md", ".lock", "pnpm-lock.yaml", "package-lock.json")

# `git diff --attr-source=<empty tree>` reads no .gitattributes, so a pull request can't mark its own files
# `-diff` (numstat then shows them as binary: 0 lines) or give them a diff driver.
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
IGNORE_ATTRIBUTES = ["--attr-source=" + EMPTY_TREE]


def merge_base(repo: Path, base: str, head: str = "HEAD") -> str | None:
    """The commit `head` and `base` last share; None when git can't say or there is more than one.

    With two, a diff from either can hide a change the merge would make, such as a revert of what `base` did since.
    Merging `base` into `head` leaves one.
    """
    command = ["git", "merge-base", "--all", head, base]
    try:
        done = subprocess.run(command, cwd=repo, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    shared = done.stdout.split()
    return shared[0] if done.returncode == 0 and len(shared) == 1 else None


def _untracked_lines(repo: Path, path: str) -> int:
    """Lines in an untracked regular file; a link, FIFO, device, binary or unreadable file counts as 0.

    The file is read in chunks up to UNTRACKED_MAX_BYTES, so a huge file can't stall the gate. O_NOFOLLOW and
    O_NONBLOCK mean a link swapped in after the lstat isn't followed and a FIFO can't block the open.
    """
    full = repo / path
    try:
        if not stat.S_ISREG(os.lstat(full).st_mode):
            return 0
        fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return 0
    lines = read = 0
    last = b"\n"
    try:
        with os.fdopen(fd, "rb") as handle:
            while read < UNTRACKED_MAX_BYTES and (chunk := handle.read(UNTRACKED_CHUNK)):
                if b"\0" in chunk:
                    return 0
                read += len(chunk)
                lines += chunk.count(b"\n")
                last = chunk[-1:]
    except OSError:
        return 0
    return lines + (last != b"\n")


def diff_stats(repo: Path, base: str, head: str | None = None) -> dict[str, int] | None:
    """Changed lines per file since the merge base with `base`; None when git can't say.

    Without `head` the diff runs to the working tree and includes untracked files. With it, the diff is between
    the two commits alone. Renames count as a delete plus an add, and a binary file as 0 lines.
    """
    point = merge_base(repo, base, head or "HEAD")
    if point is None:
        return None
    try:
        diff = subprocess.run(
            [
                "git",
                *IGNORE_ATTRIBUTES,
                "diff",
                "--numstat",
                "-z",
                "--no-renames",
                "--no-ext-diff",
                "--no-textconv",
                point,
                *([head] if head else []),
                "--",
            ],
            cwd=repo,
            capture_output=True,
            timeout=120,
        )
        untracked = b""
        if head is None:
            listing = subprocess.run(
                ["git", "ls-files", "--others", "--exclude-standard", "-z"], cwd=repo, capture_output=True, timeout=60
            )
            if listing.returncode != 0:
                return None
            untracked = listing.stdout
    except (OSError, subprocess.SubprocessError):
        return None
    if diff.returncode != 0:
        return None
    stats: dict[str, int] = {}
    for record in diff.stdout.decode("utf-8", errors="replace").split("\0"):
        if not record:
            continue
        added, _, rest = record.partition("\t")
        deleted, _, path = rest.partition("\t")
        stats[path] = int(added) + int(deleted) if added.isdigit() and deleted.isdigit() else 0
    for raw in untracked.split(b"\0"):
        if raw:
            path = raw.decode("utf-8", errors="replace")
            stats[path] = _untracked_lines(repo, path)
    return stats


def _counted(path: str) -> bool:
    return not (path.startswith(UNCOUNTED_PREFIXES) or path in UNCOUNTED_FILES or path.endswith(UNCOUNTED_SUFFIXES))


def _needs_architecture_review(stats: dict[str, int]) -> bool:
    counted = {path: lines for path, lines in stats.items() if _counted(path)}
    modules = {module for path in counted for module in MODULES if path.startswith(module)}
    return sum(counted.values()) >= ARCHITECTURE_LINES or len(modules) >= ARCHITECTURE_MODULES


AGENT_INSTRUCTIONS = re.compile(r"(?i)^(agents|claude|gemini)(\.[\w-]+)?\.md$")


def _is_docs(path: str) -> bool:
    """Prose a docs review covers: Markdown outside the agent folders, except files that instruct an agent."""
    if path.startswith((".claude/", ".agents/")) or path == ".github/copilot-instructions.md":
        return False
    if AGENT_INSTRUCTIONS.match(path.rsplit("/", 1)[-1]):
        return False
    return path.endswith(".md")


# CI runs safety-review on Opus for a change under these prefixes. It approximates AGENTS.md's Opus triggers
# (privacy, share filters, Plex and plex.tv writes, migrations, auth, secrets and tokens, watch history and
# identity) and leans toward Opus when unsure.
OPUS_SAFETY_PATHS = (
    "shortlist/engine/plex/privacy.py",
    "shortlist/engine/plex/delivery.py",
    "shortlist/engine/rows/titles.py",
    "shortlist/engine/rows/targets.py",
    "shortlist/engine/rows/posters.py",
    "shortlist/engine/pipeline.py",
    "shortlist/engine/plex/indexes.py",
    "shortlist/engine/run_inputs.py",
    "shortlist/engine/plex/shelf_order.py",
    # rows/personal.py and the modules split out of it.
    "shortlist/engine/rows/personal.py",
    "shortlist/engine/rows/settings.py",
    "shortlist/engine/rows/watched.py",
    "shortlist/engine/rows/seeds.py",
    "shortlist/engine/rows/pools.py",
    "shortlist/engine/rows/trace.py",
    "shortlist/engine/rows/cadence.py",
    "shortlist/engine/rows/order.py",
    "shortlist/engine/rows/demand.py",
    "shortlist/engine/rows/picking.py",
    "shortlist/engine/rows/delivery.py",
    "shortlist/engine/rows/shared.py",
    "shortlist/engine/rows/requested.py",
    "shortlist/engine/watching/history.py",
    "shortlist/engine/plex/group_labels.py",
    "shortlist/engine/plex/filter_flush.py",
    "shortlist/engine/watching/discover_watched.py",
    "shortlist/engine/watching/replica.py",
    "shortlist/engine/rows/watchlist.py",
    "shortlist/engine/clients/",
    "shortlist/server/db/",
    "shortlist/server/auth.py",
    "shortlist/server/oidc.py",
    "shortlist/server/sso_store.py",
    "shortlist/server/assistant_auth/",
    "shortlist/server/services/settings/secrets.py",
    "shortlist/server/settings_store.py",
    "shortlist/server/services/people/privacy_status.py",
    "shortlist/server/services/rows/collection_reconcile.py",
    "shortlist/server/services/rows/title_clashes.py",
    "shortlist/server/services/jobs.py",
    "shortlist/server/services/job_catalog.py",
    "shortlist/server/services/people/user_sync.py",
    "shortlist/server/services/trailers/played.py",
    "shortlist/server/services/watching/cache.py",
    "shortlist/server/services/watching/events.py",
    "shortlist/server/services/watching/identity.py",
    "shortlist/server/services/watching/stream.py",
    "shortlist/server/services/watching/sync.py",
    "shortlist/server/services/people/watching_account.py",
    "shortlist/server/services/convergence.py",
    "shortlist/server/services/setup/server_link.py",
    "shortlist/server/services/setup/server_replace.py",
    "shortlist/server/services/setup/old_server_records.py",
    "shortlist/server/services/setup/uninstall.py",
    "shortlist/server/api/privacy.py",
    "shortlist/server/api/setup.py",
    "shortlist/server/api/sso.py",
    "shortlist/server/api/support.py",
    "shortlist/server/api/support_models.py",
    "shortlist/server/api/support_report.py",
    "shortlist/server/api/support_schedule.py",
    "shortlist/server/api/system.py",
    "shortlist/server/api/watching_account.py",
    "shortlist/server/api/users.py",
    "shortlist/server/api/user_rows.py",
    "shortlist/server/api/collections.py",
)


def needs_opus_safety(paths: list[str]) -> bool:
    """Whether any changed path is one the safety review should read on Opus."""
    return any(path.startswith(OPUS_SAFETY_PATHS) for path in paths)


def reviewers_for(stats: dict[str, int]) -> list[str]:
    """The reviewers the changed files need, ordered code, safety, docs, architecture.

    Code review is the default for every path; only prose (see `_is_docs`) goes without it.
    """
    paths = list(stats)
    needed = []
    if any(not _is_docs(path) for path in paths):
        needed.append("code-review")
    if any(path.startswith(("shortlist/engine/", "shortlist/server/")) for path in paths):
        needed.append("safety-review")
    if any(
        _is_docs(path) or path.startswith("web/src/") or (path.startswith("docs/") and not path.endswith(".md"))
        for path in paths
    ):
        needed.append("docs-review")
    if _needs_architecture_review(stats):
        needed.append("architecture-review")
    return needed


def main(argv: list[str]) -> int:
    """Print the reviewers a diff needs, one per line.

    argv[0] is the base of the current branch's diff (default origin/dev), or a `BASE...HEAD` range.
    """
    spec = argv[0] if argv else "origin/dev"
    base, _, head = spec.partition("...")
    stats = diff_stats(Path.cwd(), base, head or None)
    if stats is None:
        fix = f"run `git fetch origin`, merge {base} in, or pass commits that exist"
        print(f"Can't diff {spec}: {fix}.", file=sys.stderr)
        return 1
    opus = needs_opus_safety(list(stats))
    for reviewer in reviewers_for(stats):
        print("safety-review (opus)" if reviewer == "safety-review" and opus else reviewer)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
