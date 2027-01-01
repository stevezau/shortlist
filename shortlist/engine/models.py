"""Engine dataclasses: inputs, intermediate stages, and run reports."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping, Set
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol
from urllib.parse import unquote

from loguru import logger

from shortlist.engine.picking.web_guidance import AiInstructions

if TYPE_CHECKING:
    from shortlist.engine.themes.themes import ThemeSpec


#: Why an agent row (#291) that has never had a list is not built.
NO_AGENT_LIST = "This row has no list yet. It is built once the AI has made one."


class SkipReason(StrEnum):
    """Why a shared row was skipped, stored beside the sentence so nothing has to read the sentence back."""

    NO_ENABLED_AUDIENCE = "no_enabled_audience"
    INSUFFICIENT_ACTIVE_AUDIENCE = "insufficient_active_audience"
    INSUFFICIENT_COMMON_HISTORY = "insufficient_common_history"
    INCOMPATIBLE_SHARED_TEMPLATE = "incompatible_shared_template"


class MediaType(StrEnum):
    MOVIE = "movie"
    SHOW = "show"


class UserType(StrEnum):
    OWNER = "owner"
    SHARED = "shared"
    MANAGED = "managed"


# Every Plex label Shortlist owns starts with this. A constant and not a setting: rows already on a server
# carry it, so a changed prefix would orphan every one of them.
LABEL_PREFIX = "shortlist"
# Group labels (`shortlistgroup_<bit>_<value>`) on a private row let a share filter hide it with 7 shared excludes
# instead of one per person. The prefix deliberately does not start with `shortlist_`, so nothing that resolves an
# owner from a `shortlist_` label can read one as a person (plex-safety rule 4).
GROUP_LABEL_PREFIX = "shortlistgroup"
GROUP_BITS = 7


#: A title someone asked never to seed from: a TMDB id with its media type, or the bare id when the type was
#: not recorded, which covers both (TMDB numbers movies and shows separately).
BlockedSeed = int | tuple[int, MediaType]


def is_blocked(blocked: Set[BlockedSeed], tmdb_id: int | None, media_type: MediaType) -> bool:
    return tmdb_id in blocked or (tmdb_id, media_type) in blocked


def is_group_label(value: str) -> bool:
    """Decoded and case-folded, because Plex title-cases what it stores."""
    return unquote(value).casefold().startswith(f"{GROUP_LABEL_PREFIX}_")


def is_shared_label(value: str) -> bool:
    """A shared row's label, however it was encoded or cased."""
    return unquote(value).casefold().startswith(SHARED_LABEL_PREFIX.casefold())


def in_audience(audience: Collection[int] | None, plex_account_id: int) -> bool:
    """Whether a row built for ``audience`` (Plex account ids; None is everyone) is for this account."""
    return audience is None or plex_account_id in audience


def as_plex_stores(label: str) -> str:
    """``label`` as Plex spells it once it is on a collection: with a capital first letter."""
    return label[:1].upper() + label[1:]


def owner_labels(names: Iterable[str]) -> list[str]:
    """Every label among ``names`` that makes a collection one person's (or one shared) row of ours.

    ``shortlist_`` with the underscore (rule 4): the constant ``shortlist`` label and the ``shortlistgroup_``
    labels name no owner. All of them, because a collection can carry more than one.
    """
    wanted = f"{LABEL_PREFIX}_".casefold()
    return [name for name in names if name.casefold().startswith(wanted)]


#: Seconds a share-filter write must trail the previous one for the PMS to be pushed a notice and apply it. A
#: narrowing written 8, 15, 25 and 40 s after the previous write all applied; the losses were at 4 s, so 30 is
#: generous and is paid once per pass (`filter_flush`).
FLUSH_GAP_S = 30.0
#: The gap before re-sending the first filter of an account that has just joined, which lists every row until the PMS
#: applies one. The PMS re-reads its accounts as someone joins, so the first write lands inside that gap and is lost:
#: one 1.4 s after joining never applied, and the same one 14 s later applied at once (2026-12-27). 8 s is the
#: shortest gap measured to work.
NEW_ACCOUNT_RESEND_S = 10.0
#: Seconds a check waits after a share-filter flush before it trusts a read of what an account can list: the PMS
#: applies a change about 25 s after the push (`pms_share_filter_boolean_semantics.json`), and this adds margin.
APPLY_WAIT_S = 45.0


def is_human_rating(value: float | None) -> bool:
    """Whether a Plex ``userRating`` was plausibly set by a PERSON rather than by a tool.

    Plex's own rating controls write whole numbers only — five stars in half-star steps on a 0..10
    scale, and thumbs, which land on the same grid. Nothing a user can press produces 6.2.

    Tools do. Kometa's rating sync writes IMDb/TMDB scores straight into ``userRating``, and those
    carry a decimal: measured on a real server, 1,455 of the owner's 1,630 watched titles
    were rated this way and 90.7% of the values were fractional, against 0 of 36 among the 49 real
    viewers. Treating those as opinions would have silently stopped dozens of the owner's own seeds
    on IMDb's say-so. Coexisting with Kometa is a standing rule here (plex-safety 4), and this is
    that rule applied to a field rather than to a collection.

    It cannot catch a tool's value that lands on a whole number by chance (~9% of them did), which is
    why `history.ratings_are_trustworthy` judges the account as well.

    Args:
        value: A 0..10 ``userRating``, or None for a title nobody rated.

    Returns:
        False for None — "not rated" is not a rating, let alone a human one.
    """
    return value is not None and float(value).is_integer()


