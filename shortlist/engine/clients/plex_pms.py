"""PMS client (plexapi) — collection/library operations, restricted to what Shortlist owns.

Plex quirks encoded here (all live-verified in Phase 0, 2026-07-12):
- Plex fixes a collection's subtype from the items it is CREATED with and never revises it, so a
  mistyped collection must be rebuilt, never edited (see ``matches_section``).
- Plex title-cases new labels (``shortlist_x`` -> ``Shortlist_x``); callers must use the label
  *as stored*, so collection helpers always read labels back after writing.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import os
import re
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from collections.abc import Set as AbstractSet
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import pairwise
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import httpx
import requests
from loguru import logger
from plexapi.collection import Collection
from plexapi.exceptions import NotFound
from plexapi.library import LibrarySection
from plexapi.server import PlexServer
from plexapi.utils import joinArgs
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from shortlist.engine.clients import http_retry
from shortlist.engine.clients.guids import parse_tmdb_guid
from shortlist.engine.marker import has_marker, log_title, marker_account
from shortlist.engine.models import (
    GROUP_LABEL_PREFIX,
    LABEL_PREFIX,
    MediaType,
    OwnedRow,
    SlowSmartCollection,
    WatchedItem,
    is_group_label,
)
from shortlist.engine.watch_replica import ItemState, OpKind, WatchState, WriteOp

# Label restrictions only apply on Home/Recommended/Related from this PMS build (PM-5174).
MIN_PMS_VERSION = (1, 43, 2, 10687)

#: The label Agregarr puts on every trailer it adds as a stand-in ("placeholder") for a title the server
#: does not have (issue #151). Hardcoded in Agregarr, not a setting (bitr8/agregarr-dev,
#: PlaceholderCreation.ts). A movie stand-in is its own item matched to the film's tmdb id; a TV
#: stand-in is a Season 00 / S00E00 trailer, with the label on the SHOW.
PLACEHOLDER_LABEL = "trailer-placeholder"


@dataclass(frozen=True)
class PlayEvent:
    """One play from the server's own history log — who, what, exactly when.

    Deliberately not a `WatchedItem`: that models watched STATE for a title (counts, flags, a
    high-water timestamp), while this is a single event with no notion of how much was seen.
    """

    plex_account_id: int
    rating_key: int
    show_rating_key: int | None
    media_type: str
    viewed_at: datetime
    #: Plex's own row id, unique per event — the dedupe key, since the log repeats itself.
    history_key: str | None


@dataclass(frozen=True)
class WatchedRead:
    """One library's watched titles, and whether the read can be trusted to be COMPLETE for its window.

    `covers_window` exists because absence has two very different meanings. When the walk provably
    returned everything at or after the cutoff, a cached title missing from `items` was un-watched.
    When the walk was truncated — a server that omits `totalSize` and caps the container, a sort that
    was not honoured — the same absence means only "we did not read that far". Deleting on the second
    is data loss, so the flag travels with the items rather than being assumed by the caller.

    For a complete (`since=None`) read the window is the WHOLE library, and the flag is earned the
    same way: the server gave a `totalSize` and the walk reached it. The cache's periodic reconcile
    replaces a section outright from such a read, so an unproven one is the most destructive shape
    available — a single short page would drop every title behind it and report success.
    """

    items: list[WatchedItem]
    covers_window: bool
    #: Rows the server returned that carry no `tmdb://` guid, so nothing here could ever match them.
    #: Zero on a healthy library; a whole library's worth when it is matched with a legacy agent.
    dropped_no_guid: int = 0
    #: The ratingKeys of those rows — on EVERY read, incremental included, unlike the count — so a
    #: run's summary can count one title once across the people it was dropped for.
    dropped_keys: frozenset[str] = frozenset()


@dataclass(frozen=True)
class LibraryTitle:
    """A title the owner's libraries hold, by its TMDB id: a member of a Plex collection a season reads, or a
    result of the season editor's title search (issue #137)."""

    tmdb_id: int
    media_type: MediaType
    title: str
    year: int | None


@dataclass(frozen=True)
class LibraryCollection:
    """A collection a season may read its films from — never one of Shortlist's own rows."""

    section_key: str
    section_title: str
    title: str
    count: int
    smart: bool
    media_type: MediaType


# Plex re-evaluates every smart collection in a library after any collection change. A rule whose only condition
# is "episode unwatched" scans every episode each time (measured on a real PMS: 8-11s per change at ~120k episodes).
MIN_EPISODES_FOR_SLOW_RULE = 20_000
_NON_CONDITION_KEYS = frozenset({"type", "sort", "limit"})


#: Titles asked of each library by `PlexClient.search_titles`. More than are shown: Plex cuts its answer before
#: an exact name can be ranked first.
_TITLE_SEARCH_PAGE = 50


def is_unnarrowed_episode_unwatched(content: str) -> bool:
    """Whether a smart collection's ``content`` URI is a show rule whose only condition is ``episode.unwatched=1``.

    ``type``, ``sort`` and ``limit`` are not conditions. Any other condition alongside it narrows the scan
    (recorded: tests/fixtures/pms_smart_collection_rules.json), so it is not flagged.

    Args:
        content: The collection's ``content`` URI, e.g. ``server://ID/.../all?type=2&episode.unwatched=1``.

    Returns:
        True only for the one rule shape measured to be slow.
    """
    pairs = parse_qsl(urlsplit(content).query, keep_blank_values=True)
    conditions = [(k, v) for k, v in pairs if k not in _NON_CONDITION_KEYS]
    return ("type", "2") in pairs and conditions == [("episode.unwatched", "1")]


class SectionNotShared(RuntimeError):
    """A library this person's token cannot see — the PMS answered 403.

    Not a failure: the owner simply hasn't shared that library with them, so "nothing watched there"
    is the *correct* answer, not a degraded one. Callers must treat it as a skip rather than an
    unreadable section — see `PlexClient.watched_titles`.
    """


SENTINEL_TITLE_PREFIX = "Shortlist privacy check "
#: The random suffix `sentinel_title` adds, and what `PlexClient._is_sentinel` requires.
_SENTINEL_SUFFIX = re.compile(r"[0-9a-f]{8}")


def sentinel_title() -> str:
    """A fresh privacy-check title. Titles are server-wide tags, so each one is unique."""
    return f"{SENTINEL_TITLE_PREFIX}{uuid.uuid4().hex[:8]}"


def is_sentinel_title(title: str) -> bool:
    """Whether a title is one `sentinel_title` made. Never proof enough to delete (see `_is_sentinel`)."""
    suffix = title.removeprefix(SENTINEL_TITLE_PREFIX)
    return title.startswith(SENTINEL_TITLE_PREFIX) and _SENTINEL_SUFFIX.fullmatch(suffix) is not None


def _is_ours_by_title(title: str) -> bool:
    """Whether a title alone says Shortlist made the collection: a row's marker or a privacy check's name."""
    return has_marker(title) or is_sentinel_title(title)


def _label_names(collection: Collection) -> list[str]:
    return [tag.tag for tag in collection.labels if tag is not None]


def owner_labels(names: Iterable[str], prefix: str = LABEL_PREFIX) -> list[str]:
    """Every label among ``names`` that makes a collection one person's (or one shared) row of ours.

    ``{prefix}_`` with the underscore (rule 4): the constant ``shortlist`` label and the ``shortlistgroup_``
    labels name no owner. All of them, because a collection can carry more than one.
    """
    wanted = f"{prefix}_".lower()
    return [name for name in names if name.lower().startswith(wanted)]


def _rating_key(collection: Collection) -> int:
    """The ratingKey of a collection Plex listed. plexapi types it as optional; a listed one always has it."""
    key = collection.ratingKey
    if key is None:
        raise ValueError("Plex listed a collection with no ratingKey")
    return int(key)


def _tag_name(title: str) -> str:
    """A collection title as Plex's `tags.tag` column compares it: `COLLATE NOCASE` folds ASCII only."""
    return "".join(ch.lower() if "A" <= ch <= "Z" else ch for ch in title)


#: What `_watched_item` dates a row that carries no `lastViewedAt`. A show marked watched rather than
#: played has none, so this is a real and common value, not a corrupt one — see `_dates_from_episodes`.
UNDATED = datetime(1970, 1, 1, tzinfo=UTC)


def is_undated(when: datetime) -> bool:
    """Whether a watch date is the stand-in `_watched_item` gives a row with no usable `lastViewedAt`."""
    return when <= UNDATED


#: How far past this host's clock a `lastViewedAt` may sit and still be believed — room for a PMS
#: whose clock runs a little ahead of ours. Beyond it the stamp is not a watch date: one reporter's
#: server dated a show ~10 years ahead, and because seed recency is measured from the newest watch,
#: every real watch then read ~3,750 days old and the same seed won every night (issue #162).
FUTURE_WATCH_TOLERANCE = timedelta(days=1)


class _FutureStamps:
    """The future-dated watch stamps one read refused, so the read can say so once instead of per row.

    An explicit collector rather than a contextvar: the reads can run on worker threads.
    """

    def __init__(self) -> None:
        self.count = 0
        self.newest = 0

    def note(self, stamp: int) -> None:
        self.count += 1
        self.newest = max(self.newest, stamp)

    def warn(self, warned: set[str], key: str, read: str) -> None:
        """Log one warning for this read unless nothing was refused or `key` already warned.

        Names no title, rating key, token or person: the count and the newest stamp are enough to
        tell a skewed clock from a stray bad row.
        """
        if not self.count or key in warned:
            return
        warned.add(key)
        try:
            newest = datetime.fromtimestamp(self.newest, tz=UTC).isoformat()
        except (OverflowError, OSError, ValueError):
            newest = f"epoch second {self.newest}"
        logger.warning(
            "watched read: {} gave {} watch date(s) more than a day ahead of this host's clock (newest {}), "
            "so they are ignored or read as undated. Check this host's clock against the Plex server's.",
            read,
            self.count,
            newest,
        )


def _watch_stamp(raw: str | None, rejected: _FutureStamps | None = None) -> int:
    """A `lastViewedAt` as epoch seconds, or 0 when it is missing or in the future (see above).

    A future stamp is also noted on `rejected`, when the caller passes one.
    """
    stamp = int(raw or 0)
    if stamp > (datetime.now(UTC) + FUTURE_WATCH_TOLERANCE).timestamp():
        if rejected is not None:
            rejected.note(stamp)
        return 0
    return stamp


def _show_was_watched(el: ET.Element) -> bool:
    """Whether a show row says this person watched it: an episode watched now, or plays Plex still records.

    The second covers a show whose watched episodes were deleted: Plex keeps the show's own `viewCount`
    and reports `viewedLeafCount=0` (issue #173). A show marked watched has the first and not the second
    (issue #108). See `pms_show_counters_after_deleting_episodes.json`.
    """
    return int(el.get("viewedLeafCount") or 0) > 0 or int(el.get("viewCount") or 0) > 0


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
    return any(_surface_flags(hub))


def _surface_flags(hub) -> tuple[bool, bool, bool]:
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

    def report_entry(self) -> dict:
        """The pass as run stats and the events feed store it. ``refused`` gets an entry of its own there."""
        entry: dict = {
            "anchor": self.anchor,
            "moved": self.moved,
            "repositioned": self.repositioned,
            "skipped": self.skipped,
        }
        if self.reason is not None:
            entry["reason"] = self.reason
        if self.verified is not None:
            entry["verified"] = self.verified
        if self.dry_run:
            entry["dry_run"] = True
        return entry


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


def _collection_key(collection: Collection) -> int | None:
    """A collection's ratingKey as an int, or None when the listing carries none."""
    key = getattr(collection, "rating_key", None) or getattr(collection, "ratingKey", None)
    return int(key) if key is not None else None


def _library_titles(items: list, section: LibrarySection) -> list[LibraryTitle]:
    """``items`` as TMDB-identified titles of ``section``'s media type; anything else is skipped.

    A TV collection may hold seasons or episodes (Kometa builds them), whose ``tmdb://`` guid is an EPISODE
    id — read as a show id it would name an unrelated series, so only items of the library's own type count.
    """
    media_type = section_kind(section)
    titles = []
    for item in items:
        if item.type != section.type:
            continue
        tmdb_id = _tmdb_guid(item)
        if tmdb_id is not None:
            titles.append(LibraryTitle(tmdb_id, media_type, item.title, item.year))
    return titles


def parse_pms_version(version: str) -> tuple[int, ...]:
    """'1.43.3.10793-cd55560bb' -> (1, 43, 3, 10793)."""
    numbers = version.split("-")[0].split(".")
    return tuple(int(n) for n in numbers if n.isdigit())


def section_kind(section: LibrarySection) -> MediaType:
    """Whether a video library holds films or shows."""
    return MediaType.SHOW if getattr(section, "type", None) == "show" else MediaType.MOVIE


def _tmdb_guid(item) -> int | None:
    """The item's TMDB id, or None."""
    ids = (parse_tmdb_guid(guid.id) for guid in getattr(item, "guids", []))
    return next((tmdb_id for tmdb_id in ids if tmdb_id is not None), None)


# A PMS call slower than this is logged at WARNING (the rest are DEBUG-timed). Delivery reads on a
# busy single-writer PMS are the dominant run cost, so making every slow one visible is how we tell
# lock-wait from real work — see _TimingHTTPAdapter.
_SLOW_PMS_S = 5.0


class _TimingHTTPAdapter(HTTPAdapter):
    """Times every PMS HTTP call (including its urllib3 retries) so the delivery path is not a black hole.

    plexapi talks to the PMS through ``requests`` DIRECTLY, bypassing the logged ``http_retry`` wrapper
    that instruments Tautulli/TMDB — so a slow ``collection.items()``/``addItems``/``fetch`` was
    completely invisible in the logs (a large production server run 3: 465s per TV row with zero log lines, 2026-07-19).
    Logs method + path + status + duration; the query string is dropped so the ``X-Plex-Token`` never
    reaches the log (rule 9).
    """

    def send(self, request, **kwargs):
        start = time.monotonic()
        status: object = "ERR"
        try:
            response = super().send(request, **kwargs)
            status = response.status_code
            return response
        finally:
            duration = time.monotonic() - start
            path = request.path_url.split("?", 1)[0]  # drop the query string (carries X-Plex-Token)
            if duration >= _SLOW_PMS_S:
                # `timing` keeps it out of a run's activity log: it is for the container log only.
                logger.bind(timing=True).warning(
                    "PMS SLOW · {} {} -> {} in {:.1f}s", request.method, path, status, duration
                )
            else:
                logger.debug("PMS · {} {} -> {} in {:.2f}s", request.method, path, status, duration)


def _retrying_session() -> requests.Session:
    """A requests session that retries transient PMS failures (read/connect timeouts, 429, 5xx).

    plexapi talks to the PMS over ``requests``; without this a single slow response fails the whole
    run (a large production server run 3 died on one 30s read timeout). Only idempotent methods are retried, so a
    collection create/label (POST/PUT) is never repeated — just the reads that dominate a run.
    """
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=1.5,  # waits 0s, ~3s, ~6s between tries
        # urllib3 defaults this to 0.0 — no jitter at all. Every parallel user shares one PMS, so a
        # 429 or a slow read hits them together and they would otherwise retry in step.
        backoff_jitter=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD", "OPTIONS"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    session = requests.Session()
    adapter = _TimingHTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


_PMS_TIMEOUTS = (
    requests.exceptions.ReadTimeout,
    requests.exceptions.ConnectTimeout,
    requests.exceptions.ConnectionError,
)

#: Plex answering with a server error rather than dropping the connection. Same transient overload
#: as a read timeout — a large production server 2026-09-06: `PUT /library/collections/687180/items` returned 500 after
#: exactly 10.0s while that very collection served eight GETs and a children read as 200 either
#: side of it — but it arrives as a `BadRequest`, not a timeout, so the retry ladder never saw it
#: and one wobble failed a whole user for the run.
_PMS_SERVER_ERROR_STATUSES = frozenset({500, 502, 503, 504})


def plex_status(error: BaseException) -> int | None:
    """The HTTP status a plexapi exception carries, or None.

    Anchored on the LEADING token, never ``"500" in``: plexapi formats the message as
    ``f'({status}) {codename}; {url} {errtext}'`` and that url carries the collection's own
    ratingKey, so a substring test matches keys like 1500 or 45002, and would swallow a 500 or 401.
    """
    match = re.match(r"\((\d{3})\)", str(error))
    return int(match.group(1)) if match else None


def failure_summary(error: BaseException) -> str:
    """An exception for a log line: its type and HTTP status, never its message.

    plexapi builds its error text from the request URL and the response body, and a URL can carry
    `X-Plex-Token` (rule 9).
    """
    status = getattr(getattr(error, "response", None), "status_code", None) or plex_status(error)
    return f"{type(error).__name__}, HTTP {status}" if status else type(error).__name__


def _is_transient_pms_error(error: BaseException) -> bool:
    """Whether a plexapi exception is a server-side wobble worth repeating."""
    return plex_status(error) in _PMS_SERVER_ERROR_STATUSES


# How many times `place_rows` will re-read the managed shelf and re-place whatever did not end
# up where it asked. A co-managing tool (agregarr, Kometa) reorders the same shelf on its own
# schedule, so a pass can genuinely lose a race; each retry re-reads first, so the next pass moves
# only what is still wrong. Three is enough for a shelf that converges and cheap for one that doesn't.
_HUB_ORDER_ATTEMPTS = 3

#: How many of one collection's removals are in flight at once. Plex has no bulk removal (a
#: comma-joined DELETE is a 404) and each removal re-evaluates every smart collection in the library,
#: which it does in parallel across requests: on a real server 2026-12-08, four together landed in
#: 2.8s against 6.8s one after another. Four is the width that was measured, not a guess at more.
_REMOVE_WORKERS = 4


