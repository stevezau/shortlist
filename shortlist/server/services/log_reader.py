"""Read, redact, and package the rotating log file for the in-app Logs view.

The whole point of this view is that a user can hand their logs to someone else — that is what the
"copy" and "download" buttons are for, and it is exactly what a beta user did in issue #1. So
everything served here goes through `scrub()` first — an alias for `http_retry.redact()`, which
covers every credential shape we know of: a query-param token, a header form, a Bearer credential, a
JSON-shaped field, or a provider API key. The two used to be separate ladders of different strength
(`redact()` matched only the query-param form); they were merged so the ladder guarding a 502 detail
or an `events` row is exactly as strong as the one guarding this view.

Credentials are only half of it, though: a log file is also the densest source of ADDRESSES in the
product — one line per PMS call, for the life of the file — and `scrub` never touched those. The
`download` export therefore adds two more passes (see `build_zip`). The live view deliberately does
not: it renders on the owner's own screen, where their own server's address is what makes a log line
readable.

Over-redaction is fine. A leaked token is not (plex-safety rule 9).
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from shortlist.engine.clients.http_retry import redact
from shortlist.logging_config import LOG_LEVELS
from shortlist.server.services.redaction import redact_all

# Loguru's default line, which is what the file sink writes:
#   2026-07-21 19:06:47.886 | INFO     | shortlist.server.db.session:run_migrations:99 - message
_LINE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}[.,]\d+)\s\|\s"
    r"(?P<level>[A-Z]+)\s*\|\s(?P<source>\S*?)\s-\s(?P<message>.*)$"
)

# Every credential shape now lives in `http_retry.redact()` (plex-safety rule 9); this is a plain
# alias kept so callers here read `scrub()`, the name that describes what a log line needs.
scrub = redact


@dataclass(frozen=True)
class LogLine:
    """One parsed log entry. A traceback is folded into the entry it belongs to, not left orphaned."""

    ts: str | None
    level: str
    source: str
    message: str

    def as_dict(self) -> dict:
        return {"ts": self.ts, "level": self.level, "source": self.source, "message": self.message}


def log_files(config_dir: Path) -> list[Path]:
    """The live log plus its rotated siblings, newest last."""
    logs = config_dir / "logs"
    if not logs.is_dir():
        return []
    dated = []
    for path in logs.glob("*.log"):
        try:
            if path.is_file():
                dated.append((path.stat().st_mtime, path))
        except OSError:  # rotation or retention took it between the listing and here
            continue
    return [path for _, path in sorted(dated)]


def _size(path: Path) -> int:
    """The file's size in bytes, or 0 when rotation has taken it."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def tail_text(path: Path, *, max_bytes: int = 4_000_000) -> str:
    """The last ``max_bytes`` of a file, starting at a line boundary.

    The file rotates at 10 MB, so reading it whole to show the last few hundred lines would mean
    holding 10 MB in memory per request. Seeking from the end keeps this flat regardless of size.
    A file that rotation takes mid-read reads as empty.
    """
    try:
        size = path.stat().st_size
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            if size > max_bytes:
                handle.seek(size - max_bytes)
                handle.readline()  # discard the partial line the seek landed inside
            return handle.read()
    except OSError:
        return ""


def parse(text: str) -> list[LogLine]:
    """Parse loguru output into entries, attaching continuation lines (tracebacks) to their entry."""
    entries: list[LogLine] = []
    for raw in text.splitlines():
        match = _LINE.match(raw)
        if match:
            entries.append(
                LogLine(
                    ts=match["ts"],
                    level=match["level"],
                    source=match["source"],
                    message=match["message"],
                )
            )
        elif entries and raw.strip():
            # A traceback frame or a wrapped message: it belongs to the entry above it. Dropping
            # these would throw away the stack trace, which is the most useful part of an error.
            previous = entries[-1]
            entries[-1] = LogLine(
                ts=previous.ts,
                level=previous.level,
                source=previous.source,
                message=f"{previous.message}\n{raw}",
            )
    return entries


def _at_least(level: str) -> set[str]:
    """Every level at or above ``level`` — "filter by level" conventionally means "and louder"."""
    start = LOG_LEVELS.index(level) if level in LOG_LEVELS else 0
    # CRITICAL is logged but is not a level the owner can pick (LOG_LEVELS), and nothing is louder.
    return {*LOG_LEVELS[start:], "CRITICAL"}


#: The quietest level taken as context around a match. DEBUG is excluded: it is so much of the file that the
#: lines either side of a warning would nearly all be request chatter.
_CONTEXT_FLOOR = "INFO"