def slugify(name: str) -> str:
    """Normalize a username into the slug used in labels: ``shortlist_<slug>``."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()
    return text or "user"


def dedupe_slug(base: str, is_taken: Callable[[str], bool], separator: str = "_") -> str:
    """Return ``base``, or ``base_2``, ``base_3``, … — the first that ``is_taken`` reports free.

    Theme and season slugs pass "-", the separator their names are slugified with.

    Slugs are what row labels are built from and must be unique per owner: two Plex display names
    can slugify alike (Plex names are free text), so the second claimant gets a numeric suffix
    rather than colliding onto the first's label — and their private row.
    """
    slug = base
    n = 2
    while is_taken(slug):
        slug = f"{base}{separator}{n}"
        n += 1
    return slug


_ENDS_IN_YEAR = re.compile(r"\((?:19|20)\d\d\)$")


def title_with_year(title: str, year: int | None) -> str:
    """``title (year)``, leaving a title that already ends in its year as it is."""
    if not year or _ENDS_IN_YEAR.search(title.rstrip()):
        return title
    return f"{title} ({year})"


def title_and_year(title: str, year: int | None) -> tuple[str, int | None]:
    """The name and the year apart, for a caller that prints both: ``("Bluey", 2018)`` for "Bluey (2018)".

    Printed as ``name (year)`` they read the same as `title_with_year`, so a year in the title wins over ``year``.
    """
    found = _ENDS_IN_YEAR.search(title.rstrip())
    name = title[: found.start()].rstrip() if found else ""
    return (name, int(found[0][1:-1])) if found and name else (title, year)


@dataclass(frozen=True)
class WatchedItem:
    """One watched title from the user's library, as Plex records it FOR THEM.

    The share-token source reads this straight from the PMS as the user (``unwatched=0``), so one item
    is one distinct TITLE they've watched — carrying Plex's own per-user counts — not one play event.
    ``watch_count`` is therefore the frequency signal (see below) rather than something a caller derives
    by counting duplicate rows. The taste profile reads it; a seed's weight does not.
    """

    title: str
    media_type: MediaType
    watched_at: datetime
    tmdb_id: int | None = None
    year: int | None = None
    rating_key: int | None = None
    # How much this title was watched. For a MOVIE it's the play count (``viewCount``); for a SHOW it's
    # episodes watched (``viewedLeafCount``). For the taste profile's favourites and for display: seed
    # weight is recency alone (`history.derive_seeds`). Defaults to 1 so a single-play source reads as one watch.
    watch_count: int = 1
    # A show's per-user watched fraction, straight from Plex (``viewedLeafCount``/``leafCount``) —
    # marks included. The finished-show check reads these directly instead of reconstructing the
    # fraction from play counts. None for movies and for sources that don't report episode totals.
    viewed_leaf_count: int | None = None
    leaf_count: int | None = None
    # What THIS person rated the title in Plex, 0..10 (5 stars x 2), or None if they haven't rated it
    # — which is 99.7% of watches on a real server, so None is the case to optimise for. Per-account:
    # the share-token read returns the rating belonging to the token it was read with, never the
    # owner's. Kept as Plex sends it, fractions included: `is_human_rating` is what sets a tool's score aside.
    user_rating: float | None = None
    #: The library this watch was read from. Blank from a source that does not say.
    section_key: str = ""

    @property
    def is_human_rating(self) -> bool:
        """Whether `user_rating` was plausibly set by a PERSON rather than a tool — see the module
        function of the same name."""
        return is_human_rating(self.user_rating)

    @property
    def is_finished(self) -> bool:
        """Did they finish this, as opposed to merely starting it?

        A MOVIE is finished whenever it is here at all: this type only ever holds titles Plex has
        already flagged watched, and for a movie that flag means played.

        A SERIES needs every episode. That threshold is OURS and has to be — Plex publishes no
        show-level watched flag, only ``viewedLeafCount``/``leafCount`` (recorded:
        ``tests/fixtures/pms_watched_shows.xml.txt``, where a show 2 episodes into 176 comes back as
        "watched"). Of the thresholds available this is the strictest and the least arguable, and it
        is already the wording the user page shows per title ("3 of 12 episodes" / "finished").

        Deliberately NOT the engine's already-seen bar (`rows.watched.watched_titles`, effectively 3
        episodes or 15%): that one answers "engaged enough not to recommend this again?", which is a
        different question with a legitimately looser answer.

        A series whose episode total is unknown reads as UNFINISHED — the opposite of the
        already-seen rule, which counts it as watched rather than risk re-recommending. Here the
        cautious direction is the other way: "we cannot show they finished it" must not become a
        claim that they did.
        """
        if self.media_type is MediaType.MOVIE:
            return True
        if not self.leaf_count:
            return False
        return (self.viewed_leaf_count or 0) >= self.leaf_count

    @property
    def only_played_earlier(self) -> bool:
        """A show Plex records as played, with none of the episodes now in the library watched.

        What deleting the watched episodes leaves behind: the show keeps its own play count while
        `viewedLeafCount` falls to 0 (issue #173, `pms_show_counters_after_deleting_episodes.json`). It
        proves they started the show and nothing more: not how far in, not when (an Agregarr trailer
        play leaves the same state once the trailer is cleaned up). So it may only ever mark a show as
        started, never seed taste or count as finished — see `UserProfile.take_history`.
        """
        return self.media_type is MediaType.SHOW and self.viewed_leaf_count == 0


@dataclass(frozen=True)
class Seed:
    """A history title used to seed candidate discovery."""

    tmdb_id: int
    title: str
    media_type: MediaType
    weight: float = 1.0  # recency decay alone, at most 1 (`history.derive_seeds`)
    # Kept so the trace can explain a seed in plain terms ("watched 4x, last 3 days ago") instead of a
    # bare number. `weight` is the decay of `recency_days`; `watch_count` plays no part in it. Display
    # only — ranking reads `weight`, never these.
    watch_count: int = 1
    recency_days: int = 0  # days between this title's most-recent watch and the newest watch overall


@dataclass(frozen=True)
class Attribution:
    """One signal's strongest evidence for a candidate — which watched title, and why.

    Separate from `Candidate.top_seed`, which answers "which seed weighed most" and drives the row
    NAME and `Pick.seed_title`. This answers "what can we honestly tell the person", which is a
    different question once more than one signal fires: a sequel found through a shared franchise and
    a title found through a shared lead are both "because you watched Dune", and saying only that
    throws away the part that would actually explain it.

    Deliberately not persisted. `Pick.reason` is already a plain string and already survives a
    carried-forward row, so the richer sentence is rendered into it and this stays live for one run —
    exactly as `top_seed` is Candidate-only and only its flattened `seed_title`/`seed_tmdb_id` reach
    the database.
    """

    signal: str  # "similarity" | "genre" | "franchise" | "cast"
    seed_title: str
    seed_tmdb_id: int
    detail: str = ""  # the shared genres, the shared actor's name, or the franchise's


class TitleKey(NamedTuple):
    """What identifies one title. TMDB numbers movies and shows separately, so the id alone does not."""

    tmdb_id: int
    media_type: MediaType


KEEP_FRACTION = 2 / 3  # on a refresh night, keep the strongest ~two-thirds; swap the weakest third


@dataclass(frozen=True)
class OverTime:
    """How a row changes from night to night (#138): all three unset is the behaviour before they existed.

    Only an AI row sets the first two; ``avoid_rows`` is any per-person row's that picks from a pool.
    """

    refresh_share: float | None = None
    repeat_cooldown_days: int | None = None
    avoid_rows: tuple[str, ...] = ()

    @property
    def active(self) -> bool:
        return self.refresh_share is not None or self.repeat_cooldown_days is not None or bool(self.avoid_rows)

    def fingerprint(self) -> str:
        """Set parts only, fixed order, avoid sorted: "share=0.5;cooldown=30;avoid=a,b"."""
        parts = []
        if self.refresh_share is not None:
            parts.append(f"share={self.refresh_share:g}")
        if self.repeat_cooldown_days is not None:
            parts.append(f"cooldown={self.repeat_cooldown_days}")
        if self.avoid_rows:
            parts.append(f"avoid={','.join(sorted(self.avoid_rows))}")
        return ";".join(parts)

    def keep_fraction(self) -> float:
        """The share of a row kept on a refresh night; the pre-existing two-thirds when unset."""
        return KEEP_FRACTION if self.refresh_share is None else 1 - min(1.0, max(0.0, self.refresh_share))


@dataclass
class Candidate:
    """A TMDB-suggested title, later intersected with the library."""

    tmdb_id: int
    title: str
    media_type: MediaType
    year: int | None = None
    genres: list[str] = field(default_factory=list)
    rating: float = 0.0  # TMDB vote_average, 0..10
    vote_count: int = 0  # TMDB vote_count — a 9.0 from 12 votes is noise; the request gate needs both
    # TMDB's own poster path ("/abc.jpg"), free in every list response. Only carried through to the
    # request inbox, which shows the artwork — a delivered pick uses Plex's copy of the title.
    poster_path: str = ""
    # TMDB's synopsis, free in the same list response as the poster and carried the same way: only
    # the request inbox reads it, so the owner can judge an unfamiliar title without leaving the page.
    overview: str = ""
    # TMDB's `original_language` (ISO 639-1, lowercase: "en", "ja", "ko"), free in every TMDB list
    # response and used only by the request gate. Empty means UNKNOWN, not English: `merge()` builds
    # candidates from a non-TMDB source's own fields and never sees a TMDB payload, so Trakt titles
    # arrive without one. The gate treats unknown as preferred — see `is_preferred_language`
    # in engine/requests/missing.py (and `language_allowed`, its base-gate wrapper).
    language: str = ""
    # False until a TMDB item has described it: a title only Trakt named carries Trakt's genre words and no rating.
    described: bool = True
    seeds: list[Seed] = field(default_factory=list)  # every seed that suggested it
    # The seeds the AI web search was credited to this title (#152): also in `seeds`, kept apart so
    # `naming_seed` can leave them out.
    web_seeds: list[Seed] = field(default_factory=list)
    # How closely each of its seeds matches it, 0..1, from a source that measures that. A seed without an entry
    # counts in full.
    match_strengths: dict[tuple[int, MediaType], float] = field(default_factory=dict)
    # The affinity this title had before the web search credited it; None when the search found it alone,
    # which is what `ranking.discount_web_only` prices.
    pre_web_affinity: float | None = None
    rating_key: int | None = None  # set once matched to the library
    # Which candidate source(s) produced it. Ranking needs this: seedless sources (tmdb_discover,
    # llm_web) would otherwise be crowded out wholesale by the seeded ones — see ranking.pre_rank,
    # which gives each source a fair share of the pool it draws the row from.
    sources: set[str] = field(default_factory=set)
    # How strongly the source that produced it vouched for it, 0..1. A title `tmdb_similar` suggested gets its
    # place in TMDB's list times how far it stays in that watch's genres. A title only the web search found
    # and credited to watches gets genre coherence times `ranking.WEB_ONLY_SCALE`; a season's or theme's title
    # gets 0.5..1.0 for how well it fits the person's genres. A source with nothing to measure (discover, Trakt,
    # a web title credited to no watch) leaves the neutral 1.0: penalising it for lacking a signal it never had
    # is what `pre_rank`'s round-robin exists to prevent. Several measures keep the strongest.
    affinity: float = 1.0
    # This candidate's measured genre-avoidance signal: the mean of its genres' shrunk log ratios,
    # negative half only (see `candidates.candidate_genre_penalty`). 0.0 = no opinion, which is what
    # every candidate carries until the owner turns `recommendations.genre_avoidance` up. A log2
    # adjustment, not a multiplier — `ranking.negative_multiplier` combines it with any future
    # negative signal BEFORE flooring, so dampeners can never compound into a floor nobody chose.
    genre_penalty: float = 0.0
    # Shares a TMDB collection with one of its own seeds — the sequel/prequel signal. Movie-only:
    # TMDB has no `belongs_to_collection` for TV, so this is inert for shows by construction.
    in_seed_franchise: bool = False
    # 0..1, how much top-billed cast this shares with its seeds, with prolific actors already
    # discounted (see `candidates.cast_idf`). 0.0 = no shared cast, or the signal is switched off.
    cast_overlap: float = 0.0
    # Every signal that fired for this candidate, for the "why you're seeing this" line. Empty until
    # a signal beyond the plain seed match actually has something to add.
    attributions: list[Attribution] = field(default_factory=list)
    # The source's own "why", used as the pick's reason instead of the one built from its seeds.
    reason: str = ""

    @property
    def key(self) -> TitleKey:
        return TitleKey(self.tmdb_id, self.media_type)

    @property
    def seed_frequency(self) -> int:
        return len(self.seeds)

    def _pull(self, seed: Seed) -> float:
        """How much of the credit for this title one of its seeds has: how recent the watch is, times the match."""
        return seed.weight * self.match_strengths.get((seed.tmdb_id, seed.media_type), 1.0)

    @property
    def top_seed(self) -> Seed | None:
        return max(self.seeds, key=self._pull) if self.seeds else None

    @property
    def naming_seed(self) -> Seed | None:
        """The strongest seed a similarity source gave it: what names a row and decides whether its seed moved.

        Seeds only the AI web search credited are left out, so a row is named and rebuilt as it was before
        that credit existed (#152).
        """
        credited = {(s.tmdb_id, s.media_type) for s in self.web_seeds}
        own = [s for s in self.seeds if (s.tmdb_id, s.media_type) not in credited]
        return max(own, key=self._pull) if own else None


#: `Pick.sources` of a trailer row's picks: titles the server does not hold, which nothing may count as held.
TRAILER_SOURCE = "trailer"


@dataclass(frozen=True)
class Pick:
    """A final ranked recommendation delivered to the user's row.

    `media_type` decides which library the pick's collection lives in. Plex collections belong
    to exactly one library section, and a collection holding items of the wrong type is matched
    by neither `filterMovies` nor `filterTelevision` — so it can never be hidden from other
    users. Delivering a show into a movie collection is therefore a privacy bug, not a cosmetic
    one (a large production server, 2026-07-12).
    """

    tmdb_id: int
    rating_key: int
    title: str
    rank: int
    reason: str
    media_type: MediaType  # required on purpose: a forgotten default is exactly the bug above
    seed_tmdb_id: int | None = None
    seed_title: str | None = None
    collection_slug: str = ""  # which row produced it, so a user's picks can be grouped per row
    # The library this pick was delivered into. A row targeting >1 library becomes one Plex collection
    # PER library, so effectiveness is tracked per (row, library): `section_key` is the stable Plex
    # section key, `library` its display name ("Movies") for the report label.
    section_key: str = ""
    library: str = ""
    # Which candidate source(s) surfaced this title, and how strongly they vouched for it. Carried
    # all the way to the UI so "why is this here?" is answerable without reading a log: a pick that
    # came from the tail of TMDB's list should LOOK different to one an LLM chose deliberately.
    sources: list[str] = field(default_factory=list)
    affinity: float = 1.0
    # Carried from the Candidate purely so a row can be ORDERED by them (RowSpec.order). Persisted on
    # PickRow, because a carried-forward pick is rebuilt from the DB and would otherwise sort as if it
    # had no rating and no release year. TMDB's vote_average and release year — the only two the
    # candidate pool already holds, so ordering by them costs no extra lookups.
    rating: float = 0.0
    year: int | None = None
    # The score the row was actually SORTED on when the owner picked a non-TMDB rating source, and that
    # source's name. Display only: never persisted (tonight's lookup is stamped on the delivered picks
    # each run, carried-forward ones included) and never read by ranking, so `rating` stays TMDB's.
    # None = the row was not sorted on another service's score.
    order_rating: float | None = None
    order_rating_source: str | None = None
    # The `row_recipe` this pick was built under. Compared against tonight's on the next run: a
    # mismatch means the owner changed a setting that decides row contents, so the row rebuilds
    # instead of waiting for its refresh cadence.
    recipe: str = ""
    # When this row's CONTENTS were last chosen — stamped on a rebuild/refresh and carried through
    # untouched on every reuse night. Deliberately not `PickRow.created_at`, which is re-stamped
    # every run because a carried-forward row is re-persisted under the new run: that says "last
    # delivered", and the idle hold needs "last decided". None on picks written before this existed,
    # which reads as "unknown" and falls back to the plain cadence (`rows.cadence.held_for_idle`).
    built_at: datetime | None = None
    # The watch this library's row was BUILT from: the newest of the row's seeds in this library's media
    # type, stamped on every pick of a row named after a seed. The `{top_seed}` title falls back to it
    # when no pick carries a seed of its own (discover and web-search picks never do), and the next run
    # compares it with tonight's to tell whether such a row's watch has moved (issue #133). None on rows
    # that name no seed, on cold starts, and on picks written before it existed ("unknown").
    lead_seed_tmdb_id: int | None = None
    lead_seed_title: str = ""

    @property
    def key(self) -> TitleKey:
        return TitleKey(self.tmdb_id, self.media_type)


@dataclass
class RowOverride:
    """One person's per-row tweaks. Any None/False field falls through to the row's own settings."""

    muted: bool = False  # this person doesn't get this row at all
    size: int | None = None  # override the row's size for this person
    recent_count: int | None = None  # override how many recent watches the web-search source searches
    favourite_count: int | None = None  # override how many long-time favourites it searches too
    older_count: int | None = None  # override how many older watches it searches too


@dataclass
class UserProfile:
    """Everything the pipeline needs to know about one enabled user."""

    username: str
    plex_account_id: int
    user_type: UserType
    slug: str = ""
    # What the owner calls them: their Shortlist nickname, else the friendly name
    # Tautulli knows them by, else their Plex username. Purely cosmetic — the SLUG (and therefore the
    # `shortlist_<slug>` label every share filter excludes) is derived from the username and never
    # moves, so renaming someone can't strand the exclusions that keep their row private.
    nickname: str = ""
    # What `{user}` renders as, chosen by the caller; "" means `display_name`.
    shown_name: str = ""
    history: list[WatchedItem] = field(default_factory=list)
    #: Shows they played whose watched episodes are no longer in the library (`WatchedItem.only_played_earlier`).
    #: Kept OUT of `history`, which feeds taste, seeds and finished-title rules, and read only to mark
    #: shows as started. Filled by `take_history`.
    played_earlier: list[WatchedItem] = field(default_factory=list)
    #: Whether `history` came from a read that can be trusted to have returned EVERYTHING — the only
    #: thing that makes ABSENCE from it evidence. False by default, and deliberately so: withdrawing
    #: pick credit acts on absence and cannot be undone, so a caller that has not proved completeness
    #: must not be able to get it wrong by omission. A fail-soft read that skipped one unreadable
    #: library still returns the other libraries' titles, which is non-empty and looks complete.
    history_complete: bool = False
    #: Whether the watch source's last read of this person failed, in part or whole, for a reason that may
    #: pass (plex.tv or a library not answering). A thin `history` then says nothing about them. Set by
    #: `HistorySource.fetch`; an account that can never be read is not a failed read.
    history_read_failed: bool = False
    excluded_genres: set[str] = field(default_factory=set)
    blocked_seeds: set[BlockedSeed] = field(default_factory=set)
    row_name_template: str | None = None
    request_tag: str = ""  # tag added to titles requested for this user (layered onto global + row tags)
    # Per-row overrides keyed by collection slug; a slug absent here uses the row's own settings.
    row_overrides: dict[str, RowOverride] = field(default_factory=dict)
    # A Radarr/Sonarr tag that marks THIS person's requests when it fits no pattern (set on their Users page).
    requested_by_tag: str = ""
    # The Overseerr account the owner chose for this person; 0 = automatic, by that account's Plex sign-in.
    seerr_user_id: int = 0
    # What identified that account when it was chosen (``{"created_at", "plex_id"}``); None for a choice made
    # before it was recorded, which is trusted until a run reads Overseerr and records it.
    seerr_identity: dict | None = None
    # The 7-bit group code this account's rows carry as group labels; None until one is claimed.
    group_code: int | None = None

    def __post_init__(self) -> None:
        if not self.slug:
            self.slug = slugify(self.username)

    def take_history(self, items: list[WatchedItem]) -> None:
        """Store a fresh watched read, setting shows only played earlier aside in `played_earlier` (#173)."""
        self.history = [item for item in items if not item.only_played_earlier]
        self.played_earlier = [item for item in items if item.only_played_earlier]

    @property
    def rated_history(self) -> list[WatchedItem]:
        """Everything their ratings are judged over: `history`, plus the shows only played earlier (#173).

        A rating is the person's own whatever became of the episodes.
        """
        return [*self.history, *self.played_earlier]

    @property
    def display_name(self) -> str:
        """What the owner calls them: the nickname when they have one, else their Plex username."""
        return self.nickname.strip() or self.username

    @property
    def row_user_name(self) -> str:
        """What `{user}` renders as on Plex."""
        return self.shown_name.strip() or self.display_name

    @property
    def label(self) -> str:
        return f"{LABEL_PREFIX}_{self.slug}"


# Shared ("popular on this server") rows live in a namespace no per-person label can collide with.
# `slugify` collapses any run of non-alphanumerics to a SINGLE "_" and strips leading ones, so a
# username can never produce a slug containing "__" — the DOUBLE underscore here makes a shared
# label unreachable from any user slug, so a private row can never be mistaken for a shared one.
# The run report and the delivery ledger key a shared row as `shared_<row slug>`, one underscore: that key is
# kept apart from people by the server's `unique_slug`, which never gives a person a slug starting `shared_`.
SHARED_SLUG_PREFIX = "shared"
SHARED_LABEL_PREFIX = f"{LABEL_PREFIX}__shared_"


def everyone_profile(*, slug: str = "everyone", history: list[WatchedItem] | None = None) -> UserProfile:
    """The synthetic person a SHARED row is built and titled for.

    A `{user}` in the row's name renders from this, at delivery and in every server-side title match.
    """
    return UserProfile(
        username="Everyone", plex_account_id=0, user_type=UserType.SHARED, slug=slug, history=history or []
    )


@dataclass
class PosterSpec:
    """How a row's Plex collection poster image is produced. Purely cosmetic — a poster never affects
    privacy, promotion, or the leak-safe ordering, and failing to make one never fails a run.

    ``mode`` is "upload" (use ``image`` bytes as-is on every collection of the row), or "text" or "ai"
    (compose a prompt from the text fields — which may contain the same ``{user}``/``{library_name}``/
    ``{top_seed}`` placeholders as a row name — and render it with the injected PosterArtist). An empty
    ``mode`` means "leave Plex's own artwork alone".
    """

    mode: str = ""
    image: bytes | None = None  # upload mode: the raw image bytes (the adapter loads them from poster_assets)
    title: str = ""  # generate mode: the headline text
    subtitle: str = ""  # generate mode: secondary text
    style: str = ""  # generate mode: art-style guidance
    #: The text was filled from something that is one person's own, which no placeholder left in it can show.
    personal: bool = False


@dataclass(frozen=True)
class RowSeason:
    """The season a seasonal row builds for on this run (discussion #124), resolved by the server.

    ``anchor`` is that year's day of the season (25 Dec 2026), which is what tells two Christmases apart:
    a new one rebuilds the row rather than carrying last year's picks forward.
    """

    slug: str
    name: str
    emoji: str
    anchor: date
    #: The custom season's source fingerprint (issue #137), so editing its sources rebuilds the row. Empty
    #: for a built-in, which keeps its recipe byte-identical to before custom seasons existed.
    content_hash: str = ""

    #: The window tonight's season shows in (`seasons.row_season_on` sets it): from ``starts`` to ``ends``. Left
    #: out of equality, since it follows from the season, its day and the row's timing. None on a season built
    #: by hand, which then counts as showing on its day alone.
    starts: date | None = field(default=None, compare=False)
    ends: date | None = field(default=None, compare=False)

    @property
    def built_for(self) -> str:
        """``slug@anchor``: the season, and the exact day of it, a collection built tonight was built for.

        The recipe's season part and the delivery ledger's record both use it. The recipe needs the full day, so
        moving a season's date rebuilds its rows; whether a collection is SHOWN for tonight is `holds`.
        """
        return f"{self.slug}@{self.anchor.isoformat()}"

    def holds(self, built: str) -> bool:
        """Whether a collection recorded as built for ``built`` holds this season, so it may be shown tonight.

        True only for this season's slug with a recorded day no further from tonight's day, either side, than
        tonight's window is wide (lead + after): the showing it was built for overlaps this one (#137 C-1).
        Another season, another year's showing (365 days off against a window of at most 120), or a day of this
        year that the owner has since moved the season far from, is a collection built for something else. A
        day moved by no more than that is not: its films were chosen for this showing, and the recipe's full day
        rebuilds the row at its next run. Symmetric on purpose: a one-sided "day before it opens to the day it
        closes" hid a row moved one day EARLIER with no days after (the default), and one moved later by more
        than lead + 1.

        Args:
            built: The record, ``slug@YYYY-MM-DD`` as `built_for` writes it. "" (built while the row followed no
                season) and a record with no readable day are never this season. A season with no window (built
                by hand, not by `seasons.row_season_on`) holds only its own day.
        """
        slug, at, day = built.rpartition("@")
        if not at or slug != self.slug:
            return False
        try:
            recorded = date.fromisoformat(day)
        except ValueError:
            return False
        width = (self.ends - self.starts).days if self.starts is not None and self.ends is not None else 0
        return abs((recorded - self.anchor).days) <= width


@dataclass(frozen=True)
class RowLimits:
    """What a row may hold. ``None`` on every field means no limit, which is today's behaviour."""

    max_runtime: int | None = None  # minutes
    min_year: int | None = None
    max_year: int | None = None
    min_rating: float | None = None  # TMDB vote_average, 0..10

    @property
    def active(self) -> bool:
        return any(v is not None for v in (self.max_runtime, self.min_year, self.max_year)) or self.rating_limited

    @property
    def rating_limited(self) -> bool:
        # 0 or less excludes nothing, so it means "no limit" — it must not change the recipe.
        return self.min_rating is not None and self.min_rating > 0

    def fingerprint(self) -> str:
        """The set limits in a fixed order, e.g. ``rt<=120;y>=1990;y<=2010;r>=7.0``."""
        parts = [
            f"rt<={self.max_runtime}" if self.max_runtime is not None else "",
            f"y>={self.min_year}" if self.min_year is not None else "",
            f"y<={self.max_year}" if self.max_year is not None else "",
            f"r>={self.min_rating}" if self.rating_limited else "",
        ]
        return ";".join(p for p in parts if p)


@dataclass
class RowSpec:
    """One curated-row definition the engine delivers, built by the adapter from a Collection row.

    A per-person spec produces one private row per audience member (label ``shortlist_<userslug>``); a
    shared spec produces one public row for the whole audience (label ``shortlist__shared_<slug>`` —
    the DOUBLE underscore puts it in a namespace no user slug can ever collide with; see
    ``SHARED_LABEL_PREFIX``).
    """

    slug: str
    name_template: str
    size: int
    media: str = "both"  # movie | show | both — the type filter; library_keys narrows to specific libraries
    # Specific Plex library section keys to deliver this row into; empty -> every library of the
    # allowed media type (the default, so a server with one movie + one show library is unchanged).
    library_keys: list[str] = field(default_factory=list)
    # A refresh after a watch writes only the libraries of these kinds; None = every one the row builds in. Not
    # `media`, which also decides the seeds and the recipe: changing it would rebuild a different row.
    write_media: frozenset[MediaType] | None = None
    shared: bool = False
    # None -> visible to everyone; otherwise the set of plex_account_ids this row is built for / seen by.
    audience: set[int] | None = None
    # Shared rows only: a title must have been watched by at least this many distinct people to
    # qualify, so no one person's solo viewing can reach a public row (aggregate-privacy floor).
    min_watchers: int = 2
    request_tag: str = ""  # tag added to titles requested because they surfaced in this row
    # Whether requests from this row also carry the WANTING PERSON'S slug as a tag, so the owner
    # can tell in Sonarr/Radarr who a title was added for. None -> inherit the global
    # `requests.auto_user_tag`; True/False overrides it for this row alone. Governs only the
    # automatic slug — a tag the owner typed on a person is theirs and is never dropped here.
    auto_user_tag: bool | None = None
    # Per-row override of which discovery sources feed this row; empty -> inherit EngineConfig.candidate_sources.
    candidate_sources: list[str] = field(default_factory=list)
    # Per-row cap on already-watched titles, as a fraction of the row (0.0 = all fresh, 1.0 = no
    # filtering). None -> inherit EngineConfig.watched_pct.
    watched_pct: float | None = None
    # Build a REWATCH row: already-finished titles are what the row is FOR, so they are ordered first
    # and unwatched ones only fill what's left.
    #
    # `watched_pct` cannot express this. It is a CEILING — `_apply_watched_cap` shows unwatched titles
    # first and merely PERMITS up to that fraction of finished ones — so on a library with plenty of
    # unwatched candidates even 1.0 yields a mostly-unwatched row. A row named "Happy to see again"
    # needs the opposite preference, which is this flag.
    #
    # Its finished titles come from the person's own HISTORY (`rows.picking._rewatch_candidates`), never from
    # the similar-titles pool: that pool only holds a finished title when a different watch's search
    # happens to name it, so a person with hundreds of finished films got a row of two (issue #114).
    rewatch: bool = False
    # Rewatch rows only: leave out anything they finished within this many days, so the shelf holds
    # old favourites rather than last night's film. 0 = no cooldown.
    rewatch_cooldown_days: int = 30
    # Shows only: drop any series this person has STARTED, however little of it. Stricter than the
    # normal watched filter, which only drops shows they have FINISHED (`rows.watched.watched_titles`) — one they
    # are three episodes into is otherwise still eligible. This is what makes "a series to start" true.
    # Meaningless for movies (a movie with any view is already finished), so it applies to shows only.
    unstarted_only: bool = False
    # How often this row re-picks its titles, in DAYS: 0 = never once built (frozen), 1 = nightly,
    # N = every N days. None -> inherit EngineConfig.refresh_days.
    refresh_days: int | None = None
    # How long this row may wait when its owner has watched nothing since it was last built, in DAYS.
    # 0 = never wait (rebuild on the cadence whatever they did); None -> inherit
    # EngineConfig.idle_hold_days. An explicit 0 is a real choice, not an absent one — it is how a
    # single row stays lively on a server that holds everything else.
    idle_hold_days: int | None = None
    # How much a title's RELEASE DATE counts when ranking it: 0.0 = ignore age, 1.0 = strongly prefer
    # new, -1.0 = lean older (a bounded boost, #174). None -> inherit EngineConfig.recency.
    #
    # Not the same axis as `refresh_days`, and the pair is the reason the UI label is "Recent
    # releases" rather than "Newness": that is a CADENCE (how often this row
    # re-picks), this is a PREFERENCE (which titles win when it does). A row can rebuild nightly and
    # still fill with 1990s titles — that combination is exactly what this setting exists for.
    recency: float | None = None
    # How many of this person's most recent watched titles the WEB-SEARCH source searches for this row
    # — one cached search per title ("what to watch if you liked X"). Fewer = tighter/cheaper, more =
    # broader reach. Only affects the llm_web source; TMDB/Trakt still use the full seed set. None ->
    # inherit EngineConfig.recent_count.
    recent_count: int | None = None
    # How many long-time favourites and older watches the WEB-SEARCH source searches for this row on top of
    # the recent ones (#152, the "history mix"). None -> inherit EngineConfig; 0 turns that group off.
    favourite_count: int | None = None
    older_count: int | None = None
    # How many of this person's watched titles SEED this row — the titles every source searches from.
    # Unlike recent_count (which only caps the web-search source), this caps the seed set itself, so it
    # decides what the whole row is derived from. Small values make a row about one or two things they
    # actually watched, which is what a `{top_seed}` ("Because you watched X") title claims; the default
    # blends the whole recent history. None -> inherit EngineConfig.max_seeds.
    max_seeds: int | None = None
    # Optional limits on what the row may hold (#138). None = no limit.
    max_runtime: int | None = None  # minutes; a show's is its typical episode
    min_year: int | None = None
    max_year: int | None = None
    min_rating: float | None = None  # TMDB vote_average, 0..10
    # What this row does for someone with too little history to recommend from ("popular" = the
    # cold-start fallback of top-rated titles, "skip" = don't build it for them at all).
    # None -> inherit EngineConfig.cold_start.
    #
    # Per ROW, not just global, because the right answer differs row to row: a `{top_seed}`
    # ("Because you watched X") row has no seed for a cold user, so it has no name unless it has a
    # fallback one, and skipping it is usually right — while a plain "Picked for You" row is perfectly happy
    # holding popular titles. Deliberately NOT a per-person override: it answers "what is this row
    # for", like `pick_order`, not "how does this person want it".
    cold_start: str | None = None
    # The name to use when `name_template` cannot be rendered — a `{top_seed}` row for someone with
    # no watch behind any of their picks. Empty means the row is NOT built for that person, because
    # the engine never substitutes a name of its own (issue #84).
    #
    # Added LAST, deliberately: several call sites build a RowSpec positionally, so a new field in
    # the middle silently shifts every argument after it.
    fallback_name: str = ""
    # This row's own Sonarr/Radarr target and request floors; None -> inherit the global RequestConfig
    # entirely. Grouped into one dataclass rather than a dozen flat fields for the reason directly
    # above. Only per-person rows can carry these: a shared row is built from titles people have
    # already WATCHED, which are by definition already on the server, so it surfaces nothing missing
    # to request (see `_shared_row`, and `rows.demand.record_demand` being reached only from `_warm_start`).
    request_overrides: RequestOverrides | None = None
    # How many of this person's most recent watches this row may be built from, of which ONE (per media
    # type) is chosen each run — the row cycles a step a day rather than sitting on their newest watch
    # for ever. 1 (the default) is the original behaviour: always the most recent.
    #
    # Distinct from `max_seeds`, which is the axis people reach for first and the wrong one: raising
    # that BLENDS more watches into one row, diluting the very claim a `{top_seed}` title makes. This
    # keeps the row about a single watch and moves WHICH one (issue #57).
    #
    # Per-row with a plain default rather than an inheritable global (like `pick_order`): whether a row
    # is about one fixed watch or a rotation is a property of what that row IS, not a server policy.
    seed_window: int = 1
    # How this row's picks are ORDERED in the delivered collection — "best" (our ranking), "rating"
    # (highest TMDB score first), "newest" (most recent release first), "shuffle" (a different order
    # each day), "new_first" (titles that arrived this run lead) or "rotate" (the front advances by one
    # title a day, so every pick gets a turn there). Plex only sorts a hand-picked collection by release
    # date, alphabetically, or by the custom order we write, so with `sorted_by == "shortlist"` every one of
    # these is applied here and delivered as that custom order.
    #
    # "new_first" and "rotate" are issue #63's two asks. Both are PRESENTATION, like the rest of this
    # setting: neither changes which titles the row holds or which ones leave it, so neither can be
    # used to make a row cycle faster — that is `refresh_days`, the refresh cadence.
    #
    # Per-row with a plain default rather than an inheritable global (like `media` and `rewatch`, not
    # like `refresh_days`): the right order is a property of what a row IS, so a server-wide default
    # would be a setting nobody sets.
    pick_order: str = "best"
    # Who sorts the delivered collection: "shortlist" (today's behaviour) or "plex", a smart collection over a
    # fixed id list that Plex sorts by `PLEX_SORTS[pick_order]`. An id list and not a label filter: Plex
    # re-evaluates a label filter over the whole library, builds an id list in milliseconds, and share filters
    # hide the result exactly like a hand-picked row (tests/fixtures/pms_smart_id_list_row.json). Only the
    # orders in `PLEX_SORTS` can be Plex's.
    sorted_by: str = "shortlist"
    # Which surfaces the OWNER's own collection appears on: "both" (Home + Library Recommended, the
    # default), "home", "library", or "off" (neither — the Collections tab only, since promote()
    # always browse-hides). "off" is a STRING, not None: `placement_friends=None` already means
    # "inherit", so a None sentinel here would be two different things at once.
    placement: str = "both"
    # The same, for each FRIEND's (shared user's) own collection — "home" means Friends' Home there.
    # None = inherit from `placement` (backward compat); set explicitly to diverge.
    placement_friends: str | None = None
    # Where THIS row sits in the Recommended shelf, per library, keyed by section key -> HubAnchor.
    # A library ABSENT here means the top of the shelf, which is the shipped default — there is no
    # global default to inherit (a second place to set the same thing would disagree with the row's
    # own screen). Not "leave it alone" either — Plex appends new hubs at the bottom, so a new row nothing
    # positions starts out of sight; opting out is `HubAnchor.enabled`, set deliberately per row.
    hub_anchors: dict[str, HubAnchor] = field(default_factory=dict)
    # Optional custom poster for this row's Plex collection(s). None -> leave Plex's own artwork alone.
    poster: PosterSpec | None = None
    # The collection's Plex SUMMARY, with the same placeholders as the name (issue #120). "" -> Shortlist
    # leaves the summary alone, so a value another tool (agregarr, Kometa) put there survives.
    description: str = ""
    # Put before the row's name to make its Plex SORT TITLE (issue #120), e.g. "!010_". It orders the
    # row in the library's Collections tab only — Home and the Recommended shelf go by hub position,
    # which is `hub_anchors`. "" -> the sort title is left alone. Always prefix + the CURRENT name, so
    # a renamed or `{top_seed}` row goes on sorting under the prefix.
    sort_title_prefix: str = ""
    # The seasons this row follows, in calendar order (discussion #124). [] -> not a seasonal row.
    seasons: list[str] = field(default_factory=list)
    # The season it builds for on this run, resolved by the server from today's date (the engine reads no
    # clock). None on a seasonal row means it is between seasons: DORMANT — not gathered, not built, and
    # its collection kept hidden until its next season.
    season: RowSeason | None = None
    # A "Your requests" row (issue #127): built from the person's Overseerr requests and Radarr/Sonarr
    # requester tags, never from the candidate pool. `requests_window_days` 0 = keep until watched.
    requests_row: bool = False
    requests_window_days: int = 90
    # Owner's own tag format for hand-managed Radarr/Sonarr setups, e.g. "req-{username}". "" = off.
    requests_tag_pattern: str = ""
    # A "From your watchlist" row: the titles on the person's own Plex watchlist (plex.tv, else Seerr) that are
    # in the library and unwatched. Built from the watchlist ledger, never from the candidate pool.
    watchlist_row: bool = False
    # A trailer row: stand-in clips of titles the server lacks, from `EngineContext.trailer_ledger`.
    trailer_row: bool = False
    # Owner-written instructions for AI web search on this row (#138); None = use the server's.
    ai_instructions: AiInstructions | None = None
    # An AI row (#138): its titles are a theme's, read once per run and ranked per person in code. None on
    # every other row.
    theme: ThemeSpec | None = None
    # Night-to-night controls for an AI row (#138); the default changes nothing.
    over_time: OverTime = field(default_factory=OverTime)
    # Per-person themes (#138): (user slug, that person's theme). A person absent here gets ``theme``.
    person_themes: tuple[tuple[str, ThemeSpec], ...] = ()
    # Appended to preserve positional callers. Frozen with this run's delivery audience.
    muted_accounts: set[int] = field(default_factory=set)
    # Plex leaves out of each viewer's row the titles that viewer has finished. Ignored on a row Plex does not
    # sort, which has no rule to carry the filter, and on a rewatch row, whose titles are finished ones.
    hide_watched: bool = False
    # A shared row counts only watches from this many days back. None = all time.
    popular_days: int | None = None
    # An AI agent row (#291): who its list is for, "everyone" (a shared row) or "person". None on every other row.
    # Its list is a ``theme`` the agent wrote; until it has one the row builds nothing.
    agent: str | None = None
    agent_tools: tuple[str, ...] = ()
    # A movie night (shared rows only): films every person in `audience` can watch and none has seen
    # (`rows.movie_night`). `mood` is what the owner asked for, and `night_picks` the saved (tmdb_id, reason)
    # list, which is all a row with a mood may hold.
    movie_night: bool = False
    mood: str = ""
    night_picks: tuple[tuple[int, str], ...] = ()
    # An Explore or trailer row is taken down in a library where fewer titles than this fit (#333). None = off.
    min_titles: int | None = None

    def fewest_titles(self, size: int) -> int:
        """The fewest titles this row is shown with at ``size``. Someone whose own size is below the row's minimum
        still gets it full. 0 = no minimum."""
        return min(self.min_titles or 0, size)

    def is_for(self, plex_account_id: int) -> bool:
        """Whether this row's audience includes the account. Says nothing about muting (`rows.settings.wants_row`)."""
        return in_audience(self.audience, plex_account_id)

    def for_person(self, user_slug: str) -> RowSpec:
        """This row as ``user_slug`` sees it: with their own theme when they have one."""
        for slug, person_theme in self.person_themes:
            if slug == user_slug:
                return replace(self, theme=person_theme)
        return self

    def limits(self) -> RowLimits:
        return RowLimits(self.max_runtime, self.min_year, self.max_year, self.min_rating)

    @property
    def follows_finish(self) -> bool:
        """Built from the newest thing this person finished, and not built until they have finished something."""
        return "just_finished" in self.candidate_sources

    @property
    def ledger_row(self) -> bool:
        """A requests, watchlist or trailer row: built from a per-person ledger read once a run, never from a
        pool."""
        return self.requests_row or self.watchlist_row or self.trailer_row

    @property
    def looks_for_titles(self) -> bool:
        """Whether a build searches this row's sources for each person, and asks for what no library holds. A row
        for everyone is built from what was watched."""
        return not (self.shared or self.ledger_row)

    @property
    def dormant(self) -> bool:
        """A seasonal row with no season tonight: kept hidden and untouched until its next one."""
        return bool(self.seasons) and self.season is None

    @property
    def effective_friends_placement(self) -> str:
        """Resolved friends placement: explicit override, or inherit from owner placement."""
        return self.placement_friends if self.placement_friends is not None else self.placement

    @property
    def show_home(self) -> bool:
        """The owner sees their OWN row on their Home screen (Plex `promotedToOwnHome`)."""
        return self.placement in ("both", "home")

    @property
    def show_friends_home(self) -> bool:
        """Each friend sees their OWN row on their Home screen (Plex `promotedToSharedHome`)."""
        return self.effective_friends_placement in ("both", "home")

    @property
    def show_owner_library(self) -> bool:
        """The OWNER's own collection sits on its library's Recommended shelf."""
        return self.placement in ("both", "library")

    @property
    def show_friends_library(self) -> bool:
        """Each FRIEND's own collection sits on its library's Recommended shelf.

        Separate from `show_owner_library` because every person gets their OWN collection, so Plex's
        single `promotedToRecommended` flag is set per collection — the owner/friends split is real,
        not cosmetic. Friends only ever see their own row on that shelf (their share filter excludes
        everyone else's), but the OWNER has no share filter to hang an exclude on, so turning this on
        also puts every friend's row on the owner's shelf. Plex limitation, surfaced in the UI.
        """
        return self.effective_friends_placement in ("both", "library")

    @property
    def show_library(self) -> bool:
        """Recommended-shelf flag for a SHARED row — one public collection rather than one per
        person, so there is nothing to split: it shows if either audience asked for it."""
        return self.show_owner_library or self.show_friends_library

    @property
    def label(self) -> str | None:
        """The privacy label for a shared row; per-person rows use the user's own label instead."""
        return f"{SHARED_LABEL_PREFIX}{self.slug}" if self.shared else None


#: Who sorts a row's delivered collection. "plex" makes it a Plex smart collection, which only the orders in
#: `PLEX_SORTS` can use.
SORTED_BY_SHORTLIST = "shortlist"
SORTED_BY_PLEX = "plex"
SORTERS = frozenset({SORTED_BY_SHORTLIST, SORTED_BY_PLEX})

#: What someone below the watch-history threshold gets: the server's popular titles, or no row.
COLD_STARTS = ("popular", "skip")
#: The only orders Plex can apply itself, as the `sort=` of a smart row's rule. "best", "new_first" and "rotate"
#: are Shortlist's own and have no Plex sort; "shuffle" is `random`, which Plex keeps between ordinary Home loads
#: and reshuffles when it rebuilds the hub.
PLEX_SORTS = {"rating": "audienceRating:desc", "newest": "originallyAvailableAt:desc", "shuffle": "random"}


def plex_sort(spec: RowSpec) -> str | None:
    """The Plex sort for a row Plex sorts, or None when Shortlist sorts it.

    The API refuses "plex" with an order Plex cannot apply, so a "plex" row with no Plex sort reached the
    database another way: it is logged, and Shortlist sorts it.
    """
    if spec.sorted_by != SORTED_BY_PLEX:
        return None
    sort = PLEX_SORTS.get(spec.pick_order)
    if sort is None:
        logger.warning(
            "Row '{}' asks Plex to sort it by '{}', which Plex cannot apply. Shortlist sorts it instead.",
            spec.slug,
            spec.pick_order,
        )
    return sort


# How much of a show Sonarr takes, as `addOptions.monitor` (MonitorTypes in Sonarr's
# src/NzbDrone.Core/Tv/MonitoringOptions.cs). A SUBSET of that enum, and the cuts are measured rather
# than guessed — every mode below was added to a real Sonarr 4.0.19 and its resulting season/episode
# monitoring read back:
#
#   all 156/162 episodes · firstSeason 26 (season 1) · lastSeason 26 (the last) · pilot 1 · none 0
#
# Left out: `unknown` and `skip` are internal, `latestSeason` is [Obsolete], the two Specials entries
# only toggle season 0 (a Season Pass concern, not "how much of this show do I want"), and
# `future`/`existing`/`recent` all measured 0/162 on a show nobody has yet — `existing` monitors what
# is on disk, `future` what has not aired, `recent` a 90-day window an older show is nowhere near.
# Meaningful in Sonarr's own Season Pass; on the only thing Shortlist ever does — a NEW add — they are
# an obscure spelling of `none`, which says it plainly. `missing` goes the other way for the same
# reason: with nothing on disk, every aired episode is missing, so it measured identically to `all`
# (156/162) and is that mode under a name that suggests restraint it does not provide.
SONARR_MONITOR_MODES = (
    "all",
    "firstSeason",
    "lastSeason",
    "pilot",
    "none",
)


# How the request gate treats a title's ORIGINAL language (TMDB's `original_language`, an ISO 639-1
# code like "en"/"ja"/"ko" — the language it was MADE in, not the audio tracks a release happens to
# carry). "any" is what every build before this setting did, and stays the default: an upgrade
# changes nothing until an owner picks otherwise.
LANGUAGE_MODES = (
    "any",  # one bar for everything — today's behaviour
    "prefer",  # preferred languages keep the normal bars; everything else needs `min_rating_other` to auto-send
    "only",  # never request anything outside the preferred list at all
)

# How far above the owner's own `min_rating` the other-language auto-send bar sits when they have not
# set one themselves. Derived rather than a flat constant so the shipped default carries the OWNER's
# taste, not ours: a permissive 6.0 server starts at 7.5 and a strict 8.0 one at 9.5, where a fixed
# 8.5 would be a huge jump for the first and a no-op for the second.
OTHER_LANGUAGE_BAR_GAP = 1.5


def row_language_mode_or_inherit(stored: str | None) -> str | None:
    """One row's stored language mode, or None when it is not a mode this build offers.

    Same degrade-to-inherit contract as :func:`row_monitor_or_inherit`, and for the same reason: a
    row holding a value the API's closed-set check refuses cannot be saved at all — not even renamed
    — because the editor PATCHes the whole row back. See that function for the full account.
    """
    return stored if stored in LANGUAGE_MODES else None


def is_language_code(value: str) -> bool:
    """Whether ``value`` has the shape of TMDB's ``original_language``: two ASCII letters, in either case.

    ``[a-z]{2}`` and not ``str.isalpha()``, which is Unicode-aware: a Cyrillic homoglyph pair passes it, reads
    back identically to the Latin spelling and matches no TMDB title.
    """
    return re.fullmatch(r"[a-z]{2}", value.strip().lower()) is not None


def normalise_languages(codes) -> tuple[str, ...]:
    """Clean a list of language codes into lowercase ISO 639-1, deduplicated, order preserved.

    TMDB reports `original_language` lowercase ("ja"), but a code typed into the settings UI or
    seeded from an env var may not be — and a case mismatch here silently reclassifies every title in
    that language as "other", which is a bar change the owner never asked for.

    NEVER RAISES, whatever it is handed. The API validates this setting, but the context builder reads
    it on every run and the value can reach here from places validation does not cover: a hand-edited
    database, a future storage format, a downgrade. A `TypeError` there is a crash loop rather than
    one broken setting — the failure mode `SettingsStore._unwrap` exists to prevent, and the shape of
    a bug this codebase has already shipped once (`row.size: "abc"` crashed every run and 500'd two
    endpoints). Anything unusable degrades to "no preferred languages", which the modes above treat
    conservatively rather than silently.

    A bare string is taken as ONE code, not iterated: `"en"` must not become `("e", "n")`, which is
    two nonsense codes that match nothing and would quietly put every title on the higher bar.
    """
    if codes is None:
        return ()
    if isinstance(codes, str):
        codes = [codes]
    elif not isinstance(codes, (list, tuple, set, frozenset)):
        return ()  # silently, like `row_monitor_or_inherit`: a warning would repeat on every run
    # A SET for the membership test, not the list — `code not in seen` on a list is O(n) per item,
    # so a pathological setting (a list of many thousands of distinct codes) made this quadratic on a
    # path the context builder runs on every single run. Order is still the owner's, from the list.
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in codes:
        if not isinstance(raw, str):
            continue  # a number or a nested object is not a language code; skip it, never crash
        code = raw.strip().lower()
        if code and code not in seen:
            seen.add(code)
            ordered.append(code)
    return tuple(ordered)


def row_languages_or_inherit(stored: object) -> tuple[str, ...] | None:
    """One row's stored language list, or None when it inherits the owner's.

    NULL inherits; a LIST is taken as given, including an EMPTY one — a row that cleared its languages
    means it, and in "only" mode that row requests nothing at all. The two must not collapse into each
    other (see the 0085 migration note), so this tests for None rather than for falsiness.
    """
    if stored is None:
        return None
    return normalise_languages(stored)


def row_monitor_or_inherit(stored: str | None) -> str | None:
    """One row's stored monitor mode, or None when it is not a mode this build offers.

    A mode can be RETIRED — `future`, `missing`, `existing` and `recent` were, once measured — and a
    row can then be holding a value the API will refuse. Left alone that bricks the row: the editor
    PATCHes the whole row back, the closed-set check rejects the field, and the owner cannot save so
    much as a rename until somebody clears it in SQLite.

    Degrades to None (inherit) rather than to a concrete mode, so the screen and the run agree — the
    editor shows "use the global", and the run sends the global. Falling back to "all" here would
    instead pick the most expensive answer on the one setting whose purpose is not doing that.
    """
    return stored if stored in SONARR_MONITOR_MODES else None


def row_season_count_or_inherit(stored: int | None) -> int | None:
    """One row's stored season count, or None (inherit) when it is not a count the editor offers.

    Same degrade-to-inherit contract as :func:`row_monitor_or_inherit`: the API refuses a count
    outside 1-99, so a row holding one could not be saved at all if it were served as itself.
    """
    return stored if isinstance(stored, int) and 1 <= stored <= 99 else None


@dataclass(frozen=True)
class ArrTarget:
    """Where and how a Sonarr/Radarr instance should file a newly-requested title."""

    url: str
    api_key: str
    quality_profile_id: int
    root_folder: str
    tag: str = ""  # if set, tag every title Shortlist adds (created in the app if it doesn't exist)


@dataclass(frozen=True)
class SeerrTarget:
    """Which Overseerr/Jellyseerr instance to file requests with, and as whom.

    No quality profile, root folder or tag — that is the whole reason to route here rather than at
    Radarr/Sonarr. The *seerr applies its own rules; Shortlist only says which title it wants.
    """

    url: str
    api_key: str
    #: The instance's user id to file as. 0/None -> omit ``userId`` and let the api key's own account
    #: own the request, which normally means auto-approved (that account is an admin). Pointing this
    #: at a non-auto-approve account is how the owner gets a second approval gate in the *seerr.
    request_as_user_id: int = 0


@dataclass(frozen=True)
class RequestSources:
    """Where a "Your requests" row reads who asked for what. Independent of the request FEATURE:
    the owner may send nothing through Shortlist and still want this row, so this is built whenever
    a URL + key exist, whatever `requests.enabled` / `requests.target` say."""

    overseerr: SeerrTarget | None = None
    radarr: ArrTarget | None = None
    sonarr: ArrTarget | None = None
    # Requests Shortlist itself files via Overseerr land on this account; they are recommendations,
    # not something the person asked for, so that account never gets a row from them.
    exclude_seerr_user_id: int = 0
    # Shortlist's own Radarr/Sonarr tag: an item carrying it never matches an own-pattern tag.
    shortlist_tag: str = ""

    def any(self) -> bool:
        return bool(self.overseerr or self.radarr or self.sonarr)


#: The two places a request can be filed. ``arr`` posts to Radarr/Sonarr directly (the original, and
#: still the default); ``overseerr`` hands the title to Overseerr/Jellyseerr and lets it drive them.
REQUEST_TARGETS = ("arr", "overseerr")

# What happens to a missing title on someone's Plex Watchlist (`requests.watchlist_mode`), and the weekly limit.
WATCHLIST_MODES = ("off", "wait", "send_suggested", "send_all")
MAX_WATCHLIST_WEEKLY = 50


@dataclass(frozen=True)
class HoldFilter:
    """One media type's "don't request these automatically" picks (see `request_holds`).

    A title with ANY picked genre or tag waits in the inbox instead of being auto-sent, unless it meets
    one of the exceptions: made by a picked production company, or rated at least ``except_min_rating``.
    Movies and shows each have their own, because TMDB gives them different genre lists and an owner
    holding stand-up specials rarely means the same thing for a sitcom.
    """

    # TMDB genre ids — the movie list for movies, the TV list for shows — and TMDB tag (keyword) ids.
    genres: frozenset[int] = frozenset()
    tags: frozenset[int] = frozenset()
    # TMDB company ids, matched against the detail payload's `production_companies`. TMDB has no network
    # search, so a show's network is not offered; its production companies are what can be picked.
    except_companies: frozenset[int] = frozenset()
    # On the request pass's chosen rating source, the same rating its floors read. None = off — not 0,
    # which would let every matched title go and is a value nobody means.
    except_min_rating: float | None = None

    @property
    def picked(self) -> bool:
        """Whether anything can be held. The exceptions alone hold nothing, so they read nothing."""
        return bool(self.genres or self.tags)


#: TMDB's own default: the English text every read without `language` returns.
DEFAULT_DISPLAY_LANGUAGE = "en-US"


@dataclass
class RequestConfig:
    """Whether — and how conservatively — to ask Sonarr/Radarr for picks the library lacks.

    Off by default and gated on several axes so an LLM's suggestions can never balloon a library.
    A title must clear the rating/vote floors of the chosen ``rating_source`` (a high score from a
    handful of votes is noise), be wanted by at least ``min_demand`` distinct people, fall inside the
    ``min_year``..``max_year`` release window, and even then only the top ``max_per_run`` across the
    whole run are requested.
    """

    enabled: bool = False
    # The language request cards (title, synopsis, poster) are shown in, as TMDB spells it ("de-DE").
    # Display only: nothing is matched, gated or sent by it. Global, with no per-row override.
    display_language: str = DEFAULT_DISPLAY_LANGUAGE
    # Which route the owner CHOSE, independent of whether its target resolved. Carried separately
    # because "no target" and "no target on the route you picked" need different explanations: with
    # only the targets to go on, a half-configured Overseerr was indistinguishable from an
    # unconfigured Radarr, and every title came back "Radarr not fully configured (check quality
    # profile and root folder)" — naming an app the owner had deliberately stopped using and two
    # settings that do not exist on their route.
    target: str = "arr"  # one of REQUEST_TARGETS
    radarr: ArrTarget | None = None  # None -> movie requests are skipped
    sonarr: ArrTarget | None = None  # None -> show requests are skipped
    # Set INSTEAD of radarr/sonarr, never alongside: the context builder reads `requests.target` and
    # populates one side or the other. When this is set the Arr targets are ignored entirely, so the
    # per-row quality-profile/root-folder/monitor overrides have nothing to act on — the *seerr owns
    # those choices, which is the point of routing through it.
    overseerr: SeerrTarget | None = None
    # Which score gates a title. TMDB is always available (no setup); imdb/trakt/tomatoes/metacritic
    # come from MDBList (needs a key). The min_rating/min_votes floors read from whichever is chosen;
    # every non-TMDB score is normalised to 0..10 so one floor works across sources.
    #
    # A non-TMDB source needs the MDBList client passed to the request pass (`mdblist=`); without one the
    # gate falls back to TMDB.
    rating_source: str = "tmdb"  # tmdb | imdb | trakt | tomatoes | metacritic
    min_rating: float = 7.0  # rating floor, 0..10, on the chosen source
    min_votes: int = 100  # vote-count floor (audience-vote sources only: imdb/trakt/tmdb)
    min_demand: int = 1  # a title must be wanted by at least this many distinct people
    # Release-year window (a show's year is its first-air year). 0 disables that end of the range.
    min_year: int = 0  # 0 -> no lower bound; else request only titles from >= this year
    max_year: int = 0  # 0 -> no upper bound; else request only titles from <= this year
    max_per_run: int = 5  # hard cap on how many titles a single run may auto-request, total
    # Hybrid tier. A title that also clears these HIGHER bars (within max_per_run) is requested
    # automatically each run; every other title that still cleared the base floors above is queued
    # for the owner to approve by hand. Set auto_send False for a fully manual queue, or set these
    # equal to the base floors for fully automatic requesting (nothing is ever queued).
    auto_send: bool = True
    auto_min_demand: int = 3  # auto-send only titles wanted by at least this many distinct people
    auto_min_rating: float = 8.0  # ...and rated at least this high on the chosen source
    # Language preference. `language_mode` is one of LANGUAGE_MODES; `preferred_languages` are the
    # ISO 639-1 codes it treats as preferred. Defaults are "any" + ("en",) — the mode is what is off,
    # so the language list is merely the value it would use, and an upgrade changes nothing.
    #
    # In "prefer" mode a non-preferred title keeps the same BASE floors as everything else and gains
    # one extra AUTO-SEND bar, `min_rating_other`. That tier is deliberate: a title below a base floor
    # is dropped and the owner never learns it existed, where a title held at the auto tier lands in
    # the inbox with its reason on it. "Prefer" means "don't send this on its own, but tell me" —
    # only "only" mode discards, and it does so at the base gate.
    language_mode: str = "any"
    preferred_languages: tuple[str, ...] = ("en",)
    # None — not 0.0 — means "follow `min_rating` + OTHER_LANGUAGE_BAR_GAP". 0.0 is a real choice
    # (a bar nothing can fail), so it cannot double as the unset sentinel; the same trap `max_per_row`
    # below records. Resolved at gate time from the ROW's resolved `min_rating` — so a row that raises
    # its own floor carries the bar up with it ONLY while this is None. Pin a number here and every
    # inheriting row takes that number instead, exactly as the other overrides behave.
    min_rating_other: float | None = None
    # Tag every request with the wanting person's slug (`guest_user` -> `guest-user`, the Arr charset),
    # so the owner can see IN Sonarr/Radarr who a title was added for — the Requests inbox why-line
    # never reaches the Arr. Off by default. A row may override it either way (`RowSpec.auto_user_tag`),
    # and an explicit per-user tag replaces the slug rather than stacking with it.
    #
    # The tag records who TRIGGERED the add, not everyone who has since wanted the title: a title the
    # Arr already tracks is skipped whole (`clients/arr.py` `add_movie`/`add_series`), tags included.
    auto_user_tag: bool = False
    # Populated by the context builder when a target was connected (URL+key) but incomplete (no
    # profile or folder selected). Surfaces in the run report so the UI can explain the skip.
    incomplete_targets: list[str] = field(default_factory=list)
    # This ROW's own ceiling on how many titles it may contribute to the run, for the allocator.
    # Only ever <= `max_per_run`: the run ceiling is what protects the library from ballooning, so a
    # row may make itself more restrictive and never less (`resolve_request_config` enforces it).
    #
    # None — not 0 — means "inherit the run ceiling". 0 is a REAL choice the UI offers and promises
    # ("this row never asks for anything on its own"), so using it as the unset sentinel handed such
    # a row the FULL run cap: the exact inverse of the control, on a path that adds titles to Radarr.
    max_per_row: int | None = None
    # Which episodes Sonarr monitors — and so searches for — when Shortlist adds a show. Passed
    # straight through as `addOptions.monitor`. "all" is Sonarr's own default and what every add did
    # before this setting existed, so an upgrade changes nothing until somebody picks another.
    # A long-running show on "all" backfills every season the night it is added (issue #100), where a
    # taster ("firstSeason") or a catch-up-from-here ("none", added unmonitored) is often what was meant.
    sonarr_monitor: str = "all"
    # How many seasons "firstSeason"/"lastSeason" take, on either request route; ignored by the other
    # modes. 1 is what those two modes always meant, so an upgrade changes nothing.
    season_count: int = 1
    # What the owner never wants requested automatically, per media type: a match waits in the inbox
    # instead (`request_holds`). Empty, the default, holds nothing.
    hold_movies: HoldFilter = HoldFilter()
    hold_shows: HoldFilter = HoldFilter()

    def __post_init__(self) -> None:
        if self.max_per_row is None:
            self.max_per_row = self.max_per_run
        # A resolved *seerr target settles the route on its own. The reverse is a real state and must
        # stay expressible — `target="overseerr"` with no target means "chosen, not connected yet",
        # which is exactly what lets the run explain itself in the right app's words — but an
        # `overseerr` target the route ignores is nothing but a way to send to the wrong app.
        if self.overseerr is not None:
            self.target = "overseerr"

    def holds_for(self, media_type: MediaType) -> HoldFilter:
        """The hold picks that apply to a title of this kind — never the other kind's."""
        return self.hold_movies if media_type is MediaType.MOVIE else self.hold_shows


@dataclass(frozen=True)
class RequestOverrides:
    """One row's per-row request settings. Every field is optional; None/"" means inherit the global.

    Kept as its own dataclass rather than ten more flat ``RowSpec`` fields because several call sites
    build a ``RowSpec`` positionally, so a run of new fields in the middle silently shifts every
    argument after it — the hazard ``RowSpec.fallback_name`` records.
    One optional field appended at the end is safe; ten in the middle are not.

    Deliberately absent: ``enabled``, ``rating_source``, ``max_per_run``, the
    rating-lookup budget and ``tag``. Those are the run's ceilings and its single API account — a row
    that could raise one would turn the owner's global setting into a suggestion.

    The Arr overrides are the FILING choices — profile, root folder, and how much of a show Sonarr
    monitors. URL and API key stay global: the case this serves is one Radarr filing a kids row into
    ``/data/Kids`` at a lower profile, not a second Radarr. Overriding any of them on a row whose
    global target is unconfigured does nothing at all, because there is no URL or key to send to.
    """

    min_rating: float | None = None
    min_votes: int | None = None
    min_demand: int | None = None
    min_year: int | None = None
    max_year: int | None = None
    auto_send: bool | None = None
    auto_min_demand: int | None = None
    auto_min_rating: float | None = None
    max_per_row: int | None = None
    radarr_quality_profile_id: int | None = None
    radarr_root_folder: str | None = None
    sonarr_quality_profile_id: int | None = None
    sonarr_root_folder: str | None = None
    sonarr_monitor: str | None = None
    language_mode: str | None = None
    # None means inherit, as everywhere else here. An EMPTY tuple is therefore not the same thing:
    # it is a row that has cleared its language list, which in "only" mode requests nothing at all.
    preferred_languages: tuple[str, ...] | None = None
    min_rating_other: float | None = None
    # Appended last, per the positional hazard above.
    season_count: int | None = None
    # Keys of the row's libraries whose titles this row must NOT request (#169). An exclusion list so a
    # library added to Plex later is on by default. It has no global and `resolve_request_config` does not
    # read it: `rows.demand.record_demand` applies it, where demand is produced.
    skip_library_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class RequestWhy:
    """One reason a missing title is in the inbox: a person, the row that surfaced it, and what
    suggested it — so the owner can see exactly how a request got here, not just a bare count.

    ``seed`` is the history title behind it ("because you watched …"); empty for seedless sources
    (tmdb_discover / llm_web). ``source`` is the candidate source that produced it.

    ``row`` is the RENDERED name the user sees ("🎯 Because you watched Bluey"), which is why
    ``row_slug`` exists beside it: the rendered name carries the person's own seed and display name,
    so it identifies nothing stable. Resolving which row's Sonarr/Radarr target a title should be
    sent under — months later, when the owner approves it from the inbox — needs the slug.
    Empty for candidates queued before per-row settings existed; those fall back to the global config.

    ``account_id`` is the person's Plex account, because ``user`` is a name two people can share and either
    can change. 0 on reasons recorded without it.
    """

    user: str
    row: str
    seed: str = ""
    source: str = ""
    row_slug: str = ""
    account_id: int = 0


@dataclass
class MissingTitle:
    """A candidate the candidate pool surfaced that no delivery library actually holds yet."""

    tmdb_id: int
    title: str
    media_type: MediaType
    year: int | None
    rating: float  # rating on the chosen source: TMDB vote_average, or the IMDb rating when rating_source="imdb"
    vote_count: int  # vote count on that same source
    demand: int = 1  # distinct users whose candidate pool contained it (multi-person demand ranks higher)
    imdb_id: str = ""  # "tt…" when TMDB has one — lets the inbox deep-link to IMDb instead of a search
    # TMDB poster path ("/abc.jpg") so the inbox can show the artwork. Free from the candidate's own
    # TMDB list response; filled in for the gated shortlist when a non-TMDB source surfaced the title.
    poster_path: str = ""
    # TMDB's synopsis, on the same terms as the poster: free from the candidate's list response, and
    # bought with a detail call only for the gated few a non-TMDB source surfaced. Empty is normal —
    # TMDB has no synopsis for some titles, and the inbox simply omits the paragraph.
    overview: str = ""
    # The candidate's `Candidate.language` (ISO 639-1, lowercase), carried through so the request gate
    # can pick a bar and the inbox can show which language it is. "" means unknown — see Candidate.
    # Declared after the fields every positional caller stops at (`vote_count`), never among them:
    # a new field in the middle silently shifts every argument after it, the hazard RequestOverrides
    # records.
    language: str = ""
    # Per-user + per-row tags to apply on request, layered on top of the target's global tag. Unioned
    # across every user who wanted the title and every row it surfaced in (deduplication merges them).
    tags: set[str] = field(default_factory=set)
    # The usernames whose taste surfaced this title (the "who" behind the demand count) — the inbox
    # shows the names so an owner sees WHY a title is being requested. len(wanters) <= demand, equal
    # when every wanting user has a distinct, non-empty username (the real run always passes one).
    wanters: set[str] = field(default_factory=set)
    # The full provenance: one entry per (person, row) that wanted this title, with the seed/source
    # behind it. Richer than `wanters` (which is just the distinct names) — this answers "which row,
    # and why". Accumulated across every user and row, deduplicated so one (person, row, seed) is
    # listed once.
    why: list[RequestWhy] = field(default_factory=list)
    # Why this title is not on the server yet — either a real send failure ("Sonarr GET …/lookup
    # returned HTTP 503"), so a FAILED auto-send is queued back to the inbox with the reason visible
    # instead of vanishing and silently retrying every night, OR the threshold that kept it waiting
    # ("rated below 7.5, your minimum for automatic sending"). Both answer the inbox's one question; `send_failed`
    # says which, and a failure outranks a note when merging (`runs.persistence._refresh_pending`).
    detail: str = ""
    # A show's resolved TheTVDB id, cached once (Sonarr keys on TVDB) so the arr-presence check and
    # the eventual send don't each pay a separate TMDB lookup. None until resolved / for movies.
    tvdb_id: int | None = None
    # The arr titleSlug of a sent title, captured at send time so the inbox links straight to its
    # Sonarr/Radarr page. None until sent / for a title that never resolved on the arr.
    arr_slug: str | None = None
    # The row that CLAIMED this title, stamped by the request pass. Distinct from the slugs in `why`,
    # which after `_merge_across_rows` list every row that WANTED it — only one row's target was
    # actually used, and a later approval has to reuse that one.
    row_slug: str | None = None
    # True when the title sits on Sonarr/Radarr's import-exclusion list (from a past delete): it's
    # surfaced for the owner but never auto-sent, since the Arr would refuse it until un-excluded.
    excluded: bool = False
    # True when `detail` is a send that was attempted and failed (`RequestOutcome.send_failed`).
    send_failed: bool = False
    # True when TMDB could not be asked for the owner's language this run, so the text is English and must
    # not replace stored text.
    text_unread: bool = False

    @property
    def key(self) -> TitleKey:
        return TitleKey(self.tmdb_id, self.media_type)


#: Where a Titles to ask for row's titles come from: what everyone's rows found missing, an AI, or both.
TitlesFrom = Literal["rows", "ai", "both"]

#: What a send did with one title. The request claim records anything but the skips it knows as an uncertain
#: send, so a new value needs a decision there too (``requests.missing._REQUEUED_SKIPS``).
RequestStatus = Literal[
    "requested",
    "would_request",
    "skipped_present",
    "skipped_claimed",
    "skipped_no_tvdb",
    "skipped_no_target",
    "skipped_unsupported",
    "skipped_no_seasons",
    "skipped_not_sent",
    "skipped_not_found",
    "skipped_refused",
    "error",
]


@dataclass
class RequestOutcome:
    """What happened when a single missing title was (or would be) requested."""

    tmdb_id: int
    title: str
    media_type: MediaType
    status: RequestStatus
    detail: str = ""
    # The arr's own titleSlug (Sonarr/Radarr) for the resolved title, so the inbox can deep-link
    # straight to the series/movie page: Sonarr has no id-based URL, only `/series/<slug>`. None when
    # the arr didn't resolve it (error) or for a source that doesn't report one.
    arr_slug: str | None = None
    #: The app, or the connection to it, failed this send, so ``detail`` is worth keeping until one succeeds. False
    #: for a skip of ours (nothing to send to, held back before anything went). Set for the statuses that can only
    #: mean that; a ``skipped_not_sent`` the app caused passes it in.
    send_failed: bool = False

    def __post_init__(self) -> None:
        if self.status in ("error", "skipped_refused", "skipped_not_found"):
            self.send_failed = True

    @property
    def key(self) -> TitleKey:
        return TitleKey(self.tmdb_id, self.media_type)


@dataclass
class RequestReport:
    """Outcome of the whole request pass for one run."""

    considered: int = 0  # titles that cleared the rating/vote thresholds
    # How the run ARRIVED at `considered`, so that a zero can be read. "0 qualifying, 0 auto-sent, 0
    # queued" is the same sentence whether the base floors emptied the pool, the rating gate rejected
    # everything it rated, or the gate ran out of lookup budget before reaching anything good — and
    # for five days in production (2026-08-13..18) it was the third, with nothing anywhere saying so.
    # Reconstructing it afterwards meant diffing settings timestamps against the rating cache by hand.
    wanted: int = 0  # missing titles the run collected at all, BEFORE any floor
    pool_size: int = 0  # titles that cleared the base floors (demand, year, language) — what the gate was handed
    # Titles the LANGUAGE mode alone removed from that pool ("only" mode). Kept apart from the other
    # base floors so the "nothing qualified" alert can name the setting that actually bound.
    dropped_by_language: int = 0
    # The LOWEST `min_demand` any row gated on this run — the fewest distinct wanters a title needed
    # to reach the rating gate through the most permissive row. Recorded so a zero can be told apart
    # from a zero that was arithmetically GUARANTEED: demand counts distinct people, so a run covering
    # fewer people than this floor can never fill the pool, whatever the owner's settings say. Six
    # such events on a real server (2026-09-02..03, all `users_ok=1` manual runs) raised
    # "loosen your floors" while the nightly 46-user run was requesting normally.
    demand_floor: int = 0
    examined: int = 0  # of those, how many the rating gate actually rated
    lookups_spent: int = 0  # live rating-API calls that cost; cached ratings are free and are not counted
    # The same three, per row slug, plus what each row actually got. A run-wide total cannot answer
    # "why did the kids row send nothing" once every row gates on its own floors and its own share of
    # the lookup budget — which row was starved is exactly the question these exist to answer.
    pool_by_row: dict[str, int] = field(default_factory=dict)
    examined_by_row: dict[str, int] = field(default_factory=dict)
    considered_by_row: dict[str, int] = field(default_factory=dict)
    sent_by_row: dict[str, int] = field(default_factory=dict)
    # What each row CLAIMED, which is not what it sent: a claim can still be skipped at the send (no
    # TheTVDB id, an Arr that refuses it). Claims are what the caps actually decide, so this is the
    # figure that answers "did my row limit bind" — measured live on 2026-08-18, where sent_by_row
    # read picked:3/because:0 while the caps had in fact allocated picked:4/because:1.
    claimed_by_row: dict[str, int] = field(default_factory=dict)
    outcomes: list[RequestOutcome] = field(default_factory=list)
    # Why the whole pass failed, redacted. Empty when it ran; a title that alone failed is in `outcomes`.
    error: str = ""
    # Titles handed back for the server to persist as pending so the owner can approve them by hand:
    # those that cleared the base floors but not the auto-send bar (or overflowed max_per_run), PLUS
    # any auto-send that was attempted and ERRORED (each carries its `.detail` so the inbox shows why).
    queued: list[MissingTitle] = field(default_factory=list)
    # The titles actually ASKED FOR this run. The server files these in the inbox as `sent`, which is
    # what stops tomorrow's run re-requesting a title that is merely still downloading — and spending
    # one of `max_per_run` on it every night, forever.
    sent: list[MissingTitle] = field(default_factory=list)
    # Every (tmdb_id, MediaType.value) an Arr already tracks, captured during the arr-state
    # reconcile. The server uses it to drop stale PENDING inbox rows: a title added to an Arr by
    # other means (manual add, another tool, an earlier send that predates the sent-ledger) is not
    # in Plex while it downloads — or ever, if unaired — so the Plex-presence prune never catches
    # it and the row would sit pending forever. Best-effort: empty when the reconcile skipped a
    # media type (none in this run's pool) or an Arr fetch failed (fail-open) — no drops that run.
    arr_present: set[TitleKey] = field(default_factory=set)
    # True when MDBList hit its daily request cap mid-run: the rating gate fell back to TMDB for the
    # rest, and the server raises a notification so the owner knows some ratings weren't the chosen
    # source tonight.
    ratings_rate_limited: bool = False
    # True when MDBList stopped answering mid-run: titles it had not already rated were not requested, and
    # nothing was judged on TMDB instead. The server names the outage rather than the rating floor.
    ratings_unavailable: bool = False
    # User-facing warnings about the request config itself (e.g. incomplete Arr setup). Surfaced in
    # the run stats so the UI can explain WHY nothing was sent, not just that nothing was sent.
    warnings: list[str] = field(default_factory=list)

    @property
    def requested(self) -> int:
        return sum(1 for o in self.outcomes if o.status in ("requested", "would_request"))


@dataclass(frozen=True, kw_only=True)
class HubAnchor:
    """Where a library's Shortlist rows should sit in Plex's managed-recommendation shelf: the very
    TOP (``to_top=True``), or right after (``before=False``) / before (``before=True``) either a
    foreign collection (``anchor_title``) or another Shortlist ROW (``anchor_row``, a row slug).
    ``to_top`` ignores both; ``anchor_row`` wins over ``anchor_title`` when both are set.

    ``anchor_row`` is a slug and not a title on purpose. A per-person row is one Plex collection PER
    PERSON — forty accounts means forty collections whose titles differ only by the invisible
    per-account marker — so a title can only ever name ONE person's copy, which is meaningless as
    "put my row after Picked for You". The slug names the row itself, and each library resolves it to
    whichever of its collections are that row's (issue #81).

    Re-applied at the end of every run so a co-managing tool (e.g. Kometa, which can push our rows to
    the bottom of the shelf) can't leave them buried. Only OUR hubs are moved; a FOREIGN anchor is
    read-only. A row anchor is one of ours and therefore also moves — which is why the rows of a
    library are placed in dependency order, never in one block.
    """

    anchor_title: str = ""
    before: bool = False
    to_top: bool = False
    anchor_row: str = ""
    #: The owner's per-row switch. OFF means Shortlist never positions this row, so it sits wherever
    #: Plex put it: a newly created hub goes to the BOTTOM of the shelf and stays there.
    enabled: bool = True


# The seeded default row title. ``{library_name}`` renders each library's own name at delivery, so a
# multi-library server gets "✨ Movies Picked for You" / "✨ TV Shows Picked for You" — distinct titles,
# which per-person rows REQUIRE (they share one label and are told apart only by title). With no library
# (a preview or a row-level summary) the placeholder is dropped. Kept in lockstep
# with settings_store's ``row.name_template`` default and with the web row editor, whose own constant for this
# template is also called DEFAULT_ROW_NAME (row-editor.tsx).
DEFAULT_ROW_TEMPLATE = "✨ {library_name} Picked for You"

# How large a row may be. THE definition — the server's three size validators (`row.size`, a row's
# own `size`, a per-user `row_size`) import these and `max_row_size` rather than restating the numbers, and web
# mirrors them (pinned by tests/unit/repo/test_web_constant_parity.py). Duplicating the maximum is how the pool
# cap below silently stopped clearing it.
MIN_ROW_SIZE = 5
MAX_ROW_SIZE = 40
# A "From your watchlist" or "Your requests" row is the person's own list, read whole and never picked from the
# candidate pool, so it may outgrow a row of suggestions (#334).
MAX_LIST_ROW_SIZE = 200


class _MayBeListRow(Protocol):
    @property
    def requests_row(self) -> bool: ...
    @property
    def watchlist_row(self) -> bool: ...


def max_row_size(row: _MayBeListRow) -> int:
    """The most titles this row may hold in one library. Takes a `RowSpec`, a stored row or a row as sent."""
    return MAX_LIST_ROW_SIZE if row.requests_row or row.watchlist_row else MAX_ROW_SIZE


# The bounds more than one of the settings validators, the settings catalog, the row API, themes and the web
# mirror (pinned by tests/unit/repo/test_web_constant_parity.py).
#: Recent watches the AI web search looks up.
MIN_RECENT_COUNT, MAX_RECENT_COUNT = 1, 25
#: Long-time favourites, and older watches, it looks up on top of those.
MIN_PAST_COUNT, MAX_PAST_COUNT = 0, 10
#: Watched titles a row is built from. A single row may go down to one ("Because you watched"); the global may not.
MIN_ROW_MAX_SEEDS, MIN_GLOBAL_MAX_SEEDS, MAX_MAX_SEEDS = 1, 5, 100
#: Watched titles someone needs before their own taste is used.
MIN_MIN_HISTORY, MAX_MIN_HISTORY = 1, 100
#: Seasons a "first/last seasons" request takes.
MIN_SEASON_COUNT, MAX_SEASON_COUNT = 1, 99
#: The longest running time a row may ask for, in minutes.
MAX_RUNTIME_MINUTES = 600
#: Release years a row's or a theme's limits may name. Request windows use `MAX_REQUEST_YEAR`, with 0 for none.
MIN_TITLE_YEAR, MAX_TITLE_YEAR = 1850, 2200
#: Titles one run may request, and one row's share of them.
MAX_REQUESTS_PER_RUN = 100

#: The latest release year a request window may name, globally and on a row.
MAX_REQUEST_YEAR = 2999
# The slowest refresh cadence a row may be set to, in days. A VALIDATION bound (reject nonsense),
# not a behaviour cap: the engine handles any period.
MAX_REFRESH_DAYS = 365


@dataclass
class EngineConfig:
    """Static configuration for one engine run (adapters build this from settings)."""

    row_size: int = 15
    row_name_template: str = DEFAULT_ROW_TEMPLATE
    # How many candidates per media type survive the pre-rank cut and are offered to the picker.
    # DERIVED from the row ceiling, never restated, so the pool always clears the largest legal row.
    # Twice the ceiling because that is what a refresh actually needs: it keeps ~2/3 of the row and
    # must find the rest among candidates NOT already in it, with slack left for watched-filtering.
    # Only a sort and a slice over a list already in memory — the gather happened before this, and
    # MDBList ratings are fetched per PICK (rows/picking.py), so a larger pool costs no extra API calls.
    candidates_pre_rank: int = MAX_ROW_SIZE * 2
    # How many of a person's most recent watched titles the web-search source searches per row (one
    # cached Exa search each). Row-overridable via RowSpec.recent_count.
    recent_count: int = 10
    # The history mix (#152): web searches for a person's long-time favourites and older watches, on top of
    # the recent ones. Either above 0 tells the AI their whole `TasteProfile` rather than the recent titles.
    # Older watches must be newer than `older_lookback_years` (0 = any time). Row- and person-overridable.
    favourite_count: int = 0
    older_count: int = 0
    older_lookback_years: int = 0
    # Whether an AI web-search title is credited to the watches that found it (#152), at the price
    # `ranking.discount_web_only` sets. Internal, not a setting:
    # False sends and ranks exactly as it did before the credit existed.
    credit_web_titles: bool = True
    # When True (default), a DISABLED (opted-out) Shortlist user has EVERY shared row hidden too — even
    # public "Popular on this server" rows — so disabling someone removes them from Shortlist entirely.
    hide_shared_from_disabled: bool = True
    min_history: int = 10  # below this -> cold-start row
    # What a cold-start user gets, server-wide: "popular" (a row of the server's top-rated titles) or
    # "skip" (no row built at all, and any row they already have is REMOVED — skipping has to mean
    # gone, or last month's row sits on their Home going stale for ever). Row-overridable via
    # RowSpec.cold_start. Defaults to "popular": the pre-existing behaviour, so an upgrade never
    # silently takes rows away.
    cold_start: str = "popular"
    # How many watched titles seed a row (the most recently watched win, balanced across media types).
    # Row-overridable via RowSpec.max_seeds.
    max_seeds: int = 30
    # Which service's score a row with `pick_order="rating"` sorts on: tmdb (free, already on every
    # candidate) or imdb/trakt/tomatoes/metacritic via MDBList. Deliberately NOT `requests.rating_source`:
    # ordering a row must not depend on whether the request feature is configured at all.
    rating_source: str = "tmdb"
    # Titles that must never seed a SHARED row, server-wide.
    #
    # Per-person blocks deliberately do NOT apply here: a shared row is public, and letting one
    # person's "don't seed this" quietly reshape what everyone else sees would make an individual
    # preference into a server-wide edit nobody else can see or undo.
    blocked_shared_seeds: set[BlockedSeed] = field(default_factory=set)
    # A title someone rated at or below this in Plex (0..10, so 2 = one star, which is also where
    # thumbs-down lands) stops seeding THEIR rows. None = ignore Plex ratings entirely.
    #
    # Like `blocked_shared_seeds` above, and for the same reason, this never applies to a shared row:
    # one person rating a film badly must not remove it from a row everyone else can see. It is
    # applied at the per-person seed derivation only.
    dislike_threshold: float | None = 2.0
    # Cap on already-watched titles in a row, as a fraction of the row. 0.0 (default): all fresh —
    # drop every finished title (a movie you watched, or a show `rows.watched.watched_titles` counts as finished;
    # one only just started stays eligible). 1.0: no filtering. Between:
    # at most that fraction of the row may be things already finished. Overridable per row.
    watched_pct: float = 0.0
    # Refresh cadence in DAYS: 0 (the dataclass default) = frozen, never rebuilt once built; 1 =
    # every night; N = every N days. Overridable per row. `settings_store` defaults the PRODUCT to 8.
    #
    # It sets HOW OFTEN a row rebuilds, never how much of it turns over: a refresh keeps the strongest
    # ~two-thirds and swaps the weakest third (`KEEP_FRACTION`, above), at every cadence including
    # nightly, unless an AI row sets its own share (`OverTime.refresh_share`). Folding turnover in here
    # would tie more variety to worse picks, since the only way to swap more of a row is to reach further
    # down the ranked list.
    refresh_days: int = 0
    # The IDLE CEILING in days: how long a row may wait when the person it belongs to has watched
    # nothing since it was last built. 0 (the default, and every existing install) = off, so a row
    # always rebuilds on its `refresh_days` cadence whatever they have been doing.
    #
    # The pair is deliberately two numbers, not one: `refresh_days` is "is it this row's night?",
    # this is "is there anything new to say?". Only when BOTH allow it does a row re-pick. See
    # `rows.cadence.held_for_idle` for why the ceiling is a ceiling and not a freeze.
    idle_hold_days: int = 0
    # How much a title's release date counts when ranking it: 0.0 (default) = ignore age entirely,
    # which is how this ranked before the setting existed; 1.0 = every ~8 years of age halves a
    # title's weight; -1.0 = older titles gain a bounded boost (see ranking.OLDER_BOOST_MAX). A WEIGHT,
    # never a filter — an old title is only ever asked to be a better
    # match. Overridable per row (see RowSpec.recency for why it is not the refresh cadence).
    #
    # The DATACLASS defaults to 0.0 so a library caller opts in rather than inheriting an opinion.
    # The product does not: `settings_store` defaults `recommendations.recency` to 0.5 for every
    # install, existing servers included, and each row adopts it on its next refresh night.
    recency: float = 0.0
    # Which candidate sources to pool (see engine/picking/candidates.py). Empty/default = TMDB similar only,
    # preserving legacy behaviour; owners widen recall by enabling more.
    candidate_sources: list[str] = field(default_factory=lambda: ["tmdb_similar"])
    # Which backend the llm_web source searches with — exactly one: 'native' (the provider's own
    # web-search tool, Claude/GPT/Gemini only), 'exa', 'searxng' or 'keenable'. Any external is the only path
    # for a local Ollama model.
    web_search_provider: str = "native"
    # The model the curator asks, recorded on what it writes that is kept ("" for the provider's own default).
    curator_model: str = ""
    # Server-wide AI web search instructions (#138); "" = Shortlist's built-in guidance.
    web_instructions: str = ""
    # Master switch for touching the Recommended-shelf ORDER. False -> Shortlist never reorders the
    # shelf (skips the whole order phase), so a co-managing tool (agregarr/Kometa) owns the order and
    # the two don't fight. True (default) -> apply the configured anchors. Independent of delivery and
    # promotion — turning it off still delivers and hides rows; it only stops the reordering.
    manage_shelf_order: bool = True
    # How much a person's measured genre avoidance counts when ranking, 0.0 (ignore it, the default
    # and every existing install) .. 1.0. A WEIGHT, never a filter: an avoided genre is only ever
    # asked to be a better match, and `ranking.negative_multiplier` floors the total so it can shade
    # the order without deciding it. Off by default in BOTH layers — unlike `recency`, which the
    # product deliberately turned on for existing servers; that was its own decision, not a
    # precedent.
    genre_avoidance: float = 0.0
    # How much "continues a story you already started" counts, 0.0 (off, the default) .. 1.0.
    # Movie-only — TMDB has no franchise concept for TV.
    franchise: float = 0.0
    # How much shared top-billed cast counts, 0.0 (off, the default) .. 1.0. Prolific actors are
    # discounted before this applies, so it means "shares someone NOTABLE", not "shares anyone".
    cast: float = 0.0
    # Wall-clock gap, in seconds, between the two independent "still unlabelled?" reads that
    # `delivery.sweep_broken_rows` demands before DELETING an orphan row — the one irreversible write
    # in the engine. A transient PMS miss (a mid library-index rebuild) clears within seconds; a
    # genuine orphan's label never arrives however long you wait, so the wait is real discriminating
    # power that a same-instant re-read does not have.
    #
    # The DATACLASS defaults to 0 (immediate, so tests stay fast and a library caller inherits no
    # opinion). `settings_store` defaults the PRODUCT to a real delay.
    orphan_confirm_delay_s: float = 0.0
    dry_run: bool = False
    # The curated rows to deliver. Empty -> a single default per-person row synthesized from
    # row_name_template/row_size, so existing callers behave exactly as before.
    rows: list[RowSpec] = field(default_factory=list)
    # Whether the caller MANAGES rows (the server does; direct/legacy engine callers may not). It is the difference
    # between "no rows configured" — synthesize the legacy default — and "every row is switched
    # OFF", which must deliver nothing. Without it, disabling every row in the UI silently rebuilt
    # "✨ Picked for You" for everyone: the Rows page said off, Plex said on.
    rows_defined: bool = False
    # Per-person rows DISABLED in the UI: no longer delivered, but their collections still sit on
    # their owners' Home (the label keeps them excluded from everyone else, so it's not a leak — just
    # "off" that isn't gone). Each is removed like a mute on the next run. Static-titled rows only; a
    # {top_seed} row can't be re-titled without picks, so it's left until the row is re-enabled.
    retired_rows: list[RowSpec] = field(default_factory=list)
    # Sonarr/Radarr requests for picks the library lacks. None -> the feature is entirely off, so
    # no missing-title bookkeeping happens at all (the common case pays nothing for it).
    requests: RequestConfig | None = None
    # Row slugs to actually (re)build this run — a per-row scheduled run only rebuilds its own rows.
    # None = build every row (a full run). Only the DELIVERY loop is scoped: privacy classification,
    # the leak-safe share-filter sync, the unhidable-row sweep, and shelf promotion all still see the
    # FULL `rows` set, so a row not built this run keeps its excludes, its placement, and its privacy.
    build_only: frozenset[str] | None = None
    # True when the caller handed us a SUBSET of the roster ("Run now" for one person) rather than
    # everyone. Shared rows are then not built at all: a "popular on this server" row assembled from
    # whoever happened to be selected is not a server-wide row, and it would be published to
    # everyone. It also stops the engine reporting "only 1 person is in this row's audience — it can
    # never build" about a perfectly healthy 10-person row. Default False = "this IS the roster",
    # the honest reading for a direct library caller.
    users_scoped: bool = False
    # A refresh after a watch (`engine.refresh`): it changes only the members, order and name of rows that exist.
    contents_only: bool = False
    # What such a run refreshes: (person's slug, row slug), with "" as the slug for a shared row.
    refresh_targets: frozenset[tuple[str, str]] = frozenset()
    # The kinds of title finished, per target. A target not named here has every library refreshed.
    refresh_media: Mapping[tuple[str, str], frozenset[MediaType]] = field(default_factory=dict)
    # Where a "Your requests" row reads from (issue #127). None -> no requests row can build; the
    # server adapter fills it whenever an Overseerr/Radarr/Sonarr URL + key exist, regardless of
    # `requests` — the row and the request feature are independent.
    request_sources: RequestSources | None = None
    # Every season a row may follow, built-ins and the owner's own (issue #137), by slug — what this run
    # reads a seasonal row's titles from, and what a seasonal row's every possible title is rendered from.
    # None, NOT an empty default: an empty catalogue read as "no such season" everywhere, which silently
    # emptied the #121 title claim. Read it through `season_catalogue`, which refuses a missing one.
    seasons: Mapping[str, Any] | None = None  # seasons.Catalogue; Any avoids an import cycle
    # Group labels on private rows, and share filters trimmed to group excludes. False keeps one exclude per person.
    group_labels: bool = False
    # The owner uninstalled and has not switched a row on since: add no group exclude while the server holds no
    # person's row, so the filters the uninstall restored stay as they were.
    uninstalled: bool = False
    # Seconds to wait for Plex to apply a share-filter write before a check reads it back.
    filter_apply_wait_s: float = APPLY_WAIT_S
    # Seconds that must pass after the last share-filter write of a pass before it is re-sent unchanged so the PMS
    # applies every write of the pass (`filter_flush`). 0 turns the flush off.
    filter_flush_gap_s: float = FLUSH_GAP_S

    def season_catalogue(self) -> Mapping[str, Any]:
        """The season catalogue, for a reader that needs one: a row in season, or a name using the season.

        Raises:
            RuntimeError: when the caller never passed one. That is a bug in the caller, and failing loudly
                beats every season reading as unknown.
        """
        if self.seasons is None:
            raise RuntimeError("EngineConfig.seasons was not set. The server must pass the season catalogue")
        return self.seasons

    def should_build(self, spec: RowSpec) -> bool:
        """Whether this run rebuilds ``spec`` (scoped run) or every row (full run)."""
        return self.build_only is None or spec.slug in self.build_only

    def default_row_spec(self) -> RowSpec:
        """The single default per-person row, synthesized when no rows are configured.

        Its name_template is left empty so it falls through to the per-user override (or config
        default) at delivery — preserving the legacy per-user row-name behaviour.
        """
        return RowSpec(slug="picked", name_template="", size=self.row_size)

    def per_person_rows(self) -> list[RowSpec]:
        """Per-person specs to deliver; a single default row only when rows aren't managed at all."""
        if not self.rows:
            return [] if self.rows_defined else [self.default_row_spec()]
        return [row for row in self.rows if not row.shared]

    def shared_rows(self) -> list[RowSpec]:
        """Shared ('popular on this server') specs to deliver."""
        return [row for row in self.rows if row.shared]


@dataclass
class StageCounts:
    """Per-stage counts surfaced in run reports and SSE progress."""

    history: int = 0
    seeds: int = 0
    candidates: int = 0
    in_library: int = 0
    picks: int = 0


@dataclass(frozen=True)
class WrittenDetails:
    """What Shortlist last wrote to one collection's summary and sort title, from the delivery ledger.

    None means Shortlist has no value there, which is the only thing that makes clearing a row's field
    safe: the revert touches a field only while Plex still holds exactly what Shortlist wrote, so a
    value somebody set by hand or with another tool is never wiped (issue #120).
    """

    summary: str | None = None
    title_sort: str | None = None


@dataclass
class CollectionDiff:
    """What delivery changed (or would change, in dry-run) on the user's collections."""

    added: list[str] = field(default_factory=list)
    # The ratingKeys of `added`, in the same order: two titles can share a name, and only the key says which.
    added_keys: list[int] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)  # rows destroyed this run (swept, or rebuilt)
    # Leftover copies of a shared row deleted beside the live one. Not `deleted`: the row itself is still
    # live, and the run page reads `deleted` as "this person no longer gets this row".
    duplicates_removed: list[str] = field(default_factory=list)
    collection_title: str = ""
    created: bool = False
    # The Plex ratingKey of the collection this landed in. The delivery LEDGER's whole point: it is
    # the only stable handle on "which object on the server is this row, for this person, in this
    # library". Titles are not — a `{top_seed}` row renders differently every run, so nothing computed
    # from config can find it later. 0 in a dry run and whenever the PMS didn't hand one back.
    rating_key: int = 0
    # Exact keys confirmed by delivery, after vanished items are omitted. None means no confirmed write.
    delivered_keys: list[int] | None = None
    # True only after delivery reread the existing collection and needed no membership write.
    membership_unchanged: bool = False
    # A Plex-sorted row whose sort changed: "<old sort> -> <new sort>"; "" when it did not.
    sort_change: str = ""
    #: What a Plex-sorted row's rule was set to do with watched titles ("hide watched titles"); "" when unchanged.
    filter_change: str = ""


@dataclass
class OwnedRow:
    """Every Shortlist collection belonging to one user, across libraries.

    A user gets at most one collection per library section (movies, shows), all carrying the
    same `shortlist_<slug>` label — which is what the share-filter excludes key off. The privacy
    check must know about ALL of them: a leak in any library is a leak.
    """

    label: str  # as stored by Plex, which title-cases labels
    rating_keys: list[int] = field(default_factory=list)
    # The TYPES of library the rows are in ("movie", "show"). A share filter is per type
    # (`filterMovies`, `filterTelevision`), so this is which filters have a row of theirs to hide.
    section_types: set[str] = field(default_factory=set)
    # Parallel to `rating_keys`: that collection's lowercased group labels, and its library section's key.
    # Left out of equality so a row compares by what it has always compared by.
    group_labels: list[frozenset[str]] = field(default_factory=list, compare=False)
    section_keys: list[str] = field(default_factory=list, compare=False)


@dataclass(frozen=True)
class PoolTitle:
    """A title a person's rows wanted that no library holds, with the facts a missing-picks message may use."""

    tmdb_id: int
    media_type: MediaType
    title: str
    year: int | None = None
    rating: float = 0.0
    votes: int = 0
    poster_path: str = ""
    overview: str = ""
    genres: tuple[str, ...] = ()
    seed_title: str = ""
    score: float = 0.0
    #: The row of theirs that found it, whose own request settings a request for it follows.
    row_slug: str = ""
    #: TMDB's code for the language it was made in. Not kept with the pool, so it is known only when just looked up.
    language: str = ""


@dataclass(frozen=True)
class PickPool:
    """One person's missing titles as a run saw them. ``partial`` adds to what is stored instead of replacing it:
    not every row of theirs was gathered, or a source failed, so a title that is absent says nothing."""

    titles: list[PoolTitle]
    partial: bool = False


@dataclass
class UserRunReport:
    """Outcome of the pipeline for a single user; users never affect each other."""

    username: str
    slug: str
    status: str = "pending"  # pending | ok | cold_start | skipped | error
    picks: list[Pick] = field(default_factory=list)
    counts: StageCounts = field(default_factory=StageCounts)
    diff: CollectionDiff | None = None
    #: Row slug -> why delivery wrote nothing for it in some library.
    left_alone: dict[str, str] = field(default_factory=dict)
    # {"row_slug", "library_key"} for every collection this run DELETED in-run (a muted/retired row, or
    # one a cold start skips). The adapter forgets these ledger entries on persist, the same way the
    # on-demand reconciles call `_forget_deliveries`.
    #
    # Without it the ledger keeps a ratingKey whose collection is gone, and these paths RE-RUN: a cold
    # user is skipped again every night, re-presenting the same dead key for as long as they stay cold.
    # Plex reuses `metadata_items.id`, so that key can come to name a different collection under this
    # same label — and `promote_user_rows` reads the ledger too, so it is not only removals at stake.
    removed_deliveries: list[dict] = field(default_factory=list)
    # Each delivered collection, as (section key, marked TITLE), mapped to the slug of the row that
    # produced it, so the promote phase applies the right row's placement/pin. Keyed by library as well
    # as title: a {top_seed} title differs library to library, and two of one person's rows may share a
    # title when they build in different libraries (issue #121). Transient (not persisted).
    placement_titles: dict[tuple[str, str], str] = field(default_factory=dict)
    # Per-(row, library) delivery result, so the UI can show "added X to Movies, Y to TV" instead of
    # one merged list. Each entry: row_slug/row_title, library_key/library_title, added/removed/kept/
    # deleted, created, and that library's own ranked picks. Persisted on RunUser.breakdown.
    breakdown: list[dict] = field(default_factory=list)
    privacy_synced: bool = False
    error: str | None = None
    # Why a NON-failing outcome happened — set alongside `skipped`, never for an error. "Skipped"
    # with no explanation sent a beta user hunting for a bug that wasn't there (issue #3): a shared
    # row with one enabled user can never reach its 2-watcher floor, and nothing on screen said so.
    # Distinct from `error` because the UI counts every non-null `error` as a failed user.
    reason: str | None = None
    #: A shared row's skip, as a code (`SkipReason`), where `reason` is one a reader can act on.
    reason_code: SkipReason | None = None
    duration_s: float = 0.0
    # Total AI tokens this user cost this run — the llm_web source (web-search title discovery) is
    # the only thing that spends them now.
    llm_tokens: int = 0
    # The output share of `llm_tokens`. Billed at several times the input rate, so the run page shows
    # the two apart rather than one total that hides where the money went.
    llm_output_tokens: int = 0
    # The same total split by WHERE it went: {"llm_web": N}. Lets the UI answer "what did the AI
    # actually spend tokens on" per person, not just a lump sum.
    llm_tokens_by_step: dict[str, int] = field(default_factory=dict)
    # Exa web searches run for this user (the llm_web external backend). Tracked apart from tokens:
    # Exa bills per search request, not per token, so the two must never be summed together.
    exa_searches: int = 0
    # Searches served from the shared web-search cache instead of billed. Reported alongside exa_searches
    # so a fully-cached run reads "1 searched · N from cache", not a bare "1" that looks like nothing ran.
    exa_cache_hits: int = 0
    # The candidate sources that failed for this person tonight, including an AI that did not answer.
    failed_sources: set[str] = field(default_factory=set)
    # The titles their rows wanted that no library holds; None leaves the stored pool as it is.
    missing_picks: PickPool | None = None
    # A per-user, JSON-serializable record of the whole pipeline — seeds derived, each source's queries
    # and returns, the LLM/Exa prompts, and the ranked pool — so the UI can show "exactly what happened
    # for this person" without re-running anything. Purely diagnostic; the engine never reads it back.
    # {} when tracing produced nothing (a skipped/cold user). Persisted on RunUser.trace.
    trace: dict = field(default_factory=dict)
    # Every per-person row and what this run decided about it FOR THIS PERSON, as
    # ``{row_slug: "due" | "not_due" | "muted" | "not_in_audience" | "out_of_season" | "sources_unusable"}``.
    #
    # `reason` says why somebody built nothing as one sentence for the whole person, which cannot be
    # attributed to a row — so a rows-first view had no way to put a skipped person under the rows
    # they were skipped for, and the largest group on a run page fell outside the tree entirely.
    # Recorded for EVERY user, not just skipped ones, so the tree is complete for a successful run too.
    #
    # "due" is intent, not outcome: it says this run meant to build the row, and the person's own
    # `status` says what became of it. Naming it "built" would claim a success that a later error in
    # the pipeline can still take away. "sources_unusable" replaces it once none of the row's title sources could
    # be asked, so the row was left as it was. {} on a cold-start skip, which never reaches the decision.
    rows_considered: dict[str, str] = field(default_factory=dict)
    # Row slugs whose no-repeat / keep-out exclusions were ignored tonight because they would have left
    # the row empty (#138). The adapter persists each as an event; the engine cannot write events.
    exclusions_skipped: list[str] = field(default_factory=list)
    # Seconds spent on work EVERY row shares — the watch-history fetch and the candidate gather.
    # All AI spend happens here (see `pool_costs`), so on a typical person this dwarfs the rows.
    # Reported as its own line rather than divided between rows, which would invent a split.
    setup_s: float = 0.0
    # Per-row cost keyed by row slug: {"duration_s": wall clock, "blocked_s": of which, waiting on
    # the shared Plex write lock}. duration_s INCLUDES blocked_s; work time is the difference.
    # At concurrency 1 blocked_s is always ~0; at 8 it is what explains a row that looks slow.
    row_timing: dict[str, dict[str, float]] = field(default_factory=dict)
    # One entry per candidate-pool COMPUTATION: {"label", "tokens", "exa_searches", "duration_s",
    # "rows": [slug, ...]}. Pools are memoised per `pool_key` and usually shared by every row, so
    # `rows` is what lets the UI say "one pool, used by both rows" instead of splitting the tokens.
    pool_costs: list[dict] = field(default_factory=list)
    # INTERNAL cursor, never persisted: which row `_timed_lock` charges write-lock waits to.
    # None means setup, whose wait is already inside `setup_s`.
    lock_bucket: str | None = None
    # Earliest confirmed per-library boundaries survive a retry that loses its final breakdown.
    # They only close older eligibility; they never claim current delivered membership.
    delivery_boundaries: list[dict] = field(default_factory=list)
    # INTERNAL, shared rows only: the (status, error) the adapter has already audited, so the end of the run
    # does not audit it twice.
    recorded_outcome: tuple[str, str | None] | None = None


@dataclass(frozen=True)
class SlowSmartCollection:
    """A Plex smart collection whose rule makes every collection change in its library slow."""

    section_key: str
    section_title: str
    rating_key: str
    title: str


@dataclass
class ShelfRecord:
    """What one run did, or could not do, to one library's Recommended shelf. Audited per record."""

    library: str
    #: Every hub moved, ours or not. None when a write failed and the count is unknown.
    repositioned: int | None
    #: False when a configured placement could not be applied.
    placed: bool = True
    #: Not placed only because the row has no collection in this library yet, which is no failure.
    nothing_built: bool = False
    #: The row that could not be placed, when the record is about one.
    row: str = ""
    anchor: str = ""
    #: Titles of our rows that were moved, or would be in a preview.
    moved: list[str] = field(default_factory=list)
    #: Whether a re-read found the wanted order. None when nothing was asked of Plex.
    verified: bool | None = None
    reason: str | None = None
    #: The adapter has already audited this record, so the end of the pass does not audit it twice.
    recorded: bool = False


# One write a pass has just made (in a dry run, would have made), handed to `EngineContext.on_write` so the adapter
# can audit it there and then (plex-safety rule 10). The report keeps its own tally, but a report is only saved if
# the process lives to the end of the pass.


@dataclass(frozen=True)
class RowSwept:
    """A row or helper the sweep deleted, under the key `RunReport.swept_rows` files it."""

    slug: str
    title: str


@dataclass(frozen=True)
class FilterWritten:
    """A share-filter write on one account: {field: (before, after)}. ``unconfirmed``: plex.tv may not hold it."""

    account_id: int
    username: str
    fields: dict[str, tuple[str, str]]
    unconfirmed: bool = False


@dataclass(frozen=True)
class TrimChanged:
    """A trim of one account as it stands now: the account's `RunReport.filter_trims` entry, told when its write is
    made and again when the leak check or an undo changes it."""

    account_id: int
    trim: dict


@dataclass(frozen=True)
class RowDemoted:
    """A row converge took off a surface: one `RunReport.converge_demotions` entry."""

    entry: dict


@dataclass(frozen=True)
class OrphanDeleted:
    """A collection converge deleted: one `RunReport.orphan_deletions` entry."""

    entry: dict


@dataclass(frozen=True)
class VerificationCleared:
    """An account whose group-label verification is no longer to be trusted."""

    account_id: int


@dataclass(frozen=True)
class SharedRowChanged:
    """A shared row as it stands now: told when its build ends, and again if promoting it fails."""

    report: UserRunReport


@dataclass(frozen=True)
class ShelfChanged:
    """One `RunReport.hub_orderings` entry, told once its library has been ordered."""

    record: ShelfRecord


WriteEvent = (
    RowSwept
    | FilterWritten
    | TrimChanged
    | RowDemoted
    | OrphanDeleted
    | VerificationCleared
    | SharedRowChanged
    | ShelfChanged
)


@dataclass
class RunReport:
    """Aggregate outcome of one engine run."""

    started_at: datetime
    finished_at: datetime | None = None
    dry_run: bool = False
    users: list[UserRunReport] = field(default_factory=list)
    # Why the AI plan stopped being asked part-way (a used-up limit, an ended sign-in); "" when it did not.
    ai_stopped: str = ""
    # Rows deleted because Plex could not hide them, keyed by the slug that owned them. Kept at
    # run level because the sweep covers the whole SERVER: a leaking row belonging to a paused or
    # disabled user is still a leaking row, and nobody would ever see it in a per-user report.
    swept_rows: dict[str, list[str]] = field(default_factory=dict)
    # Labels of rows the converge phase pulled off the OWNER's Home because this run's promote could
    # not reach them (their user is paused, disabled, deselected, errored — or the row was promoted
    # by an older build). Run level for the same reason as the sweep: these people are by definition
    # absent from the user list, so a per-user report would never show it (plex-safety rule 10).
    converged: list[str] = field(default_factory=list)
    # Labels of collections DELETED because Shortlist no longer knows the user they belong to.
    # Separate from `converged` because this is the one irreversible action converge takes, and
    # "what was destroyed at 03:31" must be answerable on its own (plex-safety rule 10).
    orphans_removed: list[str] = field(default_factory=list)
    # The same two outcomes as entries an audit event can be built from — the two lists above are bare
    # labels, which name neither the collection nor its library nor why (plex-safety rule 10). In walk
    # order, filled (and in a dry run, filled with what WOULD happen) exactly where those two are:
    #   converge_demotions: {"label", "title", "rating_key", "library_key", "library", "reason"}, where
    #     `reason` is "paused" | "shared_row_switched_off" | "unknown_owner" (off every surface) or
    #     "on_owner_home" (off the owner's Home only);
    #   orphan_deletions: {"label", "title", "rating_key", "library_key", "library"}.
    converge_demotions: list[dict] = field(default_factory=list)
    orphan_deletions: list[dict] = field(default_factory=list)
    # Reads and writes the converge pass could not finish: rows it may have left on a surface they should not hold.
    converge_failures: int = 0
    # AI poster images drawn this run, and asked for and not got. Filled by the server, whose studio draws them.
    ai_posters_made: int = 0
    ai_posters_failed: int = 0
    # Share filters we changed, keyed by plex account id. Editing someone's Plex share permissions
    # is the most sensitive write Shortlist makes, and most of the accounts we write to are not in
    # any run's user list — so without this, "what changed on whose share at 03:31" would have no
    # answer for them at all (plex-safety rule 10).
    filter_writes: dict[int, dict] = field(default_factory=dict)
    # plex account id -> `ctx.clock()` of its latest share-filter write that no flush has covered yet.
    unflushed_filter_writes: dict[int, float] = field(default_factory=dict)
    # plex account id -> (`ctx.clock()` of its last write, `ctx.clock()` when the flush covering it finished).
    # Plex applies a write ~25s after it, flushed or not, so the spot-check still needs the write time.
    flushed_filter_writes: dict[int, tuple[float, float]] = field(default_factory=dict)
    # Of those, the accounts only `filter_flush.resend_soon` covered. Plex may have ignored that early re-send, so the
    # next flush covers them again.
    resent_filter_writes: set[int] = field(default_factory=set)
    # Group-label writes of this run, in call order: {"action": "add" | "remove" | "create_sentinel" |
    # "delete_sentinel", "section_key", "label", "rating_keys", "applied", "error"?}; a conflict entry is
    # {"action": "conflict", "code", "slugs", "applied"}. In a dry run filled with what WOULD happen, `applied` False.
    group_label_writes: list[dict] = field(default_factory=list)
    # plex account id -> the group code the server verified this run (the server persists it). Accounts whose
    # sharing is left alone are listed in `group_verifications_cleared`: their record must be deleted.
    group_verifications: dict[int, int] = field(default_factory=dict)
    group_verifications_cleared: list[int] = field(default_factory=list)
    # The trim: plex account id -> {username, fields: {field: (before, after)}, removed, removed_by_field:
    # {field: labels}, verified, undone, undo_error?}, where `undo_error` says why a leaking trim could not be put
    # back; username -> why an account was not trimmed; whether a trim pass ran at all.
    filter_trims: dict[int, dict] = field(default_factory=dict)
    trim_skipped: dict[str, str] = field(default_factory=dict)
    trim_ran: bool = False
    # Whether a flush of share-filter writes ran this pass (`filter_flush.flush_filters`).
    filter_flushed: bool = False
    # Managed-recommendation shelf outcomes for this run — a run-level audit of a server-wide Plex
    # write (plex-safety rule 10). TWO kinds of entry, and a consumer has to branch on them:
    #   * a MOVE — `moved` (the row titles) and `verified` (did the shelf actually end up that way);
    #   * a placement that could NOT be applied — `placed: False`, `moved: []`, `reason` in words (an
    #     anchor that was not found, rows placed in a loop, a write that failed part-way), and
    #     deliberately NO `verified`, because no finished arrangement was read back from Plex.
    # The second must not be reported as the first: a buried row would be announced as "repositioned".
    # Empty when every library was already in place, when none holds a row of ours, or when `manage_shelf_order` is
    # off — NOT when no anchor is configured, which falls back to moving every row to the top and so fills this
    # normally.
    hub_orderings: list[ShelfRecord] = field(default_factory=list)
    # Sonarr/Radarr requests made (or, in dry-run, that would be made) for picks the library lacks.
    # None when the feature is off — distinct from an empty report (on, but nothing qualified).
    requests: RequestReport | None = None
    # MDBList's daily quota ran out, ordering a row or gating requests, so TMDB's scores were used instead.
    mdblist_rate_limited: bool = False
    # (tmdb_id, media_type) the delivery libraries now hold. Lets the server prune inbox candidates
    # that have since arrived on the server (bought/grabbed elsewhere) so they stop lingering.
    library_present: set[TitleKey] = field(default_factory=set)
    error: str | None = None  # a run-level failure (e.g. the sweep itself could not run)
    # Why promotion was blocked this run, one entry per account whose share filter could not be
    # written — the accounts a row would otherwise be visible to. Without these the operator sees
    # only "promotion skipped — a privacy sync failed", which names neither the account nor the
    # reason and sends them to the container logs (issue #1).
    promotion_blockers: list[str] = field(default_factory=list)
    # {username: [ratingKey, ...]} — rows this account can SEE that are not its own, on an account
    # Plex will not accept a hide-list for. Not a blocker: nothing we do can hide these, so stopping
    # the run would punish everyone for one account. It is reported instead, because an exposure the
    # owner is not told about is the actual failure (see privacy.unhidden_rows_visible_to).
    unhideable_rows: dict[int, dict] = field(default_factory=dict)
    # {plex account id: why} — accounts the owner asked us to LEAVE ALONE whose excludes we could not
    # actually take back off. Not a blocker (failing to remove an exclude leaves them more private
    # than asked, never less), but it is a state change the owner made that did not reach Plex, so it is
    # reported. `pipeline._leave_sharing_alone` fills it.
    left_alone_failures: dict[int, str] = field(default_factory=dict)
    # {plex account id: username} — accounts whose filter held one of our excludes where Plex ORs it with a
    # restriction the OWNER set (`X|label!=shortlist_*`), which this run moved to where Plex applies it.
    # The pre-#116 merge wrote that shape onto every account with a restriction of its own, switching
    # the owner's restriction off; repairing it switches it back on, and the people on those accounts
    # will notice what they can see shrink. Reported so the owner hears it from Shortlist first.
    restrictions_restored: dict[int, str] = field(default_factory=dict)
    # {username: why} — accounts whose share filter Plex itself cannot read (a literal `&` inside one of the
    # owner's labels makes that account's Home answer HTTP 500 — measured 2026-09-13), so no exclude of
    # ours can be written into it and verified. Not a blocker, by owner decision: one label name must not
    # take every other person's rows off Home. Read beside `unhideable_measured`, which says the privacy
    # loop ran — an empty dict clears the alert only on a run that looked.
    unreadable_filters: dict[int, dict] = field(default_factory=dict)
    # Smart collections in a big show library that make every Plex collection change slow. None = not
    # measured (privacy sync, or the check failed); [] = measured and clean, which clears the notification.
    slow_smart_collections: list[SlowSmartCollection] | None = None
    # {username: [ratingKey, ...]} — accounts whose share filter Shortlist DID write, that can still
    # see other people's rows. The read-back proves plex.tv STORED our exclusions; this asks whether
    # Plex ACTS on them.
    #
    # Written by `pipeline._verify_filters_enforced`, persisted by `runs.persistence` and read by both
    # the "Plex is ignoring the privacy filter" notification and `GET /api/privacy/status`. Read it
    # beside `filters_enforcement_measured`, never alone: empty means "nothing exposed" ONLY when
    # that flag says a check actually ran.
    filters_not_enforced: dict[int, dict] = field(default_factory=dict)
    # Whether the enforcement spot-check actually RAN. Without it an empty result is ambiguous — "we
    # looked and every account was clean" and "we never got that far" are the same empty dict — so the
    # alert could never clear itself: written only when non-empty, one bad night pinned an
    # undismissable red card through every clean run after it. Same shape as `unhideable_measured`.
    filters_enforcement_measured: bool = False
    # Whether this run actually GOT AS FAR AS looking. An empty `unhideable_rows` is ambiguous on its
    # own — "we checked and nobody is exposed" and "we died in the sweep phase" produce the same
    # dict — and the readers treat the latest measuring run as the truth. Without this flag a run
    # that failed early cleared a live exposure alert and every "Sees N rows of others'" badge while
    # the exposure was untouched, which is the exact silence the check exists to end.
    unhideable_measured: bool = False
    # Accounts the privacy loop could NOT vouch for, by username. Read beside `unhideable_measured`. The
    # run page counts every account it is not told about as hiding every row, so silence here printed a
    # green "2 of 2" over a run whose own log said it "reports nothing rather than a false all-clear".
    #   privacy_unchecked: a profiled account `_record_unhideable` could not look through (no token, no
    #     usable collections read, a read that raised), or one whose 422 was skipped with its profile
    #     unknown — no exclude written and nobody looked.
    #   privacy_write_failed: its share-filter write failed — the named half of `promotion_blockers`.
    #   privacy_left_alone: the owner chose to leave its sharing alone (`users.manage_sharing=0`), so it
    #     keeps none of our excludes and sees every row, by design.
    privacy_unchecked: list[str] = field(default_factory=list)
    privacy_write_failed: list[str] = field(default_factory=list)
    privacy_left_alone: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.error is None and all(u.status != "error" for u in self.users)


@dataclass(frozen=True)
class FilterSnapshot:
    """A user's plex.tv share filters, captured before Shortlist's first mutation."""

    plex_account_id: int
    username: str
    taken_at: datetime
    filters: dict[str, str]  # filterAll/filterMovies/filterTelevision/filterMusic/filterPhotos
    can_have_rows: bool = False  # `plextv.can_have_rows` when it was taken; not stored


@dataclass(frozen=True)
class TitleScores:
    """One title's scores, each 0 to 10 as Plex holds them, or None.

    ``genres`` and ``countries`` come with the same read, which gives all of them where a listing gives two of each.
    None when Plex left the title out.
    """

    imdb: float | None = None
    rt_critic: float | None = None
    rt_audience: float | None = None
    tmdb: float | None = None
    genres: tuple[str, ...] | None = None
    countries: tuple[str, ...] | None = None
