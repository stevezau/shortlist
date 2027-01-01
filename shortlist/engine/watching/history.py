"""Watch-history source: each user's complete watched set, read from the PMS AS them.

``ShareTokenWatchSource`` is the one source. plex.tv mints a per-user server token for every shared
invite; passed to the PMS it reads the library with that user's own ``viewCount``/``viewedLeafCount``
— so a mark-as-watched (which the playback-history API never returns, issue #12) is seen, and no PMS
database mount is needed.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Protocol

from loguru import logger
from plexapi.library import LibrarySection

from shortlist.engine.clients.plex_pms import (
    FUTURE_WATCH_TOLERANCE,
    UNDATED,
    PlexClient,
    SectionNotShared,
    WatchedRead,
    section_kind,
)
from shortlist.engine.clients.plextv import PlexTvClient
from shortlist.engine.models import (
    BlockedSeed,
    MediaType,
    Seed,
    TitleKey,
    UserProfile,
    UserType,
    WatchedItem,
    is_blocked,
    is_human_rating,
)
from shortlist.engine.timestamps import as_utc

#: A Plex rating (0..10) at or above this marks a favourite: four stars or more.
FAVOURITE_RATING = 8.0

# Seed weight halves every ~6 weeks since the watch: a title seen today weighs ~2x one from 6 weeks
# ago, ~4x one from 3 months ago. Long enough that a season finished last month still seeds strongly,
# short enough that a years-old rewatch fades to near-zero.
RECENCY_HALF_LIFE_DAYS = 45.0


class NoWatchToken(RuntimeError):
    """No server token could be obtained to read a user's watched state with.

    Distinct from "they have watched nothing", and the distinction is load-bearing: the watched-title
    cache DELETES what a read does not return, so a token failure reported as an empty set wipes the
    very history it was meant to refresh.
    """


class HistorySource(Protocol):
    """What a run and the server's watch sync ask of a source of watched titles."""

    def fetch(self, user: UserProfile, media: MediaType | None = None) -> list[WatchedItem]: ...

    def fetch_section(self, user: UserProfile, section: LibrarySection, media_type: MediaType) -> WatchedRead: ...

    def episode_dates(self, user: UserProfile, section: LibrarySection, show_keys: set[int]) -> dict[int, datetime]: ...

    def log_unmatched_summary(self) -> None: ...

    def unreadable_for_good(self, user: UserProfile) -> bool: ...


