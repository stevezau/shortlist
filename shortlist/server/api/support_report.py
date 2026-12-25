"""Building a pasteable support report: aligned sections, with secrets and addresses scrubbed out."""

from __future__ import annotations

import textwrap
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import UTC, datetime
from types import MappingProxyType

import shortlist
from shortlist.engine.clients.http_retry import redact
from shortlist.server.services import plex_reachability

# Under these names because the tools' tests replace them on this module.
from shortlist.server.services.redaction import describe_failure, redact_all

#: Copy blocks are pasted into Discord, Reddit and GitHub, all of which mangle or truncate wide
#: text. Everything rendered here stays inside this many columns.
_WIDTH = 76


# --------------------------------------------------------------------------------------------
# plain-text rendering
# --------------------------------------------------------------------------------------------


def scrub_text(s: str) -> str:
    """Strip anything credential-shaped out of a string before it reaches a client.

    Belt and braces for rule 9. No tool here renders a token deliberately — plexapi and PlexTvClient
    both send it as a header — but these responses quote EXCEPTION MESSAGES, and an HTTP client's
    error carries the URL and sometimes the headers it called with. One library that puts a
    credential in a query string, now or later, would leak it into a public GitHub issue.

    Applied in TWO places, which is the point: `Block` (so every copy block is covered) and `fail_block`
    (so every error string that reaches the JSON is too). The JSON matters as much as the block —
    `issue.tsx` prints `checks[].detail` and `error` on screen verbatim.
    """
    # `redact_all` owns the literals-then-patterns order; see its docstring for why it is not the
    # other way round. `redact` is the one credential list, so this cannot drift from the privacy status
    # endpoint, which renders the same error strings outside support mode.
    return redact_all(redact(s), KNOWN_IDENTIFIERS.get())


def location_shape(value: str) -> str:
    """`http://192.168.1.10:32400` -> `http://<host>:32400`. Empty stays empty.

    For a setting whose value is an address (`FETCHED_URL_KEYS`): a report is destined for a public issue
    tracker, and a bare LAN URL hands over someone's network layout, while a `plex.direct` hostname embeds
    their server's machine id. The scheme and port are the only parts with diagnostic value.
    """
    from urllib.parse import urlsplit

    if not value:
        return ""
    try:
        parts = urlsplit(value)
        if not parts.scheme or not parts.netloc:
            return "<set>"
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://<host>{port}"
    except ValueError:
        return "<set>"


#: Identifiers this instance is KNOWN to have, set per request from the database.
#:
#: Pattern-matching alone has now missed the same machine id three times — `\b` fails after the `F`
#: of a `%2F` escape, so a URL-encoded `uri=server%3A%2F%2F<id>%2F…` in a log line sailed through. The
#: exact values are not a guess, so they are redacted as literals and the patterns are only the net
#: for ids belonging to something else. A ContextVar rather than a global: two reports can be building
#: at once, and one must never scrub with the other's values.
KNOWN_IDENTIFIERS: ContextVar[Mapping[str, str]] = ContextVar("KNOWN_IDENTIFIERS", default=MappingProxyType({}))


def fail_block(e: BaseException) -> str:
    """One exception-to-string conversion for the whole module, scrubbed.

    Every `except` here reports its failure as CONTENT rather than propagating it, so this is the
    single choke point every such string passes through. Formatting them inline is what let the JSON
    error fields bypass the scrubber that the copy blocks had.
    """
    return describe_failure(e, KNOWN_IDENTIFIERS.get())


class Block:
    """Accumulates the fixed-width report a tool hands to "Copy for support".

    Plain text rather than markdown on purpose: the destination is a Discord message or a Reddit
    comment, both of which mangle markdown tables and neither of which the reporter will think to
    wrap in a code fence.
    """

    def __init__(self, title: str) -> None:
        self._lines: list[str] = [f"=== Shortlist support · {title} ==="[:_WIDTH]]

    def kv(self, key: str, value: object) -> Block:
        """A labelled value. Wrapped under its own label rather than cut — a truncated value reads
        as a shorter fact, not as a missing one (a caught case ended a URL at "for url 'http")."""
        return self.line(f"{key:<14}{scrub_text(str(value))}")

    def line(self, s: str = "") -> Block:
        """A prose line, WRAPPED at the width rather than truncated.

        Table cells are cut to keep columns aligned, but a sentence must never be: a caught
        truncation read "…it has not appl", which is worse than useless in the one place a
        maintainer is relying on the words. Continuations keep the original indent so an indented
        detail line still reads as subordinate.
        """
        s = scrub_text(s)
        if len(s) <= _WIDTH:
            self._lines.append(s)
            return self
        indent = " " * (len(s) - len(s.lstrip()))
        self._lines.extend(textwrap.wrap(s, width=_WIDTH, subsequent_indent=indent, break_long_words=False) or [""])
        return self

    def rule(self) -> Block:
        self._lines.append("-" * 46)
        return self

    def table(self, headers: list[str], rows: list[list[str]], widths: list[int]) -> Block:
        """A space-aligned table. Values longer than their column are truncated rather than wrapped —
        a ragged column breaks the alignment that makes these readable at a glance in chat."""
        self._lines.append("".join(h[:w].ljust(w + 2) for h, w in zip(headers, widths, strict=True))[:_WIDTH])
        for row in rows:
            self._lines.append(
                "".join(scrub_text(str(c))[:w].ljust(w + 2) for c, w in zip(row, widths, strict=True))[:_WIDTH].rstrip()
            )
        return self

    def render(self) -> str:
        return "\n".join([*self._lines, "=== end ==="])


def report_stamp(block: Block) -> Block:
    """The provenance every block carries. Read without the screen that produced it, a block is
    useless unless it says which build, which database and when — so this is not optional."""
    return (
        block.kv("version", shortlist.__version__)
        .kv("generated", datetime.now(UTC).isoformat(timespec="seconds"))
        # `localhost` and the host's own addresses mean something different from inside one.
        .kv("container", "yes" if plex_reachability.in_container() else "no")
    )