class CollectionRejectedItems(RuntimeError):
    """Plex answered 400 when items were ADDED to a collection — not to any other write on it.

    Observed on a real server: an empty collection of ours refused a batch of 30 valid shows AND a
    single one, while a sibling in the same library accepted the same item seconds later. The object
    itself was broken and stayed broken run after run. `delivery._deliver_one` treats this, and only
    this, as grounds to rebuild the row.
    """


def is_smart(collection: object) -> bool:
    """Whether a collection is a smart one (a rule, not a hand-picked list).

    `is True` and not `bool(...)`: plexapi casts the attribute to a real bool, and a collection that does not
    carry one must read as hand-picked, never as smart.
    """
    return getattr(collection, "smart", False) is True


def _smart_media_type(section: LibrarySection) -> int:
    """The `type=` of a smart rule in a library: 1 movie, 2 show."""
    return 1 if section.type == "movie" else 2


def _smart_rule_uri(base: str, media_type: int, keys: list[int], sort: str) -> str:
    """A smart row's rule: a fixed id list under `base` (the library's /all), with the sort Plex applies.

    Shape recorded in tests/fixtures/pms_smart_id_list_row.json. The type is the library's: 1 movie, 2 show.
    """
    return f"{base}?type={media_type}&id={','.join(str(k) for k in keys)}&sort={sort}"


def _smart_rule_params(content: object) -> dict[str, str]:
    """The query parameters of a smart row's rule (`type`, `id`, `sort`); empty when it carries none."""
    if not isinstance(content, str):
        return {}
    return dict(parse_qsl(urlsplit(content).query, keep_blank_values=True))


def smart_row_sort(collection: object) -> str | None:
    """The `sort=` value in a smart row's rule, or None when the rule names none."""
    return _smart_rule_params(getattr(collection, "content", None)).get("sort") or None


def retry_idempotent(
    operation: Callable[[], object],
    *,
    label: str,
    attempts: int = 4,
    already_done: type[BaseException] | tuple[type[BaseException], ...] | None = None,
    retrying: bool = False,
) -> None:
    """Retry an IDEMPOTENT PMS mutation (promotion, or a delivery collection upsert) on a read/connect
    timeout OR a 5xx, backing off between tries.

    A busy PMS expresses the same overload two ways: it drops the connection, or it answers 500. Both
    mean "try again", and neither says the request was wrong; a 4xx still raises on the first attempt so a
    genuine rejection is never repeated.

    The requests-level ``Retry`` only covers GETs, so every caller here has to carry its own reason
    to be safe to repeat, and they are not all the same reason:

    * promotion and demotion — hide + hub visibility is the same state re-applied, so a repeat is a no-op;
    * a collection delete — the retry of one that had landed answers NotFound, covered by ``already_done``;
    * ``addItems`` — one PUT with SET semantics, so re-adding a member changes nothing;
    * a per-item removal — see ``_remove_items``; the repeat is bounded to the one item that failed,
      and ``already_done`` covers the item the failed attempt had in fact removed;
    * a label write — an ABSOLUTE tag set rebuilt from the same in-memory list, so re-sending it
      writes the identical set;
    * poster upload/reset — last write wins.

    At scale a busy PMS pushes these into read timeouts, and without a retry one timeout fails the whole
    user (seen on a large production server, 48 users, 2026-07-18). The backoff also gives the server air.

    ``already_done`` is the exception type meaning "the thing you asked for is already true" on a
    RETRY — never on the first attempt, where it is a genuine surprise worth raising. ``retrying``
    says the caller already made one attempt that failed as an overload, so the first attempt here
    is itself a retry.
    """
    for attempt in range(attempts):
        try:
            operation()
            return
        except Exception as error:
            if already_done is not None and (attempt > 0 or retrying) and isinstance(error, already_done):
                # The first attempt applied it and then failed to say so — a 500 after Plex had
                # already done the work. Asking again for a state that now holds is success.
                logger.debug("{}: already applied on retry ({})", label, type(error).__name__)
                return
            if not isinstance(error, _PMS_TIMEOUTS) and not _is_transient_pms_error(error):
                raise
            if attempt == attempts - 1:
                raise
            # Jittered: eight users deliver in parallel, so a PMS wobble times out all of them within
            # the same second and an unjittered ladder marches them back in lockstep.
            delay = http_retry.jittered(2.0 * (2**attempt))  # ~2s, ~4s, ~8s
            logger.warning(
                "{}: PMS {} — retry {}/{} in {:.0f}s",
                label,
                type(error).__name__,
                attempt + 1,
                attempts - 1,
                delay,
            )
            time.sleep(delay)


def _remove_items(collection: Collection, items: list) -> None:
    """Remove ``items`` from a collection: ``_REMOVE_WORKERS`` at a time while Plex answers cleanly,
    then one at a time with retries from the first failure on.

    Always one DELETE per item, so a retry re-sends only the item that failed. The parallel pass
    makes one attempt each. A rejection there fails the delivery at once, as a first attempt always
    has. An overload (a timeout or a 5xx) means retry ladders side by side would multiply the load on
    Plex, so nothing more starts in parallel and whatever is left goes through the one-at-a-time
    pass, which raises on a removal that fails for good.

    That retry is not fully idempotent: what it repeats is a 500-after-10.0s, Plex timing out on work
    it may well have applied, so it can re-DELETE an item that is already gone. A real server
    answered that with a 200 (2026-12-08), and a NotFound is treated as the success it describes.
    """
    label = log_title(collection.title)
    faltered = threading.Event()

    def attempt(item: object) -> bool | None:
        """Try one removal: True if it landed, None if it was not sent, and False if Plex was
        overloaded, which may mean it applied the removal before failing."""
        if faltered.is_set():
            return None
        try:
            collection.removeItems([item])
        except Exception as error:
            faltered.set()
            if not isinstance(error, _PMS_TIMEOUTS) and not _is_transient_pms_error(error):
                logger.warning("{}: Plex refused a removal ({})", label, type(error).__name__)
                raise
            logger.warning("{}: a removal failed ({}), finishing one at a time", label, type(error).__name__)
            return False
        return True

    # In copies of the caller's contextvars, so those warnings stay with the run that caused them
    # (see `pipeline._deliver_phase`); one copy per call, as a context can be entered by only one
    # thread at a time.
    contexts = [contextvars.copy_context() for _ in items]
    with ThreadPoolExecutor(max_workers=_REMOVE_WORKERS, thread_name_prefix="pms-remove") as pool:
        landed = list(pool.map(lambda context, item: context.run(attempt, item), contexts, items))
    for item, done in zip(items, landed, strict=True):
        if not done:
            retry_idempotent(
                lambda it=item: collection.removeItems([it]),
                label=label,
                already_done=NotFound,
                retrying=done is False,
            )


def _forbid_redirects(session) -> None:
    """Make every request on this session refuse to follow redirects.

    Wraps `request` rather than setting an attribute: `requests` decides per call, so a library that
    issues its own requests (plexapi does) would otherwise silently follow them.
    """
    original = session.request

    def request(method, url, **kwargs):
        kwargs["allow_redirects"] = False
        return original(method, url, **kwargs)

    session.request = request


def _is_newest_first(entries: list) -> bool:
    """Are this page's `lastViewedAt` stamps in non-increasing order?

    Rows without the attribute are ignored rather than treated as 1970 — a data gap is not evidence
    that the sort broke, and treating it as such would throw away the incremental read for everyone.
    """
    return all(a >= b for a, b in pairwise(_stamps(entries)))


def _merge_leaf(prior: ItemState, later: ItemState) -> ItemState:
    """Combine the two reads that can both return one item.

    A title that is watched AND part-way through appears in `unwatched=0` and in `viewOffset>0`, and
    each read carries only its own field reliably. Taking the max of both means the order the reads
    ran in cannot change the answer.
    """
    return ItemState(
        rating_key=prior.rating_key,
        media_type=prior.media_type,
        view_count=max(prior.view_count, later.view_count),
        view_offset_ms=max(prior.view_offset_ms, later.view_offset_ms),
        last_viewed_at=max(prior.last_viewed_at, later.last_viewed_at),
        show_rating_key=prior.show_rating_key or later.show_rating_key,
        title=prior.title or later.title,
    )


def _float_or_none(raw: str | None) -> float | None:
    """A PMS attribute as a float, or None when it is absent or unparseable.

    Unparseable reads as absent on purpose: one malformed attribute must not raise out of a whole
    library's watched read, the same tolerance `_watched_item` already gives a malformed guid.
    """
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _stamps(entries: list) -> list[int]:
    """This page's parseable `lastViewedAt` values, in the order the server returned them."""
    stamps: list[int] = []
    for el in entries:
        raw = el.get("lastViewedAt")
        if raw is None:
            continue
        try:
            stamps.append(int(raw))
        except (TypeError, ValueError):
            continue
    return stamps


