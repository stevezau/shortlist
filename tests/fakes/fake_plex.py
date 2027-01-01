"""In-memory fakes of a Plex Media Server and plex.tv, served over real HTTP.

``make_fake_plex(state)`` builds a FastAPI app speaking just enough of the PMS wire protocol
(XML MediaContainer responses) for plexapi 4.x and the engine's raw ``/hubs`` calls to work
unmodified. ``make_fake_plextv(state)`` builds the plex.tv surface (``/api/users`` XML,
``/api/v2/*`` JSON) the engine's ``PlexTvClient`` talks to. Both share one ``FakePlexState``,
so tests can assert on server-side effects directly.

Fidelity notes (mirrors of real-Plex behavior the engine depends on):
- New labels are stored title-cased (``shortlist_x`` -> ``Shortlist_x``), like a real PMS.
- ``/hubs`` respects the requesting token: ``server-<accountID>`` tokens see only collections
  promoted to shared Home whose labels are NOT in that user's ``label!=`` share-filter excludes.
- plex.tv Home-user switch mints ``switch-<id>``; ``/api/v2/resources`` exchanges it for the
  server-scoped ``server-<id>`` token (the T2 canary mechanism).
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import format_datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring

import pytest
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

FILTER_FIELDS = ("filterAll", "filterMovies", "filterTelevision", "filterMusic", "filterPhotos")
_LABEL_PARAM = re.compile(r"^label\[\d+\]\.tag\.tag$")
_LABEL_REMOVE_PARAM = "label[].tag.tag-"
_SORT_KEYS = {
    "addedAt": lambda m: m.added_at,
    "audienceRating": lambda m: m.audience_rating,
    "originallyAvailableAt": lambda m: m.originally_available_at,
    "titleSort": lambda m: m.title,
}


@dataclass
class FakeMovie:
    """A library item. `media_type` decides how the PMS serves it (<Video> vs <Directory>).

    Which library it lives in is decided by the FakeSection that holds it — NOT by this field. The
    same title can exist in two libraries ("Movies" and "4K Movies") under different ratingKeys.
    """

    rating_key: int
    title: str
    year: int
    added_at: int  # epoch seconds
    tmdb_id: int
    audience_rating: float
    media_type: str = "movie"  # "movie" | "show" | "episode"
    leaf_count: int = 0  # total episodes (shows only); the share-token watched read serves it as leafCount
    #: Episodes only — the SHOW this belongs to. A real PMS puts it on every episode row of a section
    #: read (9,850 of 9,850 on a live server), unlike the history log, which carries only a path.
    grandparent_rating_key: int | None = None
    parent_index: int = 0  # season number
    index: int = 0  # episode number within the season
    #: What a share filter reads off an item. Empty by default, which every existing test assumes: no
    #: rating and no labels, so only an allow list can hide the item.
    content_rating: str = ""
    labels: list[str] = field(default_factory=list)
    #: A movie EDITION ("Director's Cut", or Agregarr's "Trailer" stand-in). Each edition is its own
    #: Plex item carrying the film's own `tmdb://` guid; a real PMS serves `editionTitle` inline.
    edition_title: str = ""
    #: ISO release date, as a real PMS serves `originallyAvailableAt` (pms_smart_id_list_row.json). Empty
    #: means the attribute is omitted. Seeded movies get dates that do NOT follow ratingKey order.
    originally_available_at: str = ""
    #: Plex's own `plex://` guid. Items that share one share every account's watch state, as a title's copies in
    #: two libraries do on a real PMS. "" gives the item a guid of its own.
    guid: str = ""
    #: The file behind the item, as the PMS sees it; "" serves no Media/Part. Set by a folder scan.
    file: str = ""
    #: Further versions of the same title, such as the real film beside a clip (pms_clip_merged_item.xml.txt).
    more_files: list[str] = field(default_factory=list)
    #: Newest-first listings still to come before Plex has matched a scanned item; until then it has no tmdb guid.
    unmatched: int = 0
    listed: bool = False
    parent_rating_key: int | None = None  # episodes: the season
    #: A listing serves the first two of each, a read of the item itself all of them (pms_listing_first_tags.json).
    genres: list[str] = field(default_factory=list)
    countries: list[str] = field(default_factory=list)
    #: ``(image, value, type)``, served only by ``/library/metadata/{ids}`` (pms_metadata_batch_ratings.json).
    ratings: list[tuple[str, float, str]] = field(default_factory=list)


def share_filter_admits(raw: str, labels, content_rating: str) -> bool:
    """Whether a share filter lets an account see a thing with these labels and this content rating.

    Grouped the way a real PMS was measured to (`pms_share_filter_allow_lists.json`): `&`-separated
    groups of `|`-separated alternatives, `(A|B)&C`. `|` binds tighter — `contentRating=XYZNOPE&
    label=recommended|contentRating=G` showed nothing, where left-to-right would have shown every G
    movie. A field the thing has no value for fails `=` and passes `!=`, which is why an unrated
    collection passes `contentRating!=R` (#116). A literal `&` inside a label raises here; a real PMS
    answers that account's Home with a 500.
    """
    if not raw:
        return True
    have = {
        "label": {unquote(label).casefold() for label in labels},
        "contentRating": {content_rating.casefold()} if content_rating else set(),
    }
    for group in raw.split("&"):
        alternatives = []
        for condition in group.split("|"):
            match = re.match(r"^([A-Za-z]+)(!=|=)(.*)$", condition)
            if match is None:
                raise ValueError(f"fake PMS cannot read share filter condition {condition!r}")
            field_name, op, rest = match.groups()
            values = {unquote(v).casefold() for v in re.split(r"%2C|%2c|,", rest) if v}
            hit = bool(have.get(field_name, set()) & values)
            alternatives.append(hit if op == "=" else not hit)
        if not any(alternatives):
            return False
    return True


@dataclass
class FakeSection:
    """One Plex library: its own key, type, title and items.

    A server can have SEVERAL libraries of one type — "Movies" + "4K Movies" is a very common
    layout. A fake that can only model one library per type cannot reproduce it, and that blind
    spot hid two production bugs: a row delivered to a non-lowest-keyed library was never promoted
    (so it stayed visible in library browse to everyone), and a row pinned to one library was
    curated against the union of all of them.
    """

    key: int
    type: str  # "movie" | "show"
    title: str
    items: dict[int, FakeMovie] = field(default_factory=dict)
    #: The library's folders as the PMS sees them (its `<Location>` children).
    locations: list[str] = field(default_factory=list)
    agent: str = ""
    scanning: bool = False
    #: Plex answers 200 to a folder change and keeps what it had.
    refuses_folders: bool = False
    #: A folder the next folder change drops, though it was sent.
    drops_folder: str = ""
    #: Newest-first listings a new item is in before Plex matches it.
    match_delay: int = 1
    #: Files whose folder was taken out of the library. Plex keeps their titles, marked deleted, until it scans.
    trashed: set[str] = field(default_factory=set)
    #: What a scan matches a title folder to instead of the id in its name; None matches nothing.
    scan_matches: dict[str, int | None] = field(default_factory=dict)
    recently_added: bool = True
    #: `contentChangedAt` (tests/fixtures/pms_sections_change_count.xml.txt); None leaves it out.
    content_changed_at: int | None = None

    def __post_init__(self) -> None:
        self.agent = self.agent or ("tv.plex.agents.movie" if self.type == "movie" else "tv.plex.agents.series")


def _default_sections() -> dict[int, FakeSection]:
    """The one-library-per-type layout every existing test assumes: Movies(1), TV Shows(2)."""
    return {
        1: FakeSection(key=1, type="movie", title="Movies"),
        2: FakeSection(key=2, type="show", title="TV Shows"),
    }


@dataclass
class FakeCollection:
    rating_key: int
    title: str
    section_id: int
    labels: list[str] = field(default_factory=list)  # stored casing, like the PMS keeps them
    item_keys: list[int] = field(default_factory=list)  # ordered item rating keys
    # Plex fixes a collection's subtype at CREATION from the items it is created with, and never
    # revises it — swapping the contents later does not re-type it. That stickiness is why a
    # mistyped collection cannot be repaired in place: it has to be deleted and recreated.
    subtype: str = "movie"
    mode: int = -1  # -1 default / 0 hide (plexapi collectionMode enum)
    sort: int = 0  # 0 release / 1 alpha / 2 custom
    promoted_recommended: bool = False
    promoted_own_home: bool = False
    promoted_shared_home: bool = False
    #: The title the MANAGED hub carries. A real PMS sets it the first time the collection is promoted
    #: and a rename does not touch it, while the collection and the served hub take the new title
    #: (tests/fixtures/pms_managed_hub_renamed_collection.json). None until then: the manage listing
    #: shows the collection's own title.
    hub_title: str | None = None
    summary: str = ""
    summary_locked: bool = False
    # None -> derived from the title at creation, as Plex does. See `plex_sort_title` and
    # tests/fixtures/pms_collection_field_edits.json for how each edit moves it.
    title_sort: str | None = None
    title_sort_locked: bool = False
    #: The name of the `tags` row holding this collection's membership. Plex renames that row in place,
    #: so a same-named twin in another library, which shares it, keeps its title while its tag moves.
    #: None until the fake first writes it: a collection seeded straight into state is tagged as titled.
    tag: str | None = None
    #: A SMART collection built from a fixed id list (`pms_smart_id_list_row.json`): the ids it names and the
    #: sort Plex applies. None for a hand-picked collection. A smart one keeps no `item_keys`; its children
    #: are evaluated from this list each time they are read.
    smart_ids: list[int] | None = None
    smart_sort: str = ""
    #: Whose watch state the rule is judged by: 0 the server owner, which is what Plex creates, 1 whoever is looking.
    filter_by_user: int = 0
    #: How many PUTs to /prefs set `filter_by_user`.
    filter_by_user_writes: int = 0
    #: How many PUTs to /items replaced this smart row's rule; a no-op delivery must leave it unchanged.
    smart_rule_writes: int = 0
    #: The `uri` the collection was created or last replaced with, which Plex echoes back as `content`.
    content: str = ""

    def __post_init__(self) -> None:
        if self.title_sort is None:
            self.title_sort = plex_sort_title(self.title)


def tag_name(title: str) -> str:
    """How Plex's `tags.tag` column compares names: `COLLATE NOCASE`, which folds ASCII letters only."""
    return "".join(ch.lower() if "A" <= ch <= "Z" else ch for ch in title)


def collection_tag(collection: FakeCollection) -> str:
    return collection.tag if collection.tag is not None else tag_name(collection.title)


RENAME_CONFLICT_BODY = "<html><head><title>Conflict</title></head><body><h1>409 Conflict</h1></body></html>"


def plex_sort_title(title: str) -> str:
    """The sort title a real PMS derives from a collection title: leading symbols dropped, the space
    after them kept (`✨ Movies Picked for You` -> ` Movies Picked for You`). Measured, not a spec —
    only the leading-emoji case is recorded (pms_collection_field_edits.json, pms_collections_listing.json)."""
    return re.sub(r"^[^\w\s]+", "", title)


@dataclass
class FakeUser:
    id: int
    username: str
    home: bool = False
    restricted: bool | None = None
    # The Plex parental preset ("little_kid"|"older_kid"|"teen", "" for none). Only /api/home/users
    # reports it, and it is what decides whether Plex accepts a label restriction at all (#20).
    restriction_profile: str = ""
    protected: bool = False
    uuid: str = ""
    filters: dict[str, str] = field(default_factory=lambda: dict.fromkeys(FILTER_FIELDS, ""))
    #: Library keys this account is shared. None = every library, which every existing test assumes. A
    #: library it is not shared reads like a filtered one (`pms_share_filter_allow_lists.json`).
    shared_sections: set[int] | None = None
    #: What the PMS applied before the last push, and until when on `FakePlexState.clock` it still does
    #: (`FakePlexState.apply_lag_s`).
    stale_filters: dict[str, str] | None = None
    stale_until: float = 0.0
    #: What the PMS still applies after plex.tv stored a write it never pushed (`FakePlexState.write_gap_s`).
    #: None = the PMS applies what plex.tv holds.
    unpushed_filters: dict[str, str] | None = None

    @property
    def effective_filters(self) -> dict[str, str]:
        """The filters the PMS has been given, which trail `filters` while a write is unpushed.

        A push still being applied is `FakePlexState.applied_filters`.
        """
        return self.unpushed_filters if self.unpushed_filters is not None else self.filters

    def __post_init__(self) -> None:
        # DERIVED, not a free field: plex.tv reports `restricted="1"` for EVERY Plex Home account,
        # preset or not (that is the whole reason #20 needed `restrictionProfile` to tell them apart).
        # Left independent, this fake could serve a home account as `restricted="0"` — a shape plex.tv
        # cannot produce, and one that silently disarms the skip in `privacy.py`, which is gated on
        # BOTH flags. A test built that way writes filters for an account Plex would 422.
        if self.restricted is None:
            self.restricted = self.home


@dataclass
class FakeHistoryEntry:
    account_id: int
    rating_key: int
    viewed_at: int  # epoch seconds
    #: The row's `historyKey` number. The fake PMS gives it when the row is first logged and never changes
    #: it, as a real log does: the server deduplicates plays on it.
    history_id: int = field(default=0, init=False, compare=False)


@dataclass(frozen=True)
class FakeWatchlisted:
    """One title on somebody's Watchlist."""

    tmdb_id: int
    title: str
    year: int
    media_type: str = "movie"
    added_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def discover_key(self) -> str:
        return f"5d{self.tmdb_id:022d}"


@dataclass
class FakePlexState:
    """Shared in-memory truth for both fake servers; tests assert on it directly."""

    machine_id: str = "fake-machine-1"
    #: What the wizard screenshots show as the server's name, so it has to read like a name somebody
    #: would actually give their server. It was "FakePlex", which told every visitor to the docs site
    #: that the picture was staged — on the one screen whose job is "this is what setup looks like".
    friendly_name: str = "Home Server"
    version: str = "1.43.3.10793"
    owner_token: str = "owner-token"
    owner_account_id: int = 555000001  # the owner's plex.tv id
    owner_username: str = "steve"
    # PMS keeps its own account table and files the OWNER's watch history under a local id, not
    # their plex.tv one — so `accountID=<owner_account_id>` matches nothing. Shared users are listed
    # under their plex.tv id, which is why only the owner needs resolving.
    owner_pms_account_id: int = 1
    pms_url: str = "http://127.0.0.1:32400"  # set by the harness once the fake PMS has a port
    sections: dict[int, FakeSection] = field(default_factory=_default_sections)
    collections: dict[int, FakeCollection] = field(default_factory=dict)
    #: Names a deleted collection left behind in Plex's `tags` table. Nothing removes them, a rename
    #: onto one is refused, and a create with one takes it over (pms_collection_title_tags.json).
    orphaned_titles: set[str] = field(default_factory=set)
    #: Managed-hub order per section — identifiers, Plex's own hubs and our collections in ONE list,
    #: because that is what `GET /hubs/sections/{id}/manage` returns and what `.../move` reorders.
    #: Shelf order used to be modelled as the insertion order of `collections`, which meant a
    #: built-in could not be moved or moved past, so the shipped default placement (a row above
    #: `movie.recentlyadded`) was unrealisable and the engine burned its retries against it.
    #: Populated lazily by `_shelf`, which appends collections it has not seen — new hubs go to the
    #: BOTTOM, as on a real server.
    hub_order: dict[int, list[str]] = field(default_factory=dict)
    users: dict[int, FakeUser] = field(default_factory=dict)  # owner is NOT in this dict
    history: list[FakeHistoryEntry] = field(default_factory=list)
    #: Every request either server got that was not a GET: (server, method, path, query).
    writes: list[tuple[str, str, str, dict[str, str]]] = field(default_factory=list)
    #: Per-account LEAF watch state — `{account_id: {rating_key: [view_count, view_offset_ms]}}`.
    #:
    #: Deliberately separate from `history`, because the real server keeps them separate too: a
    #: scrobble changes this and writes NOTHING to `/status/sessions/history/all` (probed live, 31
    #: scrobbles, log still empty). A fake that filed scrobbles as history would prove the opposite of
    #: what the server does, and the whole watching-account transfer rests on the distinction.
    leaf_state: dict[int, dict[int, list[int]]] = field(default_factory=dict)
    #: When each account last scrobbled or moved a leaf, {(account_id, rating_key): epoch seconds}.
    leaf_watched_at: dict[tuple[int, int], int] = field(default_factory=dict)
    last_history_id: int = 0
    # What each account rated each title, {(account_id, rating_key): 0..10}. Keyed by ACCOUNT because
    # that is how Plex really scopes it: live-probed across 50 accounts on a real server, a title
    # reading 6.2 for the owner carried no `userRating` at all for any of the 49 viewers. A fake that
    # served one rating to everybody would make the leak this keying prevents untestable.
    user_ratings: dict[tuple[int, int], float] = field(default_factory=dict)
    # How many episodes of a SHOW one account has watched, {(account_id, rating_key): viewedLeafCount}.
    # Absent = the seeded default of "watched means finished".
    #
    # Without this the fake could only ever serve a show as fully watched, and a partly-watched
    # series is not a corner case: on a real 47-account server (measured 2026-08-16) only 21 of 158
    # credited show picks had been finished, and 31 were a single episode. Every test of the
    # watched-vs-finished split would otherwise run against the one shape the split does not have to
    # distinguish. "The fake must be no easier than the real server" (.claude/rules/testing.md).
    partial_shows: dict[tuple[int, int], int] = field(default_factory=dict)
    next_rating_key: int = 5000
    #: Answer a PUT of `collectionFilterBasedOnUser` with a 500, for the row that is delivered without it.
    refuses_filter_by_user: bool = False
    plex_pass: bool = True
    #: The media folders the PMS can see: {folder as it names it: the real directory behind it}.
    mounts: dict[str, str] = field(default_factory=dict)
    #: `autoEmptyTrash`: without it a deleted file's title stays in the library.
    empties_trash: bool = True
    #: `FSEventLibraryUpdatesEnabled`: whether a change to a library's folders is followed by a scan nobody asked for.
    scans_by_itself: bool = True
    #: Scans asked for, as (library, folder or "" for all of it), and edits to items: {rating_key: {field: value}}.
    scans: list[tuple[int, str]] = field(default_factory=list)
    item_edits: dict[int, dict[str, str]] = field(default_factory=dict)
    #: Serve `label=`/`label!=` listings as if the filter were not there — what this endpoint does with
    #: a parameter it ignores (the whole library, 200). The real PMS honours both (measured,
    #: `pms_label_filter.json`); this exists to prove a reader does not trust an ignored one.
    ignores_label_filter: bool = False
    #: Seconds on `clock` the PMS keeps applying an account's old filter after a push changes it: Plex applies a
    #: filter change seconds after the write (`pms_share_filter_boolean_semantics.json`). 0 applies it at once.
    apply_lag_s: float = 0.0
    #: A plex.tv filter write arriving less than this many seconds after the previous one is stored but never
    #: pushed to the PMS (measured live: a second write 4 s after the first was never applied, none at 34 s or
    #: more). The next write outside the gap pushes, and the PMS then re-reads EVERY account. 0 pushes every write.
    write_gap_s: float = 0.0
    #: The clock `write_gap_s` and `apply_lag_s` are measured on; a test hands the engine and the fake the same one.
    clock: Callable[[], float] = time.monotonic
    last_filter_write_at: float | None = None
    #: Each account's Watchlist by plex.tv account id, the owner's under `owner_account_id`.
    watchlists: dict[int, list[FakeWatchlisted]] = field(default_factory=dict)
    #: The owner's Plex friends: {plex.tv account id: community id}.
    friends: dict[int, str] = field(default_factory=dict)
    #: The https address the Watchlist feeds are served from. None refuses them, as without Plex Pass: the client
    #: takes no http address, and the fake's own port is http.
    watchlist_feed_url: str | None = None

    def filter_written(self, user: FakeUser, applied_before: dict[str, str]) -> None:
        """A plex.tv filter write for `user` was just stored: push it to the PMS, or leave it unpushed."""
        now = self.clock()
        within_gap = self.last_filter_write_at is not None and now - self.last_filter_write_at < self.write_gap_s
        self.last_filter_write_at = now
        if within_gap:
            if user.unpushed_filters is None:
                user.unpushed_filters = applied_before
            return
        # A push makes the PMS re-read every account, so any account it changes is late, not only the written one.
        for other in self.users.values():
            before = applied_before if other is user else other.effective_filters
            other.unpushed_filters = None
            if self.apply_lag_s and other.effective_filters != before:
                other.stale_filters, other.stale_until = dict(before), now + self.apply_lag_s

    def applied_filters(self, user: FakeUser) -> dict[str, str]:
        """The filters the PMS is applying to `user` right now."""
        if user.stale_filters is not None and self.clock() < user.stale_until:
            return user.stale_filters
        return user.effective_filters

    def rate(self, account_id: int, rating_key: int, rating: float) -> None:
        """Record that one account rated one title — what tapping the stars in Plex does."""
        self.user_ratings[(account_id, rating_key)] = rating

    #: (account, show) pairs whose watched episodes were DELETED: the show keeps its own `viewCount` and
    #: `lastViewedAt` while `viewedLeafCount` reads 0 (issue #173, measured:
    #: `pms_show_counters_after_deleting_episodes.json`). Without it the fake cannot serve a show the
    #: `unwatched=0` half finds and the `viewedLeafCount!=0` half misses, so the OR would be untested.
    episodes_removed: set[tuple[int, int]] = field(default_factory=set)

    def remove_watched_episodes(self, account_id: int, rating_key: int) -> None:
        """This account watched some of the show, and those episode files have since been deleted."""
        self.partial_shows[(account_id, rating_key)] = 0
        self.episodes_removed.add((account_id, rating_key))

    def show_counts(self, account_id: int, show: FakeMovie) -> tuple[int, bool]:
        """What a show row says for one account: (`viewedLeafCount`, whether the show's own row says played).

        The show's own row is what `unwatched=0` filters on and what carries `viewCount`. Marking a series
        never establishes it (`invisible_to_show_read`, #108); deleting the watched episodes keeps it
        (`episodes_removed`, #173).
        """
        # `FakeMovie.leaf_count` defaults to 0, and the show read filters on `viewedLeafCount != 0` — so a
        # show seeded without an explicit leaf_count is invisible to it and the failure reads as a
        # mystery. Loud here rather than puzzling three files away.
        assert show.leaf_count, (
            f"show {show.rating_key} ({show.title!r}) was seeded with leaf_count=0, so it can "
            "never appear in a watched read — give it a real episode count"
        )
        viewed = min(self.partial_shows.get((account_id, show.rating_key), show.leaf_count), show.leaf_count)
        played = show.rating_key not in self.invisible_to_show_read and (
            viewed > 0 or (account_id, show.rating_key) in self.episodes_removed
        )
        return viewed, played

    def watch_episodes(self, account_id: int, rating_key: int, viewed: int) -> None:
        """This account has watched `viewed` of the show's episodes — a series in progress.

        Plex reports a show through `viewedLeafCount`/`leafCount` and has no show-level watched flag,
        so this is the only way the state exists at all.
        """
        self.partial_shows[(account_id, rating_key)] = viewed

    @property
    def section_id(self) -> int:
        """The default (lowest-keyed) movie library — what a one-library-per-type test means."""
        return self.default_section("movie").key

    @property
    def show_section_id(self) -> int:
        return self.default_section("show").key

    @property
    def movies(self) -> dict[int, FakeMovie]:
        """Items of the DEFAULT movie library. A test with several movie libraries must address
        them through `sections`, since "the movie library" is no longer a single thing."""
        return self.default_section("movie").items

    @property
    def shows(self) -> dict[int, FakeMovie]:
        return self.default_section("show").items

    def default_section(self, kind: str) -> FakeSection:
        """The lowest-keyed library of a type — the one `sections_by_type()` picks."""
        return min((s for s in self.sections.values() if s.type == kind), key=lambda s: s.key)

    def add_section(self, key: int, kind: str, title: str) -> FakeSection:
        """Add a library. A second library of an existing type is the point: see FakeSection."""
        section = FakeSection(key=key, type=kind, title=title)
        self.sections[key] = section
        return section

    def disk_of(self, path: str) -> Path | None:
        """The real directory behind a folder as the PMS names it, or None outside every mount."""
        for mount, disk in self.mounts.items():
            if path == mount or path.startswith(mount + "/"):
                return Path(disk) / path[len(mount) :].lstrip("/")
        return None

    def new_rating_key(self) -> int:
        self.next_rating_key += 1
        return self.next_rating_key

    def item(self, rating_key: int) -> FakeMovie | None:
        for section in self.sections.values():
            if rating_key in section.items:
                return section.items[rating_key]
        return None

    def section_of(self, rating_key: int) -> FakeSection | None:
        """Which library holds this item. RatingKeys are server-unique, so at most one does."""
        return next((s for s in self.sections.values() if rating_key in s.items), None)

    def section_type(self, section_id: int) -> str:
        return self.sections[section_id].type

    def items_in(self, section_id: int) -> dict[int, FakeMovie]:
        return self.sections[section_id].items

    def members(self, collection: FakeCollection) -> list[int]:
        """The items a collection actually contains, per Plex's real model.

        A Plex collection is a TAG on items, keyed by TITLE within a library — not an independent
        bag with its own membership. So two collections with the same title in the same library
        are ONE membership: each returns the union of both. Verified on a live server (2026-07-13): a film
        picked for one user alone appeared in another user's row, carrying a single collection tag.

        This is why every user's row must have a title no other row in that library uses. Modelling
        collections as independent objects is exactly what let the bug ship.
        """
        if collection.smart_ids is not None:
            return self.smart_members(collection)
        keys: list[int] = []
        for other in self.collections.values():
            if other.section_id != collection.section_id or other.title != collection.title:
                continue
            if other.smart_ids is not None:
                continue  # a smart row is its own rule, never part of a tag's shared membership
            for key in other.item_keys:
                if key not in keys:
                    keys.append(key)
        return keys

    def members_for(self, collection: FakeCollection, token: str) -> list[int]:
        """`members` as the server answers the holder of `token`.

        A smart row whose rule hides watched titles leaves out what the OWNER watched, whoever asks, until its
        `collectionFilterBasedOnUser` is 1. Then each account is answered without what that account watched.
        `childCount` stays the full number either way (pms_smart_hide_watched_*.xml.txt).
        """
        members = self.members(collection)
        if collection.smart_ids is None:
            return members
        rule = parse_qs(urlsplit(collection.content).query)
        finished_only = rule.get("show.unwatchedLeaves") == ["1"]
        account = self.watched_account_id(token if collection.filter_by_user else self.owner_token)
        if account is None or not (finished_only or rule.get("unwatched") == ["1"]):
            return members
        watched = self.watched_now(account)

        def hidden(item: FakeMovie) -> bool:
            if item.media_type != "show":
                return item.rating_key in watched
            episodes = self.episodes_of(item.rating_key)
            if episodes:
                seen = sum(1 for episode in episodes if episode.rating_key in watched)
                return seen == len(episodes) if finished_only else seen > 0
            if item.rating_key not in watched:
                return False
            return not finished_only or self.show_counts(account, item)[0] >= item.leaf_count

        return [key for key in members if (item := self.item(key)) is None or not hidden(item)]

    def smart_members(self, collection: FakeCollection) -> list[int]:
        """A smart id-list collection's children: the listed ids that still exist, in the rule's sort.

        Missing ids are skipped, as the recorded server does. `audienceRating` and `originallyAvailableAt`
        sort by the item's own field; `random` keeps listed-id order (a real PMS shuffles, which no test
        can assert on).
        """
        items = [item for key in collection.smart_ids or [] if (item := self.item(key)) is not None]
        fieldname, _, direction = collection.smart_sort.partition(":")
        if fieldname in _SORT_KEYS:
            items = sorted(items, key=_SORT_KEYS[fieldname], reverse=direction == "desc")
        return [item.rating_key for item in items]

    def filterable(self, collection: FakeCollection) -> bool:
        """Whether a real PMS could hide this collection with a `label!=` share filter.

        Share filters are applied per library: `filterMovies` to the movie libraries,
        `filterTelevision` to the TV ones. A collection whose SUBTYPE doesn't match the library
        it sits in (e.g. a show-subtype collection inside a movie library) is matched by NEITHER
        filter, so its label exclude does nothing and it stays visible to every user. That is not
        a hypothetical: it is exactly how two users' rows ended up on everyone's Home screen on a
        live server (2026-07-12).

        Subtype is sticky — see FakeCollection.subtype — so swapping in items of the right type
        does NOT make a mistyped collection filterable again.
        """
        return collection.subtype == self.section_type(collection.section_id)

    @staticmethod
    def store_label(label: str) -> str:
        """Title-case a new label exactly like a real PMS does (``shortlist_x`` -> ``Shortlist_x``)."""
        return label[:1].upper() + label[1:] if label else label

    def user_for_token(self, token: str) -> FakeUser | None:
        """Resolve a server-scoped ``server-<accountID>`` token; None for unknown tokens."""
        if token.startswith("server-") and token.removeprefix("server-").isdigit():
            return self.users.get(int(token.removeprefix("server-")))
        return None

    def watched_account_id(self, token: str) -> int | None:
        """Which PMS account a share-token watched read (``unwatched=0``) speaks for.

        The share-token read is served AS the token's owner, so the watched set is theirs. The owner
        reads with the admin token and their history is filed under the local ``owner_pms_account_id``
        (never their plex.tv id — see the class notes); a shared/Home user reads with a
        ``server-<accountID>`` token filed under that same plex.tv id.
        """
        if token == self.owner_token:
            return self.owner_pms_account_id
        user = self.user_for_token(token)
        return user.id if user else None

    def last_viewed_at(self, account_id: int, rating_key: int) -> int:
        """The most recent watch time for one title, or 0 if never watched by this account."""
        times = [h.viewed_at for h in self.history if h.account_id == account_id and h.rating_key == rating_key]
        return max([*times, self.leaf_watched_at.get((account_id, rating_key), 0)])

    def log_plays(self) -> None:
        """Number every play that has no history key yet, in the order the plays were added."""
        for entry in self.history:
            if not entry.history_id:
                self.last_history_id += 1
                entry.history_id = self.last_history_id

    def leaf(self, account_id: int, rating_key: int) -> list[int]:
        """`[view_count, view_offset_ms]` for one account and one leaf, created empty on first touch."""
        return self.leaf_state.setdefault(account_id, {}).setdefault(rating_key, [0, 0])

    def same_title(self, item: FakeMovie) -> list[FakeMovie]:
        """Every item whose watch state is this item's: itself, plus any sharing its `guid`."""
        if not item.guid:
            return [item]
        return [
            other for section in self.sections.values() for other in section.items.values() if other.guid == item.guid
        ]

    def add_item(self, section_key: int, item: FakeMovie) -> None:
        """A title arrives in a library, already carrying whatever watch state its `guid` has."""
        twins = self.same_title(item)
        self.sections[section_key].items[item.rating_key] = item
        for twin in twins:
            if twin is item:
                continue
            for account_id, leaves in self.leaf_state.items():
                if (state := leaves.get(twin.rating_key)) is None:
                    continue
                leaves[item.rating_key] = list(state)
                if (watched_at := self.leaf_watched_at.get((account_id, twin.rating_key))) is not None:
                    self.leaf_watched_at[(account_id, item.rating_key)] = watched_at
                if item.media_type == "show":
                    # None of this copy's episodes are played; its own row says what the guid's row says.
                    self.partial_shows[(account_id, item.rating_key)] = 0
                    if state[0]:
                        self.episodes_removed.add((account_id, item.rating_key))

    def play(self, account_id: int, rating_key: int) -> None:
        """This account plays one item to its end.

        An episode also leaves a play on its SHOW's row, which un-scrobbling the episode does not clear.
        """
        self.scrobble(account_id, rating_key)
        self.history.append(FakeHistoryEntry(account_id, rating_key, int(time.time())))
        show = self.item(self.item(rating_key).grandparent_rating_key or 0)
        if show is None:
            return
        for twin in self.same_title(show):
            self.leaf(account_id, twin.rating_key)[0] += 1
            seen = sum(1 for e in self.episodes_of(twin.rating_key) if self.leaf_view(account_id, e.rating_key)[0])
            self.partial_shows[(account_id, twin.rating_key)] = seen
            self.leaf_watched_at[(account_id, twin.rating_key)] = int(time.time())

    def episodes_of(self, show_rating_key: int) -> list[FakeMovie]:
        for section in self.sections.values():
            found = [i for i in section.items.values() if i.grandparent_rating_key == show_rating_key]
            if found:
                return sorted(found, key=lambda i: (i.parent_index, i.index))
        return []

    def scrobble(self, account_id: int, rating_key: int) -> bool:
        """Mark one key played, exactly as the PMS does — INCREMENTING, never setting.

        A SHOW key marks every episode. That is the real behaviour and it is the bug the transfer
        exists to stop reintroducing, so the fake reproduces it rather than refusing: write a show key
        here and the e2e will show all ten episodes watched, which is what a live server does.
        """
        item = self.item(rating_key)
        if item is None:
            return False
        targets = self.episodes_of(rating_key) if item.media_type == "show" else [item]
        for target in targets or [item]:
            for leaf in self.same_title(target):
                entry = self.leaf(account_id, leaf.rating_key)
                entry[0] += 1
                # A scrobble CLEARS an offset the item already carries — probed live, 480,000 read back
                # as 0 after one scrobble. Leaving it here would make the fake easier than the server and
                # hide a title losing its position every time its count is topped up.
                entry[1] = 0
                self.leaf_watched_at[(account_id, leaf.rating_key)] = int(time.time())
        return True

    def unscrobble(self, account_id: int, rating_key: int) -> bool:
        """Clear a key. Zeroes the view count AND the offset — measured, and load-bearing.

        It is the only call that clears an offset, which is why the planner treats clearing one as a
        full reset of the item rather than a surgical edit.
        """
        item = self.item(rating_key)
        if item is None:
            return False
        targets = self.episodes_of(rating_key) if item.media_type == "show" else [item]
        if item.media_type == "show":
            # The show's own row goes too.
            for show in self.same_title(item):
                self.leaf(account_id, show.rating_key)[:] = [0, 0]
                self.leaf_watched_at.pop((account_id, show.rating_key), None)
                self.partial_shows[(account_id, show.rating_key)] = 0
                self.episodes_removed.discard((account_id, show.rating_key))
        for target in targets:
            for leaf in self.same_title(target):
                self.leaf(account_id, leaf.rating_key)[:] = [0, 0]
                self.leaf_watched_at.pop((account_id, leaf.rating_key), None)
        return True

    def set_progress(self, account_id: int, rating_key: int, offset_ms: int) -> bool:
        """Set a playback position — and IGNORE `time=0`, exactly as a real server does.

        Live-probed 2026-08-25: `/:/progress?time=0` left an offset of 1,139,347 untouched. Only
        `/:/unscrobble` clears one. The fake used to honour `time=0`, which made an undo look like it
        worked here while leaving 293 items part-watched on a real account — a fake easier than the
        server, which is the one thing it may never be.
        """
        item = self.item(rating_key)
        if item is None:
            return False
        if offset_ms <= 0:
            return True
        for leaf in self.same_title(item):
            self.leaf(account_id, leaf.rating_key)[1] = offset_ms
            self.leaf_watched_at[(account_id, leaf.rating_key)] = int(time.time())
        return True

    def leaf_view(self, account_id: int, rating_key: int) -> tuple[int, int]:
        """`(view_count, view_offset_ms)` without creating an entry — for the read path.

        Falls back to `history` when this account has no explicit leaf entry, so the fake has ONE
        watch-state model rather than two that can disagree. A real PMS serves the same `viewCount`
        to every read of a title; a fake where the share-token read said "watched" and the leaf read
        said "not watched" would let a real inconsistency through as a passing suite.

        An explicit entry always wins, including an explicit zero — that is what an un-scrobble
        leaves behind, and it has to be able to override seeded history.
        """
        entry = self.leaf_state.get(account_id, {}).get(rating_key)
        if entry is not None:
            return entry[0], entry[1]
        plays = sum(1 for h in self.history if h.account_id == account_id and h.rating_key == rating_key)
        return plays, 0

    #: Show keys a real PMS would OMIT from `?type=2&unwatched=0` despite their episodes being
    #: watched — the issue #108 shape. Marking a series or a season watched sets the episodes without
    #: establishing the show-level watch-state row the query filters on, and 20 of 491 shows on a real
    #: server were in exactly this state. Without it the fake answers the show-level read from the
    #: same set as the episode read, the two can never disagree, and the whole recovery path is dead
    #: code in every full-stack test — the "fake must be no easier than the real server" rule.
    invisible_to_show_read: set[int] = field(default_factory=set)

    #: Show ratingKeys the show read RETURNS but with **no** `lastViewedAt` — the mark-as-watched
    #: shape. A real PMS sets the show's own watch-state row only when the show itself was played;
    #: marking a series or a season leaves `viewedLeafCount` correct and the date absent, and 19 of
    #: 492 shows on a real server were in exactly this state. Without it `_movie_xml` dates every
    #: watched show, no show is ever undated, and `_dates_from_episodes` — the whole reason the
    #: episode roll-up exists — is dead code in every full-stack test.
    undated_in_show_read: set[int] = field(default_factory=set)

    def watched_now(self, account_id: int) -> set[int]:
        """Every key this account currently counts as watched: history plays plus scrobbles.

        A scrobble writes no history row (none on a real server either), so history alone would report a
        freshly replicated account as empty.
        """
        keys = {h.rating_key for h in self.history if h.account_id == account_id}
        keys |= {k for k, v in self.leaf_state.get(account_id, {}).items() if v[0] > 0}
        return {k for k in keys if self.leaf_view(account_id, k)[0] > 0}

    def sees(self, user: FakeUser | None, collection: FakeCollection) -> bool:
        """Whether a real PMS would show this account `collection`, given its share filter.

        `filterMovies` applies to movie libraries and `filterTelevision` to TV. The owner (`None`) has
        no filter, and an off-type collection is matched by neither (see `filterable`). A collection
        carries labels and no content rating — see `share_filter_admits` for how the filter is read.
        """
        if user is None or not self.filterable(collection):
            return True
        if user.shared_sections is not None and collection.section_id not in user.shared_sections:
            return False
        fieldname = "filterMovies" if self.section_type(collection.section_id) == "movie" else "filterTelevision"
        return share_filter_admits(self.applied_filters(user).get(fieldname) or "", collection.labels, "")

    def admits_item(self, user: FakeUser | None, item: FakeMovie) -> bool:
        """Whether this account's share filter lets it see one library item (recorded: a batch read AS a
        restricted account leaves out what its filter hides)."""
        if user is None:
            return True
        section = self.section_of(item.rating_key)
        if section is not None and user.shared_sections is not None and section.key not in user.shared_sections:
            return False
        kind = section.type if section else ("movie" if item.media_type == "movie" else "show")
        fieldname = "filterMovies" if kind == "movie" else "filterTelevision"
        return share_filter_admits(self.applied_filters(user).get(fieldname) or "", item.labels, item.content_rating)


#: The demo library the docs screenshots are taken against. Real titles, because every one of
#: them sits beside its own poster in a published image, and a placeholder name under real cover
#: art reads as a mock-up — the owner's verdict on the drawn version was "it looks a bit odd".
#:
#: The ARTWORK is not in this repo. `scripts/fetch_demo_posters.py` downloads it from TMDB into
#: `tests/e2e/assets/posters/` (gitignored) and `_fake_poster` serves it when present, falling
#: back to a drawn placeholder — so an ordinary test run still needs no network and no key. Only
#: the finished screenshots are committed, which is the posture the hero image already has.
#:
#: Index order is load-bearing: item N keeps rating_key 100+N (movies) or 300+N (shows), so every
#: fixture, seeded watch and recorded expectation that addresses an item by KEY is untouched by
#: what it is called. Tests that need a name should ask `movie_title()` / `show_title()` rather
#: than hardcoding one.
DEMO_MOVIES: tuple[tuple[str, int], ...] = (
    ("The Shawshank Redemption", 1994),
    ("The Godfather", 1972),
    ("The Dark Knight", 2008),
    ("Pulp Fiction", 1994),
    ("Inception", 2010),
    ("Interstellar", 2014),
    ("The Matrix", 1999),
    ("GoodFellas", 1990),
    ("Se7en", 1995),
    ("Fight Club", 1999),
    ("Forrest Gump", 1994),
    ("Gladiator", 2000),
    ("The Departed", 2006),
    ("Whiplash", 2014),
    ("Parasite", 2019),
    ("Mad Max: Fury Road", 2015),
    ("Blade Runner 2049", 2017),
    ("Arrival", 2016),
    ("Dune", 2021),
    ("Heat", 1995),
    ("No Country for Old Men", 2007),
    ("There Will Be Blood", 2007),
    ("The Prestige", 2006),
    ("Casino Royale", 2006),
    ("Sicario", 2015),
    ("Prisoners", 2013),
    ("Nightcrawler", 2014),
    ("Ex Machina", 2015),
    ("Her", 2013),
    ("Drive", 2011),
)

DEMO_SHOWS: tuple[tuple[str, int], ...] = (
    ("Breaking Bad", 2008),
    ("The Sopranos", 1999),
    ("The Wire", 2002),
    ("Chernobyl", 2019),
    ("Band of Brothers", 2001),
    ("True Detective", 2014),
    ("Better Call Saul", 2015),
    ("Succession", 2018),
    ("Severance", 2022),
    ("The Bear", 2022),
    ("Fargo", 2014),
    ("MINDHUNTER", 2017),
    ("Dark Matter", 2024),
    ("Stranger Things", 2016),
    ("The Last of Us", 2023),
    ("Andor", 2022),
    ("The Expanse", 2015),
    ("Peaky Blinders", 2013),
    ("Sherlock", 2010),
    ("Black Mirror", 2011),
    ("Ted Lasso", 2020),
    ("The Crown", 2016),
    ("Ozark", 2017),
    ("Narcos", 2015),
    ("Westworld", 2016),
    ("House of the Dragon", 2022),
    ("Yellowstone", 2018),
    ("Slow Horses", 2022),
    ("Shōgun", 2024),
    ("The Boys", 2019),
)

#: The film the captured email offers to request, by TMDB id. No fake library has it.
DEMO_REQUESTABLE: tuple[int, str, int] = (915935, "Anatomy of a Fall", 2023)


def movie_title(index: int) -> str:
    """The demo library's Nth film, 1-based — the title on rating_key ``100 + index``."""
    return DEMO_MOVIES[index - 1][0]


def show_title(index: int) -> str:
    """The demo library's Nth show, 1-based — the title on rating_key ``300 + index``."""
    return DEMO_SHOWS[index - 1][0]


def seed_state() -> FakePlexState:
    """Two libraries (30 movies, 30 shows), 3 users (one Home user without a PIN), history.

    The TV library is not decoration: a server with only movies cannot exhibit the class of bug
    where a show is delivered into a movie collection, so every test would pass while the real
    thing leaked.
    """
    state = FakePlexState()
    base_added = 1_700_000_000
    for i in range(1, 31):
        title, year = DEMO_MOVIES[i - 1]
        state.movies[100 + i] = FakeMovie(
            rating_key=100 + i,
            title=title,
            year=year,
            added_at=base_added + i * 86_400,
            tmdb_id=9000 + i,
            audience_rating=5.0 + (i * 7) % 40 / 10,
            countries=["United States of America" if i % 2 else "United Kingdom"],
            ratings=[
                ("imdb://image.rating", 5.0 + (i * 7) % 40 / 10, "audience"),
                ("rottentomatoes://image.rating.ripe", 4.0 + (i * 11) % 60 / 10, "critic"),
                ("rottentomatoes://image.rating.upright", 4.0 + (i * 13) % 60 / 10, "audience"),
            ],
            originally_available_at=f"2020-{1 + (i * 5) % 12:02d}-{1 + (i * 3) % 28:02d}",
        )
    # 30 shows, like the movie library: a TV catalog barely bigger than what a user has already
    # watched starves the candidate pool and makes row sizes a property of the fixture, not the
    # engine.
    for i in range(1, 31):
        title, year = DEMO_SHOWS[i - 1]
        state.shows[300 + i] = FakeMovie(
            rating_key=300 + i,
            title=title,
            year=year,
            added_at=base_added + i * 86_400,
            tmdb_id=7000 + i,
            audience_rating=5.0 + (i * 3) % 40 / 10,
            media_type="show",
            ratings=[("imdb://image.rating", 5.0 + (i * 3) % 40 / 10, "audience")],
            leaf_count=10,  # 10 episodes; a seeded "watched" show is served fully watched (finished)
        )
    state.users[201] = FakeUser(id=201, username="sarah")
    state.users[202] = FakeUser(id=202, username="mike")
    state.users[203] = FakeUser(id=203, username="jess", home=True, uuid="uuid-203")
    # A managed account with a parental preset. Plex refuses a label filter for one, so Shortlist
    # writes it no excludes — and this account can still SEE collections, which is the whole point:
    # `little_kid` sees none, `older_kid` sees them (measured on a real server, 2026-08-11, #76).
    # The listing above serves every collection to every token, which for an account carrying no
    # excludes is exactly what a real PMS does, so this models the case faithfully.
    state.users[204] = FakeUser(id=204, username="kid", home=True, uuid="uuid-204", restriction_profile="older_kid")
    base_viewed = 1_752_000_000
    # One run then covers the whole delivery matrix: sarah watches both types (two rows), mike
    # watches only TV (one row, in the TV library), jess has no history (cold start).
    watched = {
        201: list(range(101, 109)) + list(range(301, 305)),
        202: list(range(305, 313)),
        # The owner, under the id PMS files THEM under — never their plex.tv id. A test that seeded
        # this under `owner_account_id` would pass while the real server returned nothing.
        state.owner_pms_account_id: list(range(109, 117)) + list(range(313, 317)),
    }
    for account, keys in watched.items():
        for offset, key in enumerate(keys):
            state.history.append(FakeHistoryEntry(account_id=account, rating_key=key, viewed_at=base_viewed + offset))
    return state


#: A valid 1x1 PNG, for the artwork endpoint. Real bytes rather than a placeholder string so the
#: proxy's content-type passthrough and the browser's `<img>` both behave as they would live.
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _xml(root: Element) -> Response:
    return Response(content=tostring(root, encoding="unicode"), media_type="text/xml")


def _el(parent: Element, name: str, /, **attrs) -> Element:
    child = SubElement(parent, name)
    for key, value in attrs.items():
        child.set(key, str(value))
    return child


def _container(**attrs) -> Element:
    root = Element("MediaContainer")
    for key, value in attrs.items():
        root.set(key, str(value))
    return root


def _part_xml(element: Element, item: FakeMovie) -> None:
    """A `<Media><Part file=...>` for each version, as a listing carries it (pms_clip_merged_item.xml.txt)."""
    for number, file in enumerate([item.file, *item.more_files] if item.file else []):
        part_id = item.rating_key * 10 + number
        _el(_el(element, "Media", id=part_id), "Part", id=part_id, file=file)


def _scan(state: FakePlexState, section: FakeSection, under: str = "") -> None:
    """A scan of a whole library, or of the folder ``under``. Hidden folders inside a library folder are skipped,
    and an empty or missing folder removes nothing (a disk that is not connected). Only a scan of the whole library
    drops the titles of a folder that was taken out of it."""
    if not under and state.empties_trash:
        inside = tuple(f"{location}/" for location in section.locations)
        for file in [file for file in section.trashed if not file.startswith(inside)]:
            _drop_file(section, file)
    for location in section.locations:
        if under and under != location and not under.startswith(location + "/"):
            continue
        base = under or location
        disk = state.disk_of(base)
        if disk is None or not disk.is_dir() or not any(disk.iterdir()):
            continue
        present = {
            f"{base}/{path.relative_to(disk).as_posix()}"
            for path in disk.rglob("*")
            if path.suffix in (".mp4", ".mkv")
            and not any(part.startswith(".") for part in path.relative_to(disk).parts)
        }
        section.trashed -= present
        if state.empties_trash:
            _empty_trash(section, base, present)
        known = {file for item in section.items.values() for file in (item.file, *item.more_files)}
        for file in sorted(present - known):
            _add_file(state, section, file, file[len(location) + 1 :])


def _drop_file(section: FakeSection, file: str) -> None:
    section.trashed.discard(file)
    _empty_trash(section, file.rpartition("/")[0], set())


def _empty_trash(section: FakeSection, base: str, present: set[str]) -> None:
    for key, item in list(section.items.items()):
        files = [f for f in (item.file, *item.more_files) if f]
        kept = [f for f in files if not f.startswith(base + "/") or f in present]
        if kept == files:
            continue
        if kept:
            item.file, item.more_files = kept[0], kept[1:]
            continue
        del section.items[key]
        if show := section.items.get(item.grandparent_rating_key):
            show.leaf_count -= 1
            if not any(other.grandparent_rating_key == show.rating_key for other in section.items.values()):
                del section.items[show.rating_key]


def _add_file(state: FakePlexState, section: FakeSection, file: str, relative: str) -> None:
    """A new file becomes a new item, or joins the one Plex already has for the title: a film whose item has a file
    (no Plex Pass), a show always."""
    name = relative.split("/")[0]
    named = re.search(r"\{tmdb-(\d+)\}", name)
    tmdb_id = section.scan_matches.get(name, int(named[1]) if named else None)
    title = re.sub(r" \(\d{4}\)| \{.*?\}|\.(mp4|mkv)$", "", name)
    owner = next(
        (
            item
            for item in section.items.values()
            if tmdb_id and item.tmdb_id == tmdb_id and item.media_type == section.type
            if item.media_type == "show" or item.file
        ),
        None,
    )
    if owner and section.type == "movie":
        owner.more_files.append(file)
        return
    now = int(time.time())
    if owner is None:
        owner = FakeMovie(state.new_rating_key(), title, 2024, now, tmdb_id or 0, 7.0, media_type=section.type)
        owner.unmatched = section.match_delay if tmdb_id else 10**9
        section.items[owner.rating_key] = owner
        if section.type == "movie":
            owner.file = file
            return
    numbered = re.search(r"S(\d+)E(\d+)", relative.rsplit("/", 1)[-1])
    season, number = (int(numbered[1]), int(numbered[2])) if numbered else (1, 1)
    siblings = [e for e in state.episodes_of(owner.rating_key) if e.parent_index == season]
    if same := next((e for e in siblings if e.index == number and e.file), None):
        same.more_files.append(file)  # another version of the episode (pms_clip_shared_episode.xml.txt)
        return
    sibling = siblings[0] if siblings else None
    season_key = sibling.parent_rating_key if sibling else state.new_rating_key()
    episode = FakeMovie(state.new_rating_key(), f"Episode {number}", 2024, now, 0, 0.0, media_type="episode")
    episode.grandparent_rating_key, episode.parent_rating_key = owner.rating_key, season_key
    episode.parent_index, episode.index, episode.file = season, number, file
    section.items[episode.rating_key] = episode
    owner.leaf_count += 1


def _edit_item(state: FakePlexState, rating_key: int, query, labels: list[str]) -> None:
    """A field edit on a library item (or a season, which the fake keeps no item for)."""
    edits = state.item_edits.setdefault(rating_key, {})
    edits.update({key: value for key, value in query.items() if key not in ("type", "id")})
    if item := state.item(rating_key):
        item.labels.extend(label for label in labels if label not in item.labels)
        removed = query.get(_LABEL_REMOVE_PARAM, "").casefold()
        item.labels = [label for label in item.labels if label.casefold() != removed]
        if "addedAt.value" in query:
            item.added_at = int(query["addedAt.value"])


def _leaf_xml(parent: Element, item: FakeMovie, view_count: int, view_offset: int, watched_at: int) -> Element:
    """One `<Video>` row of a LEAF read, shaped like the recorded fixtures.

    `viewCount` and `viewOffset` are OMITTED when zero, exactly as a real server omits them — the
    absent-vs-zero distinction is load-bearing: 72 films on a live account carried an offset and no
    `viewCount` at all, and reading that as "watched once" would mark every one of them finished.
    A part-watched row still carries `lastViewedAt`. A test that writes `leaf_state` by hand gives no
    watch time (`watched_at` 0) and the row carries no date: one that reads the date records it in
    `leaf_watched_at`.
    """
    element = SubElement(parent, "Video")
    element.set("ratingKey", str(item.rating_key))
    element.set("key", f"/library/metadata/{item.rating_key}")
    element.set("type", item.media_type)
    element.set("title", item.title)
    element.set("duration", "3600000")
    element.set("addedAt", str(item.added_at))
    if item.grandparent_rating_key is not None:
        element.set("grandparentRatingKey", str(item.grandparent_rating_key))
        element.set("grandparentKey", f"/library/metadata/{item.grandparent_rating_key}")
        element.set("parentIndex", str(item.parent_index))
        element.set("index", str(item.index))
    if view_count:
        element.set("viewCount", str(view_count))
    if view_offset:
        element.set("viewOffset", str(view_offset))
    if (view_count or view_offset) and watched_at:
        element.set("lastViewedAt", str(watched_at))
    if item.parent_rating_key is not None:
        element.set("parentRatingKey", str(item.parent_rating_key))
    _part_xml(element, item)
    return element


def _movie_xml(
    parent: Element, state: FakePlexState, movie: FakeMovie, *, watched_by: int | None = None, itself: bool = False
) -> Element:
    """One library item. Plex serves movies as <Video> and shows as <Directory>.

    When ``watched_by`` is set, the element also carries that account's per-user watched counts the way
    a real ``unwatched=0`` read does: ``viewCount``/``lastViewedAt`` for a movie, and
    ``viewedLeafCount``/``leafCount`` for a show (the share-token watched read reads exactly these).
    ``itself`` is a read by ratingKey rather than a listing, which gives every genre and country.
    """
    is_show = movie.media_type == "show"
    section = state.section_of(movie.rating_key)
    element = _el(
        parent,
        "Directory" if is_show else "Video",
        ratingKey=movie.rating_key,
        key=f"/library/metadata/{movie.rating_key}" + ("/children" if is_show else ""),
        type=movie.media_type,
        title=movie.title,
        year=movie.year,
        audienceRating=movie.audience_rating,
        **({"originallyAvailableAt": movie.originally_available_at} if movie.originally_available_at else {}),
        # Artwork, in the shape a real PMS serves it — a server-relative path whose trailing segment
        # is the artwork's own stamp (recorded: `pms_play_history.xml.txt`,
        # `pms_collections_listing.json`). The poster proxy reads exactly this and builds its ETag
        # from that stamp, so leaving it off would exercise only the "no artwork" branch.
        thumb=f"/library/metadata/{movie.rating_key}/thumb/{movie.added_at}",
        # The library that actually holds it — never inferred from the type, or a second movie
        # library's items would all claim to live in the first one.
        librarySectionID=section.key if section else state.section_id,
    )
    element.set("addedAt", str(movie.added_at))
    edits = state.item_edits.get(movie.rating_key, {})
    if edits.get("titleSort.locked") == "1":  # left out when it is the title's own (pms_clip_merged_item.xml.txt)
        element.set("titleSort", edits["titleSort.value"])
    if released := edits.get("originallyAvailableAt.value"):
        element.set("originallyAvailableAt", released)
    # A real PMS serves each item's Plex guid inline in a listing. Discover knows an item by the hex in it.
    if movie.media_type in ("movie", "show"):
        element.set("guid", movie.guid or f"plex://{movie.media_type}/{movie.rating_key:024x}")
    if movie.edition_title:
        element.set("editionTitle", movie.edition_title)
    if is_show and watched_by is None:
        # Every show listing carries its episode count inline; the per-user read sets its own below.
        # Season 0 counts too (pms_label_filter.json: 28 of 28 shows with specials).
        element.set("leafCount", str(movie.leaf_count))
    if watched_by is not None:
        # Omitted for a show in `undated_in_show_read`: see the field. The episode read is then the
        # only place its date exists, which is what the production date-repair path is built on.
        if not (is_show and movie.rating_key in state.undated_in_show_read):
            element.set("lastViewedAt", str(state.last_viewed_at(watched_by, movie.rating_key)))
        # Only for the account being read AS — the real PMS omits the attribute entirely for anyone
        # who hasn't rated it, which is what makes "never rated" distinguishable from a 0.
        rating = state.user_ratings.get((watched_by, movie.rating_key))
        if rating is not None:
            element.set("userRating", str(rating))
        if is_show:
            # A watched show defaults to fully watched (viewed == total) — the "finished the series"
            # case. `state.watch_episodes()` overrides it per account so the fake can also serve a
            # series IN PROGRESS, which is what `unwatched=0` mostly returns on a real server and the
            # only shape that tells `watched` and `finished` apart.
            viewed, played = state.show_counts(watched_by, movie)
            element.set("viewedLeafCount", str(viewed))
            element.set("leafCount", str(movie.leaf_count))
            if played:
                element.set("viewCount", str(max(1, state.leaf_view(watched_by, movie.rating_key)[0])))
        else:
            # viewCount = how many times this account has this title in history (>= 1, since it's watched).
            plays, offset = state.leaf_view(watched_by, movie.rating_key)
            element.set("viewCount", str(max(1, plays)))
            # A title can be watched AND part-way through a rewatch. Omitted when zero, as a real
            # server omits it — the absent-vs-zero distinction is load-bearing for partial plays.
            if offset:
                element.set("viewOffset", str(offset))
    if movie.content_rating:
        element.set("contentRating", movie.content_rating)
    for kind, tags in (("Genre", movie.genres), ("Country", movie.countries)):
        for tag in tags if itself else tags[:2]:
            _el(element, kind, tag=tag)
    if not movie.unmatched:
        _el(element, "Guid", id=f"tmdb://{movie.tmdb_id}")
    _part_xml(element, movie)
    return element


def _collection_xml(
    parent: Element, state: FakePlexState, collection: FakeCollection, *, labels: bool = True
) -> Element:
    directory = _el(
        parent,
        "Directory",
        ratingKey=collection.rating_key,
        # `/library/collections/<rk>/children`, exactly as PMS 1.43.3 returns it — recorded from a
        # real server 2026-08-10. plexapi strips the `/children` to build `key`, and every reload of
        # this object then goes to `/library/collections/<rk>`, which is why that route must exist.
        key=f"/library/collections/{collection.rating_key}/children",
        type="collection",
        # Unique per collection and in every real listing (pms_collections_listing.json).
        guid=f"collection://{collection.rating_key}",
        subtype=collection.subtype,
        title=collection.title,
        titleSort=collection.title_sort,
        # Always present in a real listing, empty or not (pms_collections_listing.json). Leaving it off
        # would make plexapi re-read the collection behind `collection.summary`.
        summary=collection.summary,
        smart="1" if collection.smart_ids is not None else "0",
        collectionMode=collection.mode,
        collectionSort=collection.sort,
        librarySectionID=collection.section_id,
    )
    if collection.smart_ids is not None:
        directory.set("content", collection.content)
        directory.set("childCount", str(len(state.smart_members(collection))))
        if collection.filter_by_user:  # a real listing leaves it off a row nobody set it on
            directory.set("collectionFilterBasedOnUser", str(collection.filter_by_user))
    # A real PMS returns NO <Label> children in the section LISTING — verified against 1.43.3.10861:
    # 103 collections, zero with labels. They appear only on a read of the collections themselves. Serving
    # them inline made every test prove label identity against a shape Plex does not produce, and hid
    # the fact that the whole feature depends on that second read.
    if labels:
        for i, tag in enumerate(collection.labels, start=1):
            _el(directory, "Label", id=i, tag=tag)
        # Lock state, like labels, is served only on the per-collection read (pms_collections_listing.json).
        for name, locked in (("summary", collection.summary_locked), ("titleSort", collection.title_sort_locked)):
            if locked:
                _el(directory, "Field", locked="1", name=name)
    # plexapi's editAdvanced (modeUpdate/sortUpdate) reads these to validate enum values.
    preferences = SubElement(directory, "Preferences")
    for setting_id, default, value, enums in (
        ("collectionMode", "-1", collection.mode, "-1:Library default|0:Hide collection|1:Hide items|2:Show items"),
        ("collectionSort", "0", collection.sort, "0:Release date|1:Alphabetical|2:Custom"),
        ("collectionFilterBasedOnUser", "0", collection.filter_by_user, "0:Admin|1:User"),
    ):
        _el(preferences, "Setting", id=setting_id, type="int", default=default, value=value, enumValues=enums)
    return directory


def _managed_hub_xml(parent: Element, section_id: int, collection: FakeCollection) -> Element:
    # Identifier matches what plexapi synthesizes (custom.collection.<sectionID>.<ratingKey>)
    # so ManagedHub.reload() can find this hub again after updateVisibility.
    return _el(
        parent,
        "Hub",
        identifier=f"custom.collection.{section_id}.{collection.rating_key}",
        title=collection.hub_title or collection.title,
        deletable="1",
        promotedToRecommended=int(collection.promoted_recommended),
        promotedToOwnHome=int(collection.promoted_own_home),
        promotedToSharedHome=int(collection.promoted_shared_home),
        homeVisibility="all" if collection.promoted_shared_home else "none",
        recommendationsVisibility="all" if collection.promoted_recommended else "none",
    )


#: Plex's OWN hubs, which `GET /hubs/sections/{id}/manage` returns alongside the collections —
#: recorded in `tests/fixtures/pms_managed_hubs.xml.txt`. The fake served collections only, and their
#: promotion flags are now load-bearing on both sides of the app: `can_anchor` refuses an anchor that
#: is promoted nowhere, and the anchor picker greys the same ones out. With no built-in in the fake,
#: no full-stack path ever saw one (testing rule: the fake must be no easier than the real server).
#:
#: One ON and one OFF, because the OFF case is the one that used to be silently unplaceable: a
#: built-in the owner switched off in Manage Recommendations reads with all three flags at 0.
_BUILTIN_HUBS = (
    ("movie.recentlyadded", "Recently Added", True),
    ("movie.genre", "By Genre", False),
)


def _builtin_hub_xml(parent: Element, identifier: str, title: str, promoted: bool) -> Element:
    """A built-in hub as a real PMS serves it: no `deletable`, and all three flags always present."""
    return _el(
        parent,
        "Hub",
        identifier=identifier,
        title=title,
        promotedToRecommended=int(promoted),
        promotedToOwnHome=0,
        promotedToSharedHome=0,
        homeVisibility="none",
        recommendationsVisibility="all" if promoted else "none",
    )


def _page(request: Request, total: int) -> tuple[int, int]:
    """Container paging: plexapi sends X-Plex-Container-Start/Size as headers OR query params."""
    query, headers = request.query_params, request.headers
    start = int(query.get("X-Plex-Container-Start") or headers.get("X-Plex-Container-Start") or 0)
    raw_size = query.get("X-Plex-Container-Size") or headers.get("X-Plex-Container-Size")
    size = int(raw_size) if raw_size is not None else total
    return start, size


def _meta_xml(state: FakePlexState, section_id: int, total: int) -> Element:
    """Filter metadata plexapi loads before validating any sort= argument."""
    root = _container(size=0, totalSize=total)
    meta = SubElement(root, "Meta")
    section = state.sections[section_id]
    kind = section.type
    item_type = _el(
        meta,
        "Type",
        key=f"/library/sections/{section_id}/all?type={1 if kind == 'movie' else 2}",
        type=kind,
        title=section.title,
    )
    for key, direction, title in (
        ("addedAt", "asc", "Date Added"),
        ("audienceRating", "desc", "Audience Rating"),
        ("titleSort", "asc", "Title"),
    ):
        _el(item_type, "Sort", key=key, defaultDirection=direction, title=title)
    collection_type = _el(
        meta, "Type", key=f"/library/sections/{section_id}/all?type=18", type="collection", title="Collections"
    )
    _el(collection_type, "Sort", key="titleSort", defaultDirection="asc", title="Title")
    return root


def _sorted_items(items: list[FakeMovie], sort: str | None) -> list[FakeMovie]:
    if not sort:
        return sorted(items, key=lambda m: m.rating_key)
    fieldname, _, direction = sort.split(",")[0].rsplit(".", 1)[-1].partition(":")  # 'movie.addedAt:asc' -> addedAt
    return sorted(items, key=_SORT_KEYS.get(fieldname, lambda m: m.rating_key), reverse=direction == "desc")


def _poster_title_lines(draw, title: str, font, max_width: int) -> list[str]:
    """Wrap a poster title to at most two lines, ellipsising the second — a title block has no third."""
    lines = [""]
    for word in title.split():
        trial = f"{lines[-1]} {word}".strip()
        if not lines[-1] or draw.textlength(trial, font=font) <= max_width:
            lines[-1] = trial
        elif len(lines) < 2:
            lines.append(word)
        else:
            lines[-1] = f"{lines[-1]}\u2026"
            break
    return lines


#: Where `scripts/fetch_demo_posters.py` puts real cover art. Gitignored and usually absent.
_DEMO_POSTERS = Path(__file__).resolve().parents[1] / "e2e" / "assets" / "posters"
#: Only a capture run draws on that art; every other run gets the drawn placeholder, so the
#: bytes a test sees never depend on what somebody happened to download.
_CAPTURING = bool(os.environ.get("SHOTS_DIR"))


@lru_cache(maxsize=256)
def _fake_poster(rating_key: int, title: str = "") -> bytes:
    """A poster-SHAPED, per-title-COLOURED image carrying its own title, not a stretched single pixel.

    The 1x1 placeholder below is right for asserting "artwork was served"; it is wrong for the
    screenshots the docs site ships, where every pick rendered as the same flat green rectangle and
    the pick list looked broken rather than illustrated. Since `.claude/rules/testing.md` says the
    fake must be no EASIER than the real server, and a real PMS returns a distinct 2:3 image per
    title with that title printed on it, this returns one too — at 400x600, because the docs site's
    hero renders a poster around 360 device pixels wide and a 200px source upscales to mush.

    Deterministic from the rating key and title, so a screenshot re-taken tomorrow is byte-identical
    and does not churn the repo. Falls back to the flat pixel if Pillow is missing, so the fake never
    becomes the reason a test cannot run.
    """
    # Real cover art, but ONLY while capturing the docs images — see `scripts/fetch_demo_posters.py`.
    #
    # Gated on SHOTS_DIR rather than on the file simply being there, which is how it was written
    # first and was wrong: whether a developer had ever run the fetch script then decided what these
    # bytes were, so `test_a_delivered_pick_serves_the_artwork_the_server_actually_holds` passed on
    # CI and failed on the machine that had. A fixture must not depend on untracked local state.
    if _CAPTURING and (real := _DEMO_POSTERS / f"{rating_key}.jpg").is_file():
        return real.read_bytes()

    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:  # pragma: no cover - Pillow ships in requirements.lock via the posters extra
        return _PNG_1X1

    width, height, band = 400, 600, 118
    hue = (rating_key * 47) % 360  # spread neighbouring keys far apart so a list looks varied
    image = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(image)
    for y in range(height):
        # Top-to-bottom darkening, which is what makes it read as artwork rather than a colour swatch.
        lightness = 62 - int(38 * y / height)
        draw.line([(0, y), (width, y)], fill=f"hsl({hue}, 45%, {lightness}%)")
    # A darker band where a real poster carries its title block.
    draw.rectangle([0, height - band, width, height], fill=f"hsl({hue}, 40%, 14%)")
    if title:
        # The same built-in face `poster_service` renders row posters with, so the fake needs no font
        # file on disk and CI, the Mac and the image all produce identical bytes.
        font = ImageFont.load_default(size=36)
        lines = _poster_title_lines(draw, title, font, width - 40)
        y = height - band + (band - len(lines) * 44) // 2
        for line in lines:
            draw.text(((width - draw.textlength(line, font=font)) / 2, y), line, font=font, fill=(238, 238, 242))
            y += 44
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _log_writes(app: FastAPI, state: FakePlexState, server: str) -> None:
    @app.middleware("http")
    async def log(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            state.writes.append((server, request.method, request.url.path, dict(request.query_params)))
        return await call_next(request)


def make_fake_plex(state: FakePlexState) -> FastAPI:
    """PMS surface (path prefix '') — enough for plexapi + the engine's raw /hubs calls."""
    app = FastAPI()
    _log_writes(app, state, "pms")

    def _collection(rating_key: int) -> FakeCollection:
        collection = state.collections.get(rating_key)
        if collection is None:
            raise HTTPException(status_code=404, detail=f"collection {rating_key} not found")
        return collection

    @app.get("/")
    @app.get("/identity")
    def root() -> Response:
        attrs = {"friendlyName": state.friendly_name, "machineIdentifier": state.machine_id}
        if state.plex_pass:
            attrs["myPlexSubscription"] = "1"
        return _xml(_container(size=0, version=state.version, **attrs))

    @app.get("/library")
    def library_root() -> Response:
        return _xml(_container(size=1, title1="Plex Library", identifier="com.plexapp.plugins.library"))

    @app.get("/library/sections")
    def sections(request: Request) -> Response:
        # A shared account's token lists only the libraries it is shared.
        user = state.user_for_token(request.headers.get("X-Plex-Token", ""))
        listed = [
            s
            for s in state.sections.values()
            if user is None or user.shared_sections is None or s.key in user.shared_sections
        ]
        root = _container(size=len(listed), allowSync="0", title1="Plex Library")
        for section in listed:
            listed_as = _el(
                root,
                "Directory",
                key=section.key,
                type=section.type,
                title=section.title,
                uuid=f"section-uuid-{section.key}",
                filters="1",
                agent=section.agent,
                refreshing="1" if section.scanning else "0",
            )
            if section.content_changed_at is not None:
                listed_as.set("contentChangedAt", str(section.content_changed_at))
            for number, location in enumerate(section.locations, 1):
                _el(listed_as, "Location", id=section.key * 100 + number, path=location)
        return _xml(root)

    @app.put("/library/sections/{section_id}")
    def edit_folders(section_id: int, request: Request) -> Response:
        # The whole list is replaced by what is sent. What was only in a folder left out is marked deleted, and comes
        # back or goes at the next scan (PMS 1.43.6).
        section = state.sections[section_id]
        if not section.refuses_folders:
            sent = [path for path in request.query_params.getlist("location") if path != section.drops_folder]
            before, section.locations, section.drops_folder = section.locations, sent, ""
            gone = tuple(f"{folder}/" for folder in set(before) - set(sent))
            files = {file for item in section.items.values() for file in (item.file, *item.more_files)}
            section.trashed |= {file for file in files if gone and file.startswith(gone)}
            if state.scans_by_itself:
                _scan(state, section)
        return Response(status_code=200)

    @app.get("/services/browse/{encoded:path}")
    def browse(encoded: str) -> Response:
        # Hidden folders are not listed, a missing folder answers none, and a hidden folder's own content is listed
        # (pms_browse_*.xml.txt).
        folder = base64.b64decode(encoded).decode()
        disk = state.disk_of(folder)
        root = _container()
        for path in sorted(disk.iterdir()) if disk and disk.is_dir() else []:
            if path.is_dir() and not path.name.startswith("."):
                _el(root, "Path", key=path.name, title=path.name, path=f"{folder.rstrip('/')}/{path.name}")
        root.set("size", str(len(root)))
        return _xml(root)

    @app.get("/:/prefs")
    def prefs() -> Response:
        root = _container(size=1)
        _el(root, "Setting", id="autoEmptyTrash", type="bool", value="1" if state.empties_trash else "0")
        return _xml(root)

    @app.put("/library/metadata/{rating_key}/refresh")
    def refresh_item(rating_key: int) -> Response:
        edits = state.item_edits.get(rating_key, {})
        if edits.get("originallyAvailableAt.locked") == "0":  # an unlocked field keeps its value until a refresh
            edits.pop("originallyAvailableAt.value", None)
        return Response(status_code=200)

    @app.get("/library/sections/{section_id}/all")
    @app.get("/library/sections/{section_id}/collections")
    def section_all(section_id: int, request: Request) -> Response:
        if section_id not in state.sections:
            return Response(status_code=404)  # a library deleted in Plex, seen on PMS 1.43.6
        query = request.query_params
        items = state.items_in(section_id)
        if (query.get("sort") or "").startswith("addedAt"):
            for item in items.values():
                if item.unmatched and item.listed:
                    item.unmatched -= 1
                item.listed = True
        if query.get("includeMeta") == "1":
            return _xml(_meta_xml(state, section_id, len(items)))
        if query.get("type") == "18" or request.url.path.endswith("/collections"):
            # Answered AS the requesting account: its share filter hides collections from this listing too.
            user = state.user_for_token(request.headers.get("X-Plex-Token", ""))
            owned = [c for c in state.collections.values() if c.section_id == section_id and state.sees(user, c)]
            root = _container(size=len(owned), totalSize=len(owned), librarySectionID=section_id)
            for collection in owned:
                _collection_xml(root, state, collection, labels=False)
            return _xml(root)
        # LEAF reads — the watching-account transfer's four reads. `type=4` is episodes; `viewOffset>`
        # is the only way a PARTIAL play is visible at all, and both filters ARE honoured server-side
        # (unlike `lastViewedAt>=`, which this PMS silently drops — see the note further down).
        if query.get("type") == "4" or query.get("viewOffset>") is not None:
            account_id = state.watched_account_id(request.headers.get("X-Plex-Token", ""))
            want_episodes = query.get("type") == "4"
            listing = []
            for item in _sorted_items(list(items.values()), query.get("sort")):
                if want_episodes and item.media_type != "episode":
                    continue
                if not want_episodes and item.media_type != "movie":
                    continue
                count, offset = state.leaf_view(account_id or 0, item.rating_key)
                if query.get("viewOffset>") is not None and offset <= int(query["viewOffset>"]):
                    continue
                if query.get("unwatched") == "0" and count <= 0:
                    continue
                listing.append((item, count, offset))
            start, size = _page(request, len(listing))
            root = _container(
                size=len(listing[start : start + size]), totalSize=len(listing), librarySectionID=section_id
            )
            for item, count, offset in listing[start : start + size]:
                _leaf_xml(root, item, count, offset, state.last_viewed_at(account_id or 0, item.rating_key))
            return _xml(root)
        # The share-token watched read (ShareTokenWatchSource): `unwatched=0` filters to what the
        # REQUESTING account has watched, served AS them with their own per-user viewCount/leaf counts.
        # The token is in the X-Plex-Token header (includeToken=False keeps the owner's out of the URL).
        if query.get("unwatched") == "0" or query.get("viewedLeafCount!") is not None:
            account_id = state.watched_account_id(request.headers.get("X-Plex-Token", ""))
            watched = state.watched_now(account_id) if account_id is not None else set()
            # The two queries DISAGREE, exactly as they do on a real server (issue #108).
            # `unwatched=0` filters on the show's own watch-state row, which marking a series or a
            # season never establishes — so a finished series is missing from it while its episode
            # counts are correct. `viewedLeafCount!=0` filters on the counts and returns it.
            #
            # Modelled because otherwise both answer from the same set, they can never disagree, and
            # the whole reason the read changed is unrepresentable here — the rule that a fake must
            # be no easier than the real server.
            #
            # `push=1&viewedLeafCount!=0&or=1&unwatched=0&pop=1` asks for EITHER (issue #173): a show
            # whose watched episodes were deleted passes only `unwatched=0`. Ungrouped, the fake ANDs
            # the filters; the real server answers that with garbage, never the union.
            by_counts = query.get("viewedLeafCount!") is not None
            by_show_row = query.get("unwatched") == "0"
            either = by_counts and by_show_row and all(query.get(k) == "1" for k in ("push", "or", "pop"))

            wanted = {"1": "movie", "2": "show"}.get(query.get("type") or "")

            def in_read(item: FakeMovie) -> bool:
                if wanted and item.media_type != wanted:
                    return False
                if item.media_type != "show":
                    return True  # a film is in `watched` exactly when `unwatched=0` would return it
                viewed, played = state.show_counts(account_id, item)
                if either:
                    return viewed > 0 or played
                return (viewed > 0 or not by_counts) and (played or not by_show_row)

            listing = [
                item
                for item in _sorted_items(list(items.values()), None)
                if item.rating_key in watched and in_read(item)
            ]
            # The INCREMENTAL read asks for `sort=lastViewedAt:desc` and stops client-side at the
            # first title older than its cutoff. It deliberately does NOT send a `lastViewedAt>=`
            # filter: real PMS 1.43.3 silently ignores that (live-probed 2026-07-30), and a fake that
            # honoured a filter the real server drops would make the e2e suite prove the opposite of
            # the truth. So honour the SORT — which the real server does — and nothing else.
            if query.get("sort") == "lastViewedAt:desc" and account_id is not None:
                listing = sorted(listing, key=lambda i: state.last_viewed_at(account_id, i.rating_key), reverse=True)
            start, size = _page(request, len(listing))
            page = listing[start : start + size]
            root = _container(size=len(page), totalSize=len(listing), librarySectionID=section_id)
            for item in page:
                _movie_xml(root, state, item, watched_by=account_id)
            return _xml(root)
        listing = _sorted_items(list(items.values()), query.get("sort"))
        # `type=1`/`type=2` lists films or shows, never the episodes a show library also holds.
        if (kind := {"1": "movie", "2": "show"}.get(query.get("type") or "")) is not None:
            listing = [item for item in listing if item.media_type == kind]
        # `id=a,b,c` narrows the listing to those ratingKeys, after `type`: an id that is unknown, or of the
        # other type, is simply absent (PMS 1.43.6, `PlexClient.library_items`).
        if (ids := query.get("id")) is not None:
            asked = set(ids.split(","))
            listing = [item for item in listing if str(item.rating_key) in asked]
        # The season editor's film search (#137). A real PMS reads `title=` as a case-insensitive
        # SUBSTRING match and counts every match in totalSize before the container headers cut the page
        # (tests/fixtures/pms_section_title_search.xml.txt: "free" -> totalSize 21, size 5).
        if (title := query.get("title")) is not None:
            listing = [item for item in listing if title.casefold() in item.title.casefold()]
        # Item labels, by tag NAME and case-insensitively, `=` and `!=` — as a real PMS answers them
        # (tests/fixtures/pms_label_filter.json: the two partition a library exactly).
        if not state.ignores_label_filter:
            if (want := query.get("label")) is not None:
                listing = [i for i in listing if want.casefold() in {lb.casefold() for lb in i.labels}]
            if (avoid := query.get("label!")) is not None:
                listing = [i for i in listing if avoid.casefold() not in {lb.casefold() for lb in i.labels}]
        if query.get("limit") is not None:
            listing = listing[: int(query["limit"])]
        start, size = _page(request, len(listing))
        page = listing[start : start + size]
        root = _container(size=len(page), totalSize=len(listing), librarySectionID=section_id)
        for item in page:
            _movie_xml(root, state, item)
        return _xml(root)

    @app.get("/library/sections/{section_id}/refresh")
    def scan_library(section_id: int, request: Request) -> Response:
        section, folder = state.sections[section_id], request.query_params.get("path", "")
        state.scans.append((section_id, folder))
        # A scan of one folder does nothing in a library that holds no titles at all.
        if not folder or section.items:
            _scan(state, section, folder)
        return Response(status_code=200)

    @app.get("/:/scrobble")
    def scrobble(request: Request) -> Response:
        """Mark one key played AS the requesting account.

        No history row is written, deliberately: probed against a real server, 31 scrobbles left
        `/status/sessions/history/all` empty. The whole transfer design turns on that, so a fake that
        recorded them here would let a regression through unnoticed.

        404 for a key this account cannot see — the shape `scrobble_as` treats as skip, not failure.
        """
        account_id = state.watched_account_id(request.headers.get("X-Plex-Token", ""))
        key = int(request.query_params.get("key") or 0)
        if account_id is None or not state.scrobble(account_id, key):
            raise HTTPException(status_code=404, detail="not found")
        return _xml(_container(size=0))

    @app.get("/:/unscrobble")
    def unscrobble(request: Request) -> Response:
        account_id = state.watched_account_id(request.headers.get("X-Plex-Token", ""))
        key = int(request.query_params.get("key") or 0)
        if account_id is None or not state.unscrobble(account_id, key):
            raise HTTPException(status_code=404, detail="not found")
        return _xml(_container(size=0))

    @app.get("/:/progress")
    def progress(request: Request) -> Response:
        """Set a playback position — the only way a PARTIAL watch is written.

        It does NOT clear one: `time=0` is ignored here exactly as the server ignores it (see
        `set_progress`). Only `/:/unscrobble` clears an offset. The claim that this endpoint could
        clear one is the assumption that left 293 items part-watched after a live undo, so it does not
        get to live in the file whose job is to encode what the server really does.
        """
        account_id = state.watched_account_id(request.headers.get("X-Plex-Token", ""))
        key = int(request.query_params.get("key") or 0)
        offset = int(request.query_params.get("time") or 0)
        if account_id is None or not state.set_progress(account_id, key, offset):
            raise HTTPException(status_code=404, detail="not found")
        return _xml(_container(size=0))

    @app.put("/library/sections/{section_id}/all")
    def section_edit(section_id: int, request: Request) -> Response:
        """plexapi's tag/field edit endpoint (addLabel, editTitle, edit): type=18&id=...&label[0].tag.tag=..."""
        query = request.query_params
        labels = [value for key, value in query.multi_items() if _LABEL_PARAM.match(key)]
        removed = {value.casefold() for key, value in query.multi_items() if key == _LABEL_REMOVE_PARAM}
        for raw_id in (query.get("id") or "").split(","):
            collection = state.collections.get(int(raw_id)) if raw_id.isdigit() else None
            if collection is None:
                if raw_id.isdigit():
                    _edit_item(state, int(raw_id), query, labels)
                continue
            if query.get("title.value"):
                # A title is a server-wide tag row: the rename is refused while any OTHER row carries the
                # name, live in any library or orphaned by a delete (pms_collection_title_tags.json).
                wanted, own = tag_name(query["title.value"]), collection_tag(collection)
                taken = wanted in state.orphaned_titles or any(
                    collection_tag(other) == wanted for other in state.collections.values()
                )
                if wanted != own and taken:
                    return Response(RENAME_CONFLICT_BODY, status_code=409, media_type="text/html")
            # A label write ADDS and `label[].tag.tag-` removes only what it names
            # (pms_collection_label_batch_edit.json).
            for value in labels:
                if value.casefold() not in {label.casefold() for label in collection.labels}:
                    collection.labels.append(state.store_label(value))
            collection.labels = [label for label in collection.labels if label.casefold() not in removed]
            if "summary.value" in query:
                collection.summary = query["summary.value"]
                collection.summary_locked = query.get("summary.locked") == "1"
            # titleSort BEFORE title: a PUT that unlocks the sort title and sends a title gets the
            # title's derived sort title, exactly as a real PMS does (pms_collection_field_edits.json).
            if "titleSort.value" in query:
                # A blank value is not stored blank: Plex rebuilds it from the FULL title, emoji kept.
                collection.title_sort = query["titleSort.value"] or collection.title
                collection.title_sort_locked = query.get("titleSort.locked") == "1"
            if query.get("title.value"):
                # Renamed IN PLACE: every collection on the row moves with it, a twin's title does not.
                own, wanted = collection_tag(collection), tag_name(query["title.value"])
                for other in state.collections.values():
                    if collection_tag(other) == own:
                        other.tag = wanted
                collection.title = query["title.value"]
                if not collection.title_sort_locked:
                    collection.title_sort = plex_sort_title(collection.title)
        return Response(status_code=200)

    def _parse_smart_uri(uri: str) -> tuple[list[int], str]:
        """The id list and sort out of `server://<id>/com.plexapp.plugins.library/library/sections/1/all?...`."""
        rule = parse_qs(urlsplit(uri).query)
        ids = [int(k) for k in (rule.get("id") or [""])[0].split(",") if k.isdigit()]
        return ids, (rule.get("sort") or [""])[0]

    @app.post("/library/collections")
    def create_collection(request: Request) -> Response:
        query = request.query_params
        if query.get("smart") == "1":
            ids, sort = _parse_smart_uri(query["uri"])
            smart = FakeCollection(
                rating_key=state.new_rating_key(),
                title=query.get("title", ""),
                section_id=int(query.get("sectionId") or state.section_id),
                subtype="show" if query.get("type") == "2" else "movie",
                smart_ids=ids,
                smart_sort=sort,
                content=query["uri"],
            )
            state.orphaned_titles.discard(collection_tag(smart))
            state.collections[smart.rating_key] = smart
            root = _container(size=1)
            _collection_xml(root, state, smart)
            return _xml(root)
        item_keys = [int(k) for k in query["uri"].rsplit("/library/metadata/", 1)[-1].split(",")]
        kept = [k for k in item_keys if state.item(k)]
        types = {state.item(k).media_type for k in kept}
        collection = FakeCollection(
            rating_key=state.new_rating_key(),
            title=query.get("title", ""),
            section_id=int(query.get("sectionId") or state.section_id),
            # The PMS happily puts a collection of shows in a movie library — it only objects to
            # MIXING types in one collection (plexapi rejects that client-side). Refusing the
            # wrong-library case here would hide the very bug this fake exists to catch.
            item_keys=kept,
            # Subtype comes from the items, NOT from the library — that is how a movie library
            # ends up holding a show-subtype collection that no share filter can touch.
            subtype=types.pop() if len(types) == 1 else "movie",
        )
        # A create is never refused on its name: it takes over the tag row that name already has.
        state.orphaned_titles.discard(collection_tag(collection))
        state.collections[collection.rating_key] = collection
        root = _container(size=1)
        _collection_xml(root, state, collection)
        return _xml(root)

    @app.get("/library/collections/{rating_key}")
    def collection_detail(rating_key: int) -> Response:
        """The per-collection read plexapi falls back to whenever it wants a field the section
        listing does not carry — labels being the one Shortlist's whole identity model rests on.

        Real PMS 1.43.3 serves labels ONLY here, never in the listing, so this route is the only
        reason `collection.labels` is ever non-empty in production. Without it the tests exercised
        an easier server than the real one.
        """
        collection = _collection(rating_key)
        root = _container(size=1, librarySectionID=collection.section_id)
        _collection_xml(root, state, collection, labels=True)
        return _xml(root)

    @app.get("/library/collections/{rating_key}/children")
    def collection_children(rating_key: int, request: Request) -> Response:
        # NOT filtered by the caller's share filter — recorded: a real PMS served every member of a row
        # the account could not see on this path (`pms_share_filter_allow_lists.json`).
        collection = _collection(rating_key)
        # Shared with any same-titled collection in this library.
        members = state.members_for(collection, request.headers.get("X-Plex-Token", ""))
        # Shaped as recorded (tests/fixtures/pms_collection_children.xml.txt): the container carries ONLY
        # `size`, and each member names its own library and carries its `tmdb://` guid inline.
        root = _container(size=len(members))
        for key in members:
            if (item := state.item(key)) is not None:
                element = _movie_xml(root, state, item)
                if (section := state.section_of(item.rating_key)) is not None:
                    element.set("librarySectionKey", f"/library/sections/{section.key}")
                    element.set("librarySectionTitle", section.title)
        return _xml(root)

    @app.get("/library/metadata/{rating_key}/allLeaves")
    def episodes_of_a_show(rating_key: int) -> Response:
        if state.item(rating_key) is None:
            raise HTTPException(status_code=404)
        episodes = state.episodes_of(rating_key)
        root = _container(size=len(episodes))
        for episode in episodes:
            _leaf_xml(root, episode, 0, 0, 0)
        return _xml(root)

    @app.get("/library/metadata/{rating_key}/children")
    def metadata_children(rating_key: int, request: Request) -> Response:
        show = state.item(rating_key)
        if show is not None and show.media_type == "show":
            # A show's seasons, from its episodes, beside the "All episodes" entry a real PMS lists first
            # with no `index` (tests/fixtures/pms_label_filter.json, `show_children`).
            seasons = Counter(e.parent_index for e in state.episodes_of(rating_key))
            root = _container(size=len(seasons) + 1)
            _el(root, "Directory", key=f"/library/metadata/{rating_key}/allLeaves", title="All episodes")
            for index, count in sorted(seasons.items()):
                _el(root, "Directory", type="season", index=index, leafCount=count, parentRatingKey=rating_key)
            return _xml(root)
        # Filtered, like a real PMS: 404 for a row the account cannot see, else only the items it can.
        user = state.user_for_token(request.headers.get("X-Plex-Token", ""))
        collection = _collection(rating_key)
        if not state.sees(user, collection):
            raise HTTPException(status_code=404, detail=f"no collection {rating_key}")
        members = [
            item
            for key in state.members_for(collection, request.headers.get("X-Plex-Token", ""))
            if (item := state.item(key)) is not None and state.admits_item(user, item)
        ]
        root = _container(size=len(members), totalSize=len(members))
        for item in members:
            _movie_xml(root, state, item)
        return _xml(root)

    @app.put("/library/collections/{rating_key}/items")
    @app.put("/library/metadata/{rating_key}/items")
    def collection_add_items(rating_key: int, request: Request) -> Response:
        collection = _collection(rating_key)
        if collection.smart_ids is not None:
            # Replaces the rule in place and keeps the ratingKey (pms_smart_id_list_row.json).
            collection.smart_ids, collection.smart_sort = _parse_smart_uri(request.query_params["uri"])
            collection.content = request.query_params["uri"]
            collection.smart_rule_writes += 1
            return Response(status_code=200)
        for raw in request.query_params["uri"].rsplit("/library/metadata/", 1)[-1].split(","):
            key = int(raw)
            if state.item(key) and key not in collection.item_keys:
                collection.item_keys.append(key)
        return Response(status_code=200)

    @app.delete("/library/collections/{rating_key}/items/{item_key}")
    @app.delete("/library/metadata/{rating_key}/items/{item_key}")
    def collection_remove_item(rating_key: int, item_key: int) -> Response:
        collection = _collection(rating_key)
        # In place, as one list operation: removals for a collection arrive in parallel, and a
        # read-then-reassign here would let one request overwrite another's removal.
        with contextlib.suppress(ValueError):
            collection.item_keys.remove(item_key)
        return Response(status_code=200)

    @app.put("/library/collections/{rating_key}/items/{item_key}/move")
    @app.put("/library/metadata/{rating_key}/items/{item_key}/move")
    def collection_move_item(rating_key: int, item_key: int, request: Request) -> Response:
        collection = _collection(rating_key)
        after = request.query_params.get("after")
        collection.item_keys.remove(item_key)
        position = collection.item_keys.index(int(after)) + 1 if after else 0
        collection.item_keys.insert(position, item_key)
        return Response(status_code=200)

    @app.put("/library/collections/{rating_key}/prefs")
    @app.put("/library/metadata/{rating_key}/prefs")
    def collection_prefs(rating_key: int, request: Request) -> Response:
        collection = _collection(rating_key)
        if request.query_params.get("collectionFilterBasedOnUser") is not None and state.refuses_filter_by_user:
            return Response(status_code=500)
        if request.query_params.get("collectionMode") is not None:
            collection.mode = int(request.query_params["collectionMode"])
        if request.query_params.get("collectionSort") is not None:
            collection.sort = int(request.query_params["collectionSort"])
        if request.query_params.get("collectionFilterBasedOnUser") is not None:
            collection.filter_by_user = int(request.query_params["collectionFilterBasedOnUser"])
            collection.filter_by_user_writes += 1
        return Response(status_code=200)

    @app.delete("/library/collections/{rating_key}")
    @app.delete("/library/metadata/{rating_key}")
    def delete_collection(rating_key: int) -> Response:
        collection = _collection(rating_key)
        # A collection is a TAG keyed by title. We have verified on a real PMS that same-titled
        # collections in one library SHARE their membership; we have NOT verified what deleting one
        # does to the others. So the fake assumes the worse of the two possibilities — the tag goes,
        # and every same-titled sibling empties — because code that is correct under that is correct
        # either way, and code that is only correct under the kinder assumption would fail live.
        for other in state.collections.values():
            if (
                other is not collection
                and other.section_id == collection.section_id
                and other.title == collection.title
            ):
                other.item_keys = [k for k in other.item_keys if k not in collection.item_keys]
        del state.collections[rating_key]
        # The tag row outlives its last collection: the name stays taken for renames, not for creates.
        tag = collection_tag(collection)
        if not any(collection_tag(other) == tag for other in state.collections.values()):
            state.orphaned_titles.add(tag)
        return Response(status_code=200)

    @app.get("/library/metadata/{rating_keys}")
    def metadata(rating_keys: str, request: Request) -> Response:
        # Read AS a shared account, the batch leaves out what its share filter hides, and 404s when that
        # is everything — the same shape as a batch of deleted keys (`pms_share_filter_allow_lists.json`).
        user = state.user_for_token(request.headers.get("X-Plex-Token", ""))
        root = _container()
        found = 0
        for raw in rating_keys.split(","):
            key = int(raw)
            if (item := state.item(key)) is not None:
                if not state.admits_item(user, item):
                    continue
                element = _movie_xml(root, state, item, itself=True)
                account = state.watched_account_id(request.headers.get("X-Plex-Token", ""))
                if account is not None and (plays := state.leaf_view(account, key)[0]):
                    element.set("viewCount", str(plays))  # as the account asking, and left out at zero
                    element.set("lastViewedAt", str(state.last_viewed_at(account, key)))
                for image, value, kind in item.ratings:
                    _el(element, "Rating", image=image, value=value, type=kind)
                found += 1
            elif key in state.collections:
                if not state.sees(user, state.collections[key]):
                    continue
                _collection_xml(root, state, state.collections[key])
                found += 1
        if not found:
            raise HTTPException(status_code=404, detail=f"no items for {rating_keys}")
        root.set("size", str(found))
        # The first row's library, whatever the others are in (`pms_collections_batch.json`).
        root.set("librarySectionID", root[0].get("librarySectionID") or str(state.section_id))
        if "json" in request.headers.get("Accept", ""):
            # A real PMS answers in JSON when asked (recorded: `pms_metadata_batch_partial.json`).
            metadata = []
            for child in root:
                entry: dict = dict(child.attrib)
                if rated := [dict(r.attrib, value=float(r.get("value"))) for r in child.findall("Rating")]:
                    entry["Rating"] = rated
                for kind in ("Genre", "Country"):
                    if tags := [dict(tag.attrib) for tag in child.findall(kind)]:
                        entry[kind] = tags
                metadata.append(entry)
            return JSONResponse({"MediaContainer": {"size": found, "Metadata": metadata}})
        return _xml(root)

    @app.get("/library/metadata/{rating_key}/thumb/{stamp}")
    def item_thumb(rating_key: int, stamp: str) -> Response:
        """One item's artwork bytes.

        Served ONLY behind the metadata read, exactly as a real PMS does: the caller has to learn the
        path (stamp included) from `/library/metadata/{key}` first. Guessing it — or asking for an
        item that is gone — is a 404, so the proxy's "missing item" branch is a real branch here and
        not something only the mocks can reach.
        """
        item = state.item(rating_key)
        if item is None or stamp != str(item.added_at):
            raise HTTPException(status_code=404, detail=f"no artwork at {rating_key}/thumb/{stamp}")
        # Sniffed, not assumed: a real PMS serves whatever the artwork happens to be, and while
        # capturing this is a JPEG off TMDB rather than the drawn PNG.
        art = _fake_poster(rating_key, item.title)
        return Response(art, media_type="image/jpeg" if art[:2] == b"\xff\xd8" else "image/png")

    def _shelf(section_id: int) -> list[str]:
        """This section's managed-hub order, as one list of identifiers.

        Self-maintaining: it starts as Plex's own hubs, and every collection the section has that is
        not in it yet is APPENDED — which is exactly what a real PMS does with a newly created
        collection, and the reason an unplaced row sinks out of sight. Collections that have gone are
        dropped. Returned by reference so `move_hub` reorders the state.
        """
        order = state.hub_order.setdefault(section_id, [identifier for identifier, _t, _p in _BUILTIN_HUBS])
        live = [
            f"custom.collection.{section_id}.{c.rating_key}"
            for c in state.collections.values()
            if c.section_id == section_id
        ]
        order[:] = [i for i in order if not i.startswith("custom.collection.") or i in live]
        order.extend(i for i in live if i not in order)
        return order

    @app.get("/hubs/sections/{section_id}/manage")
    def manage_hubs(section_id: int, request: Request) -> Response:
        wanted = request.query_params.get("metadataItemId")
        root = _container()
        builtins = dict((identifier, (title, promoted)) for identifier, title, promoted in _BUILTIN_HUBS)
        for identifier in _shelf(section_id):
            if identifier in builtins:
                # A single-hub lookup asks about one COLLECTION, so Plex's own hubs are not in it.
                if wanted is None:
                    title, promoted = builtins[identifier]
                    if identifier.endswith(".recentlyadded"):
                        section = state.sections.get(section_id)
                        promoted = promoted and (section is None or section.recently_added)
                    _builtin_hub_xml(root, identifier, title, promoted)
                continue
            collection = state.collections.get(int(identifier.rsplit(".", 1)[-1]))
            if collection is None:
                continue
            if wanted is not None and collection.rating_key != int(wanted):
                continue
            _managed_hub_xml(root, section_id, collection)
        root.set("size", str(len(root)))
        return _xml(root)

    def _apply_hub_flags(collection: FakeCollection, query) -> None:
        if collection.hub_title is None:
            collection.hub_title = collection.title
        collection.promoted_recommended = query.get("promotedToRecommended") == "1"
        collection.promoted_own_home = query.get("promotedToOwnHome") == "1"
        collection.promoted_shared_home = query.get("promotedToSharedHome") == "1"

    @app.post("/hubs/sections/{section_id}/manage")
    def promote_hub(section_id: int, request: Request) -> Response:
        collection = _collection(int(request.query_params["metadataItemId"]))
        _apply_hub_flags(collection, request.query_params)
        return Response(status_code=200)

    @app.put("/hubs/sections/{section_id}/manage/{identifier}/move")
    def move_hub(section_id: int, identifier: str, request: Request) -> Response:
        # after=None (no query) -> pinned to the top of the Managed Recommendations shelf.
        after = request.query_params.get("after")
        # Really reorder the shelf `manage_hubs` serves: `place_rows` re-reads it after moving and retries
        # a move that did not take, as a real PMS was once caught not taking one (2026-08-12).
        order = _shelf(section_id)
        if identifier not in order:
            return Response(status_code=404)
        order.remove(identifier)
        if after is None:
            order.insert(0, identifier)
        elif after in order:
            order.insert(order.index(after) + 1, identifier)
        else:
            order.append(identifier)
        return Response(status_code=200)

    @app.put("/hubs/sections/{section_id}/manage/{identifier}")
    def update_hub(section_id: int, identifier: str, request: Request) -> Response:
        collection = _collection(int(identifier.rsplit(".", 1)[-1]))
        _apply_hub_flags(collection, request.query_params)
        return Response(status_code=200)

    @app.get("/hubs")
    def hubs(request: Request) -> JSONResponse:
        token = request.headers.get("X-Plex-Token", "")
        user = state.user_for_token(token)
        if user is None and token != state.owner_token:
            return JSONResponse({"errors": [{"code": 1001, "message": "Unauthorized"}]}, status_code=401)
        hub_list: list[dict] = [
            {"key": "/hubs/home/continueWatching", "title": "Continue Watching", "type": "mixed", "promoted": True}
        ]
        for collection in state.collections.values():
            # Plex splits Home by OWNER vs everyone-else, NOT by Plex-Home membership:
            # `promotedToOwnHome` "applies to the server owner", `promotedToSharedHome` "applies to
            # all shared users, including managed users" —
            # https://support.plex.tv/articles/manage-recommendations/. `user is None` is the owner.
            promoted = collection.promoted_own_home if user is None else collection.promoted_shared_home
            if not promoted:
                continue
            if not state.sees(user, collection):
                continue
            children_key = f"/library/collections/{collection.rating_key}/children"
            hub_list.append(
                {
                    "key": children_key,
                    "hubKey": children_key,
                    "title": collection.title,
                    "type": collection.subtype,
                    "hubIdentifier": f"custom.collection.{collection.rating_key}",
                    "promoted": True,
                }
            )
        return JSONResponse({"MediaContainer": {"size": len(hub_list), "Hub": hub_list}})

    @app.get("/accounts")
    def accounts() -> Response:
        """PMS's own account table. The owner is a LOCAL account here (not their plex.tv id), which
        is why the owner's history has to be looked up by the id PMS files it under."""
        root = _container(size=len(state.users) + 2)
        _el(root, "Account", id=0, key="/accounts/0", name="", defaultAudioLanguage="", autoSelectAudio="1")
        _el(
            root,
            "Account",
            id=state.owner_pms_account_id,
            key=f"/accounts/{state.owner_pms_account_id}",
            name=state.owner_username,
            defaultAudioLanguage="en",
            autoSelectAudio="1",
        )
        for user in state.users.values():
            _el(root, "Account", id=user.id, key=f"/accounts/{user.id}", name=user.username, autoSelectAudio="1")
        return _xml(root)

    def _play_attrs(entry: FakeHistoryEntry, item: FakeMovie) -> dict:
        """One play-log row, shaped like `pms_play_history.xml.txt`.

        TV plays are logged as EPISODE rows that name their show by path (`grandparentKey`) and carry no
        `grandparentRatingKey`. A history entry holding a show's key means "played an episode of it".
        """
        section = state.section_of(item.rating_key)
        assert section is not None
        attrs = {
            "historyKey": f"/status/sessions/history/{entry.history_id}",
            "key": f"/library/metadata/{item.rating_key}",
            "ratingKey": item.rating_key,
            "librarySectionID": section.key,
            "title": item.title,
            "type": item.media_type,
            "originallyAvailableAt": item.originally_available_at,
            "viewedAt": entry.viewed_at,
            "accountID": entry.account_id,
        }
        if item.media_type == "movie":
            return attrs
        if item.media_type == "show":
            show_key, show_title, season, number = item.rating_key, item.title, 1, 1
            episode_key = 90_000 + show_key
            attrs |= {"key": f"/library/metadata/{episode_key}", "ratingKey": episode_key, "title": "Episode 1"}
        else:
            show = state.item(item.grandparent_rating_key)
            assert show is not None
            show_key, show_title, season, number = show.rating_key, show.title, item.parent_index, item.index
        return attrs | {
            "type": "episode",
            "parentKey": f"/library/metadata/{80_000 + show_key}",
            "grandparentKey": f"/library/metadata/{show_key}",
            "grandparentTitle": show_title,
            "parentIndex": season,
            "index": number,
        }

    @app.get("/status/sessions/history/all")
    def history(request: Request) -> Response:
        state.log_plays()
        account_id = request.query_params.get("accountID")
        since = int(request.query_params.get("viewedAt>") or 0)
        rows = [
            h for h in state.history if (account_id is None or h.account_id == int(account_id)) and h.viewed_at >= since
        ]
        if of := request.query_params.get("metadataItemID"):
            # One film's plays, or those of a show's episodes (`pms_trailer_clip_plays.json`).
            wanted = {int(of)} | {episode.rating_key for episode in state.episodes_of(int(of))}
            rows = [h for h in rows if h.rating_key in wanted]
        rows.sort(key=lambda h: h.viewed_at, reverse=True)
        start, size = _page(request, len(rows))
        page = rows[start : start + size]
        root = _container(size=len(page), totalSize=len(rows))
        for entry in page:
            if (item := state.item(entry.rating_key)) is not None:
                _el(root, "Video", **_play_attrs(entry, item))
        return _xml(root)

    return app


def redirect_plextv(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """Send every call Shortlist makes to plex.tv to ``url``: the app and the engine read the one constant."""
    monkeypatch.setattr("shortlist.engine.clients.plextv.PLEXTV", url)
    # The Watchlist hosts (`_watchlist_routes`). A test must never reach the real ones.
    monkeypatch.setattr("shortlist.engine.clients.plextv.DISCOVER", url)
    monkeypatch.setattr("shortlist.engine.clients.plex_watchlist.DISCOVER", url)
    monkeypatch.setattr("shortlist.engine.clients.plex_watchlist.COMMUNITY", f"{url}/api")
    monkeypatch.setattr("shortlist.engine.clients.plex_watchlist_feed.DISCOVER", url)


def _watchlist_routes(app: FastAPI, state: FakePlexState) -> None:
    """Discover, community.plex.tv and the Watchlist feeds, as far as Shortlist reads them.

    Shapes: `plextv_watchlist_feed.json`, `plex_community_*.json` and `plex_discover_watchlist*.json`.
    """

    def owner_only(request: Request) -> None:
        if request.headers.get("X-Plex-Token") != state.owner_token:
            raise HTTPException(status_code=401, detail="bad token")

    def page(items: list, start: int, size: int) -> tuple[list, bool]:
        return items[start : start + size], start + size < len(items)

    @app.post("/api")
    async def community(request: Request) -> JSONResponse:
        owner_only(request)
        body = await request.json()
        if "allFriendsV2" in body["query"]:
            rows = [{"user": {"id": community_id, "idRaw": account}} for account, community_id in state.friends.items()]
            return JSONResponse({"data": {"allFriendsV2": rows}})
        asked = body["variables"]
        account = next((a for a, c in state.friends.items() if c == asked["user"]["id"]), None)
        if account is None:
            return JSONResponse({"data": {"userV2": None}})
        start = int(asked.get("after") or 0)
        items, more = page(state.watchlists.get(account, []), start, asked["first"])
        listing = {
            "nodes": [{"id": item.discover_key, "type": item.media_type.upper()} for item in items],
            "pageInfo": {"hasNextPage": more, "endCursor": str(start + len(items)) if more else None},
        }
        return JSONResponse({"data": {"userV2": {"watchlist": listing}}})

    @app.get("/library/sections/watchlist/all")
    def own_watchlist(request: Request) -> JSONResponse:
        owner_only(request)
        listed = state.watchlists.get(state.owner_account_id, [])
        start = int(request.headers.get("X-Plex-Container-Start", 0))
        items, _ = page(listed, start, int(request.headers.get("X-Plex-Container-Size", 100)))
        metadata = [{"ratingKey": item.discover_key, "type": item.media_type} for item in items]
        return JSONResponse(
            {"MediaContainer": {"offset": start, "totalSize": len(listed), "size": len(items), "Metadata": metadata}}
        )

    @app.get("/library/metadata/{keys}")
    def discover_metadata(keys: str, request: Request) -> JSONResponse:
        owner_only(request)
        listed = {item.discover_key: item for items in state.watchlists.values() for item in items}
        metadata = [
            {
                "ratingKey": item.discover_key,
                "type": item.media_type,
                "title": item.title,
                "year": item.year,
                "Guid": [{"id": f"tmdb://{item.tmdb_id}"}],
            }
            for item in (listed.get(key) for key in keys.split(","))
            if item is not None
        ]
        if not metadata:
            raise HTTPException(status_code=404)
        return JSONResponse({"MediaContainer": {"Metadata": metadata}})

    @app.post("/rss")
    async def feed_address(request: Request) -> JSONResponse:
        owner_only(request)
        if state.watchlist_feed_url is None:
            raise HTTPException(status_code=404)
        kind = (await request.json())["feedType"]
        return JSONResponse({"RSSInfo": [{"url": f"{state.watchlist_feed_url}/rss-feed/{kind}"}]})

    @app.get("/rss-feed/{kind}")
    def feed(kind: str, request: Request) -> Response:
        """No token: the real address opens without signing in."""
        authors = {state.owner_account_id: "c-owner"} if kind == "watchlist" else state.friends
        added = sorted(
            ((item, author) for account, author in authors.items() for item in state.watchlists.get(account, [])),
            key=lambda pair: pair[0].added_at,
            reverse=True,
        )
        items = [
            {
                "author": author,
                "category": item.media_type,
                "guids": [f"tmdb://{item.tmdb_id}"],
                "pubDate": format_datetime(item.added_at, usegmt=True),
                "title": f"{item.title} ({item.year})",
            }
            for item, author in added[:50]
        ]
        body = json.dumps({"title": "Plex Watchlist", "items": items})
        etag = f'"{hashlib.sha256(body.encode()).hexdigest()}"'
        if request.headers.get("If-None-Match") == etag:
            return Response(status_code=304, headers={"etag": etag})
        return Response(content=body, media_type="application/json", headers={"etag": etag})


def make_fake_plextv(state: FakePlexState) -> FastAPI:
    """plex.tv surface — mounted as its own app because the engine hits absolute plex.tv URLs."""
    app = FastAPI()
    _log_writes(app, state, "plextv")
    _watchlist_routes(app, state)

    @app.get("/api/users")
    def list_users() -> Response:
        root = _container(friendlyName="myPlex", identifier="com.plexapp.plugins.myplex", size=len(state.users))
        for user in state.users.values():
            user_el = _el(
                root,
                "User",
                id=user.id,
                title=user.username,
                username=user.username,
                email=f"{user.username}@example.com",
                thumb=f"https://plex.tv/users/{user.id}/avatar",
                home=int(user.home),
                restricted=int(user.restricted),
                protected=int(user.protected),
                **user.filters,
            )
            _el(
                user_el,
                "Server",
                id=user.id,
                serverId="1",
                machineIdentifier=state.machine_id,
                name=state.friendly_name,
            )
        return _xml(root)

    @app.get("/api/servers/{machine_id}/shared_servers")
    def shared_servers(machine_id: str) -> Response:
        """The per-user server tokens plex.tv mints for every shared invite (ShareTokenWatchSource).

        Every shared/Home user gets one; the token is ``server-<accountID>`` so the PMS fake serves
        that user's own watched set for it (``user_for_token``). The owner is NOT here — they own the
        server rather than being shared to it, so the source reads their state with the admin token.
        """
        root = _container(size=len(state.users))
        for user in state.users.values():
            _el(
                root,
                "SharedServer",
                id=user.id,
                userID=user.id,
                username=user.username,
                accessToken=f"server-{user.id}",
            )
        return _xml(root)

    @app.put("/api/users/{account_id}")
    def update_user(account_id: int, request: Request) -> Response:
        user = state.users.get(account_id)
        if user is None:
            raise HTTPException(status_code=404, detail=f"user {account_id} not found")
        applied_before = dict(user.effective_filters)
        for fieldname in FILTER_FIELDS:
            if fieldname in request.query_params:
                user.filters[fieldname] = request.query_params[fieldname]
        if any(f in request.query_params for f in FILTER_FIELDS):
            state.filter_written(user, applied_before)
        return Response(status_code=200, content="<Response code='200'/>", media_type="text/xml")

    @app.get("/api/home/users")
    def home_users_v1() -> Response:
        """The v1 XML surface, which is the ONLY one carrying `restrictionProfile`.

        Served because `PlexTvClient.list_users()` reads it to tell a parental-controlled managed
        account from a plain one — the distinction issue #20 turns on. Without it here, every
        full-stack test took the fail-open branch and the enrichment was never exercised at all.
        """
        rows = "".join(
            f'<User id="{u.id}" title="{u.username}" restricted="{int(u.restricted)}"'
            + (f' restrictionProfile="{u.restriction_profile}"' if u.restriction_profile else "")
            + ' protected="0"/>'
            for u in state.users.values()
            if u.home
        )
        return Response(
            status_code=200,
            content=f'<?xml version="1.0" encoding="UTF-8"?><MediaContainer>{rows}</MediaContainer>',
            media_type="text/xml",
        )

    @app.get("/api/v2/home/users")
    def home_users() -> JSONResponse:
        home = [u for u in state.users.values() if u.home]
        rows = [{"id": u.id, "uuid": u.uuid, "title": u.username, "protected": u.protected} for u in home]
        return JSONResponse({"users": rows})

    @app.post("/api/v2/home/users/{uuid}/switch")
    def switch_home_user(uuid: str) -> JSONResponse:
        user = next((u for u in state.users.values() if u.uuid == uuid), None)
        if user is None:
            raise HTTPException(status_code=404, detail=f"unknown home user {uuid}")
        return JSONResponse({"authToken": f"switch-{user.id}"})

    @app.post("/api/v2/pins")
    def create_pin() -> JSONResponse:
        """Mint a PIN. The e2e sign-in must run the REAL endpoint: a browser stub that forged the
        session cookie would keep passing even if `poll_pin` stopped setting one."""
        return JSONResponse({"id": 1234, "code": "ABCD"})

    @app.get("/api/v2/pins/{pin_id}")
    def poll_pin(pin_id: int) -> JSONResponse:
        """Already linked — a human typed the code at plex.tv while we weren't looking."""
        return JSONResponse({"id": pin_id, "code": "ABCD", "authToken": state.owner_token})

    @app.get("/api/v2/user")
    def whoami(request: Request) -> JSONResponse:
        """Who this token belongs to, and whether they have Plex Pass (the setup probe asks)."""
        if request.headers.get("X-Plex-Token") != state.owner_token:
            raise HTTPException(status_code=401, detail="bad token")
        return JSONResponse(
            {
                "id": state.owner_account_id,
                "username": state.owner_username,
                "title": state.owner_username.title(),
                "thumb": f"https://plex.tv/users/{state.owner_account_id}/avatar",
                "subscription": {"active": True},
            }
        )

    @app.get("/api/v2/resources")
    def resources(request: Request) -> JSONResponse:
        token = request.headers.get("X-Plex-Token", "")
        server = {
            "name": state.friendly_name,
            "clientIdentifier": state.machine_id,
            "provides": "server",
            "productVersion": state.version,
            "owned": True,
            # What the server picker consumes: several advertised addresses, only one of which
            # actually answers — exactly the situation the picker exists to resolve.
            "connections": [
                {"uri": state.pms_url, "local": True, "relay": False},
                {"uri": "http://10.255.255.1:32400", "local": False, "relay": False},
            ],
        }
        if token.startswith("switch-"):
            # The T2 canary flow: exchange a Home-user switch token for a server access token.
            account_id = token.removeprefix("switch-")
            return JSONResponse([{**server, "accessToken": f"server-{account_id}"}])
        return JSONResponse([server])

    return app