class ShareTokenWatchSource:
    """Each user's COMPLETE watched set, read from the PMS with that user's own server token.

    plex.tv mints a per-user server ``accessToken`` for every shared invite; passed to the PMS it
    reads the library AS that user — with their ``viewCount``/``viewedLeafCount``, which INCLUDE a
    mark-as-watched. The playback-history API never returns a mark (issue #12); this returns everything,
    marks and all, in one read per library.

    Token per user (rule 9 — a live per-user credential, kept in memory for the run, never logged):
      * OWNER  — the owner is not shared to their own server, so read with the admin token.
      * SHARED / Home — plex.tv lists them in ``shared_servers`` with a token; one call covers the roster.
      * a MANAGED sub-account with no share invite — switch to it and exchange for a server token
        (the same path the privacy canary uses).
    """

    def __init__(self, plex: PlexClient, plextv: PlexTvClient, *, owner_token: str):
        self._plex = plex
        self._plextv = plextv
        self._owner_token = owner_token
        # {plex_account_id: server token} for the shared roster, fetched once and reused for the run.
        self._shared_tokens: dict[int, str] | None = None
        # fetch() runs per-user inside a ThreadPoolExecutor when run.concurrency > 1, all sharing this
        # one instance — the lock makes the roster fetch happen exactly once instead of N racing GETs
        # bursting plex.tv (rule 6: be polite to shared infra).
        self._tokens_lock = threading.Lock()
        # Account ids a lookup found to have no token for good, so `unreadable_for_good` can say so without
        # asking plex.tv, and warning, a second time. Ids only, and each is one person's own, so no lock.
        self._no_token_for_good: set[int] = set()
        # {section key: (ratingKeys dropped for want of a tmdb:// guid, account ids they were dropped for)}
        # for `log_unmatched_summary`. One source lives for one run or one sync job, which is the span
        # the summary covers; locked because reads run on the engine's per-user pool.
        self._unmatched: dict[str, tuple[set[str], set[int]]] = {}
        self._unmatched_lock = threading.Lock()

    def _tokens(self) -> dict[int, str]:
        with self._tokens_lock:
            if self._shared_tokens is None:
                self._shared_tokens = self._plextv.shared_server_tokens()
            return self._shared_tokens

    def server_token_for(self, user: UserProfile) -> str | None:
        """The server token to read this user's watched state with, or None if none can be obtained.

        The one place the owner/shared/managed split is made (see the class docstring); the watching-account
        transfer and the privacy checks read Plex as an account through it too. The token is live and
        per-user: never logged (`plex-safety` rule 9).
        """
        return self._lookup_token(user)[0]

    def unreadable_for_good(self, user: UserProfile) -> bool:
        """Whether there is no token for this user and asking again changes nothing.

        Args:
            user: The person.

        Returns:
            True when they are PIN-protected, not a Home user, or given no access to this server. False while
            plex.tv is the one not answering.

        Raises:
            Exception: Whatever plex.tv raised when its list of shared tokens could not be read.
        """
        if user.plex_account_id in self._no_token_for_good:
            return True
        token, unanswered = self._lookup_token(user)
        return token is None and not unanswered

    def _lookup_token(self, user: UserProfile) -> tuple[str | None, bool]:
        """(`server_token_for`, whether there is none only because plex.tv did not answer)."""
        if user.user_type is UserType.OWNER:
            return self._owner_token, False
        token = self._tokens().get(user.plex_account_id)
        if token is not None:
            return token, False
        # Not in the shared list: a managed Home profile with no invite of its own. Switch + exchange.
        try:
            return self._plextv.home_user_server_token(user.plex_account_id), False
        except Exception as e:
            logger.warning("{}: no server token available ({})", user.username, type(e).__name__)
            # PIN-protected, not a Home user, or given no access to this server: asking again changes nothing.
            for_good = isinstance(e, PermissionError | LookupError)
            # A KeyError is a reply with a field missing, and the next reply may be whole: not remembered.
            if for_good and not isinstance(e, KeyError):
                self._no_token_for_good.add(user.plex_account_id)
            return None, not for_good

    def episode_dates(self, user: UserProfile, section: LibrarySection, show_keys: set[int]) -> dict[int, datetime]:
        """When each of these shows was last watched, read from its episodes AS this user.

        Sits beside `fetch_section` because it needs the same per-user token.

        Unlike `fetch_section` this is best-effort, and deliberately: the caller is improving a date
        it already has, so a show that will not read keeps the date it had rather than costing the
        sync. Only the TOKEN raises — an unreadable episode list, or a walk that could not prove it
        finished, comes back simply absent from the result.

        Raises:
            NoWatchToken: no server token could be obtained for this user.
        """
        token = self.server_token_for(user)
        if token is None:
            raise NoWatchToken(f"no server token for {user.username}")
        return self._plex.newest_episode_dates(section.key, token, show_keys)

    def fetch_section(self, user: UserProfile, section: LibrarySection, media_type: MediaType) -> WatchedRead:
        """One library's watched titles for this user — the unit the server's cache syncs.

        Separate from `fetch` because the cache records each (person, library) on its own.

        Raises rather than swallowing: the caller decides whether one unreadable library is fatal,
        and for the cache it must be, since it deletes cached titles a read did not return.

        That includes a missing token: the cache treats what a complete read returns as the truth and
        deletes the rest, so an empty list for "plex.tv would not mint a token just now" would wipe the
        person's cached history and stamp the sync a success.

        Returns:
            A `WatchedRead` — the titles PLUS whether the read provably saw the whole library. The
            cache deletes cached titles the read did not return, so it needs to know the difference
            between "not watched any more" and "we did not read that far".

        Raises:
            NoWatchToken: No server token could be obtained for this user.
        """
        token = self.server_token_for(user)
        if token is None:
            raise NoWatchToken(f"no server token for {user.username}")
        read = self._plex.watched_titles(section.key, media_type, token)
        return self._note_unmatched(user, section, self._without_trailers(user, section, media_type, read))

    def _without_trailers(self, user: UserProfile, section, media_type: MediaType, read: WatchedRead) -> WatchedRead:
        """The read minus plays of Agregarr trailers (#151): a trailer carries the film's own tmdb id, so
        one play would otherwise mark the film watched and seed recommendations from it, and the S00E00
        trailer of a show not yet on the server would read as the whole show finished.

        Every play on a placeholder is dropped, whatever its date. With Plex Pass a trailer edition keeps a watch
        state of its own; without it, it takes on the film's (`pms_trailer_clip_plays.json`). Either way a real
        watch of a title since deleted is kept by the watch cache instead.

        Coverage is unchanged: a dropped play is one we chose not to count, not one we failed to read, so
        the cache may still delete what a complete read leaves out — which is how a trailer play already
        cached goes away.
        """
        trailers = self._plex.stand_in_keys(section.key, media_type)
        if not trailers:
            return read
        kept = [w for w in read.items if w.rating_key not in trailers]
        dropped = len(read.items) - len(kept)
        if not dropped:
            return read
        logger.info(
            "{}: {} Agregarr trailer play(s) in section {} not counted as watched",
            user.username,
            dropped,
            section.key,
        )
        return replace(read, items=kept)

    def _note_unmatched(self, user: UserProfile, section, read: WatchedRead) -> WatchedRead:
        dropped = read.dropped_keys
        if dropped:
            with self._unmatched_lock:
                keys, people = self._unmatched.setdefault(str(section.key), (set(), set()))
                keys.update(dropped)
                people.add(user.plex_account_id)
        return read

    def log_unmatched_summary(self) -> None:
        """One WARNING per library: how many distinct watched titles were dropped for want of a
        ``tmdb://`` guid since the last summary, and from how many people's watched sets.

        The PMS client warns about this once per library per client, so it names only the first person
        it happened to; every other person loses the same titles in silence. Not only legacy agents do
        it: on a real server (2026-09-23) they were `plex://` shows whose metadata links only IMDb/TVDB,
        and a custom sports agent's items. Call once, when the run or sync job has finished reading; the
        tally resets, so a second call says nothing new.
        """
        with self._unmatched_lock:
            unmatched, self._unmatched = self._unmatched, {}
        for section_key, (keys, people) in unmatched.items():
            logger.warning(
                "watched read: section {} — {} distinct watched title(s) carry no tmdb:// guid, so they are "
                "missing from {} person(s)' watched sets this pass.",
                section_key,
                len(keys),
                len(people),
            )

    def fetch(self, user: UserProfile, media: MediaType | None = None) -> list[WatchedItem]:
        """Watched titles across every movie/show library, as this user, or only one kind's with ``media``.

        What counts as watched is Plex's own rule: a partly-watched movie is not. A read that could not
        finish returns what it got and sets ``user.history_read_failed``.
        """
        token, user.history_read_failed = self._lookup_token(user)
        if token is None:
            if not user.history_read_failed:
                logger.warning("{}: treating them as having watched nothing", user.username)
            return []
        items: list[WatchedItem] = []
        for section in self._plex.sections():
            media_type = section_kind(section)
            if media is not None and media_type is not media:
                continue
            try:
                read = self._plex.watched_titles(str(section.key), media_type, token)
                read = self._without_trailers(user, section, media_type, read)
                matched = self._note_unmatched(user, section, read).items
                items.extend(replace(item, section_key=str(section.key)) for item in matched)
            except SectionNotShared:
                # Not shared with them, so "nothing watched there" is the right answer, not a
                # degraded one. DEBUG, not WARNING: `sections()` is the OWNER's library list, so
                # every library a person isn't given is expected to land here on every single read.
                logger.debug("{}: section {} not shared — skipped", user.username, section.key)
            except Exception as e:
                # The rest is still returned: a history long enough to build from is used as it is.
                user.history_read_failed = True
                logger.warning(
                    "{}: watched read failed for section {} ({})", user.username, section.key, type(e).__name__
                )
        logger.debug("{}: {} watched titles via share token", user.username, len(items))
        return items


