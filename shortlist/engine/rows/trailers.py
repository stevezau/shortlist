"""The read behind a trailer row: the stand-in clips chosen for one person, from `EngineContext.trailer_ledger`.

The titles are chosen and their clips made by the server's ``trailers.prepare`` job; a run only delivers them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from shortlist.engine.models import TRAILER_SOURCE, MediaType, Pick, RowSpec
from shortlist.engine.rows.ledger import ledger_picks, record_selection, section_lookup

if TYPE_CHECKING:
    from shortlist.engine.rows.pools import RowPolicy


@dataclass(frozen=True)
class TrailerTitle:
    """One stand-in chosen for one person."""

    row: str  # the row's slug
    tmdb_id: int
    media_type: MediaType
    title: str
    section_key: str
    rating_key: int
    reason: str = ""


def build_trailer_picks(
    policy: RowPolicy, spec: RowSpec, targets: list, k: int, ledger: dict[int, list[TrailerTitle]]
) -> dict[str, list[Pick]]:
    """This person's stand-ins in each library that holds clips, those they can see.

    A title a library now holds is left out. Someone a library is not shared with sees none of it.

    Returns:
        ``{str(section.key): picks}`` for every target section.
    """
    mine = [t for t in ledger.get(policy.user.plex_account_id, []) if t.row == spec.slug]
    out: dict[str, list[Pick]] = {}
    for section in targets:
        kind, _index, _trailers = section_lookup(policy, section)
        rows: dict[int, dict] = {}
        keep: list[tuple[TrailerTitle, int]] = []
        for t in (x for x in mine if x.section_key == str(section.key) and x.media_type is kind):
            held = t.tmdb_id in policy.library_index[kind]
            if not held:
                keep.append((t, t.rating_key))
            rows[t.tmdb_id] = {
                "tmdb_id": t.tmdb_id,
                "media_type": kind.value,
                "title": t.title,
                "result": "arrived" if held else "in_row",
            }
        picks = ledger_picks(policy, kind, keep, rows, k, reason=lambda t: t.reason, source=TRAILER_SOURCE)
        out[str(section.key)] = picks
        if not rows:  # most libraries hold no clips, and a run builds the row in all of them
            continue
        record_selection(
            policy,
            spec,
            section,
            decision="trailers",
            size=k,
            delivered=len(picks),
            candidates=len(rows),
            pick_order="chosen",
            trailers=list(rows.values()),
        )
    return out