class PlexClient:
    """PMS operations, restricted to collections Shortlist owns (label-gated)."""

    def __init__(self, base_url: str, token: str, *, timeout: int = 20, follow_redirects: bool = True):
        # This 20s default is for the fast-fail connection probes (setup/test-connection/section list).
        # The RUN's client is built by context_builder with the configurable `plex.timeout_s` (default
        # 45), because a large TV library's collection rebuild legitimately takes 15-20s and 20s timed
        # those out + retried (a large production server 47-user run, 2026-07-20).
        # On why the default is 20, not 60: on a LAN PMS a single call taking >20s means the server is
        # stalled, not working, and waiting the full 60s just multiplied the damage (a stuck GET retried
        # 4x = ~240s, serialized behind the write-lock; a large production server, 2026-07-19). The retrying
        # session's backoff still covers real transients, and the reorder does not hold the write-lock (deferred,
        # best-effort), so there is no reason to keep the ceiling high for it.
        session = _retrying_session()
        if not follow_redirects:
            # `net_guard.check_url` validates the ADDRESS, and its own docstring says the check is
            # worthless unless the caller also refuses redirects — a permitted host can answer 302 and
            # bounce the fetch to a blocked one. Enforced at the session, not per call, because
            # plexapi issues the requests and would otherwise have to be trusted to pass the flag.
            _forbid_redirects(session)
        self._server = PlexServer(base_url, token, session=session, timeout=timeout)
        self._http = session
        # The ADMIN token, kept for the raw reads that are deliberately server-wide rather than
        # per-user: `play_history` is one call covering every account, where the watched-state read is
        # made as each user with their own share token.
        self._token = token
        # Every raw (non-plexapi) PMS read in this class must use THIS, not a hardcoded number —
        # plexapi's own calls already get `timeout` via the PlexServer above; `user_hubs` and
        # `_read_watched_page` take it here too, so the operator's configured `plex.timeout_s`
        # applies to the two heaviest raw reads.
        self._timeout = timeout
        # Per-run read caches. A PlexClient is built fresh for each run (the server adapter
        # constructs one per run), so these live exactly one run — no cross-run staleness. Library
        # sections don't change mid-run; a section's collection LIST changes only when WE create or
        # delete one, so it is busted on exactly those two operations. Item edits, label adds and
        # promotes mutate the cached Collection objects in place, so they need no busting.
        self._sections_cache: list[LibrarySection] | None = None
        self._collections_cache: dict[str, list[Collection]] = {}
        # Per-run memo for cold-start top-rated: the highest-rated titles of a section are identical for
        # every cold user, so a cold-heavy night (a Tautulli outage pushes many users below min_history)
        # otherwise repeats the same search O(cold_users x sections). Keyed (section.key, limit).
        self._top_rated_cache: dict[tuple[str, int], list[tuple[int, object]]] = {}
        # Each library's Agregarr trailers, and the lock that makes one thread read them.
        self._placeholder_memo: dict[str, dict[int, str] | None] = {}
        self._placeholder_locks: dict[str, threading.Lock] = {}
        # What has already been warned about, so a fault every person's read meets is logged once.
        self._warned_future_stamps: set[str] = set()
        self._warned_unmatched: set[str] = set()

    def close(self) -> None:
        """Close the HTTP connections this client holds, for a client used once and dropped."""
        self._http.close()

    @property
    def machine_id(self) -> str:
        return self._server.machineIdentifier

    @property
    def version(self) -> str:
        return self._server.version

    @property
    def server_name(self) -> str:
        """The server's friendly name — what setup/settings show the owner."""
        return self._server.friendlyName

    def sections(self, types: tuple[str, ...] = ("movie", "show")) -> list[LibrarySection]:
        if self._sections_cache is None:
            self._sections_cache = self._server.library.sections()
        return [s for s in self._sections_cache if s.type in types]

    def _section_collections(self, section: LibrarySection) -> list[Collection]:
        """This section's collections, fetched once per run and reused (busted on create/delete).

        The full collection list of a section is otherwise re-pulled for every owned-collections
        scan, every delivery, and every promote — the biggest single source of repeated PMS reads.
        """
        if section.key not in self._collections_cache:
            self._collections_cache[section.key] = section.collections()
        return self._collections_cache[section.key]

    def invalidate_collections_cache(self, section_key: int | None = None) -> None:
        """Make the next collection read hit the PMS: for one library, or for every library with no key.

        A delete passes its library (a removed collection must vanish from that list); create instead APPENDS
        to keep the cache warm (see ``create_collection``). The privacy sync passes nothing, so its row
        enumeration is a genuine fresh server read, never the in-process cache.
        """
        if section_key is None:
            self._collections_cache.clear()
            return
        for key in [k for k in self._collections_cache if str(k) == str(section_key)]:
            del self._collections_cache[key]

    def sections_by_type(self) -> dict[MediaType, LibrarySection]:
        """One representative library per media type — used for cold-start discovery, NOT for
        choosing where rows are delivered.

        Row delivery targets ``library_keys`` (all libraries by default; see the delivery module),
        so a server with several libraries of a type builds rows in every one. This helper is only a
        stable single pick per type for the callers that need just one: the lowest section key
        wins — deliberately NOT the order the PMS lists them in, so a reordering can't shift which
        library those callers read.
        """
        by_type: dict[MediaType, LibrarySection] = {}
        for section in sorted(self.sections(), key=lambda s: int(s.key)):
            kind = section_kind(section)
            by_type.setdefault(kind, section)
        return by_type

    def build_library_index(
        self, section: LibrarySection, *, genre_counts: Counter[str] | None = None
    ) -> dict[int, int]:
        """Scan a section once, returning ``tmdb_id -> ratingKey`` for every TMDB-identified item.

        The finished-show fraction no longer needs a total episode count here — the share-token watch
        read carries each user's own ``viewedLeafCount``/``leafCount`` (marks included), so the total is
        read per user rather than reconstructed from a server-wide index.

        Pass ``genre_counts`` to also tally every item's genres during the SAME scan — an optional
        out-parameter, like ``candidates.filter_candidates``' ``dropped``, so no existing caller has
        to change. It is free: a real PMS serves ``<Genre>`` children inline in the section listing,
        so plexapi answers ``.genres`` from the response already parsed. That is NOT true of
        ``.labels``, which triggers a silent per-item re-read — the asymmetry is pinned by
        ``test_genres_ride_free_on_the_section_listing_but_labels_do_not`` because the whole
        library-genre baseline depends on it staying free.
        """
        # A title with both a real copy and an Agregarr trailer resolves to the real copy, whichever Plex
        # lists last; a trailer-only title keeps the trailer, so it stays pickable (#151).
        trailers = self.placeholder_keys(section.key, section_kind(section)) or frozenset()
        index: dict[int, int] = {}
        for item in section.all():
            if genre_counts is not None:
                # Tolerant like every other row-level read in this scan: one item with an odd genre
                # shape must not abort a whole section.
                with contextlib.suppress(Exception):
                    genre_counts.update(g.tag for g in (item.genres or []) if getattr(g, "tag", None))
            tmdb_id = _tmdb_guid(item)
            if tmdb_id is None:
                continue
            held = index.get(tmdb_id)
            if item.ratingKey in trailers and held is not None and held not in trailers:
                continue
            index[tmdb_id] = item.ratingKey
        logger.debug(
            "library index for '{}': {} of {} items have TMDB ids ({} Agregarr trailers)",
            section.title,
            len(index),
            section.totalSize,
            len(trailers),
        )
        return index

    def placeholder_keys(self, section_key: str | int, media_type: MediaType) -> frozenset[int] | None:
        """The ratingKeys in one library that are nothing but an Agregarr trailer, or None if unknown.

        Every labelled movie counts. A labelled SHOW counts only while Season 0 is all it has (see
        `_only_season_zero`).

        Read once per client — a client lives for one run or one sync — because every person's watch read
        asks for the same library.

        Returns:
            The keys; empty when the library has none. None when the read failed or Plex's answer does not
            add up, which callers treat as "no trailers known", today's behaviour. Guessing instead would
            be worse: an ignored label filter answers with the whole library, and taking that as the answer
            would make every title a trailer and nobody's watch history count.
        """
        guids = self.placeholder_guids(section_key, media_type)
        return None if guids is None else frozenset(guids)

    def placeholder_guids(self, section_key: str | int, media_type: MediaType) -> dict[int, str] | None:
        """The same placeholders as `placeholder_keys`, each with its Plex guid (`plex://movie/<hex>`).

        The guid rides inline on every item of the listing the keys come from, so this costs no request
        beyond them. None under the same conditions as `placeholder_keys`.
        """
        key = str(section_key)
        # Locked because a sync reads every person at once on a thread pool: unlocked, each would miss
        # together, read the library again, and one failing read would leave people in the same pass with
        # different answers. One lock per library, so a slow TV read never holds up the films.
        # `setdefault` is atomic, so the locks themselves need no lock.
        with self._placeholder_locks.setdefault(key, threading.Lock()):
            if key not in self._placeholder_memo:
                try:
                    self._placeholder_memo[key] = self._read_placeholders(key, media_type)
                except Exception as e:
                    logger.warning(
                        "placeholder read: section {} failed ({}), so Agregarr trailers count as titles this pass",
                        key,
                        type(e).__name__,
                    )
                    self._placeholder_memo[key] = None
            return self._placeholder_memo[key]

    def _read_placeholders(self, section_key: str, media_type: MediaType) -> dict[int, str] | None:
        url = self._server.url(f"/library/sections/{section_key}/all", includeToken=False)
        plex_type = 1 if media_type is MediaType.MOVIE else 2
        label = quote(PLACEHOLDER_LABEL)

        def read(condition: str, *, count_only: bool) -> ET.Element:
            headers = {"X-Plex-Token": self._token}
            if count_only:
                headers |= {"X-Plex-Container-Start": "0", "X-Plex-Container-Size": "0"}
            # Built by hand: httpx percent-encodes a params KEY, and the `!=` operator lives in the key
            # (see `_read_watched_page`).
            r = http_retry.get(f"{url}?type={plex_type}{condition}", headers=headers, timeout=self._timeout)
            r.raise_for_status()
            return ET.fromstring(r.text)

        labelled = list(read(f"&label={label}", count_only=False))
        if not labelled:
            # An ignored filter answers with the whole library, never with nothing, so none is the truth.
            return {}
        # Item labels are not inline in a listing (pms_label_filter.json), so the answer is checked the
        # one way available: what carries the label and what does not must add up to the library.
        others = read(f"&label!={label}", count_only=True).get("totalSize")
        total = read("", count_only=True).get("totalSize")
        if others is None or total is None or len(labelled) + int(others) != int(total):
            logger.warning(
                "placeholder read: section {} answered {} labelled + {} unlabelled of {} items, which does not "
                "add up, so Agregarr trailers count as titles this pass",
                section_key,
                len(labelled),
                others,
                total,
            )
            return None
        guids = {int(key): el.get("guid", "") for el in labelled if (key := el.get("ratingKey"))}
        if media_type is MediaType.MOVIE:
            return guids
        return {key: guid for key, guid in guids.items() if self._only_season_zero(key)}

    def _only_season_zero(self, show_key: int) -> bool:
        """Whether a labelled show holds nothing but Season 0 — Agregarr's own test for a TV stand-in.

        Asked of the show's seasons, not its episode count: the label stays on until Agregarr's cleanup,
        which runs after real episodes have landed, and a show with real episodes in it has real plays.
        A read that fails answers False: the show's plays are kept, which loses nobody's history, and the
        library index and a "Your requests" row treat the show as before #151.
        """
        try:
            r = http_retry.get(
                self._server.url(f"/library/metadata/{show_key}/children", includeToken=False),
                headers={"X-Plex-Token": self._token},
                timeout=self._timeout,
            )
            r.raise_for_status()
            # Seasons carry an `index`; the "All episodes" entry a real PMS lists beside them does not.
            indexes = [el.get("index") for el in ET.fromstring(r.text) if el.get("index") is not None]
        except Exception as e:
            logger.warning(
                "placeholder read: show {} seasons unreadable ({}), so its plays count", show_key, type(e).__name__
            )
            return False
        return bool(indexes) and all(index == "0" for index in indexes)

    def section_signature(self, section: LibrarySection) -> str | None:
        """A cheap fingerprint of a section's contents for the cross-run index cache — its item count
        plus last-updated stamp, both already loaded on the section, plus which items are Agregarr
        trailers. Returns None when neither count nor stamp is available, which tells the caller to scan
        rather than trust a cache.

        The trailers are part of it because they decide which copy the index keeps, and Agregarr labels
        an item AFTER Plex has scanned it: a signature blind to the label would serve the trailer's key
        from the cache for a week. Added only when there are some, so every other server keeps its key.
        """
        total = getattr(section, "totalSize", None)
        updated = getattr(section, "updatedAt", None)
        if total is None and updated is None:
            return None
        stamp = int(updated.timestamp()) if hasattr(updated, "timestamp") else updated
        signature = f"{total}:{stamp}"
        key = getattr(section, "key", None)
        if key is not None and (trailers := self.placeholder_keys(key, section_kind(section))):
            signature += ":ph" + hashlib.sha256(",".join(map(str, sorted(trailers))).encode()).hexdigest()[:12]
        return signature

    def top_rated(self, section: LibrarySection, limit: int) -> list[tuple[int, object]]:
        """Highest audience-rated titles that carry a TMDB id — the cold-start 'popular' source.

        Returns ``(tmdb_id, item)`` pairs, up to ``limit``. Over-fetches (2x) because titles with
        no TMDB guid are skipped, so a library with sparse ids still fills the request. Owns the
        ``tmdb://`` guid grammar so cold start never has to parse a guid itself.

        Memoized per (section, limit) for the run: a section's top-rated list is the same for every
        cold-start user, so many cold users share one PMS search instead of one each.
        """
        cache_key = (str(section.key), limit)
        if cache_key in self._top_rated_cache:
            return self._top_rated_cache[cache_key]
        out: list[tuple[int, object]] = []
        for item in section.search(sort="audienceRating:desc", limit=limit * 2):
            tmdb_id = _tmdb_guid(item)
            if tmdb_id is None:
                continue
            out.append((tmdb_id, item))
            if len(out) == limit:
                break
        self._top_rated_cache[cache_key] = out
        return out

    def list_collections(self) -> list[LibraryCollection]:
        """Every collection in the movie and TV libraries that a season may read its films from.

        Read-only, like everything a season does with a collection Shortlist does not own (#137 D6,
        plex-safety rule 4). Shortlist's own collections are never offered: a row reading another row's picks
        would feed itself, and a leftover privacy check is deleted by the next run that checks.
        """
        found = []
        for section in self.sections():
            for collection in self._section_collections(section):
                if _is_ours_by_title(collection.title):
                    continue
                found.append(
                    LibraryCollection(
                        section_key=str(section.key),
                        section_title=section.title,
                        title=collection.title,
                        count=int(collection.childCount or 0),
                        smart=bool(collection.smart),
                        media_type=section_kind(section),
                    )
                )
        return found

    def slow_smart_collections(self) -> list[SlowSmartCollection]:
        """Smart collections that make every collection change slow in a big show library. Read-only.

        Shortlist never edits these (plex-safety rule 4); the result only tells the owner what to change. A
        section whose episode count cannot be read is skipped with a warning.
        """
        found = []
        for section in self.sections(("show",)):
            try:
                episodes = int(section.totalViewSize(libtype="episode", includeCollections=False))
            except Exception as exc:
                logger.warning(
                    "smart collection check skipped for library {}: {}",
                    section.title,
                    http_retry.describe_error(exc),
                )
                continue
            if episodes <= MIN_EPISODES_FOR_SLOW_RULE:
                continue
            for collection in self._section_collections(section):
                if collection.smart and collection.content and is_unnarrowed_episode_unwatched(collection.content):
                    found.append(
                        SlowSmartCollection(
                            section_key=str(section.key),
                            section_title=section.title,
                            rating_key=str(collection.ratingKey),
                            title=collection.title,
                        )
                    )
        return found

    def collection_members(self, section_key: str, title: str) -> list[LibraryTitle] | None:
        """A collection's titles by TMDB id, or None when that library has no collection of that title.

        Found by library and TITLE, never ratingKey (#137 D5): Kometa deletes its seasonal collections out of
        season and recreates them under a new key, so "absent tonight" is a normal answer, not an error. The
        title is compared as Plex compares it (`_tag_name`), so a re-cased title still matches. Smart and
        regular collections read alike; every member carries its ``tmdb://`` guid inline
        (tests/fixtures/pms_collection_children.xml.txt). Read-only.
        """
        section = next((s for s in self.sections() if str(s.key) == str(section_key)), None)
        if section is None:
            return None
        wanted = _tag_name(title)
        collection = next(
            (
                c
                for c in self._section_collections(section)
                if not _is_ours_by_title(c.title) and _tag_name(c.title) == wanted
            ),
            None,
        )
        if collection is None:
            return None
        items = collection.items()
        titles = _library_titles(items, section)
        if dropped := len(items) - len(titles):
            logger.info(
                "collection “{}” in {}: {} of its {} items are skipped — no TMDB id, or not a {}",
                collection.title,
                section.title,
                dropped,
                len(items),
                section.type,
            )
        return titles

    def search_titles(self, query: str, limit: int = 10) -> list[LibraryTitle]:
        """Titles in the movie and TV libraries whose name contains ``query`` — the season editor's film search.

        Plex's ``title=`` is a substring match (tests/fixtures/pms_section_title_search.xml.txt). Every library
        is asked for `_TITLE_SEARCH_PAGE` (or ``limit``, if more), then an exact name is listed first and a name
        starting with ``query`` next, so looser matches cannot push them out before the cut to ``limit``. A title
        two libraries hold (a 4K one and an HD one) is listed once.
        """
        query = query.strip()
        if not query:
            return []
        found: dict[tuple[int, MediaType], LibraryTitle] = {}
        for section in self.sections():
            for title in _library_titles(
                section.search(title=query, maxresults=max(limit, _TITLE_SEARCH_PAGE)), section
            ):
                found.setdefault((title.tmdb_id, title.media_type), title)
        wanted = query.casefold()

        def closeness(title: LibraryTitle) -> int:
            name = title.title.casefold()
            return 0 if name == wanted else 1 if name.startswith(wanted) else 2

        return sorted(found.values(), key=closeness)[:limit]

    def owned_collections(self, label_prefix: str = "shortlist") -> dict[str, OwnedRow]:
        """Map slug -> OwnedRow for every shortlist-owned collection, across every library.

        The PMS is the source of truth for label casing (Plex title-cases new labels) and for
        the collection ids behind a user's rows. A user has one collection per library they get
        picks in, so ids accumulate — collapsing them to a single id once
        hid a real leak: only the last collection was seen while two other
        rows were visible to everyone.
        """
        owned: dict[str, OwnedRow] = {}
        for section in self.sections():
            for collection in self._section_collections(section):
                names = _label_names(collection)
                for label in owner_labels(names, label_prefix):
                    slug = label[len(label_prefix) + 1 :].lower()
                    row = owned.setdefault(slug, OwnedRow(label=label))
                    row.rating_keys.append(_rating_key(collection))
                    row.section_types.add(section.type)
                    row.group_labels.append(frozenset(name.lower() for name in names if is_group_label(name)))
                    row.section_keys.append(str(getattr(section, "key", "")))
        return owned

    def marked_account_ids(self) -> set[int]:
        """Plex account ids that still have a marker-carrying collection on this server.

        A SECOND, INDEPENDENT answer to "does this person's row still exist", deliberately not derived
        from ``collection.labels``. ``owned_collections`` above reads labels, and plex-safety rule 4 is
        explicit that a label re-read which SUCCEEDS carrying no ``<Label>`` is indistinguishable from
        a genuinely unlabelled row — so a prune that removes an exclude on the strength of that one
        read can un-hide a live row (see ``privacy.dead_private``, which now requires both sources to
        agree before it removes anything).

        Independent because the marker travels in the TITLE, which arrives inline in the collections
        listing that a real PMS returns — no per-collection re-read, and therefore not the read that
        can come back silently empty. Costs no extra PMS calls either: ``_section_collections`` is
        cached for the run.

        Not a replacement for the label read: a marked row with no label is exactly the orphan
        ``sweep_broken_rows`` deletes, and only the label is what a ``label!=`` exclude can match on.
        This is here to make the pair disagree loudly rather than to be believed alone.
        """
        return {account for _collection, account in self._marked()}

    def marked_collections(self) -> dict[int, int]:
        """ratingKey -> marker account id for every marker-carrying collection (a shared row's is 0).

        Read from the titles of the cached listing, like `marked_account_ids`, so it does not depend on the label
        re-read that can come back empty. A key here that `owned_collections` did not return is a row of ours
        whose labels read empty.
        """
        marked: dict[int, int] = {}
        for collection, account in self._marked():
            key = _collection_key(collection)
            if key is not None:
                marked[key] = account
        return marked

    def _marked(self) -> Iterator[tuple[Collection, int]]:
        """Every collection in the cached listing whose title carries a marker, with the marker's account id."""
        for section in self.sections():
            for collection in self._section_collections(section):
                account = marker_account(collection.title)
                if account is not None:
                    yield collection, account

    def list_owned_collections(self, label_prefix: str = "shortlist") -> list[dict]:
        """Every shortlist-owned collection currently on the server — one entry each (NOT collapsed by
        slug), for a cleanup audit. Read-only and label-based, so it lists rows even for users or rows
        no longer in the database (exactly the drift a cleanup needs to catch). Returns one
        ``{library, title, label, rating_key}`` per collection."""
        out: list[dict] = []
        for section in self.sections():
            for collection in self._section_collections(section):
                label = next(iter(owner_labels(_label_names(collection), label_prefix)), None)
                if label is None:
                    continue
                out.append(
                    {
                        "library": section.title,
                        "title": collection.title,  # raw (carries the invisible marker); caller strips it
                        "label": label,
                        "rating_key": collection.ratingKey,
                    }
                )
        return out

    def confirm_unlabelled(self, collection: Collection, label_prefix: str = "shortlist") -> bool:
        """Re-read ONE collection straight from the PMS and report whether it really has no label.

        The guard on the only destructive decision Shortlist makes from a label read. A real PMS does
        NOT return ``<Label>`` children in the section listing — verified on 1.43.3.10861: 103
        collections, zero labels — so ``collection.labels`` is only ever populated because plexapi
        silently re-reads each collection behind the attribute access. That is an implementation
        detail of a third-party library sitting on the path to ``delete()``. A re-read that FAILS raises
        and is caught; the dangerous case is a re-read that SUCCEEDS carrying no ``<Label>``, which is
        indistinguishable from a genuinely unlabelled row.

        Get it wrong in that direction and every Shortlist row on the server is an unlabelled orphan
        — ``delete_owned_collection`` accepts our title marker alone as proof of ownership, so the
        sweep would delete all of them and the run would report success.

        So before deleting, ask the server again, explicitly. Returns True only when a fresh read
        still shows no ``{label_prefix}_*`` label. A failed re-read returns False — refusing to
        delete on an unreadable answer is the whole point.
        """
        try:
            collection.reload()
        except Exception as e:
            logger.warning(
                "{}: could not re-read labels before deleting — leaving it alone ({})",
                log_title(collection.title),
                type(e).__name__,
            )
            return False
        return not owner_labels(_label_names(collection), label_prefix)

    def owned_row_surfaces(self, label_prefix: str = "shortlist", *, flags: bool = True) -> list[dict]:
        """Every Shortlist collection with the surfaces it is CURRENTLY claiming. Read-only.

        The answer to a question nothing in the app could previously ask. ``promotedToOwnHome`` is the
        one surface no share filter can hide — the owner is never restricted (rule 5) — so when
        somebody reports seeing another person's row on their Home screen, these three flags ARE the
        diagnosis. No tool reported them, so the report could not be investigated at all (issue #75).

        A collection counts as ours if it carries our label OR our invisible title marker, and BOTH
        are reported, because the two disagreeing is itself the finding: a marked collection with no
        label is one that no ``label!=`` exclude can hide and that ``sweep_broken_rows`` deletes as an
        orphan (issue #76). Anything with neither is somebody else's and is skipped (rule 4).

        ``flags=False`` skips the surface read entirely, for a caller that only needs to know WHICH
        collections are ours — the flags cost one ``visibility()`` round-trip each (91 of them on a
        real 46-user server), which is worth paying to answer "where is this row showing" and not
        worth paying to count rows.
        """
        out: list[dict] = []
        for section in self.sections():
            for collection in self._section_collections(section):
                label = next(iter(owner_labels(_label_names(collection), label_prefix)), None)
                marked = has_marker(collection.title)
                if label is None and not marked:
                    continue
                row = {
                    "library": section.title,
                    "library_key": str(section.key),
                    # Marker stripped and the account id it encodes shown instead — two users' rows
                    # are otherwise IMPOSSIBLE to tell apart by eye (see log_title).
                    "title": log_title(collection.title),
                    "label": label or "",
                    "marked": marked,
                    "rating_key": int(collection.ratingKey),
                }
                if flags:
                    try:
                        recommended, own_home, shared_home = _surface_flags(collection.visibility())
                        row |= {"recommended": recommended, "own_home": own_home, "shared_home": shared_home}
                    except Exception as e:
                        # One unreadable hub must not cost the whole walk — this is the tool someone
                        # reaches for when the server is already misbehaving.
                        row["error"] = http_retry.describe_error(e)
                out.append(row)
        return out

    def matches_section(self, collection: Collection, section: LibrarySection) -> bool:
        """Whether this collection's type matches the library it lives in.

        Plex fixes a collection's subtype from the items it is CREATED with and never revises it,
        so a collection built from shows keeps `subtype="show"` even after its contents are
        swapped for movies. A mismatched collection is matched by neither `filterMovies` nor
        `filterTelevision`, which makes it impossible to hide from anyone — so it must be
        deleted and recreated, never edited in place (a large production server, 2026-07-12).

        The subtype is conclusive, so it answers on its own: falling through to the items would
        cost a PMS round-trip per user per library, every night, for rows that are already fine.
        The item check is only the fallback for a collection with no subtype at all — and an
        EMPTY one is deliberately treated as matching, because a collection with nothing in it
        shows nobody anything.
        """
        subtype = getattr(collection, "subtype", None)
        if subtype:
            return subtype == section.type
        return all(item.type == section.type for item in collection.items())

    def collections_titled(self, title: str) -> list[Collection]:
        """Every collection on the server, in ANY library, whose title Plex treats as ``title``.

        A collection's title is a row in Plex's server-wide `tags` table, compared `COLLATE NOCASE`
        (ASCII letters only), so a rename is refused while any other collection anywhere carries the
        name — not just one in the same library (tests/fixtures/pms_collection_title_tags.json).

        Read from the server, never the run's cache: this is asked right after Plex refused a rename, and
        the cache holds collections renamed earlier in the run under their old titles.
        """
        wanted = _tag_name(title)
        if self._sections_cache is None:
            self._sections_cache = self._server.library.sections()
        return [c for s in self._sections_cache for c in s.collections() if _tag_name(c.title) == wanted]

    def find_owned_collections(self, section: LibrarySection, wanted_label: str) -> list[Collection]:
        """Every collection in this section carrying `wanted_label` (case-insensitive).

        A user can have several rows, all sharing their label and told apart by title — so delivery
        picks the one with the matching title, and promotion promotes them all.
        """
        wl = wanted_label.lower()
        return [c for c in self._section_collections(section) if any(label.tag.lower() == wl for label in c.labels)]

    def create_collection(self, section: LibrarySection, title: str, items: list) -> Collection:
        collection = self._server.createCollection(title=title, section=section, items=items)
        # Keep the per-section cache WARM: append the new collection rather than wiping the whole
        # cache. Wiping meant every subsequent user re-read the ENTIRE (and growing) section.collections()
        # list to find their own row — O(N^2) PMS reads across a rollout, the dominant delivery cost on a
        # busy server (a 48-user run, 2026-07-18). Its label is applied next (stored_label reloads
        # this same object in place), so the cached entry becomes correctly labelled.
        self._remember_created(section, collection)
        return collection

    def _remember_created(self, section: LibrarySection, collection: Collection) -> None:
        """Keep the section's collection cache warm after a create: append, never wipe (see ``create_collection``)."""
        cached = self._collections_cache.get(section.key)
        if cached is not None:
            cached.append(collection)

    def _smart_write(self, key: str, method: str):
        """Send the smart-row write at `key` with the HTTP `method` ("post" or "put") through the PMS session."""
        session = self._server._session
        return self._server.query(key, method=getattr(session, method))

    def create_smart_collection(self, section: LibrarySection, title: str, keys: list[int], sort: str) -> Collection:
        """Create a smart collection whose rule is the fixed id list ``keys``, sorted by Plex with ``sort``.

        Plex builds an id-list row in a few milliseconds where a hand-picked one costs 140 to 290 ms in a large
        Movies library (tests/fixtures/pms_smart_id_list_row.json). The caller labels it straight away, as for
        any new row. The cache is kept warm exactly like ``create_collection``.
        """
        machine = self._server.machineIdentifier
        base = f"server://{machine}/com.plexapp.plugins.library/library/sections/{section.key}/all"
        args = {
            "uri": _smart_rule_uri(base, _smart_media_type(section), keys, sort),
            "type": _smart_media_type(section),
            "title": title,
            "smart": 1,
            "sectionId": section.key,
        }
        key = f"/library/collections{joinArgs(args)}"
        created = self._smart_write(key, "post")
        if created is None:
            raise RuntimeError(f"Plex answered the create of smart row '{log_title(title)}' with nothing")
        collection = Collection(self._server, created[0], initpath=key)
        self._remember_created(section, collection)
        return collection

    def set_smart_items(self, collection: Collection, keys: list[int], sort: str) -> None:
        """Replace a smart row's id list and sort in place. The ratingKey and every setting stay.

        The rule keeps the library and type it was created with: only the ids and the sort are swapped.
        """
        content = getattr(collection, "content", None)
        if not isinstance(content, str) or "?" not in content:
            raise ValueError(f"smart collection '{log_title(collection.title)}' carries no rule to rewrite")
        media_type = _smart_rule_params(content).get("type", "1")
        uri = _smart_rule_uri(content.split("?", 1)[0], int(media_type), keys, sort)
        key = f"{collection.key}/items{joinArgs({'uri': uri})}"
        retry_idempotent(lambda: self._smart_write(key, "put"), label=log_title(collection.title))
        logger.info("{}: smart row set to {} item(s), sorted by {}", log_title(collection.title), len(keys), sort)

    def stored_label(
        self, collection: Collection, label: str, *, required: tuple[str, ...] = (), extra: str | None = None
    ) -> str:
        """Ensure `label` is on the collection and return it AS STORED (Plex title-cases it).

        ``extra`` puts a SECOND label on in the same write. Measured on a large server 2026-09-06: a label PUT
        costs ~9.3s whatever it carries, and every new row takes two of them (its ``shortlist_<user>``
        and the constant ``shortlist``) — 64 PUTs, 593s, 21% of that run. plexapi's ``editTags``
        sends ONE ``PUT /library/sections/<key>/all``, so passing both spends one write instead of two.

        ``required`` labels (the owner's group labels) ride in the same write and are as critical as
        ``label``: once share filters are trimmed they are the only thing hiding the row from some
        accounts, so one that does not persist raises and the caller deletes the row.

        The batch endpoint (`edit_labels_batch`) ADDS to the labels already on a collection and removes none
        (`tests/fixtures/pms_collection_label_batch_edit.json`). plexapi's ``addLabel`` is different: it sends an
        absolute label list built from the in-memory ``collection.labels`` plus the new ones, so a stale in-memory
        list can drop a label the server has. ``delivery._apply_shortlist_label`` keeps its own guard on existing
        rows for that reason.

        ``extra`` is cosmetic (Kometa coexistence), so a miss warns and returns normally.
        """
        present = {tag.tag.lower(): tag.tag for tag in collection.labels}
        existing = present.get(label.lower())
        critical = [name for name in (label, *required) if name.lower() not in present]
        wanted = list(critical)
        if extra is not None and extra.lower() not in present:
            wanted.append(extra)
        if not wanted:
            return existing  # type: ignore[return-value]

        try:
            # Retried like any other idempotent PMS write: re-sending the same label set is a no-op,
            # and a transient 5xx here makes the CALLER DELETE THE ROW (see
            # `delivery._create_labelled_collection`). Plex answers 500-at-10.0s under load often
            # enough that the self-test for this change needed four attempts to create one
            # collection, so an un-retried label write would bin rows for no reason.
            retry_idempotent(lambda: collection.addLabel(wanted), label=log_title(collection.title))
        except Exception as error:
            # Gate on WHICH labels failed, never on how many were sent: a row that already carries
            # everything critical and needs only the cosmetic one sends `wanted == [extra]`, and
            # raising then would DELETE a row over a label that is decorative.
            if not critical:
                logger.warning(
                    "{}: could not add the '{}' label ({}) — the row is fine, but a co-managing tool may keep "
                    "reordering it",
                    log_title(collection.title),
                    extra,
                    failure_summary(error),
                )
            elif len(wanted) == len(critical):
                raise
            else:
                # Fall back to the critical labels alone, so a batched failure is no worse than the
                # separate writes this replaced.
                logger.warning(
                    "{}: could not write labels {} together ({}) — retrying with {} alone",
                    log_title(collection.title),
                    wanted,
                    failure_summary(error),
                    critical,
                )
                retry_idempotent(lambda: collection.addLabel(critical), label=log_title(collection.title))
        collection.reload()
        stored_names = {name.lower(): name for name in _label_names(collection)}
        for name in (label, *required):
            if name.lower() not in stored_names:
                raise RuntimeError(f"label {name!r} did not persist on collection {log_title(collection.title)!r}")
        stored = stored_names[label.lower()]
        if stored != label:
            logger.debug("Plex stored label {!r} as {!r}", label, stored)
        if extra is not None and extra.lower() not in stored_names:
            # Never fatal, and never silent: the row is found, hidden and managed entirely through
            # `label`. All this costs is a co-managing tool reordering this one row.
            logger.warning(
                "{}: the '{}' label did not persist — the row is fine, but a co-managing tool may keep reordering it",
                log_title(collection.title),
                extra,
            )
        return stored

    def edit_labels_batch(self, section_key: str, rating_keys: list[int], label: str, *, remove: bool = False) -> None:
        """Add `label` to, or remove it from, many collections of one library in ONE write.

        Shapes recorded in `tests/fixtures/pms_collection_label_batch_edit.json`: an add keeps every label
        already there, and `label[].tag.tag-` removes only the named label. Plex stores a new tag with its
        first letter capitalised, so compare case-folded.

        Raises:
            Whatever the PMS write raises after the retries.
        """
        tag = "label[].tag.tag-" if remove else "label[0].tag.tag"
        query = urlencode(
            [("type", "18"), ("id", ",".join(str(k) for k in rating_keys)), ("label.locked", "1"), (tag, label)]
        )
        path = f"/library/sections/{section_key}/all?{query}"
        retry_idempotent(
            lambda: self._server.query(path, method=self._server._session.put),
            label=f"{'remove' if remove else 'add'} label {label!r} on {len(rating_keys)} collections",
        )

    def visible_collection_keys(self) -> set[int]:
        """ratingKeys of every collection this client's account can list in any library.

        Read AS that account (build the client with its token). A failed read raises: it must never look like
        "nothing visible".
        """
        visible: set[int] = set()
        for section in self.sections():
            for collection in self._section_collections(section):
                key = _collection_key(collection)
                if key is not None:
                    visible.add(key)
        return visible

    def _is_sentinel(self, collection: Collection) -> bool:
        """A privacy-check collection: the title prefix, no `shortlist_` person label, and either both group-0 labels
        or (a run died between creating it and labelling it) nothing but the constant `shortlist` label, or no label.

        An empty label read is not proof (rule 4): a collection that reads as holding no real label must also end
        in the random suffix we add, and a fresh re-read must still show one of those label sets.
        """
        # The title first: reading `collection.labels` is a PMS round trip per collection, and a foreign one never
        # has this title.
        if not collection.title.startswith(SENTINEL_TITLE_PREFIX):
            return False
        labels = {name.lower() for name in _label_names(collection)}
        if owner_labels(labels):
            return False
        group_zero = {f"{GROUP_LABEL_PREFIX}_0_0", f"{GROUP_LABEL_PREFIX}_0_1"}
        if group_zero <= labels:
            return True
        if not labels <= {LABEL_PREFIX} or not is_sentinel_title(collection.title):
            return False
        if not self.confirm_unlabelled(collection, LABEL_PREFIX):
            return False
        reread = {name.lower() for name in _label_names(collection)}
        return reread <= {LABEL_PREFIX} or group_zero <= reread

    def privacy_sentinels(self) -> list[Collection]:
        """Every leftover privacy-check collection (see `_is_sentinel`)."""
        return [c for section in self.sections() for c in self._section_collections(section) if self._is_sentinel(c)]

    def delete_privacy_sentinel(self, collection: Collection) -> None:
        """Delete a privacy-check collection, and only one.

        Raises:
            PermissionError: Unless `_is_sentinel` holds: the title prefix, no person label, and either both group-0
                labels or the 8-hex suffix plus a fresh re-read that confirms nothing but `shortlist` (or no label).
        """
        if not self._is_sentinel(collection):
            raise PermissionError(f"refusing to delete {collection.title!r}: not a privacy-check collection")
        self._delete(collection)

    def promote(
        self,
        collection: Collection,
        *,
        shared: bool = True,
        # Defaults to OFF: `home` is promotedToOwnHome, the SERVER OWNER's Home shelf, and the owner
        # has no share filter — anything landing there is visible to them with nothing able to hide
        # it. A privacy tool must never put a row on that surface by omission; callers say so.
        home: bool = False,
        recommended: bool = True,
    ) -> None:
        """Hide from library browsing but promote onto the chosen surfaces (Home / Library Recommended).

        ``modeUpdate(hide)`` is unconditional — it hides the collection from normal library BROWSE and
        is the leak-safe half of promotion, independent of where the row is shown. ``home``/``shared``/
        ``recommended`` pick the surfaces (a per-row placement).

        Position is NOT set here: ``move(after=None)`` per collection per run is the very primitive
        `place_rows` documents as unusable on its own — it writes ``min - 1000``, and a built-in stuck
        at the minimum (a library's own `movie.recentlyadded` refuses to move) makes everything sent
        above it land ON that value (measured: one rebuild collapsed 72 of 94 hubs onto `1000`).
        `place_rows` owns position, and a row with no per-library placement already defaults to the top.
        """
        start = time.monotonic()

        def _apply() -> None:
            collection.modeUpdate(mode="hide")
            hub = collection.visibility()
            hub.updateVisibility(recommended=recommended, home=home, shared=shared)

        # Retry the whole promote on a PMS timeout — it's idempotent, and a busy server can time out a
        # single mutation that a retry (with the server given room to breathe) then completes.
        retry_idempotent(_apply, label=log_title(collection.title))
        logger.info(
            "{}: promoted (home={} shared={} library={}) in {:.1f}s",
            log_title(collection.title),
            home,
            shared,
            recommended,
            time.monotonic() - start,
        )

    def hide_from_browse(self, collection: Collection) -> None:
        """Hide a collection from its library's normal browse view, without promoting it anywhere.

        The browse-hiding half of ``promote``, for a row that must not wait for promotion: a person's
        first row has no ``label!=`` exclude in anyone's share filter until the run's merge phase. Not
        retried — callers treat it as best-effort, and ``promote`` applies the same mode again.
        """
        collection.modeUpdate(mode="hide")

    def reads_as_on_owner_home(self, collection: Collection) -> bool:
        """Is this collection currently on the owner's Home shelf? A read, never a write.

        Split out so a DRY RUN can report the real list. Previewing by title alone would name every
        collection considered rather than the ones actually stranded, and the preview is what an
        operator reads before authorising the live pass.
        """
        return bool(getattr(collection.visibility(), "promotedToOwnHome", False))

    def claims_any_surface(self, collection: Collection) -> bool:
        """Does this collection claim ANY surface right now? A read, never a write.

        The dry-run twin of ``demote_all``. Without it a preview counts every candidate rather than
        the ones that would actually change — so the Tools button offered to "fix" rows that were
        already down (caught on the live server: preview said 2, the live pass corrected 0).
        """
        return any(_surface_flags(collection.visibility()))

    def demote_all(self, collection: Collection, *, reason: str = "") -> bool:
        """Take a collection off EVERY surface, leaving it (and its label) in place.

        This is what "pause" means: the person stops seeing their row, but the collection and its
        label survive, so every other account's `label!=` exclude still matches it and unpausing is
        a re-promote rather than a rebuild. Deleting would cost a full LLM re-curation to undo.

        Monotonically private — it only ever removes visibility — so it needs no privacy gate.
        Idempotent: reads first and writes nothing when the collection already claims nothing.
        """
        hub = collection.visibility()
        claims = _surface_flags(hub)
        if not any(claims):
            return False
        retry_idempotent(
            lambda: hub.updateVisibility(recommended=False, home=False, shared=False),
            label=log_title(collection.title),
        )
        logger.info("{}: taken off every surface{}", log_title(collection.title), f" ({reason})" if reason else "")
        return True

    def demote_own_home(self, collection: Collection) -> bool:
        """Take a collection off the SERVER OWNER's Home shelf, leaving its other surfaces alone.

        The one convergence write that is always safe: ``promotedToOwnHome`` is the owner's Home, the
        owner has no share filter, and so nothing can hide a row that lands there. Clearing it only
        ever makes the server MORE private, which is why this needs no privacy gate and can run for
        collections the promote phase never reached.

        Idempotent by design — reads the hub first and writes nothing when the flag is already off,
        so a nightly converge over hundreds of collections costs reads, not writes. Returns True only
        when a write actually happened.
        """
        hub = collection.visibility()
        recommended, own_home, shared_home = _surface_flags(hub)
        if not own_home:
            return False
        retry_idempotent(
            lambda: hub.updateVisibility(recommended=recommended, home=False, shared=shared_home),
            label=log_title(collection.title),
        )
        logger.info("{}: demoted off the owner's Home (converge)", log_title(collection.title))
        return True

    def place_rows(
        self,
        section: LibrarySection,
        *,
        label_prefix: str,
        sequence: list[tuple[str, object]],
        dry_run: bool = False,
        attempts: int = _HUB_ORDER_ATTEMPTS,
    ) -> ShelfPlacement:
        """Arrange this library's Recommended shelf so our rows sit where the owner asked.

        ``sequence`` is the wanted arrangement of OUR rows and the landmarks they are placed against,
        top first. Every ``("rows", …)`` block is preceded by exactly one POSITION marker that applies
        to it alone — ``("anchor", title)`` to sit below that hub, ``("anchor_before", title)`` to sit
        above it, or ``("top", "")`` for the top of the shelf (``ANCHOR_KINDS`` and ``TOP``). A marker may
        repeat; blocks against one anchor accumulate in sequence order. An entry is therefore either a
        marker — naming a hub we did not create, chosen by the owner as the thing to sit next to — or
        ``("rows", {ratingKeys})``, one
        row's collections, whose order among themselves is meaningless and is left as it is.

        HOW, AND WHY IT IS THE ONLY WAY THAT LASTS. Plex stores each hub's position as a float
        (``hub_templates."order"``) and inserts by halving a gap, so a gap dies after ~50 inserts and
        every later move is accepted and silently dropped — for every client, Plex's own web app
        included — until the values are re-spaced. Two operations never halve: "to the top" takes
        ``min - 1000`` and "after the last hub" takes ``max + 1000``.

        To-the-top is not usable. A library's built-in hub (``movie.recentlyadded``) can hold the
        minimum and refuses to move, so everything sent above it lands ON its value instead: measured
        on a real server, one 94-hub rebuild collapsed 72 hubs onto a single float (2026-09-12).

        So the shelf is built from the BOTTOM. Walk the wanted order and send each hub to the end in
        turn; every move takes ``max + 1000``, so the shelf finishes in exactly that order with values
        1000 apart. It re-spaces as a side effect, which means it REPAIRS a collapsed library instead
        of eroding it — verified on both of that server's libraries: 130 and 137 moves, exact
        arrangement, every hub left with its own value.

        The cost is that it repositions hubs we did not create. Their order relative to each other is
        preserved exactly — only our rows move within them — and it is the only way to honour "put my
        row after that collection" without the halving insert. Owner decision, 2026-09-12.

        Writes NOTHING when the shelf already matches: the comparison happens before any move, so a
        settled shelf costs one read.
        """
        owned = [
            c
            for c in self._section_collections(section)
            if has_marker(c.title) or owner_labels(_label_names(c), label_prefix)
        ]
        key_by_title = {c.title: c.ratingKey for c in owned}
        owned_keys = {c.ratingKey for c in owned}
        title_by_key = {c.ratingKey: c.title for c in owned}

        def key_of(hub) -> int | None:
            """The ratingKey of OUR collection behind this hub, or None when the hub is not ours.

            By identifier. The manage listing keeps a collection's title from when it was promoted, so
            matching by title made every row renamed in place — a `{top_seed}` row, most nights — read
            as another tool's hub: the pass found the shelf out of order, rebuilt all of it, and
            reported every row as put back (a large production server, 2026-09-16). Title is only the fallback for an
            identifier that names no ratingKey at all.
            """
            rating_key = hub_rating_key(hub)
            if rating_key is None:
                return key_by_title.get(getattr(hub, "title", "") or "")
            return rating_key if rating_key in owned_keys else None

        #: The anchors this pass actually placed against. Built inside the attempt loop from the
        #: anchors that RESOLVED, because naming a refused one here put it in the "we arranged the
        #: shelf" record as well as in its own "could not place" record.
        audit_anchor = TOP
        moved: dict[str, str] = {}
        #: EVERY hub this call repositioned, ours or not. `moved` holds only our row titles, because
        #: that is what the events feed is read for — but the skipped/verified decision has to know a
        #: write happened at all, and a bottom-build moves the backbone too. Counting only our rows
        #: made a pass that moved one foreign hub report "already in place" on its next attempt.
        writes = 0

        for attempt in range(1, attempts + 2):
            order = [hub for hub in section.managedHubs() if hub is not None]
            idents = [h.identifier for h in order]
            by_ident = {h.identifier: h for h in order}
            title_of = {h.identifier: (getattr(h, "title", "") or "") for h in order}
            key_by_ident = {h.identifier: key_of(h) for h in order if is_collection_hub(h)}
            #: Our rows named as they are NOW, for the audit — the manage listing's title can be stale.
            row_title = {ident: title_by_key.get(key) or title_of[ident] for ident, key in key_by_ident.items()}

            plan = plan_shelf(
                [
                    ShelfHub(
                        identifier=h.identifier,
                        title=title_of[h.identifier],
                        promoted=is_promoted(h),
                        anchorable=can_anchor(h),
                        row_key=key_by_ident.get(h.identifier),
                    )
                    for h in order
                ],
                sequence,
            )
            wanted, spliced, refused = plan.wanted, plan.spliced, plan.refused
            for name in refused:
                logger.info(
                    "hub order: anchor {!r} is not on {}'s shelf — leaving those rows where they are",
                    name,
                    section.title,
                )
            audit_anchor = ", ".join(plan.anchors) or TOP
            if not spliced:
                return ShelfPlacement(
                    anchor=audit_anchor,
                    moved=list(moved.values()),
                    # `writes`, not 0 — a retry can reach here having already moved hubs, and
                    # reporting none lost them from the audit (plex-safety rule 10).
                    repositioned=writes,
                    skipped=not writes,
                    # Every block we had was refused, so say THAT rather than "nothing delivered here".
                    reason="anchor not found" if refused else "no rows in this library",
                    refused=refused,
                )

            # Compare only the hubs this call is arranging. A hub left OUT — a paused person's row,
            # or anyone's hub promoted nowhere — sits on no shelf, so where it falls is not a reason
            # to rewrite anything. Comparing the whole list made every pass find a difference it could
            # never fix and rewrite the shelf for ever.
            in_play = set(wanted)
            current = [i for i in idents if i in in_play]
            if current == wanted:
                if not writes:
                    return ShelfPlacement(
                        anchor=audit_anchor,
                        moved=[],
                        repositioned=0,
                        skipped=True,
                        reason="already in place",
                        refused=refused,
                    )
                logger.info(
                    "hub order: arranged {} hub(s) in {} — {} move(s) over {} attempt(s), verified",
                    len(wanted),
                    section.title,
                    writes,
                    attempt - 1,
                )
                return ShelfPlacement(
                    anchor=audit_anchor,
                    moved=list(moved.values()),
                    repositioned=writes,
                    skipped=False,
                    verified=True,
                    refused=refused,
                )
            if attempt > attempts:
                break
            if dry_run:
                logger.info("[dry-run] hub order: would arrange {} hub(s) in {}", len(wanted), section.title)
                return ShelfPlacement(
                    anchor=audit_anchor,
                    # `spliced`, not `ours_here` — the same accounting the real pass uses. Keyed on
                    # ownership, the preview credited a row whose anchor was REFUSED as one it would
                    # move, next to a record saying it could not be placed.
                    moved=[row_title[i] for i in displaced_rows(current, wanted, spliced)],
                    # The preview must state what a real pass would WRITE, backbone included — an
                    # owner told to trust it should not be shown a smaller number than the truth.
                    repositioned=sum(1 for n, i in enumerate(wanted) if not (n == 0 and i == idents[-1])),
                    skipped=False,
                    dry_run=True,
                    refused=refused,
                )

            if not writes:
                # Judged once, on the shelf as we found it. A retry starts from our own half-finished
                # moves, and rows displaced by those are not evidence of anything. `spliced`, not
                # `ours_here`: a row whose anchor was REFUSED rides along in the backbone, and the feed
                # must not say "we moved Row A" beside "we could not place Row A".
                moved = {ident: row_title[ident] for ident in displaced_rows(current, wanted, spliced)}

            # Bottom-build: each hub in turn to the END of the shelf, which is the one insert with
            # room to spare. `tail` tracks the hub currently last so the model never re-reads.
            tail = idents[-1]
            for ident in wanted:
                if ident == tail:
                    continue
                by_ident[ident].reload().move(after=by_ident[tail])
                writes += 1
                tail = ident

        logger.warning(
            "hub order: {}'s shelf is still not in the wanted order after {} attempts and {} move(s) — "
            "Plex accepted the moves and did not apply them, which is what a library whose hub "
            "positions have collapsed onto one float value looks like from here",
            section.title,
            attempts,
            writes,
        )
        return ShelfPlacement(
            anchor=audit_anchor,
            moved=list(moved.values()),
            repositioned=writes,
            skipped=False,
            verified=False,
            refused=refused,
        )

    def set_items(self, collection: Collection, existing_items: list, add_items: list, wanted_keys: list[int]) -> None:
        """Add/remove to make the collection exactly ``wanted_keys``, and pin it to custom sort — but do
        NOT order it (that's the deferred ``order_collection`` pass).

        The caller passes the ALREADY-FETCHED current membership (``existing_items``) and ONLY the media
        items to add (``add_items``), so this makes ZERO extra PMS reads. Re-reading
        ``collection.items()`` here, or fetching every wanted item when only a few changed, is the dominant
        per-user delivery cost on a slow, single-writer PMS, serialized across users (a large production
        server, 2026-07-18).

        Ordering (Plex's ``moveItem``, one PMS round-trip per item, no bulk API) is deliberately NOT done
        here: it runs once at the very end via ``order_collection`` — best-effort, so a slow PMS degrades
        the ordering, never the delivery or the leak-safe promotion.
        """
        wanted_set = set(wanted_keys)
        to_remove = [i for i in existing_items if i.ratingKey not in wanted_set]
        if add_items:
            try:
                # Safe to repeat: a Plex collection is a SET, so re-adding an item the first attempt
                # already landed is a no-op, and a partially-applied add converges on the retry.
                retry_idempotent(lambda: collection.addItems(add_items), label=log_title(collection.title))
            except Exception as exc:
                if plex_status(exc) != 400:
                    raise
                # Raised from HERE, not inferred by the caller, so "the collection refuses items" can
                # never be confused with a 400 from the removeItems or sortUpdate below. Those are
                # different endpoints and a rebuild does not fix them.
                raise CollectionRejectedItems(str(exc)) from exc
        if to_remove:
            _remove_items(collection, to_remove)
        retry_idempotent(lambda: collection.sortUpdate(sort="custom"), label=log_title(collection.title))
        # INFO only when the membership actually MOVED. A steady row is the common case on a nightly
        # converge, and "items +0 -0" once per collection buried the lines that mattered — a
        # 96-collection server logged ~96 of them a night saying nothing happened.
        if add_items or to_remove:
            logger.info("{}: items +{} -{}", log_title(collection.title), len(add_items), len(to_remove))
        else:
            logger.debug("{}: items unchanged", log_title(collection.title))

    def order_collection(self, collection: Collection, wanted_keys: list[int]) -> int:
        """Order a collection to ``wanted_keys`` (ranked) via ``moveItem`` — the expensive one-call-per-item
        step, run in a best-effort pass AFTER promotion (never under the delivery write-lock). Moves ONLY
        items actually out of place, so a steady row that barely changed costs a few calls or none.
        Returns the number of moves made.

        The WHOLE row, deliberately uncapped. This ordered only the top 15 until an owner opened a
        30-pick row and found it ranked to halfway and alphabetical after that — and concluded the
        release-date weighting was broken, because the half they could see was the unranked half. The
        cap's premise (it is "the part a viewer sees before see all") holds for the Home shelf and fails
        in the collection itself, which is where someone checking their row actually looks.

        No runaway risk to guard: ``row.size`` and a row's own ``size`` are both validated 5..40, so this
        list is already bounded by a number the owner sets and can see. A second hardcoded cap only meant
        two numbers had to be kept in step while one of them was invisible — set 30, silently get 15.
        Cost is a few minutes on a cold rollout where every collection is new, and seconds once rows are
        in order; this is the last phase, everything is already delivered, hidden and promoted before it
        runs, and the next run re-applies whatever it misses.
        """
        start = time.monotonic()
        collection.reload()
        now = collection.items()
        by_key = {i.ratingKey: i for i in now}
        order = [i.ratingKey for i in now]  # our model of the live order, kept in sync as we move
        target = [k for k in wanted_keys if k in by_key]
        moves = 0
        previous: int | None = None  # the ratingKey the current target item must sit right after
        for key in target:
            want_idx = 0 if previous is None else order.index(previous) + 1
            if order.index(key) != want_idx:
                collection.moveItem(by_key[key], after=(by_key[previous] if previous is not None else None))
                order.remove(key)
                order.insert(0 if previous is None else order.index(previous) + 1, key)
                moves += 1
            previous = key
        if moves:
            logger.info(
                "{}: reordered {}/{} in {:.1f}s",
                log_title(collection.title),
                moves,
                len(target),
                time.monotonic() - start,
            )
        return moves

    def upload_poster(self, collection: Collection, image: bytes) -> None:
        """Set a custom poster on a collection from raw image bytes (cosmetic; our own collection only).

        Callers only ever pass a collection Shortlist owns (just-created + labelled, or found by our
        label), so this doesn't re-check ownership — a freshly created collection's ``labels`` aren't
        yet populated, and reloading purely to re-assert an invariant the caller already holds would
        cost a PMS round-trip per poster.

        plexapi's ``uploadPoster`` reads from a URL or a filepath, so the in-memory bytes are written
        to a temp file, uploaded, then deleted in a ``finally`` (rule 7: no scaffolding left behind on
        the server or the local disk, even if the write or upload fails). Retried like any idempotent
        PMS write.
        """
        # Reserve the path first, then write INSIDE the try, so a failed write still hits the finally.
        fd, path = tempfile.mkstemp(suffix=".png")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(image)
            label = f"uploadPoster {log_title(collection.title)!r}"
            retry_idempotent(lambda: collection.uploadPoster(filepath=path), label=label)
        finally:
            with contextlib.suppress(OSError):
                os.remove(path)

    def reset_poster(self, collection: Collection) -> None:
        """Revert a collection to Plex's own artwork after we set a custom poster (cosmetic, best-effort).

        Selects a Plex-provided poster from the collection's options (the first that isn't our upload) and
        unlocks the field so Plex manages it again. A collection with no such poster is only unlocked. A
        selection that still fails after the retries is logged and the field is unlocked anyway.

        Raises:
            Exception: The unlock failed after the retries.
        """

        def _select_default() -> None:
            options = collection.posters()
            # Our uploads carry provider "upload"/"local"; prefer anything else (a Plex/agent poster).
            default = next(
                (p for p in options if (getattr(p, "provider", None) or "") not in ("upload", "local", "")),
                None,
            )
            if default is not None:
                collection.setPoster(default)

        name = log_title(collection.title)
        label = f"resetPoster {name!r}"
        try:
            retry_idempotent(_select_default, label=label)
        except Exception as e:
            logger.warning(
                "{}: could not put Plex's own artwork back, so the custom poster may stay ({})", name, type(e).__name__
            )
        retry_idempotent(collection.unlockPoster, label=label)  # hand thumb management back to Plex

    def edit_collection_fields(self, collection: Collection, fields: dict[str, str | None]) -> None:
        """Set or hand back text fields on one of our collections, all in ONE PUT (issue #120).

        ``fields`` maps a Plex field name (``summary``, ``titleSort``) to the value to lock in, or to None
        to blank and unlock it so Plex manages it again. Locked, because an unlocked custom sort title
        is overwritten by the next title edit; and a blank unlocked one is rebuilt by Plex from the title
        (tests/fixtures/pms_collection_field_edits.json).

        ``Collection.edit`` rather than plexapi's batch mode on purpose: an object left in batch mode by
        a failure QUEUES every later edit instead of sending it — including a label write, which would
        then silently never reach Plex.
        """
        params: dict[str, str | int] = {}
        for name, value in fields.items():
            params[f"{name}.value"] = value or ""
            params[f"{name}.locked"] = 0 if value is None else 1
        retry_idempotent(lambda: collection.edit(**params), label=f"edit fields {log_title(collection.title)!r}")

    def reread_collection(self, collection: Collection) -> Collection:
        """A FRESH copy of one of our collections, read from the PMS now — for a decision the run's
        cached listing is too old to make (issue #120: whether a field still holds what Shortlist wrote).

        A separate object on purpose, never ``collection.reload()``: reloading the cached object would
        overwrite its labels with whatever this read returns, and a read that comes back without
        ``<Label>`` children would drop the row out of every later lookup this run (plex-safety rule 4).
        """
        return self._server.fetchItem(collection.key)  # a GET: the session's own Retry covers it

    def delete_owned_collection(self, collection: Collection, label_prefix: str) -> None:
        """Delete a collection only if it is provably ours (Kometa coexistence, plex-safety rule 4).

        Ownership is proven by EITHER a ``{label_prefix}_*`` label OR Shortlist's invisible 64-char
        title marker. The marker case matters for an ORPHAN — a per-user row whose label write never
        landed after an interrupted run: with no label, no ``label!=`` share filter can hide it, so it
        leaks to every user, and a label-only check would refuse to clean it up. The marker (a
        64-char zero-width suffix no other tool produces) still identifies it as ours."""
        labelled = bool(owner_labels(_label_names(collection), label_prefix))
        if not labelled and not has_marker(collection.title):
            raise PermissionError(
                f"refusing to delete {collection.title!r}: no {label_prefix}_* label, so it is not ours"
            )
        self._delete(collection)

    def _delete(self, collection: Collection) -> None:
        """Take a collection off every surface, then delete it. The caller has proven it is ours.

        The two writes are retried separately: after a delete lands there is no visibility left to read, and
        a delete that timed out after applying answers NotFound on the retry.
        """
        label = log_title(collection.title)
        # Read before the delete: plexapi reloads an object to fill a missing attribute, which a deleted one 404s.
        section_key = getattr(collection, "librarySectionID", None)

        def hide() -> None:
            collection.visibility().updateVisibility(recommended=False, home=False, shared=False)

        try:
            retry_idempotent(hide, label=label)
            retry_idempotent(collection.delete, label=label, already_done=NotFound)
        finally:
            # An int, or the whole cache goes: not knowing the library must not leave the dead collection listed.
            self.invalidate_collections_cache(section_key if isinstance(section_key, int) else None)

    def fetch_items(self, rating_keys: list[int]) -> tuple[list, list[int]]:
        """``(items, missing)`` for these ratingKeys — what Plex still has, and what has gone.

        Returns BOTH because a caller cannot otherwise tell: a partial batch comes back as a 200 with
        the dead keys simply absent (recorded: ``tests/fixtures/pms_metadata_batch_partial.json``,
        from a real PMS 1.43.3.10793), so the omission is silent. Reporting a row as having delivered
        a title Plex does not hold makes "why isn't X in my row" unanswerable from the audit trail,
        which is the one thing plex-safety rule 10 exists to guarantee.

        Plex 404s only when NOT ONE requested key exists — so a ``NotFound`` here means every one has
        been deleted, and the honest answer is nothing found, everything missing. That case is
        ordinary and must not fail the run: ``to_add_keys`` is the DELTA, so on a steady night whose
        only change was a deletion, the delta IS the dead keys. Live on a real server
        (2026-08-18, run #17) that raised, taking down one person's whole delivery and the shared row
        while the other 45 were fine.

        An expired token (401 -> Unauthorized), an unreachable server and a 5xx all still raise: none
        is a NotFound, so a real outage can never be mistaken for a tidied library.
        """
        if not rating_keys:
            return [], []
        try:
            items = self._server.fetchItems(rating_keys)
        except NotFound:
            logger.warning(
                "PMS · none of the {} requested ratingKey(s) still exist: {}",
                len(rating_keys),
                ", ".join(str(k) for k in rating_keys[:10]),
            )
            return [], list(rating_keys)
        got = {int(k) for i in items if (k := getattr(i, "ratingKey", None)) is not None}
        missing = [k for k in rating_keys if k not in got]
        if missing:
            logger.warning(
                "PMS · {} of {} ratingKey(s) no longer exist: {}",
                len(missing),
                len(rating_keys),
                ", ".join(str(k) for k in missing[:10]),
            )
        return items, missing

    #: Keys per batch read. A ratingKey list rides in the URL path, so it is kept well short of URL limits.
    _VISIBLE_BATCH = 50

    def visible_to(self, token: str, rating_keys: list[int]) -> set[int]:
        """Which of these library items the account holding `token` can see (#115).

        Read AS that account: ``GET /library/metadata/{k1,k2,...}`` with its own server token. Recorded on
        a real PMS (`tests/fixtures/pms_share_filter_allow_lists.json`, ``read_as_account``): items its
        share filter hides are simply absent from a 200, and a batch holding none it can see is a 404.

        Args:
            token: The account's server token (plex-safety rule 9: never logged).
            rating_keys: Library items to check.

        Returns:
            The subset of `rating_keys` the account can see.

        Raises:
            Whatever the read raises for anything but a 404 — an expired token must never read as
            "nothing visible", which would empty that person's rows.
        """
        visible: set[int] = set()
        for start in range(0, len(rating_keys), self._VISIBLE_BATCH):
            batch = rating_keys[start : start + self._VISIBLE_BATCH]
            r = http_retry.get(
                self._server.url(f"/library/metadata/{','.join(str(k) for k in batch)}", includeToken=False),
                headers={"X-Plex-Token": token, "Accept": "application/json"},
                timeout=self._timeout,
            )
            if r.status_code == 404:
                continue
            r.raise_for_status()
            visible.update(int(m["ratingKey"]) for m in r.json().get("MediaContainer", {}).get("Metadata", []) or [])
        return visible & set(rating_keys)

    def user_hubs(self, user_token: str, path: str = "/hubs") -> list[dict]:
        """Fetch hubs AS another user (for visibility checks). Uses that user's server token, not the owner's."""
        r = http_retry.get(
            self._server.url(path, includeToken=False),
            headers={"X-Plex-Token": user_token, "Accept": "application/json"},
            timeout=self._timeout,
        )
        r.raise_for_status()
        return r.json().get("MediaContainer", {}).get("Hub", []) or []

    def item_thumb_path(self, rating_key: int) -> str | None:
        """The server-relative artwork path for one library item, or None when it has none.

        Read through :meth:`fetch_items` so **plexapi owns the response shape**, not this repo. There
        is no recorded fixture for a single ``GET /library/metadata/{key}`` carrying a ``thumb``
        (rule 11): the recorded ``pms_metadata_batch_partial.json`` settles the envelope and the
        partial-batch behaviour but was trimmed to ``ratingKey``/``type``, and every recorded ``thumb``
        this repo holds (``pms_collections_listing.json``, ``pms_play_history.xml.txt``) came off a
        different endpoint. Rather than parse a shape nobody has recorded, this leans on the same
        plexapi path the delivery pipeline already depends on in production.

        Defensive on purpose. An item with no artwork, or one whose ``thumb`` is anything other than a
        path on THIS server, is reported as None so the caller can answer "no picture" — never by
        following an absolute URL somewhere else, and never by inventing one.

        Args:
            rating_key: The item's Plex ratingKey.

        Returns:
            A path beginning with ``/`` (e.g. ``/library/metadata/123/thumb/1699999999``), or None.
        """
        items, _missing = self.fetch_items([rating_key])
        if not items:
            return None
        thumb = str(getattr(items[0], "thumb", "") or "")
        # A server-relative path only. plexapi hands back whatever the PMS wrote, and an absolute URL
        # would turn this into a fetcher for a host the owner never pointed us at.
        return thumb if thumb.startswith("/") and not thumb.startswith("//") else None

    def read_artwork(self, thumb_path: str) -> tuple[bytes, str]:
        """``(bytes, content-type)`` for a server-relative artwork path on this PMS.

        The owner's token goes in the HEADER, never the query string (rule 9): these bytes are handed
        to a browser by a proxy, and a token in the URL is a token in the browser's history.

        Args:
            thumb_path: A path from :meth:`item_thumb_path`. Must start with ``/``.

        Returns:
            The image bytes and the content type the PMS reported.

        Raises:
            ValueError: The path is not server-relative.
            httpx.HTTPStatusError: The PMS refused the read.
        """
        if not thumb_path.startswith("/") or thumb_path.startswith("//"):
            raise ValueError("artwork path must be relative to this server")
        r = http_retry.get(
            self._server.url(thumb_path, includeToken=False),
            headers={"X-Plex-Token": self._token},
            timeout=self._timeout,
        )
        r.raise_for_status()
        return r.content, r.headers.get("content-type", "image/jpeg")

    def scrobble_as(self, rating_key: int, token: str, *, dry_run: bool = False) -> bool:
        """Mark one item played AS another account, using that account's server token.

        **Plex stamps this `now` and offers no way to say otherwise.** There is no documented
        endpoint for setting another account's `lastViewedAt`, so a transferred history arrives on
        the PMS dated today no matter what. That is why `WatchedTitle.source_viewed_at` exists —
        Plex gets the checkmark, Shortlist keeps the real date. Never infer a watch DATE from a
        scrobbled item; read the column.

        Returns True when the PMS accepted the write (or would have, under dry run). Returns False —
        rather than raising — when the item is simply not visible to that account, which is the
        normal outcome for a title in a library they were not shared, and must not abort a transfer
        of thousands of others.

        Each call ADDS a play, so it is re-sent only when it certainly did not land (no connection, or
        a 429). A timeout or 5xx raises: the play may have been counted.
        """
        if dry_run:
            logger.info("[dry-run] would mark ratingKey={} played for the target account", rating_key)
            return True
        return self._user_write("/:/scrobble", {"key": str(rating_key)}, rating_key, token, repeatable=False)

    def unscrobble_as(self, rating_key: int, token: str, *, dry_run: bool = False) -> bool:
        """Mark one item UNWATCHED as another account — the only call here that removes state.

        Zeroes `viewCount`. Returns False rather than raising when the item is not visible to that
        account (401/403/404), exactly like `scrobble_as`: one unreachable title must not abandon a
        run of thousands.

        It ALSO clears any view offset the item carries, and it is the ONLY call that does —
        `/:/progress?time=0` leaves one exactly where it was (live-probed: 1,139,347 stayed
        1,139,347). An undo that relies on `time=0` leaves items part-watched while reporting success
        (measured: 293 of them).
        """
        if dry_run:
            logger.info("[dry-run] would mark ratingKey={} UNWATCHED for the target account", rating_key)
            return True
        return self._user_write("/:/unscrobble", {"key": str(rating_key)}, rating_key, token)

    def set_progress_as(self, rating_key: int, offset_ms: int, token: str, *, dry_run: bool = False) -> bool:
        """Set one item's playback position as another account.

        This is the only way a PARTIAL watch can be replicated: `unwatched=0` never returns one, and
        `/:/scrobble` can only say "finished". Live-probed against a real server — the offset comes
        back exactly as sent, with `viewCount` untouched, so a film that is both watched and 8 minutes
        in survives scrobble-then-progress with both facts intact.

        `offset_ms=0` does NOT clear the position — the PMS ignores it. Use `unscrobble_as`, which is
        the only call that clears an offset (and zeroes the view count with it). Measured, twice.
        """
        if dry_run:
            logger.info("[dry-run] would set ratingKey={} to offset {}ms for the target account", rating_key, offset_ms)
            return True
        return self._user_write(
            "/:/progress",
            {"key": str(rating_key), "time": str(int(offset_ms)), "state": "stopped"},
            rating_key,
            token,
        )

    def _user_write(
        self, path: str, params: dict[str, str], rating_key: int, token: str, *, repeatable: bool = True
    ) -> bool:
        """One state write as another account. False (not an exception) when they cannot see the item.

        `includeToken=False` keeps the OWNER's token out of the URL — the per-user token goes in the
        header instead (rule 9).

        ``repeatable`` says whether sending the write twice leaves the same state, and so whether a
        timeout or 5xx may be retried. These writes are GETs, so the method does not say.
        """
        send = http_retry.get if repeatable else partial(http_retry.request, "GET")
        r = send(
            self._server.url(path, includeToken=False),
            params={**params, "identifier": "com.plexapp.plugins.library"},
            headers={"X-Plex-Token": token, "Accept": "application/json"},
            timeout=self._timeout,
        )
        if r.status_code in (401, 403, 404):
            logger.debug("{} skipped for ratingKey={} (HTTP {})", path, rating_key, r.status_code)
            return False
        r.raise_for_status()
        return True

    def apply_watch_op(self, op: WriteOp, token: str, *, dry_run: bool = False) -> bool:
        """Apply one planned write. Returns whether the PMS took it.

        A scrobble only ever ADDS one, so `op.scrobbles` — the shortfall the planner worked out
        against a fresh read of the target — is the call count, not `op.view_count`, which is the
        total it should end up at. Using the total would take a film already watched once to four
        rather than three. Probed live: three scrobbles 28 ms apart left `viewCount=3`, so the repeat
        needs no pacing.
        """
        if op.kind is OpKind.MARK:
            ok = True
            for _ in range(max(1, op.scrobbles)):
                ok = self.scrobble_as(op.rating_key, token, dry_run=dry_run) and ok
            return ok
        if op.kind is OpKind.UNMARK:
            return self.unscrobble_as(op.rating_key, token, dry_run=dry_run)
        if op.kind is OpKind.SET_OFFSET:
            return self.set_progress_as(op.rating_key, op.offset_ms, token, dry_run=dry_run)
        # CLEAR_OFFSET is an un-scrobble, NOT `/:/progress?time=0`. Live-probed: `time=0` leaves the
        # offset exactly where it was, so an undo using it left 293 items still part-watched while
        # reporting success. `unscrobble` is the only call that clears one, and the planner accounts
        # for its zeroing the view count too.
        return self.unscrobble_as(op.rating_key, token, dry_run=dry_run)

    def read_watch_state(self, sections: list[tuple[str | int, MediaType]], token: str) -> WatchState:
        """Everything one account has watched or started, across these libraries, read AS that account.

        Four reads per library pair rather than one, because Plex has no single query for "watched or
        in progress": `unwatched=0` filters on `viewCount>0` and so cannot see a partial, while
        `viewOffset>0` cannot see a finished title. Both filters ARE honoured server-side (unlike
        `lastViewedAt>=`, which this PMS silently ignores).

        **Leaves only** — movies and EPISODES, never shows. A show row is state Plex derives, and it
        can disagree with its own episodes: a show-key scrobble leaves it reading 47/47 while the
        show-level query cannot see it at all. Show totals are aggregated from episodes by whoever
        needs them.

        Rating keys are server-scoped, and a transfer moves between two accounts on the SAME server,
        so keys compare directly and no TMDB mapping is involved.

        Args:
            sections: `(section_key, media_type)` pairs to read.
            token: The server-scoped token to read as — never the owner's when reading someone else.

        Returns:
            A `WatchState` keyed by rating key. A library this token cannot see is skipped, not an
            error (`SectionNotShared`). It and a library whose paging never ended are named in `unreadable`.
        """
        items: dict[int, ItemState] = {}
        unreadable: list[str] = []
        rejected = _FutureStamps()
        for section_key, media_type in sections:
            plex_type = 1 if media_type is MediaType.MOVIE else 4
            kind = "movie" if media_type is MediaType.MOVIE else "episode"
            try:
                for params in ({"unwatched": 0}, {"viewOffset>": 0}):
                    rows, complete = self._leaf_rows(section_key, plex_type, token, params)
                    if not complete and str(section_key) not in unreadable:
                        # Same reason as the unshared library below: a copy must not treat this as the whole.
                        logger.warning("watch state: section {} did not finish paging — read is PARTIAL", section_key)
                        unreadable.append(str(section_key))
                    for el in rows:
                        parsed = self._leaf_state(el, kind, rejected)
                        if parsed is None:
                            continue
                        # The two reads overlap on a title that is both watched and in progress. Merge
                        # rather than overwrite: whichever read came second would otherwise erase the
                        # other's field and the item would replicate as half of what it is.
                        prior = items.get(parsed.rating_key)
                        items[parsed.rating_key] = _merge_leaf(prior, parsed) if prior else parsed
            except SectionNotShared:
                # Recorded, never silently swallowed. A caller that mirrors from this state must know
                # it is partial: treating a truncated read as authoritative deletes everything the
                # missing library holds on the other account. See `WatchState.unreadable`.
                logger.warning("watch state: section {} is not shared with this token — read is PARTIAL", section_key)
                unreadable.append(str(section_key))
        # Keyed by the read: it spans several libraries, so there is no single section to key by.
        rejected.warn(self._warned_future_stamps, "watch state", "watch state")
        return WatchState(items=items, unreadable=tuple(unreadable))

    def _leaf_rows(
        self, section_key: str | int, plex_type: int, token: str, extra: dict
    ) -> tuple[list[ET.Element], bool]:
        """``(rows, complete)`` of one filtered leaf read, paged. ``complete`` is False if paging never ended.

        BOTH container headers or nothing — `X-Plex-Container-Size` alone is ignored by this PMS and
        it returns the whole library, the same trap `play_history` documents.
        """
        rows: list[ET.Element] = []
        complete = self._page_through(
            self._server.url(f"/library/sections/{section_key}/all", includeToken=False),
            token,
            f"section {section_key} is not shared with this user",
            rows.extend,
            params={"type": plex_type, **extra},
            short_page_ends=True,
        )
        return rows, complete

    @staticmethod
    def _leaf_state(el: ET.Element, kind: str, rejected: _FutureStamps | None = None) -> ItemState | None:
        """One `<Video>` row as an `ItemState`, or None if it carries no usable rating key."""
        try:
            rating_key = int(el.get("ratingKey") or 0)
        except ValueError:
            return None
        if not rating_key:
            return None
        show_key: int | None = None
        # Present on every episode of both show libraries on a real server (9,850 of 9,850), so unlike
        # the history log — which carries only a `grandparentKey` path — this needs no parsing.
        raw_show = el.get("grandparentRatingKey")
        if raw_show and raw_show.isdigit():
            show_key = int(raw_show)
        return ItemState(
            rating_key=rating_key,
            media_type=kind,
            view_count=int(el.get("viewCount") or 0),
            view_offset_ms=int(el.get("viewOffset") or 0),
            last_viewed_at=_watch_stamp(el.get("lastViewedAt"), rejected),
            show_rating_key=show_key,
            title=el.get("title") or "",
        )

    # A watched-titles read for one section, paged. Plex defaults to 50 unless X-Plex-Container-Size
    # says otherwise; a heavy watcher has thousands of watched titles, so we page rather than trust a
    # single response to hold them all (a silent cap here would hide older watches from the
    # already-watched filter — the very 200-row bug the share-token read exists to end).
    _WATCHED_PAGE = 500

    # Safety stop for every paged read (`_page_through` and `watched_titles`). At 500 a page this is
    # 100,000 rows — an order of magnitude past the largest library measured (9,563 watched episodes) — so
    # reaching it means the server is not terminating, not that someone watches a lot.
    _EPISODE_PAGE_LIMIT = 200
    #: History pages. Both container headers are required — see `play_history`.
    _HISTORY_PAGE = 1000

    @property
    def token(self) -> str:
        """The admin token, for the callers that must send it themselves (the notification socket)."""
        return self._token

    def notification_socket_url(self) -> str:
        """The PMS notification websocket, WITHOUT the token.

        Token-free on purpose: this URL is passed to a websocket library that puts it in log lines and
        exception messages, and rule 9 says a token never reaches either. The caller sends it as a
        header instead.
        """
        base = self._server._baseurl.rstrip("/")
        scheme = "wss" if base.startswith("https://") else "ws"
        return f"{scheme}://{base.split('://', 1)[1]}/:/websockets/notifications"

    def active_sessions(self, *, owner_account_id: int | None = None) -> dict[str, dict]:
        """What is playing right now, keyed by Plex's `sessionKey`.

        The notification socket carries no user and no runtime — only a session key, a rating key and
        an offset — so this read is what turns an anonymous position update into "this person is 40%
        through this title". Shared/Home users carry their plex.tv account ID. The server owner
        instead carries the PMS-local ID 1 (observed during a genuine Plex Web play). Only a caller
        that verified this server's identity may supply its canonical owner account. Without that
        evidence the owner stays unresolved; neither a display name nor the local ID proves a
        plex.tv identity.
        """
        r = http_retry.get(
            self._server.url("/status/sessions", includeToken=False),
            headers={"X-Plex-Token": self._token},
            timeout=self._timeout,
        )
        r.raise_for_status()
        out: dict[str, dict] = {}
        for el in ET.fromstring(r.text):
            key = el.get("sessionKey")
            if not key:
                continue
            user = el.find("User")
            account_id = int(user.get("id")) if user is not None and (user.get("id") or "").isdigit() else None
            if account_id == 1:
                account_id = owner_account_id if type(owner_account_id) is int and owner_account_id > 0 else None
            grandparent = (el.get("grandparentRatingKey") or "").strip()
            out[key] = {
                "account_id": account_id,
                "rating_key": int(el.get("ratingKey") or 0) or None,
                "show_rating_key": int(grandparent) if grandparent.isdigit() else None,
                "media_type": el.get("type") or "",
                # Milliseconds, and the denominator for every percentage we report. Absent on some
                # live items, so it stays optional rather than defaulting to something wrong.
                "duration_ms": int(el.get("duration") or 0) or None,
                "state": (el.find("Player").get("state") if el.find("Player") is not None else "") or "",
            }
        return out

    def play_history(self, *, since: datetime | None = None, limit: int = 20000) -> list[PlayEvent]:
        """Every play the SERVER recorded, newest first, as the admin — one call for all users.

        This is `/status/sessions/history/all`, the durable log Shortlist never read. It is the only
        source of an exact per-play timestamp: the library read exposes `lastViewedAt`, which is the
        LATEST view, so a rewatch erases the date of the first one. It is also self-healing — the log
        lives on the server (101,604 rows reaching back to 2020-10-26 on a real server), so
        anything missed while Shortlist was down is still there afterwards.

        It records COMPLETIONS only. Probed live: an episode at 73% with no `viewCount` had no entry.
        Starts come from the websocket, never from here.

        Args:
            since: Only plays at or after this moment. Unlike the library read — where `lastViewedAt>=`
                is silently ignored by this PMS build — `viewedAt>` IS honoured here, verified against
                a real server (101,604 rows unfiltered, 2,049 for 30 days, 102 for 24 hours). So the
                incremental read is genuinely incremental rather than a sort-and-stop.
            limit: Stop after this many events. A backstop for a first read with no cursor, which
                would otherwise pull six years of history in one go.

        Returns:
            Newest first, so a caller that hits `limit` keeps the RECENT end rather than 2020's.
        """
        out: list[PlayEvent] = []
        rejected = _FutureStamps()
        rows_read = 0

        def fold(page: list[ET.Element]) -> bool:
            nonlocal rows_read
            rows_read += len(page)
            out.extend(event for el in page if (event := self._play_event(el, rejected)) is not None)
            return rows_read >= limit

        params: dict[str, object] = {"sort": "viewedAt:desc"}
        if since is not None:
            params["viewedAt>"] = int(since.timestamp())
        # BOTH container headers or nothing: `X-Plex-Container-Size` alone is IGNORED by this PMS and the
        # server returns the entire log (101,604 rows, ~40 MB, on a request that asked for 1,000; live-probed
        # 2026-08-23). Sending Start as well makes it honour both and fill in `totalSize`.
        finished = self._page_through(
            self._server.url("/status/sessions/history/all", includeToken=False),
            self._token,
            None,
            fold,
            params=params,
            page_size=self._HISTORY_PAGE,
            short_page_ends=True,
        )
        if not finished:
            logger.warning(
                "play history did not finish paging in {} pages, so older plays are missing", self._EPISODE_PAGE_LIMIT
            )
        if rows_read >= limit:
            logger.warning("play history stopped at its limit of {} rows, so any older plays were not read", limit)
        rejected.warn(self._warned_future_stamps, "play history", "play history")
        return out[:limit]

    @staticmethod
    def _play_event(el: ET.Element, rejected: _FutureStamps | None = None) -> PlayEvent | None:
        """One `<Video>` history row, or None if it carries nothing we can attribute.

        A history row is thin — `accountID`, `ratingKey`, `viewedAt`, `type`, and for an episode the
        show's `grandparentKey`. There is no duration, no viewOffset and no TMDB guid, so this cannot
        say how much was watched and does not pretend to.
        """
        try:
            account_id = int(el.get("accountID") or 0)
            rating_key = int(el.get("ratingKey") or 0)
            viewed_at = _watch_stamp(el.get("viewedAt"), rejected)
        except ValueError:
            return None
        if not account_id or not rating_key or not viewed_at:
            return None
        # The SHOW's key, dug out of `/library/metadata/592373` — history entries carry no
        # `grandparentRatingKey` attribute, only the path. This is the field that actually matches a
        # pick: a series pick stores the show's key while history reports the episode played, and over
        # 30 days of real history 46 of 78 matches were reachable only this way.
        show_key: int | None = None
        tail = (el.get("grandparentKey") or "").rsplit("/", 1)[-1]
        if tail.isdigit():
            show_key = int(tail)
        return PlayEvent(
            plex_account_id=account_id,
            rating_key=rating_key,
            show_rating_key=show_key,
            media_type=el.get("type") or "",
            viewed_at=datetime.fromtimestamp(viewed_at, tz=UTC),
            history_key=el.get("historyKey") or None,
        )

    def watched_titles(
        self,
        section_key: str | int,
        media_type: MediaType,
        token: str,
        *,
        since: datetime | None = None,
    ) -> WatchedRead:
        """Every title in one library this user has watched, read from the PMS AS that user.

        The filter DIFFERS by media type, and the difference is issue #108:

        * **Movies** — ``unwatched=0``, i.e. ``viewCount>0``. Plex's own binary watched flag, which
          INCLUDES a mark-as-watched (the playback-history API never returns marks; issue #12).
        * **Shows** — ``viewedLeafCount!=0`` OR ``unwatched=0``, in one read. Each half alone misses
          shows. ``unwatched=0`` filters on the show's own watch-state row, which marking a series or a
          season does not establish, so a series finished by marking is absent from it (issue #108:
          533 shows against 491 on two servers). ``viewedLeafCount!=0`` counts only the episodes still
          in the library, so a show whose watched episodes were deleted is absent from it while Plex
          still records the show as played (issue #173). The filter is applied again client-side,
          because an ignored query param on this endpoint is answered with the whole library rather
          than an error.

        ``includeGuids=1`` inlines each item's ``tmdb://`` GUID, so a title resolves to its tmdb_id here
        with no dependency on the run's library index — the same on a sync as on a run (live-verified
        2026-07-24: 100% of a friend's watched movies carried an inline TMDB GUID).

        A show is returned once, at the show level, carrying the user's own ``viewedLeafCount`` /
        ``leafCount`` — so the finished-show fraction is Plex's, not a reconstruction from play counts,
        and a bulk-marked season is counted correctly. Movies carry ``viewCount`` as ``watch_count``.

        Args:
            section_key: The library section key to read.
            media_type: Which type the section holds — selects Plex's ``type`` (1=movie, 2=show).
            token: The server-scoped ``X-Plex-Token`` to read as (this user's, not the owner's) — a
                live per-user credential, never logged (rule 9).
            since: Return only titles last viewed at or after this moment — an INCREMENTAL read.

                Done by ORDERING, not filtering: the read is sorted ``lastViewedAt:desc`` and stops at
                the first title older than the cutoff. A `lastViewedAt>=` query filter was tried first
                and is **silently ignored** by PMS 1.43.3 (live-probed 2026-07-30 against a large production server:
                unfiltered, `>=` and `>>=` all returned the same totalSize of 1077 — as did a `year>>=`
                control, so param filtering on this endpoint does not work at all). Ignoring a filter
                is the worst failure mode available: it returns everything while looking like it
                worked. Sorting IS honoured, so the cutoff is applied client-side against an order the
                server guarantees.

                Still a partial answer by construction — it cannot see a title that was un-watched or
                deleted — so callers must keep doing a periodic full read. ``None`` (the default) reads
                everything, unsorted, exactly as before.

        Returns:
            A `WatchedRead`: one WatchedItem per distinct watched title (newest watch first is NOT
            guaranteed — callers sort; titles with no ``tmdb://`` GUID are dropped, they can never
            match a candidate), plus `covers_window`, which says whether this read can be trusted to
            have returned EVERYTHING at or after ``since``. See `WatchedRead` — a caller that deletes
            on absence must check it.
        """
        plex_type = 1 if media_type is MediaType.MOVIE else 2
        # Captured BEFORE the walk: the sort fallback below sets `since = None` mid-read, so by the
        # end `since is None` no longer distinguishes "asked for everything" from "asked for a window
        # and gave up on the sort". Only the first earns the complete-read coverage rule.
        full_read = since is None
        rejected = _FutureStamps()
        items: list[WatchedItem] = []
        # Rows Plex DID return that we then threw away for want of a `tmdb://` guid. Counted because
        # the drop is otherwise invisible: a title the person really has watched simply never reaches
        # the cache, the log says "5 titles" rather than "5 of 8", and nothing anywhere says why. A
        # library matched with the legacy TheTVDB agent yields `tvdb://` only, so this is a whole
        # library's worth of silence, not a stray row.
        dropped = 0
        dropped_keys: set[str] = set()
        # Rows the SERVER should have filtered out and did not. A handful is normal; a library's
        # worth means the show filter was ignored and we are paging everything, which the
        # client-side filter hides completely — the answer stays right, the cost silently multiplies.
        filtered_out = 0
        start = 0
        reached_cutoff = False
        read_whole_library = False
        # Only ever set False. The cutoff stop is sound only while the server sorts newest-first, and
        # the fallback below abandons the sort MID-WALK — the pages already read stay in whatever
        # order they arrived, so one failure taints the whole read, not just the page that failed.
        sort_honoured = True
        # `_is_newest_first` is vacuously true on a page carrying fewer than two comparable stamps,
        # so "the sort didn't visibly break" is not the same as "the sort was observed working". The
        # cutoff stop trusts the ORDER, so it may only prove coverage once the order has actually
        # been seen holding. Reaching a reported total needs no such evidence — it counts rows.
        order_observed = False
        for _ in range(self._EPISODE_PAGE_LIMIT):
            root = self._read_watched_page(section_key, plex_type, token, start, since=since)
            entries = list(root)
            # Validate the ORDER before trusting the early stop, not while walking it. The stop is
            # only sound while the server honours `sort=lastViewedAt:desc` — and `lastViewedAt>=` was
            # also documented as supported and is silently ignored by this PMS, so the sort earns the
            # same suspicion. Checked up front because an ascending page puts its OLDEST row first:
            # detecting mid-walk is too late, the stop has already fired and truncated the read to
            # something that looks exactly like a quiet night.
            if since is not None and not _is_newest_first(entries):
                logger.warning(
                    "PMS returned watched items out of order for section {} — the incremental sort "
                    "was not honoured, so this read falls back to a complete one",
                    section_key,
                )
                since = None
                sort_honoured = False
            elif since is not None and len(_stamps(entries)) >= 2:
                order_observed = True
            for el in entries:
                # Apply the filter OURSELVES rather than trusting the server to have applied it.
                # Query-param filtering on this endpoint is silently ignored by some responses — a
                # 200 carrying the FULL library, which is the worst failure available here: every
                # show in the library would read as watched and nothing would ever be recommended
                # again. Filtering client-side makes the answer correct either way; an honoured
                # filter just means fewer rows crossed the wire.
                if media_type is MediaType.SHOW and not _show_was_watched(el):
                    filtered_out += 1
                    continue
                item = self._watched_item(el, media_type, rejected)
                if item is None:
                    # Only on a complete read. An incremental walk stops at a cutoff, so a row it
                    # skipped may simply be outside the window — counting it would report a match
                    # problem that isn't one. Every sync reads complete now, so nothing is lost.
                    dropped += full_read
                    # Named on any read: the title is missing from this person's watched set whichever
                    # read met it, and a row past the cutoff is still one they watched.
                    if rating_key := el.get("ratingKey"):
                        dropped_keys.add(rating_key)
                    continue
                if since is not None and item.watched_at < since:
                    # An item with NO believable `lastViewedAt` — none at all, or one in the future —
                    # is stamped 1970 by `_watched_item`, so it looks older than any cutoff. Treating
                    # that as "everything after this is older" would end the walk on a data gap and
                    # silently drop every title behind it — a future row sorts FIRST — and the read
                    # would look like a quiet night rather than a truncation. Skip it and keep going;
                    # only a real timestamp may end the walk.
                    if is_undated(item.watched_at):
                        # Returned, not just stepped over. The `continue` only has to stop the walk
                        # ENDING here; dropping the row as well made an incremental read report a
                        # show the full read had dated from its episodes as absent, which is
                        # indistinguishable from an un-watch and let a delete judge it gone.
                        # The show filter already proved it watched, so returning it is right.
                        items.append(item)
                        continue
                    # Sorted newest-first, so everything from here on is older. Stop reading — this
                    # is where the saving actually comes from, since the server ignores the filter.
                    reached_cutoff = True
                    break
                items.append(item)
            # NEVER fall back to `size`: on a paged response that is the size of THIS PAGE, so a
            # server omitting `totalSize` made `total` equal the page length and the walk stopped
            # after one page — a partial watched set reported as complete, which is exactly the
            # already-watched-titles-recommended bug this paging exists to prevent. `totalSize` is
            # now an upper bound only; a SHORT page is what proves the end.
            reported_total = root.get("totalSize")
            total = int(reported_total) if reported_total is not None else None
            start += len(entries)
            # Two ways to know we are done, and which one applies depends on whether the server told
            # us a total:
            #
            # * `totalSize` present -> trust it. A server may legitimately return fewer rows per page
            #   than we asked for, so a short page does NOT mean the end when a bigger total is known.
            # * `totalSize` absent  -> a short page is the only end-signal available. Falling back to
            #   `size` (the PAGE size) made `total` equal the page length and stopped the walk after
            #   one page — a partial watched set reported as complete.
            #
            # An empty page always stops us, so a server ignoring the paging headers cannot loop.
            done = start >= total if total is not None else len(entries) < self._WATCHED_PAGE
            if total is not None and done:
                # The server told us a total and we reached it, so the library was read end to end.
                # A short page WITHOUT a total proves nothing — see `covers_window` below.
                read_whole_library = True
            if reached_cutoff or not entries or done:
                break
            if total is None:
                logger.warning(
                    "PMS gave no totalSize for section {} — paging on short-page detection alone",
                    section_key,
                )
        else:
            # A server ignoring the paging headers, with no totalSize, answers a full page for ever.
            logger.warning(
                "watched read: section {} did not finish paging in {} pages", section_key, self._EPISODE_PAGE_LIMIT
            )
        # Did this read definitely return everything at or after `since`?
        #
        # This is the difference between an under-read and DELETED WATCH HISTORY. The cache drops
        # cached titles the read did not return, so a caller that assumes coverage turns every
        # truncated walk into "they un-watched all of it". Two ways to have earned the claim:
        #
        # * `reached_cutoff` + `order_observed` — we saw a real timestamp older than the cutoff, so
        #   everything newer had already been emitted. Paired with `order_observed` because that stop
        #   is only as good as the sort, and a page with fewer than two comparable stamps passes the
        #   order check without demonstrating anything;
        # * `read_whole_library` — the server gave a `totalSize` and we walked to it, so there was
        #   nothing left to miss.
        #
        # Everything else is unproven, and the unproven cases are real: a server that omits
        # `totalSize` AND caps the container below our page size ends the walk on a short page having
        # read only part of the window. `sort_honoured` gates both, because the fallback drops the
        # sort mid-walk and leaves the earlier pages in an order nothing verified.
        #
        # A COMPLETE read (`since is None`) has no cutoff to stop at, so `read_whole_library` is the
        # only proof available — and it is the one the cache's reconcile pass checks before replacing
        # a section wholesale.
        covers_window = (
            read_whole_library
            if full_read
            else (sort_honoured and ((reached_cutoff and order_observed) or read_whole_library))
        )
        if filtered_out > len(items) and filtered_out > 10 and str(section_key) not in self._warned_unmatched:
            # More thrown away than kept: the server is not applying the show filter, so every
            # sync pages the whole library instead of the watched part of it. Correctness is
            # unaffected — the filter is applied here too — but on a real server this is 4,880 rows
            # against 491, per person, per sync, with nothing else to show for it.
            self._warned_unmatched.add(str(section_key))
            logger.warning(
                "watched read: section {} — the server returned {} shows nobody watched "
                "alongside {} watched ones, so it is ignoring the show filter and this read is "
                "paging the whole library every time. Correct, but far more expensive than it needs "
                "to be.",
                section_key,
                filtered_out,
                len(items),
            )
        if dropped and str(section_key) not in self._warned_unmatched:
            # ONCE per library per client, not once per person. What it reports is a property of the
            # LIBRARY — its metadata agent — and it is invariant across users and across nights,
            # while this method runs per (person, library). Unguarded it produced one identical line
            # per user per sync: ~100 a day on a 47-user server, which is how a warning becomes
            # wallpaper. The per-read count is on the DEBUG line below for anyone counting.
            #
            # WARNING, not debug: every one of these is a title the person has watched that Shortlist
            # will keep recommending back to them, and the only cure is fixing the match in Plex.
            self._warned_unmatched.add(str(section_key))
            agent = "TheTVDB" if media_type is MediaType.SHOW else "the legacy Movie"
            logger.warning(
                "watched read: section {} — Plex returned {} watched title(s) with no tmdb:// guid, "
                "so they cannot be matched and are ignored. A library matched with {} does this to "
                "EVERY title; re-matching it against Plex's own agent fixes it.",
                section_key,
                dropped,
                agent,
            )
        logger.debug(
            "watched read: section {} ({}) -> {} titles{}{}{}",
            section_key,
            media_type.value,
            len(items),
            f" ({dropped} dropped — no tmdb:// guid)" if dropped else "",
            f" since {since.isoformat()}" if since else "",
            "" if covers_window else " (INCOMPLETE — coverage unproven)",
        )
        if media_type is MediaType.SHOW and full_read:
            items = self._dates_from_episodes(section_key, token, items, rejected)
        # Once per library per client, like the no-guid warning above: a host whose clock runs ahead
        # refuses stamps for every person in every library, so unguarded this is one line per person
        # per library every night. The count and newest are those of the read that logged it.
        rejected.warn(self._warned_future_stamps, str(section_key), f"section {section_key}")
        return WatchedRead(
            items=items, covers_window=covers_window, dropped_no_guid=dropped, dropped_keys=frozenset(dropped_keys)
        )

    def _dates_from_episodes(
        self,
        section_key: str | int,
        token: str,
        shows: list[WatchedItem],
        rejected: _FutureStamps | None = None,
    ) -> list[WatchedItem]:
        """Give a show with no watch date of its own the date of its newest watched EPISODE.

        Marking a series or a season watched sets the episodes and leaves the show row with no
        `lastViewedAt` — the same omission behind issue #108. `_watched_item` has to date such a row
        1970, which is not a small inaccuracy: `watched_at` drives seed recency (a 1970 date weighs
        zero, so the show never seeds) and the effectiveness report, which showed a series finished
        minutes ago as "finished 20697d ago".

        Only runs when at least one show came back undated, and reads once for the whole library
        rather than per show. On a real server 19 of 491 shows were undated, of which the episodes
        could date 2 — the rest have no watched episodes either, so nothing anywhere knows when, and
        they keep the epoch. That is the honest answer rather than a guess.
        """
        undated = [item for item in shows if item.rating_key is not None and is_undated(item.watched_at)]
        if not undated:
            return shows
        try:
            newest = self._newest_episode_stamps(section_key, token, rejected)
        except Exception as e:
            # Dates only — never worth losing a good read over. Degrades to the epoch, which is what
            # these rows carried before this existed.
            logger.warning(
                "watched read: section {} — could not read episodes to date {} undated show(s) ({})",
                section_key,
                len(undated),
                type(e).__name__,
            )
            return shows
        if newest is None:
            # Coverage unproven — see `_newest_episode_stamps`. Dating from an arbitrary prefix of an
            # unordered list would put a wrong date on a real row, which is worse than none: the
            # epoch at least says "unknown" and weighs zero, while a plausible-looking wrong date
            # silently mis-weights the seed and the effectiveness report.
            return shows

        dated = 0
        out = []
        for item in shows:
            stamp = newest.get(item.rating_key or -1, 0) if is_undated(item.watched_at) else 0
            if stamp:
                dated += 1
                out.append(replace(item, watched_at=datetime.fromtimestamp(stamp, tz=UTC)))
            else:
                out.append(item)
        logger.debug(
            "watched read: section {} — dated {} of {} undated show(s) from their episodes",
            section_key,
            dated,
            len(undated),
        )
        return out

    #: Above this many shows needing a date, ONE library-wide episode read is cheaper than a call
    #: each. The library walk is ~2.8s over 9,563 episodes; a single show is one page of at most a few
    #: dozen rows, so ~0.1-0.2s — the crossover is a dozen or so, not the ~3 the 1.1s SECTION read
    #: would suggest (that read returns every show in the library, which is a different question).
    #: Marking a handful of shows is the normal case, so the per-show path is the one that runs.
    _PER_SHOW_DATE_LIMIT = 12

    def newest_episode_dates(self, section_key: str | int, token: str, show_keys: set[int]) -> dict[int, datetime]:
        """When each of these shows was last WATCHED, taken from its episodes.

        For a show whose own `lastViewedAt` is stale — marking a partly-watched series bumps
        `viewedLeafCount` and leaves the show's date alone (issue #108) — the episodes are the only
        place the real date exists. The caller decides which shows need it; this just answers.

        Args:
            section_key: The library, used only to pick the bulk read when there are many.
            token: The user's own server token — these are per-user watch states.
            show_keys: The shows to date. Empty returns empty without a request.

        Returns:
            `{show ratingKey: newest watched-episode datetime}`, omitting any show nothing could date.
        """
        if not show_keys:
            return {}
        rejected = _FutureStamps()
        if len(show_keys) > self._PER_SHOW_DATE_LIMIT:
            stamps = self._newest_episode_stamps(section_key, token, rejected)
            rejected.warn(self._warned_future_stamps, str(section_key), f"section {section_key}")
            if stamps is None:
                return {}
            return {k: datetime.fromtimestamp(v, tz=UTC) for k, v in stamps.items() if k in show_keys and v > 0}
        out: dict[int, datetime] = {}
        for key in sorted(show_keys):
            try:
                stamp = self._newest_leaf_stamp(key, token, rejected)
            except Exception as e:
                # Dates only — one show that will not read must not cost the other libraries their
                # sync. It keeps the date it had, which is the pre-repair behaviour.
                logger.warning("watched read: could not date show {} from its episodes ({})", key, type(e).__name__)
                continue
            if stamp:
                out[key] = datetime.fromtimestamp(stamp, tz=UTC)
        rejected.warn(self._warned_future_stamps, str(section_key), f"section {section_key}")
        return out

    def _newest_leaf_stamp(self, show_rating_key: int, token: str, rejected: _FutureStamps | None = None) -> int:
        """Newest `lastViewedAt` across one show's WATCHED episodes, or 0 if none are.

        Two things this endpoint does that the section read does not, both live-probed 2026-09-05 and
        recorded in `pms_all_leaves.xml.txt`:

        * ``?unwatched=0`` is **silently ignored** here — the filtered and unfiltered answers were
          byte-for-byte the same 8 rows. So the filter is applied client-side, on ``viewCount``.
        * ``totalSize`` is omitted entirely unless an explicit container size is asked for (One Piece
          answered `size=1175` with no total, and `size=50 totalSize=1175` when paged). So the page
          headers are always sent — without them a 1,175-episode show is one 3.6MB response.

        A partially-watched episode carries a `lastViewedAt` and NO `viewCount` (recorded: episode 2
        of the fixture, `viewOffset` only). It is excluded, because it is equally excluded from the
        `viewedLeafCount` this repair exists to explain — counting it would date a show from an
        episode nobody finished.
        """
        newest = 0

        def fold(page: list[ET.Element]) -> None:
            nonlocal newest
            for el in page:
                try:
                    views = int(el.get("viewCount") or 0)
                    stamp = _watch_stamp(el.get("lastViewedAt"), rejected)
                except ValueError:
                    continue
                if views > 0:
                    newest = max(newest, stamp)  # unwatched and part-watched rows are both excluded

        url = self._server.url(f"/library/metadata/{show_rating_key}/allLeaves", includeToken=False)
        if not self._page_through(url, token, f"show {show_rating_key} is not visible to this user", fold):
            logger.warning("watched read: show {} did not finish paging its episodes", show_rating_key)
        return newest

    def _page_through(
        self,
        url: str,
        token: str,
        not_shared_message: str | None,
        fold_page: Callable[[list[ET.Element]], object],
        *,
        params: dict[str, object] | None = None,
        page_size: int | None = None,
        short_page_ends: bool = False,
    ) -> bool:
        """GET ``url`` page by page as ``token``, handing each page's elements to ``fold_page``.

        Each page starts after the rows received, so a server that caps pages below ``page_size`` loses none.

        Args:
            url: The read. With ``params`` it must carry no query of its own: httpx would replace it.
            token: The ``X-Plex-Token`` to read as.
            not_shared_message: Raise `SectionNotShared` with this on a 403, or None to leave a 403 an HTTP error.
            fold_page: Called with each page's elements. Returning True stops the walk: the caller has enough.
            params: Query parameters.
            page_size: Rows asked for per page; `_WATCHED_PAGE` when None.
            short_page_ends: When the server reports no ``totalSize``, take a page under ``page_size`` as the
                last one instead of asking until an empty page.

        Returns:
            True once the end is reached (an empty page, ``start`` reaching a reported ``totalSize``, or
            ``fold_page`` stopping it), False when `_EPISODE_PAGE_LIMIT` pages passed without that.

        Raises:
            SectionNotShared: The server answered 403 and ``not_shared_message`` was given.
        """
        size = page_size or self._WATCHED_PAGE
        start = 0
        for _ in range(self._EPISODE_PAGE_LIMIT):
            r = http_retry.get(
                url,
                params=params,  # None keeps the query the URL already carries
                headers={
                    "X-Plex-Token": token,
                    "X-Plex-Container-Start": str(start),
                    "X-Plex-Container-Size": str(size),
                },
                timeout=self._timeout,
            )
            if r.status_code == 403 and not_shared_message:
                raise SectionNotShared(not_shared_message)
            r.raise_for_status()
            root = ET.fromstring(r.text)
            page = list(root)
            if fold_page(page) or not page:
                return True
            start += len(page)
            reported = root.get("totalSize")
            if reported is not None:
                if start >= int(reported):
                    return True
            elif short_page_ends and len(page) < size:
                return True
        return False

    def _newest_episode_stamps(
        self, section_key: str | int, token: str, rejected: _FutureStamps | None = None
    ) -> dict[int, int] | None:
        """`{show ratingKey: newest watched episode lastViewedAt}` for one show library, read as `token`.

        Folded per page rather than accumulating elements. The library this exists for holds 9,563
        watched episodes (recorded: `pms_watched_episodes_rollup.xml.txt`) — retaining them was 14MB
        held per user per library per sync to extract a handful of integers, while the dict is a few
        hundred ints.

        Returns:
            The stamps, or **None** when the walk could not be proven complete — see below. Never a
            partial answer: the episode list is not ordered by `lastViewedAt`, so a truncated read is
            an arbitrary subset and every date taken from it is arbitrarily too old.
        """
        newest: dict[int, int] = {}

        def fold(page: list[ET.Element]) -> None:
            for el in page:
                raw = el.get("grandparentRatingKey")
                if raw is None:
                    continue  # a season or show row — only leaves carry the key we fold on
                try:
                    key, stamp = int(raw), _watch_stamp(el.get("lastViewedAt"), rejected)
                    views = int(el.get("viewCount") or 0)
                except ValueError:
                    continue
                # `viewCount`, client-side, exactly as `_newest_leaf_stamp` does — so the two paths
                # that date a show cannot disagree about the same show. A part-watched episode
                # carries a `lastViewedAt` and no `viewCount`, and on the first real show this was
                # tried against its stamp was NEWER than the only episode actually finished. This
                # server's `unwatched=0` does exclude those (probed 2026-09-05: episode 460770,
                # viewOffset-only, absent from all 9,581 rows) — but the same endpoint family
                # silently ignores `viewedLeafCount!=0` and `lastViewedAt>=`, so depending on the
                # server to filter is the assumption that keeps being wrong here.
                if views <= 0:
                    continue
                if stamp > newest.get(key, 0):
                    newest[key] = stamp

        # A server that reports no `totalSize` AND caps the container below what we asked for
        # answers every page short, so "short page" cannot mean "the end" — that read stops after one
        # page and dates every show from the first 2% of an unordered list. `_page_through` pages until
        # the server returns an EMPTY page instead, which costs one extra request and cannot be
        # misread. Its page bound is a safety stop against a server that never empties, not an
        # expected exit.
        url = self._server.url(f"/library/sections/{section_key}/all", includeToken=False)
        # `?` or `&`: plexapi appends `?X-Plex-Token=...` to `url()` even with `includeToken=False`
        # whenever `log.show_secrets` is on, and a hardcoded `?` then made `type=4` part of the
        # token value rather than a parameter — answered with the whole library, not its episodes.
        url = f"{url}{'&' if '?' in url else '?'}type=4&unwatched=0"
        if self._page_through(url, token, f"section {section_key} is not shared with this user", fold):
            return newest
        logger.warning(
            "watched read: section {} — episode read did not terminate in {} pages, dates left unknown",
            section_key,
            self._EPISODE_PAGE_LIMIT,
        )
        return None

    def _read_watched_page(
        self,
        section_key: str | int,
        plex_type: int,
        token: str,
        start: int,
        *,
        since: datetime | None = None,
    ) -> ET.Element:
        """One page of a section's watched titles as XML, read as ``token``. Retries transient reads."""
        # Query params rather than plexapi: we need the raw per-user response as a specific token, and
        # includeGuids inlines the TMDB id so no library index is consulted. includeToken=False keeps
        # the OWNER's token out of the URL — we set the per-user token in the header instead (rule 9).
        url = self._server.url(f"/library/sections/{section_key}/all", includeToken=False)
        params: dict[str, object] = {"type": plex_type, "includeGuids": 1}
        show_filter = ""
        if plex_type == 2:  # a show library
            # Shows with a watched episode in the library, OR shows Plex records as played. Each half
            # alone misses shows, measured on real servers:
            #
            # * `unwatched=0` filters on the show's own watch-state row, which marking a series or a
            #   season never establishes. `unwatched=0` returned 533 shows where `viewedLeafCount!=0`
            #   returned 491, and 20 shows with watched episodes were missing from it (issue #108).
            # * `viewedLeafCount!=0` counts only the episodes still in the library. Delete the watched
            #   ones and the show keeps its own `viewCount`/`lastViewedAt` but reads 0 here, so a show
            #   someone has watched looked untouched to a 0% row (issue #173: 62 of one owner's shows).
            #
            # `push`/`or`/`pop` group the two into one OR. On a 5,012-show library it returned exactly the
            # 547-show union, for the owner and for each of ten shared tokens, and the sort still holds
            # (`pms_watched_shows_either.xml.txt`). Without the brackets, `or=1` returned 5,953 rows.
            #
            # APPENDED to the URL, not passed through `params`, because Plex's filter OPERATOR lives
            # in the key and httpx percent-encodes a key: `params={"viewedLeafCount!": 0}` goes on the
            # wire as `viewedLeafCount%21=0`. plexapi's own `joinArgs` encodes only the VALUE for exactly
            # this reason, and a server that did not decode it would fall back to the whole library.
            show_filter = "push=1&viewedLeafCount!=0&or=1&unwatched=0&pop=1"
        else:
            params["unwatched"] = 0
        if since is not None:
            # SORT, not filter. `lastViewedAt>=` (and `>>=`) are silently ignored by PMS 1.43.3 —
            # live-probed 2026-07-30, see `watched_titles`. Sorting newest-first IS honoured, and the
            # caller stops at the first title older than the cutoff.
            params["sort"] = "lastViewedAt:desc"
        # The query is assembled here rather than handed to httpx as `params`, because httpx REPLACES
        # a URL's existing query with `params` — so the show filter has to travel with the rest, and
        # it has to keep its literal `!` (see above).
        query = str(httpx.QueryParams(params))
        if show_filter:
            query = f"{query}&{show_filter}"
        r = http_retry.get(
            f"{url}{'&' if '?' in url else '?'}{query}",
            headers={
                "X-Plex-Token": token,
                "X-Plex-Container-Start": str(start),
                "X-Plex-Container-Size": str(self._WATCHED_PAGE),
            },
            timeout=self._timeout,
        )
        # 403 here is the PMS saying this token cannot see this library — an unshared library, not a
        # broken read. It has to be a distinct signal: treated as a generic failure it invalidated the
        # WHOLE person's watch cache on every sync, forcing an uncached complete re-read of every
        # library for ever (a large production server: two users, hourly, silently). See `SectionNotShared`.
        if r.status_code == 403:
            raise SectionNotShared(f"section {section_key} is not shared with this user")
        r.raise_for_status()
        return ET.fromstring(r.text)

    @staticmethod
    def _watched_item(
        el: ET.Element, media_type: MediaType, rejected: _FutureStamps | None = None
    ) -> WatchedItem | None:
        """Build a WatchedItem from one ``<Video>``/``<Directory>`` element, or None if it has no TMDB id."""
        ids = (parse_tmdb_guid(guid.get("id") or "") for guid in el.iter("Guid"))
        tmdb_id = next((found for found in ids if found is not None), None)
        if tmdb_id is None:
            return None
        last_viewed = _watch_stamp(el.get("lastViewedAt"), rejected)
        watched_at = datetime.fromtimestamp(last_viewed, tz=UTC) if last_viewed else UNDATED
        year = el.get("year")
        # `userRating` belongs to the TOKEN this page was read with, not to the server — live-probed
        # 2026-08-06 across 50 accounts on a real server: a title reading 6.2 as the owner came back
        # with no `userRating` at all for all 49 viewers. So it needs no extra request and cannot leak
        # one person's opinion into another's row. Absent on all but ~0.3% of watched rows.
        user_rating = _float_or_none(el.get("userRating"))
        if media_type is MediaType.MOVIE:
            return WatchedItem(
                title=el.get("title") or "",
                media_type=MediaType.MOVIE,
                watched_at=watched_at,
                tmdb_id=tmdb_id,
                year=int(year) if year else None,
                rating_key=int(el.get("ratingKey")) if el.get("ratingKey") else None,
                watch_count=int(el.get("viewCount") or 1),
                user_rating=user_rating,
            )
        viewed_leaf = el.get("viewedLeafCount")
        leaf = el.get("leafCount")
        viewed_leaf_count = int(viewed_leaf) if viewed_leaf else 0
        return WatchedItem(
            title=el.get("title") or "",
            media_type=MediaType.SHOW,
            watched_at=watched_at,
            tmdb_id=tmdb_id,
            year=int(year) if year else None,
            rating_key=int(el.get("ratingKey")) if el.get("ratingKey") else None,
            # Episodes watched is the frequency signal for a show — a 50-episode binge weighs like 50
            # movie plays (see WatchedItem.watch_count). Floor at 1: a show whose watched episodes were
            # deleted reads 0 here, and is still one show they watched (issue #173). Its own `viewCount`
            # counts plays, not episodes, so it must not stand in for the episode count.
            watch_count=max(1, viewed_leaf_count),
            viewed_leaf_count=viewed_leaf_count,
            leaf_count=int(leaf) if leaf else None,
            user_rating=user_rating,
        )