#: What makes two watches the same title: its media type and TMDB id, or for a watch no id is known for, its
#: media type, title and year.
WatchKey = TitleKey | tuple[MediaType, str, int | None]


def group_watches(
    history: list[WatchedItem], resolve_tmdb_id: Callable[[WatchedItem], int | None] | None = None
) -> dict[WatchKey, list[WatchedItem]]:
    """The watches of each title together, in the order each title first appears in ``history``.

    The name alone does not identify a title (a film and its remake share it), and one title can carry two
    names across libraries, so the TMDB id decides. A copy with no id joins the copy of the same title and
    year that has one, else is resolved, else is grouped by title and year.

    Args:
        history: Watched titles, any order.
        resolve_tmdb_id: Asked once per title and year that no copy gives an id for.
    """
    own_ids: dict[tuple[MediaType, str, int | None], int] = {}
    for item in history:
        if item.tmdb_id is not None:
            own_ids.setdefault((item.media_type, item.title, item.year), item.tmdb_id)
    resolved: dict[tuple[MediaType, str, int | None], int | None] = {}
    groups: dict[WatchKey, list[WatchedItem]] = {}
    for item in history:
        name = (item.media_type, item.title, item.year)
        tmdb_id = item.tmdb_id if item.tmdb_id is not None else own_ids.get(name)
        if tmdb_id is None and resolve_tmdb_id is not None:
            if name not in resolved:
                resolved[name] = resolve_tmdb_id(item)
            tmdb_id = resolved[name]
        groups.setdefault(name if tmdb_id is None else TitleKey(tmdb_id, item.media_type), []).append(item)
    return groups


