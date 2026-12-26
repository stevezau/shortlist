"""What the ledger rows share: "Your requests" and "From your watchlist".

A ledger row is built from a per-person list read once a run (what they asked for, what they saved), not from a
candidate pool. These turn one person's eligible titles into the picks for one library section.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.models import MediaType, Pick, RowSpec

if TYPE_CHECKING:
    # rows/personal.py imports the ledger rows; a runtime import here would close the cycle.
    from shortlist.engine.rows.pools import RowPolicy


class LedgerTitle(Protocol):
    """A title a ledger row holds for one person: a request, or a watchlist entry."""

    @property
    def tmdb_id(self) -> int: ...

    @property
    def title(self) -> str: ...


def section_lookup(policy: RowPolicy, section: Any) -> tuple[MediaType, dict[int, int], frozenset[int]]:
    """A library section's media type, its tmdb_id -> rating key index, and its Agregarr trailer keys.

    The index keeps an Agregarr trailer for a title Plex has nothing else of (#151). On a row of things a person
    asked for or saved, that would hand them the trailer as the film, so callers treat a trailer key as absent.
    """
    ctx = policy.ctx
    kind = section_kind(section)
    return (
        kind,
        ctx.section_index.get(str(section.key), {}),
        ctx.plex.placeholder_keys(section.key, kind) or frozenset(),
    )


#: A ``selection`` entry's decision when a requests row was left as it was because not every source could be read.
SOURCES_UNREADABLE = "sources_unreadable"


def record_selection(
    policy: RowPolicy,
    spec: RowSpec,
    section: Any,
    *,
    decision: str,
    size: int,
    delivered: int,
    candidates: int,
    pick_order: str,
    **extra: Any,
) -> None:
    """Add one library section's ``selection`` entry to the person's trace, which the run page reads."""
    policy.report.trace.setdefault("selection", []).append(
        {
            "row": spec.slug,
            "library": getattr(section, "title", str(section.key)),
            "decision": decision,
            "size": size,
            "delivered": delivered,
            "candidates": candidates,
            "pick_order": pick_order,
            **extra,
        }
    )


def ledger_picks[T: LedgerTitle](
    policy: RowPolicy,
    kind: MediaType,
    keep: list[tuple[T, int]],
    rows: dict[int, dict],
    k: int,
    *,
    reason: Callable[[T], str],
    source: str,
) -> list[Pick]:
    """The picks a ledger row delivers into one section, from its eligible titles in row order.

    Drops what this person can't see, cuts to the row size and fetches the rest from Plex. Each dropped title's
    trace row in ``rows`` (keyed by tmdb_id) is marked ``hidden``, ``over_size`` or ``not_on_plex``, and each
    delivered one takes the title Plex gives it.

    Args:
        policy: The person's row policy: its visibility check and the run context.
        kind: The section's media type.
        keep: ``(title, rating key)`` for every eligible title, already in row order.
        rows: The section's trace rows, updated in place.
        k: The row size.
        reason: The line a pick shows under its title.
        source: The pick's source label.

    Returns:
        The picks, ranked from 1.
    """
    seen = policy.visible([key for _, key in keep]) if keep else None
    if seen is not None:
        for t, key in keep:
            if key not in seen:
                rows[t.tmdb_id]["result"] = "hidden"
        keep = [(t, key) for t, key in keep if key in seen]
    for t, _key in keep[k:]:
        rows[t.tmdb_id]["result"] = "over_size"
    keep = keep[:k]
    items, _missing = policy.ctx.plex.fetch_items([key for _, key in keep]) if keep else ([], [])
    by_key = {int(getattr(i, "ratingKey", 0)): i for i in items}
    picks: list[Pick] = []
    for t, key in keep:
        item = by_key.get(key)
        if item is None:
            rows[t.tmdb_id]["result"] = "not_on_plex"
            continue
        title = str(getattr(item, "title", "") or t.title)
        rows[t.tmdb_id]["title"] = title
        picks.append(
            Pick(
                tmdb_id=t.tmdb_id,
                rating_key=key,
                title=title,
                rank=len(picks) + 1,
                reason=reason(t),
                media_type=kind,
                sources=[source],
                year=getattr(item, "year", None),
            )
        )
    return picks


def is_watched(policy: RowPolicy, media_type: MediaType, tmdb_id: int) -> bool:
    """Whether this person has watched the title: a movie once, a show to its last episode."""
    if media_type is MediaType.MOVIE:
        return tmdb_id in policy.watched_movies
    viewed, total = policy.watched_shows.get(tmdb_id, (0, None))
    # `total > 0`: a show Plex holds zero episodes of is not finished — `0 >= 0` would drop it as watched.
    return total is not None and total > 0 and viewed >= total
