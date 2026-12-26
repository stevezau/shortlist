"""The invisible title marker: how a collection is told to be Shortlist's, and whose it is.

A leaf module with no imports from the package, so both delivery and the Plex client can use it. The format
cannot change: every row on every server carries it.
"""

from __future__ import annotations

# Zero-width space / zero-width non-joiner. Both render as nothing. A 0 bit and a 1 bit.
MARKER_CHARS = ("\u200b", "\u200c")
#: One character per bit of a 64-bit Plex account id.
MARKER_LENGTH = 64


def row_marker(plex_account_id: int) -> str:
    """An invisible per-account suffix that makes a row's title unique within its library.

    A Plex collection is a TAG on items, keyed by TITLE within a library — not an independent bag
    with its own membership. Two rows sharing a title in one library are therefore ONE membership,
    and every user's row shows the union of everyone's picks: on a live server a film picked for a
    single user turned up in another user's row, carrying one collection tag (a large production server, 2026-07-13).
    "Picked for You" has to mean picked for YOU, so the titles must differ.

    They must also LOOK identical — nobody wants their own name stapled to their row — so the
    difference is invisible: the account id, written in zero-width characters. Verified against a
    real PMS: the suffix survives the round trip, and two titles differing only by it have separate
    memberships.

    The encoding is injective over the full 64-bit id, so distinct accounts always get distinct
    markers. Truncating it would quietly reintroduce the bug for any two ids congruent modulo the
    cutoff — a collision no test could see.
    """
    return "".join(MARKER_CHARS[(plex_account_id >> bit) & 1] for bit in range(MARKER_LENGTH))


def has_marker(title: str) -> bool:
    """Whether a title ends with a valid Shortlist marker — proof the collection is ours even when its
    ``shortlist_*`` label is missing (an orphan from an interrupted run). No other tool produces a
    64-char zero-width suffix, so this is a safe ownership test (plex-safety rule 4)."""
    suffix = title[-MARKER_LENGTH:]
    return len(suffix) == MARKER_LENGTH and all(c in MARKER_CHARS for c in suffix)


def strip_marker(title: str) -> str:
    """A collection's human title with the invisible per-account marker removed — for display in
    audits and for matching a delivered display name against what Plex stores.

    The marker is ALWAYS exactly `MARKER_LENGTH` marker-chars (``row_marker``), so strip that fixed-width
    suffix rather than every trailing invisible char — a human title that legitimately ends in one is kept.
    """
    return title[:-MARKER_LENGTH] if has_marker(title) else title


def marker_account(title: str) -> int | None:
    """Decode the Plex account id a marker encodes (inverse of ``row_marker``), or None if unmarked —
    so an unlabelled orphan can still be attributed to a user in the audit trail."""
    if not has_marker(title):
        return None
    return sum((1 << bit) for bit, c in enumerate(title[-MARKER_LENGTH:]) if c == MARKER_CHARS[1])


def log_title(title: str) -> str:
    """A collection title fit for a log line, never for matching or writing to Plex.

    The marker is 64 invisible characters, so two people's rows look identical in a log. This prints the
    account id it encodes instead.
    """
    account = marker_account(title)
    return title if account is None else f"{strip_marker(title)} [acct {account}]"