def distinct_recent(history: list[WatchedItem], limit: int) -> list[WatchedItem]:
    """The most-recent DISTINCT titles, newest first — episodes of a show collapse to the one show.

    A binge counts once: 20 episodes of the same show yield a single entry, so it doesn't crowd out
    everything else and the caller sees real variety. Looks back through the WHOLE history to fill
    ``limit`` distinct titles (a person who only ever watched one show still returns just that one —
    we can't invent watches). The kept item per title is its most recent watch.

    Args:
        history: Meaningful watches, any order.
        limit: Max distinct titles to return.
    """
    newest_first = sorted(history, key=lambda w: w.watched_at, reverse=True)
    return [copies[0] for copies in group_watches(newest_first).values()][:limit]


def _cycle_window(seeds: list[Seed], window: int, offset: int) -> list[Seed]:
    """Move one of the ``window`` most recent seeds to the front, advancing one step per offset.

    A CYCLE rather than a random pick, deliberately. Random repeats: choosing from three watches at
    random gives the same one two nights running about a third of the time, and a row that names its
    seed then looks exactly as stuck as the bug this feature exists to relieve (issue #57 — a person
    watching plenty of new things still saw "Because you watched Little Brother" for weeks).

    The step is taken over the window ordered by TMDB ID, not by recency. Ordering by recency looks
    like the obvious choice and is wrong: that list's head shifts by one every time the person watches
    something new, and the offset advances by one a night, so for anyone watching nightly the two
    cancel exactly — the same seed leads for `window` nights running and the watches that entered in
    between never lead at all. Measured before this was keyed on identity: at window 3, a person
    finishing a film a night saw C, C, C, F, F, F while their newest watch went D, E, F, G, H. That is
    a WORSE row than not cycling, handed to the heaviest watchers, who are the ones most likely to
    turn it on. An ID order is arbitrary but stable, so the cancellation cannot arise: when their
    window is unchanged it cycles cleanly through every member, and when it churns the churn itself is
    the variety.

    The rest of the window is kept BEHIND the chosen seed in weight order rather than dropped, so a
    row whose budget is wider than one still fills from the same recent watches it always did.
    """
    w = min(window, len(seeds))
    if w <= 1:
        return seeds
    chosen = sorted(seeds[:w], key=lambda s: s.tmdb_id)[offset % w]
    i = next(n for n, s in enumerate(seeds) if s.tmdb_id == chosen.tmdb_id)
    return [seeds[i], *seeds[:i], *seeds[i + 1 :]]