def _with_context(entries: list[LogLine], hits: list[int], context: int) -> list[LogLine]:
    """The entries at ``hits`` and ``context`` entries either side of each, in file order and without repeats."""
    kept: set[int] = set()
    for i in hits:
        kept.update(range(max(0, i - context), min(len(entries), i + context + 1)))
    return [entries[i] for i in sorted(kept)]


def read_lines(config_dir: Path, *, level: str = "DEBUG", query: str = "", limit: int = 1000, context: int = 0) -> dict:
    """The most recent log entries, filtered, redacted, and newest-last.

    Args:
        config_dir: The app's config directory (its ``logs/`` subdirectory holds the files).
        level: Minimum level to include.
        query: Case-insensitive substring the message or source must contain.
        limit: Maximum matches to return (the newest are kept).
        context: Also keep this many entries either side of each match, taken from INFO and louder
            whatever they say. They are added after ``limit`` and are not counted in ``total_matched``.

    Returns:
        ``{"lines": [...], "total_matched": int, "truncated": bool, "file": str | None}``
    """
    files = log_files(config_dir)
    if not files:
        return {"lines": [], "total_matched": 0, "truncated": False, "file": None}
    # The page polls this every 3s while it is open, and scrubbing dominates the cost (~0.2s per
    # 4 MB, on the shared default executor the nightly run also uses). 1 MB is ~7000 entries — far
    # more than `limit` can show — so the idle poll costs a quarter as much. A SEARCH is different:
    # it is user-initiated, one-off, and the whole point is finding something further back, so it
    # gets the full window rather than quietly reporting "no matches" for a line 2 MB ago.
    wanted = _at_least(level)
    needle = query.strip().lower()

    surrounding = wanted | _at_least(_CONTEXT_FLOOR)

    def matches(e: LogLine) -> bool:
        return e.level in wanted and (not needle or needle in e.message.lower() or needle in e.source.lower())

    def scan(window: int) -> tuple[list[LogLine], list[int]]:
        entries = parse(scrub(tail_text(files[-1], max_bytes=window)))
        if context > 0:
            entries = [e for e in entries if e.level in surrounding]
        return entries, [i for i, e in enumerate(entries) if matches(e)]

    entries, matched = scan(4_000_000 if needle else 1_000_000)
    # The window is bytes, not lines: a run's DEBUG chatter can fill 1 MB with no INFO line in it,
    # and the Log tab then read "nothing logged yet" on a server that had just finished a run. An
    # empty quiet view pays for the wider read once instead of lying.
    if not matched and not needle and _size(files[-1]) > 1_000_000:
        entries, matched = scan(4_000_000)
    newest = matched[-limit:] if limit > 0 else matched
    kept = _with_context(entries, newest, max(context, 0))
    return {
        "lines": [e.as_dict() for e in kept],
        "total_matched": len(matched),
        "truncated": len(newest) < len(matched),
        "file": files[-1].name,
    }


def build_zip(config_dir: Path, literals: Mapping[str, str] = MappingProxyType({})) -> bytes:
    """Every log file, redacted, as a zip — what the operator attaches to a bug report.

    Redacted file-by-file rather than shipping the raw files: the export is the single most likely
    thing to end up in a public issue tracker. Two passes, because `scrub` only ever covered the
    first of them:

    1. credentials (`scrub`),
    2. this install's own identifiers, then addresses and machine ids by pattern (`redact_all`) — a
       log file is the densest source of these anywhere in the product, one line per PMS call for the
       life of the file.

    Args:
        config_dir: The instance's config directory, holding the log files.
        literals: This server's known identifiers, from `redaction.known_identifiers`. Defaulted so a
            caller with no session still gets the pattern pass rather than failing closed to none.

    Returns:
        The zip archive as bytes.
    """
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        files = log_files(config_dir)
        for path in files:
            try:
                body = scrub(path.read_text(encoding="utf-8", errors="replace"))
                archive.writestr(f"logs/{path.name}", redact_all(body, literals))
            except OSError as e:  # a file that vanished under rotation shouldn't sink the export
                # Redacted like everything else, and named rather than pathed: `OSError.__str__`
                # carries the absolute path, which on a non-Docker install is a home directory and an
                # OS username. This branch was the one writer into the zip with no passes at all.
                archive.writestr(
                    f"logs/{path.name}.unreadable.txt",
                    redact_all(f"could not read {path.name}: {type(e).__name__}", literals),
                )
        if not files:
            archive.writestr("logs/EMPTY.txt", "No log files were found in this instance's config directory.")
    return buffer.getvalue()
