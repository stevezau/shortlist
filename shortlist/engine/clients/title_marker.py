"""The invisible per-account suffix on a row's title, which also marks a collection as Shortlist's.

The alphabet and the length are in titles on live servers: changing either orphans every row.
"""

from __future__ import annotations

#: Zero-width space and zero-width non-joiner, one per bit of the account id. Both render as nothing.
_INVISIBLE = ("\u200b", "\u200c")
_MARKER_BITS = 64


def row_marker(plex_account_id: int) -> str:
    """The suffix that makes one account's row title unique within its library.

    A Plex collection is a tag keyed by title, so two rows with one title in a library are one membership.
    All 64 bits of the id are written: a truncated id would give two accounts the same title.
    """
    return "".join(_INVISIBLE[(plex_account_id >> bit) & 1] for bit in range(_MARKER_BITS))


def has_marker(title: str) -> bool:
    """Whether a title ends in a marker, which is proof the collection is ours even with no label."""
    suffix = title[-_MARKER_BITS:]
    return len(suffix) == _MARKER_BITS and all(c in _INVISIBLE for c in suffix)


def strip_marker(title: str) -> str:
    """The title without its marker. Exactly the marker's width, so a title's own invisible ending stays."""
    return title[:-_MARKER_BITS] if has_marker(title) else title


def marker_account(title: str) -> int | None:
    """The Plex account id the title's marker encodes, or None if it carries none."""
    if not has_marker(title):
        return None
    return sum((1 << bit) for bit, c in enumerate(title[-_MARKER_BITS:]) if c == _INVISIBLE[1])


def log_title(title: str) -> str:
    """A collection title fit for a log line, never for matching or writing to Plex.

    The marker is 64 invisible characters, so two people's rows look identical in a log. This prints the
    account id it encodes instead.
    """
    account = marker_account(title)
    return title if account is None else f"{strip_marker(title)} [acct {account}]"