#: Below this share of a person's ratings being whole numbers, none of their ratings are believed.
#:
#: The per-value check (`WatchedItem.is_human_rating`) rejects a fractional rating outright, but a
#: tool writing thousands of scores lands some of them on whole numbers by chance — the owner's
#: server had 1,455 tool-written ratings of which ~9% were whole, and those look exactly like an
#: opinion. So a SECOND, account-level check: if most of what an account carries could not have been
#: typed by a person, the whole account is treated as tool-managed and none of it is used.
#:
#: 0.8 leaves room for a real rater whose library also carries a few stray tool-written values,
#: while the case this exists to catch sits at 0.093 — two orders of margin, not a fine line.
_HUMAN_RATING_FLOOR = 0.8

#: Below this many ratings, the account-level check above abstains and per-value screening stands
#: alone. A single fractional rating is 0% whole, which would otherwise condemn an account for one
#: stray value — and real raters are sparse (14 of 49 people on a live server had rated anything at
#: all, a median of 2 titles each), so the common case must not be the failing one.
_MIN_RATINGS_TO_JUDGE = 5


def ratings_are_trustworthy(ratings: Iterable[float]) -> bool:
    """Whether a person's Plex ratings look like OPINIONS rather than a tool's output.

    Takes the ratings themselves rather than the items carrying them, so the server can ask the
    question straight from a `SELECT user_rating` without rebuilding history — the page and the run
    must answer it identically, and the surest way to guarantee that is one function over one input.

    See `_HUMAN_RATING_FLOOR`. An account with no ratings is trivially trustworthy: there is nothing
    to disbelieve, and the seed filter is a no-op for them either way.

    Args:
        ratings: Every 0..10 rating this person has, in any order. Nones are ignored.
    """
    rated = [r for r in ratings if r is not None]
    if len(rated) < _MIN_RATINGS_TO_JUDGE:
        return True
    return sum(1 for r in rated if is_human_rating(r)) / len(rated) >= _HUMAN_RATING_FLOOR


def disliked_seed_keys(history: list[WatchedItem], threshold: float | None) -> set[tuple[int, MediaType]]:
    """Titles this person rated at or below `threshold` in Plex — the ones to stop seeding from.

    Returns empty for `threshold=None` (the feature off), for an account whose ratings failed
    `ratings_are_trustworthy`, and for the ~70% of people who have never rated anything. Only a
    rating that could have come from a person counts: see `is_human_rating`.

    Keyed on ``(tmdb_id, media_type)``, never the id alone. TMDB numbers movies and shows in separate
    namespaces, so 1399 is both a film and Game of Thrones — and a bare-id exclusion built from one
    person's movie rating silently deleted the identically-numbered SHOW from their seeds, a title
    they had never rated and could not have. The same mismatch is called out on
    `db/models.py`'s PickRow, and this is the auto-populated version of it: nobody typed the id, so
    nobody would ever look at the row and spot it.

    IMPORTANT — call this over the person's WHOLE history, once, not over a row's slice. Trust is an
    account-level judgement (`ratings_are_trustworthy` abstains below `_MIN_RATINGS_TO_JUDGE`), so
    computing it per row lets a media- or library-scoped row see too few ratings to judge, abstain,
    and act on values the full-history verdict rejects. That is how a Kometa-managed movie library
    and a hand-rated TV library end up disagreeing with each other about the same person.

    Args:
        history: The person's COMPLETE watched titles, carrying their own `user_rating`.
        threshold: 0..10 rating at or below which a title stops seeding, or None to ignore ratings.

    Returns:
        ``(tmdb_id, media_type)`` pairs to exclude from seeding. Excluded from SEEDING only — a title
        rated low is still watched, and must stay in history so the already-watched rules keep
        working on it.
    """
    if threshold is None or not ratings_are_trustworthy(item.user_rating for item in history):
        return set()
    return {
        (item.tmdb_id, item.media_type)
        for item in history
        if item.tmdb_id is not None and item.is_human_rating and item.user_rating <= threshold
    }


