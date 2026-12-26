"""Reading and planning the recommended shelf: which hubs are ours, what is promoted and the moves that put rows
where they belong. Pure functions over what was read; `PlexClient` does the writing."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from itertools import pairwise

from shortlist.engine.models import (
    ShelfRecord,
)

#: The identifier family Plex gives a COLLECTION's hub. Prefix only, and deliberately NOT a format.
#: The two shapes recorded from `/hubs` disagree about everything after it:
#: `custom.collection.1.527794.527794` (section id, and the ratingKey DOUBLED —
#: `pms_hubs_shared_account.json`, PMS 1.43.3) and `custom.collection.571285` (no section id at all —
#: `pms_hubs_home.json`). plexapi's own `custom.collection.<sectionID>.<ratingKey>` (`collection.py`,
#: `visibility()`) is what it SYNTHESIZES when a hub is missing, and matches neither `/hubs` capture — so
#: anything stricter than the family name rejects a real collection and silently disables the guard.
#: Built-ins are a different family (`home.television.recentlyadded`, `movie.recentlyadded`).
#:
#: Those are `hubIdentifier` on `/hubs`. The `identifier` on `/hubs/sections/<key>/manage`, which is what
#: this reads, is `custom.collection.<sectionID>.<ratingKey>` (`pms_managed_hubs.xml.txt`). The
#: `custom.collection~68` and bare `custom.collection` strings in the `/hubs` captures are `context` values.
_COLLECTION_HUB_PREFIX = "custom.collection"


def is_collection_hub(hub) -> bool:
    """Whether a managed hub IS one of the library's collections, as opposed to a built-in Plex hub.

    By IDENTIFIER, never by title. Titles COLLIDE — "Top Rated" is both a stock Plex hub and a stock
    Kometa collection — so a built-in would be mistaken for a collection and refused as an anchor. And
    a title check has to be answered from ``section.collections()``, a listing that can come back
    SHORT; a truncated one would reclassify a real collection as a built-in and wave through the very
    burial issue #106 is about. The identifier travels on the hub itself, so neither applies.

    The manage listing is recorded (`pms_managed_hubs.xml.txt`, `pms_managed_hub_renamed_collection.json`)
    and names a collection with this family. `place_rows` finds our own rows through this function, so an
    identifier it does not recognise means that row is not found and not placed.
    """
    return str(getattr(hub, "identifier", "") or "").startswith(_COLLECTION_HUB_PREFIX)


def hub_rating_key(hub) -> int | None:
    """The ratingKey a collection's managed hub names in its identifier, or None if it names none.

    Every identifier shape recorded off a real PMS ends in the ratingKey — `custom.collection.1.683081`
    (`/hubs/sections/<key>/manage`), `custom.collection.1.527794.527794` and `custom.collection.571285`
    (`/hubs`) — so the last segment is read, and nothing else about the format is assumed.

    This, and never the hub's title, is what ties a hub to its collection. The manage listing keeps
    the title a collection had when it was promoted, so after an in-place rename the two disagree
    (`pms_managed_hub_renamed_collection.json`) while the identifier still names the right row.
    """
    identifier = str(getattr(hub, "identifier", "") or "")
    if not is_collection_hub(hub):
        return None
    last = identifier.rsplit(".", 1)[-1]
    return int(last) if last.isdigit() else None


def displaced_rows(current: list[str], wanted: list[str], ours: AbstractSet[str]) -> list[str]:
    """The hubs of ours that were out of place before a pass, in wanted order.

    ``current`` and ``wanted`` hold the same hubs. A bottom-build re-sends every one of them, so what it
    wrote says nothing about what was wrong; this does. A row of ours counts when either:

    - it is not among the hubs that already stand in the wanted relative order (the longest run the
      two orders share). A new row Plex appended at the bottom is one of these; the rows around it
      are not, or every insertion would name its neighbours too.
    - a hub that is NOT ours sits directly above it where the arrangement wants something else. That
      is the fight `_shelf_contention` looks for: another tool slides its hub in under the anchor,
      and our first row is the one that lost its place. The shared-order test alone would blame the
      intruder and name nothing of ours.
    - it heads a block (the arrangement puts a foreign hub directly above it) and the nearest foreign
      hub above it has changed. Another tool moved the row's anchor to BELOW it: the hub directly
      above the row is still ours and the shared-order test drops the anchor, so neither check above
      names anything, and a fight that repeats every half hour would never reach the alert.
    """
    position = {ident: n for n, ident in enumerate(current)}
    sequence = [position[ident] for ident in wanted]
    # Longest increasing run of current positions, read in wanted order, with back-pointers.
    tails: list[int] = []
    tail_at: list[int] = []
    parent = [-1] * len(sequence)
    for k, value in enumerate(sequence):
        j = bisect_left(tails, value)
        if j == len(tails):
            tails.append(value)
            tail_at.append(k)
        else:
            tails[j] = value
            tail_at[j] = k
        parent[k] = tail_at[j - 1] if j else -1
    kept: set[str] = set()
    k = tail_at[-1] if tail_at else -1
    while k != -1:
        kept.add(wanted[k])
        k = parent[k]
    above_now = dict(pairwise(reversed(current)))
    above_wanted = dict(pairwise(reversed(wanted)))
    foreign_above_now = _nearest_foreign_above(current, ours)
    foreign_above_wanted = _nearest_foreign_above(wanted, ours)

    def out_of_place(ident: str) -> bool:
        if ident not in kept:
            return True
        if above_now.get(ident) != above_wanted.get(ident) and above_now.get(ident) not in ours:
            return True
        return above_wanted.get(ident) not in ours and foreign_above_now[ident] != foreign_above_wanted[ident]

    return [ident for ident in wanted if ident in ours and out_of_place(ident)]


def _nearest_foreign_above(order: list[str], ours: AbstractSet[str]) -> dict[str, str | None]:
    """For each hub of ours, the closest hub above it that is not ours (None at the top)."""
    nearest: dict[str, str | None] = {}
    last: str | None = None
    for ident in order:
        if ident in ours:
            nearest[ident] = last
        else:
            last = ident
    return nearest


#: The sequence entries that name a POSITION rather than a block of our rows. Every `("rows", …)`
#: block is preceded by exactly one of these, and it applies to that block alone:
#:
#:   ("anchor", title)         the block goes immediately BELOW that hub
#:   ("anchor_before", title)  the block goes immediately ABOVE it
#:   ("top", "")               the block goes to the very top of the shelf
#:
#: All three are spelled out because none can be inferred from position in the list. A block sitting
#: before an anchor entry is indistinguishable from one that simply wants the top; and a block with
#: no marker at all would inherit the PREVIOUS block's anchor, so a row set to "Top" after an
#: anchored row would silently land under that row's collection.
ANCHOR_KINDS = ("anchor", "anchor_before")


TOP = "top"


def can_anchor(hub) -> bool:
    """Whether a hub is something a row can be placed relative to — i.e. it HAS a position to sit
    next to. That means being on a shelf at all, which is `is_promoted`, for a built-in exactly as
    much as for somebody's collection.

    ONE definition, called by the engine's ordering pass AND by the editor's anchor picker
    (`api/system.library_collections`). They have to agree: `on_shelf` in the picker exists purely to
    predict what the ordering pass will do, so a disagreement greys out an anchor that places fine, or
    offers one that will be refused. This rule has been rewritten three times over issue #106 with the
    two copies kept in step by hand, which is a function's job, not a reviewer's.

    A built-in is not exempt: one the owner switched off in Manage Recommendations reads unpromoted
    (recorded, `pms_managed_hubs.xml.txt`), and `place_rows` builds its backbone from promoted hubs only, so a
    block spliced onto it would leave the arrangement and the pass would still answer "already in place". An
    unusable anchor is refused out loud: `place_rows` names it in `refused`, and the pipeline audits one record
    per refused anchor into the events feed (issue #106).
    """
    return is_promoted(hub)


def is_promoted(hub) -> bool:
    """Whether a managed hub is on ANY surface — shared Home, the owner's Home, or Recommended.

    ``managedHubs()`` lists every managed hub, promoted or not. A hub with all three flags off is
    invisible to everyone, so its position on the shelf is meaningless and moving it is pure churn.
    Any single flag is enough: a row on the owner's Home alone still has a visible position.
    """
    return any(surface_flags(hub))


def surface_flags(hub) -> tuple[bool, bool, bool]:
    """A managed hub's ``(recommended, own_home, shared_home)`` promotion flags; a missing one reads False."""
    return (
        bool(getattr(hub, "promotedToRecommended", False)),
        bool(getattr(hub, "promotedToOwnHome", False)),
        bool(getattr(hub, "promotedToSharedHome", False)),
    )


@dataclass(frozen=True)
class ShelfHub:
    """One managed hub of a library's Recommended shelf, as read."""

    identifier: str
    title: str
    #: On any surface (`is_promoted`). A hub that is not has no position anyone sees.
    promoted: bool
    #: Whether a row can be placed against it (`can_anchor`).
    anchorable: bool
    #: The ratingKey of OUR collection behind it, or None.
    row_key: int | None


@dataclass(frozen=True)
class ShelfPlan:
    """The arrangement `plan_shelf` wants."""

    #: Identifiers of the hubs being arranged, top first. A hub on no shelf is not in it.
    wanted: list[str]
    #: Our rows being placed. Empty when there is nothing to place.
    spliced: frozenset[str]
    #: Names of the anchors actually placed against, and of the ones that could not be used.
    anchors: list[str]
    refused: list[str]


@dataclass(frozen=True)
class ShelfPlacement:
    """What one `PlexClient.place_rows` pass did to a library's shelf."""

    #: Names of the hubs placed against, or ``TOP``.
    anchor: str
    #: Titles of our rows that were put back, or would be in a preview.
    moved: list[str]
    #: Every hub repositioned, ours or not.
    repositioned: int
    #: Nothing was written.
    skipped: bool
    #: Anchors that could not be used; the rows pointed at them were left where they are.
    refused: list[str]
    #: Why it was skipped.
    reason: str | None = None
    #: Whether a re-read found the wanted order after the moves. None when nothing was moved.
    verified: bool | None = None
    dry_run: bool = False

    def record(self, library: str) -> ShelfRecord:
        """The pass as the run's report keeps it. ``refused`` gets a record of its own."""
        return ShelfRecord(
            library=library,
            repositioned=self.repositioned,
            anchor=self.anchor,
            moved=self.moved,
            verified=self.verified,
            reason=self.reason,
        )


class ShelfWriteError(RuntimeError):
    """A shelf write failed after hubs had already moved. The failure itself is the ``__cause__``."""

    def __init__(self, repositioned: int) -> None:
        super().__init__(f"the shelf write failed after {repositioned} move(s)")
        self.repositioned = repositioned


def _row_keys(value: object) -> frozenset[object]:
    """The ratingKeys of a ``("rows", …)`` entry of a shelf sequence."""
    if not isinstance(value, Iterable):
        raise TypeError(f"a shelf row block holds ratingKeys, not {type(value).__name__}")
    return frozenset(value)


def _anchor_title(value: object) -> str:
    """The hub title an anchor entry of a shelf sequence names."""
    if not isinstance(value, str):
        raise TypeError(f"a shelf anchor is named by its title, not {type(value).__name__}")
    return value


def plan_shelf(shelf: list[ShelfHub], sequence: list[tuple[str, object]]) -> ShelfPlan:
    """Where every hub should sit for ``sequence`` to hold. Pure: reads nothing, moves nothing.

    Args:
        shelf: The hubs in their current order.
        sequence: As `PlexClient.place_rows` takes it.
    """
    rows = {n: _row_keys(value) for n, (kind, value) in enumerate(sequence) if kind == "rows"}
    anchor_names = {n: _anchor_title(value) for n, (kind, value) in enumerate(sequence) if kind in ANCHOR_KINDS}
    ours_keys = {key for keys in rows.values() for key in keys}
    ours_here = {h.identifier for h in shelf if h.row_key in ours_keys and h.promoted}

    #: Our rows, grouped as the sequence asks and each group in its CURRENT shelf order — the
    #: order inside a row is one collection per person and nobody sees anyone else's, so
    #: re-sorting it would be writes nobody asked for.
    blocks: dict[int, list[str]] = {
        n: [h.identifier for h in shelf if h.row_key in keys and h.promoted] for n, keys in rows.items()
    }

    # Every named anchor has to actually be on the shelf. A collection promoted nowhere names
    # no position a viewer can see, so following it buries the row (issue #106); refused here
    # rather than silently reinterpreted. The same holds for a built-in (see `can_anchor`).
    anchor_ident: dict[str, str] = {}
    # Anchors we cannot use, BY NAME. Giving up on the whole library for one unusable anchor would
    # let a single row pointed at a hub the owner had switched off in Manage Recommendations stop
    # every other row here from being placed. So an unusable anchor costs that row its placement
    # and nothing else, and each name is audited on its own.
    refused: list[str] = []
    for value in anchor_names.values():
        if value in anchor_ident or value in refused:
            continue
        hit = next((h for h in shelf if h.title == value and h.identifier not in ours_here and h.anchorable), None)
        if hit is None:
            refused.append(value)
            continue
        # Keyed by IDENTIFIER from here on. Splicing by title would attach the block to
        # whichever hub shares that title first in shelf order — not necessarily the one just
        # validated as being on a shelf.
        anchor_ident[value] = hit.identifier

    # The backbone is every hub that is not ours, in the order the shelf already has them, so
    # a co-managing tool's rows keep their own arrangement. Our blocks are spliced in at the
    # point the owner named; a block with no anchor before it goes to the very top.
    after_anchor: dict[str, list[str]] = {}
    before_anchor: dict[str, list[str]] = {}
    seen_anchor = ""
    seen_before = False
    leading: list[str] = []
    unusable = False
    for n, (kind, _) in enumerate(sequence):
        if kind == TOP:
            seen_anchor, seen_before, unusable = "", False, False
        elif kind in ANCHOR_KINDS:
            unusable = anchor_names[n] in refused
            if unusable:
                continue
            seen_anchor = anchor_ident[anchor_names[n]]
            seen_before = kind == "anchor_before"
            (before_anchor if seen_before else after_anchor).setdefault(seen_anchor, [])
        elif unusable:
            continue  # its landmark is on no shelf, so leave these rows exactly where they are
        elif not seen_anchor:
            leading += blocks[n]
        elif seen_before:
            before_anchor[seen_anchor] += blocks[n]
        else:
            after_anchor[seen_anchor] += blocks[n]

    # Rows we are actually placing. A row of ours whose anchor was REFUSED is not one of
    # them, and it falls through to the backbone below — so it keeps its position relative to
    # the hubs we do not move, exactly like a co-managing tool's row, instead of dropping out
    # of the arrangement altogether and stranding itself between an anchor and its row.
    spliced = frozenset(
        ident for block in (leading, *before_anchor.values(), *after_anchor.values()) for ident in block
    )
    arrangement = list(leading)
    for hub in shelf:
        ident = hub.identifier
        if ident in spliced:
            continue
        if not hub.promoted:
            # Promoted nowhere, so on no shelf at all. Arranging it spends a write on a hub we
            # do not own for a position nobody can see.
            continue
        arrangement += before_anchor.pop(ident, [])
        arrangement.append(ident)
        arrangement += after_anchor.pop(ident, [])
    # First occurrence wins. An identifier listed TWICE — two row slugs sharing one collection
    # in the delivery ledger — can never match the comparison in `place_rows`, which sees each hub
    # once, so the pass rebuilt the whole shelf on every attempt and still answered `verified: False`.
    return ShelfPlan(
        wanted=list(dict.fromkeys(arrangement)),
        spliced=spliced,
        anchors=list(anchor_ident),
        refused=refused,
    )