def create_or_remove_stray(
    plex: PlexClient,
    section,
    title: str,
    *,
    create: Callable[[], Collection],
    delete: Callable[[Collection], None],
) -> Collection:
    """Run one collection create; if it raises, delete what Plex made anyway and let the error out.

    A create Plex applies but answers with a timeout or a 5xx hands back nothing to label, and an
    unlabelled collection is hidden by no share filter. What was there beforehand is noted by ratingKey,
    so only a collection this create made can be taken: a rebuild creates under a title the old row still
    holds. The later sweep still covers a create that lands after this re-read. Call it inside the hold of
    the write lock that covers the create.

    A listing that cannot be read beforehand does not stop the create: the clean-up then takes any unlabelled
    collection of this exact title, which is one of ours (a marked row title or a privacy check's unique name)
    and what the sweep would delete anyway.

    Args:
        plex: The client the create goes through.
        section: The library the collection is created in.
        title: The exact title `create` uses.
        create: Makes the collection.
        delete: The guarded delete for this kind of collection.
    """
    try:
        before = {_rating_key(c) for c in section.collections()}
    except Exception as exc:
        logger.debug("could not list '{}' before a create ({})", section.title, type(exc).__name__)
        before = set()
    try:
        return create()
    except Exception:
        _delete_stray_create(plex, section, title, before, delete)
        raise


def _delete_stray_create(
    plex: PlexClient, section, title: str, before: set[int], delete: Callable[[Collection], None]
) -> None:
    """Delete the unlabelled collection titled `title` that appeared since `before`. Never raises: the
    create's own error is the one the caller has to see."""
    try:
        for collection in section.collections():
            if _rating_key(collection) in before or collection.title != title:
                continue
            if not plex.confirm_unlabelled(collection, LABEL_PREFIX):
                continue
            delete(collection)
            logger.warning(
                "'{}' in '{}': the create failed but Plex had made the collection (ratingKey {}); deleted it, "
                "because it has no label and no share filter could hide it",
                log_title(title),
                section.title,
                _rating_key(collection),
            )
    except Exception as exc:
        logger.error(
            "'{}' in '{}': the create failed and Shortlist could not check for or delete what it left ({}). "
            "If Plex made it, other people may see it until the next sweep deletes it.",
            log_title(title),
            section.title,
            failure_summary(exc),
        )