@dataclass(frozen=True)
class RatingsPolicy:
    """What this person's Plex ratings did to their seeds on one run — and, when nothing, why.

    Exists because "nothing was dropped" has three causes that are indistinguishable from the outcome
    alone: the setting is off, they rated nothing low, or their ratings are tool-written and were
    disbelieved wholesale. The third is a silent no-op that looks exactly like a healthy run, so the
    trace has to be able to say which one happened.
    """

    threshold: float | None  # rating at or below which a title stops seeding; None = feature off
    trusted: bool  # False = tool-written ratings (`ratings_are_trustworthy`), so none of them counted
    blocked: set[tuple[int, MediaType]] = field(default_factory=set)  # what actually stopped seeding
    rated: int = 0  # how many of their watches carry any rating at all — "on, but they've rated nothing"
    # ...of which these could have been typed by a person. The two differ on an account only PARTLY
    # written by a tool: `ratings_are_trustworthy` tolerates a fifth of them being fractional, so the
    # account stays trusted while `is_human_rating` still skips each fractional value one by one.
    # Counting off `rated` there would report "none of their 10 ratings are 1 star or lower" over a
    # set containing an uncounted 0.75 — the same silent no-op this whole summary exists to expose.
    rated_human: int = 0

    @property
    def enabled(self) -> bool:
        return self.threshold is not None


def ratings_policy(history: list[WatchedItem], threshold: float | None) -> RatingsPolicy:
    """Decide, ONCE over the whole history, what ratings do to this person's seeds.

    One call site per user, for the reason spelled out on `disliked_seed_keys`: trust is an
    account-level judgement, so anything deriving it from a slice can reach a different verdict than
    the run did. The run filters with `blocked` and the trace explains itself from the same object,
    which is what stops the explanation and the behaviour from drifting apart.

    Args:
        history: The person's COMPLETE watched titles, carrying their own `user_rating`.
        threshold: 0..10 rating at or below which a title stops seeding, or None when the feature is off.
    """
    return RatingsPolicy(
        threshold=threshold,
        trusted=ratings_are_trustworthy(item.user_rating for item in history),
        blocked=disliked_seed_keys(history, threshold),
        rated=sum(1 for item in history if item.user_rating is not None),
        rated_human=sum(1 for item in history if item.is_human_rating),
    )


def _without_future_date(item: WatchedItem, now: datetime) -> WatchedItem:
    """The item, redated to the epoch when it is dated more than a day after `now`.

    Dropping it from the `newest` max alone would leave a negative `recency_days` and a weight above 1,
    so it would sort first; undated gives it the lowest weight instead.
    """
    if as_utc(item.watched_at) > now + FUTURE_WATCH_TOLERANCE:
        # Keep the original's timezone (or lack of one): the caller's max() can't compare naive with aware.
        return replace(item, watched_at=UNDATED.replace(tzinfo=item.watched_at.tzinfo))
    return item


def derive_seeds(
    history: list[WatchedItem],
    resolve_tmdb_id: Callable[[WatchedItem], int | None],
    *,
    max_seeds: int = 30,
    blocked: set[BlockedSeed] | None = None,
    window: int = 1,
    cycle_offset: int = 0,
    disliked: set[tuple[int, MediaType]] | None = None,
    now: datetime | None = None,
) -> list[Seed]:
    """Collapse history into weighted seeds: distinct titles (`group_watches`), weighted purely by RECENCY.

    Weight is ``0.5 ** (recency_days / RECENCY_HALF_LIFE_DAYS)``, an exponential decay off the
    person's most-recent watch, with no frequency term: what someone reached for lately is the signal
    of what to recommend tonight, and counting plays would let an old favourite rewatched many times
    years ago outweigh a title watched yesterday. ``watch_count`` is carried on each Seed for display,
    not scored. Seeds come back heaviest first, except that cycling (``window``) and the share reserved
    for each media type can reorder them.

    Args:
        history: Watched titles, any order.
        resolve_tmdb_id: Callable (WatchedItem) -> int | None, used only for a title no copy of which carries
            a ``tmdb_id`` (adapters resolve via the library index or TMDB search). One that resolves to None
            is skipped.
        max_seeds: Cap (the most recently watched titles win).
        window: How many of the most recent watches this row may be built from, of which
            ``cycle_offset`` selects one per media type. 1 (the default) always takes the most recent,
            which is every caller's behaviour before seed cycling existed.
        cycle_offset: Which of the window to lead with — the run's day plus a stable per-(row, user)
            phase, so one person's row advances a step a day and two people's rows advance out of step.
        disliked: ``(tmdb_id, media_type)`` pairs this person rated low, from `disliked_seed_keys`
            over their WHOLE history. Taken pre-computed rather than derived here from a threshold,
            because this function is handed a row's SLICE of history — deriving it here judged each
            row's slice separately, and a slice too small to judge abstains and acts on ratings the
            full-history verdict rejects. Callers building a SHARED row pass nothing: one person's
            rating must not reshape a row everyone sees (see `EngineConfig.dislike_threshold`).
        now: The caller's clock (the engine reads none). A watch dated more than `FUTURE_WATCH_TOLERANCE`
            after it is read as undated, as `_watch_stamp` reads one, so a stored or mis-stamped future
            date cannot decide the newest watch. Its title stays in the history. None trusts every date.
    """
    if not history:
        return []
    if now is not None:
        history = [_without_future_date(item, now) for item in history]
    newest = max(item.watched_at for item in history)
    seeds = []
    for key, items in group_watches(history, resolve_tmdb_id).items():
        if len(key) != 2:
            continue  # no TMDB id, so nothing to search from
        tmdb_id, media_type = key
        title = max(items, key=lambda i: i.watched_at).title
        if blocked and is_blocked(blocked, tmdb_id, media_type):
            continue
        if disliked and (tmdb_id, media_type) in disliked:
            continue
        watch_count = sum(i.watch_count for i in items)
        recency_days = (newest - max(i.watched_at for i in items)).days
        seeds.append(
            Seed(
                tmdb_id=tmdb_id,
                title=title,
                media_type=media_type,
                weight=0.5 ** (recency_days / RECENCY_HALF_LIFE_DAYS),
                watch_count=watch_count,
                recency_days=recency_days,
            )
        )
    seeds.sort(key=lambda s: s.weight, reverse=True)

    # Guarantee each media type the person watches a share of the seed budget. Otherwise the global
    # top-N by weight can be entirely one type: a TV-heavy watcher's seeds are then all shows, so the
    # movie half of a `media=both` row gets no candidates and never builds.
    movies = [s for s in seeds if s.media_type is MediaType.MOVIE]
    shows = [s for s in seeds if s.media_type is MediaType.SHOW]
    if window > 1:
        # Cycle within each media type, not across the flat list. A `media=both` row seeds one movie
        # and one show, so rotating the flat list would spend the whole window on whichever type this
        # person watches more of and leave the other half pinned to its newest title for ever.
        movies = _cycle_window(movies, window, cycle_offset)
        shows = _cycle_window(shows, window, cycle_offset)
        # Rebuild the flat list to LEAD with what the cycle chose. The balancing below re-derives
        # `ordered` by filtering this list, so leaving it in pure weight order would quietly undo the
        # rotation and hand back the newest watch again.
        # Weight order, NOT (movies, shows) order. `max_seeds=1` keeps only the first of these, so
        # listing movies unconditionally first handed every one-seed movies-and-TV row to a film —
        # a TV watcher who turned cycling on had their row start naming a film from a month ago.
        leads = sorted((group[0] for group in (movies, shows) if group), key=lambda s: s.weight, reverse=True)
        lead_keys = {(s.tmdb_id, s.media_type) for s in leads}
        seeds = leads + [s for s in seeds if (s.tmdb_id, s.media_type) not in lead_keys]
    if not (movies and shows):
        return seeds[:max_seeds]  # single media type — nothing to balance
    per_type = max(1, max_seeds // 3)  # each present type keeps >= a third of the budget (if it has that many)
    # Keyed on (tmdb_id, media_type), the identity every other module uses, not object identity.
    reserved = {(s.tmdb_id, s.media_type) for s in movies[:per_type]} | {
        (s.tmdb_id, s.media_type) for s in shows[:per_type]
    }
    # Reserved seeds first, then the rest — but weight order is preserved WITHIN each group (both lists
    # are already weight-sorted), so a balanced watcher's ordering is unchanged; only a lopsided one's
    # minority-media seeds get promoted above the cutoff.
    ordered = [s for s in seeds if (s.tmdb_id, s.media_type) in reserved] + [
        s for s in seeds if (s.tmdb_id, s.media_type) not in reserved
    ]
    return ordered[:max_seeds]
