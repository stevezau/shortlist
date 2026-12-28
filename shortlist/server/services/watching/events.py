"""The play-event feed, and the question it exists to answer: was this in their row at the time?

Two halves.

**Ingest** pulls Plex's own play log into `watch_events`. One admin call, incremental on a stored
cursor, deduped on Plex's `historyKey`. It is the cheap half and the self-healing one — the log lives
on the server, so a week of Shortlist downtime costs nothing but latency.

**Attribution** answers, for a play at time T, whether the title was in a row that person could see at
T. That is the whole point: crediting a pick to the moment someone pressed play, rather than to the
state of their row now. Being watched is exactly what makes the engine DROP a title from a row, so
"is it in their row now" is false for precisely the titles that earned their credit.

Nothing here talks to Plex except `ingest_play_history`, and nothing here writes to Plex at all.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Collection as Among
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import batched

from loguru import logger
from sqlalchemy import Integer, cast, func, or_, select, true
from sqlalchemy.orm import Session

from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.models import SHARED_SLUG_PREFIX, TRAILER_SOURCE
from shortlist.engine.timestamps import as_utc
from shortlist.server.db.models import (
    Collection,
    Delivery,
    PickRow,
    RowDeliverySnapshot,
    User,
    WatchEvent,
    WatchSession,
)
from shortlist.server.services.watching.identity import (
    LOCAL_OWNER_ACCOUNT_ID,
    canonical_account_id,
    verified_owner_account_id,
)

#: Where the incremental read resumes from.
CURSOR_KEY = "sync.history_cursor"
#: How far behind the cursor each read starts. A device that was offline reports its plays days late
#: (78 hours seen), dated when they happened.
LATE_PLAY_DAYS = 14
#: A first read with no cursor. Six years of history exists; picks do not go back anywhere near that
#: far, so anything older can never be attributed to anything.
BACKFILL_DAYS = 90
#: Rating keys per IN clause, under SQLite's bound-parameter limit (32,766).
_KEYS_PER_QUERY = 500


#: `WatchEvent.source` of a row that is not this person playing the title: someone else's watch copied onto their
#: account, or a stand-in's trailer.
NOT_THEIR_PLAY = ("transfer", "trailer")


def _trailer_keys(plex) -> frozenset[int]:
    """ratingKeys of Agregarr trailer placeholders across the libraries (#151).

    A trailer-only title can sit in a row, and playing its trailer is not watching the pick. A library
    whose trailers cannot be read contributes none, so its plays are recorded as before.
    """
    keys: set[int] = set()
    for section in plex.sections():
        keys |= plex.placeholder_keys(section.key, section_kind(section)) or frozenset()
    return frozenset(keys)


def ingest_play_history(session: Session, plex, store, *, limit: int = 20000) -> int:
    """Pull new plays into `watch_events`. Returns how many rows were added.

    Idempotent by construction: `history_key` is unique, so re-reading an overlapping window inserts
    nothing. That matters because the cursor is deliberately rewound by :data:`LATE_PLAY_DAYS` — a play
    that reaches the log after we read past its date would otherwise be lost for ever, and the cost of
    re-asking is rows that collide on insert.

    Args:
        session: Open session; the caller commits.
        plex: A `PlexClient` (admin token — one call covers every account).
        store: `SettingsStore`, for the cursor.
        limit: Cap on a single read, so a first run cannot pull the entire log.
    """
    raw = store.get(CURSOR_KEY)
    since: datetime | None = None
    if isinstance(raw, str) and raw:
        try:
            since = as_utc(datetime.fromisoformat(raw)) - timedelta(days=LATE_PLAY_DAYS)
        except ValueError:
            logger.warning("watch-events: unreadable history cursor {!r}, backfilling instead", raw)
    if since is None:
        since = datetime.now(UTC) - timedelta(days=BACKFILL_DAYS)

    events = plex.play_history(since=since, limit=limit)
    if not events:
        return 0
    # PMS history uses the same local owner alias as active sessions. Resolve only at this
    # verified ingestion boundary; keep the raw parser and previously persisted evidence intact.
    owner_account_id = (
        verified_owner_account_id(session, plex)
        if any(e.plex_account_id == LOCAL_OWNER_ACCOUNT_ID for e in events)
        else None
    )

    known = {
        key
        for (key,) in session.query(WatchEvent.history_key)
        .filter(WatchEvent.history_key.in_([e.history_key for e in events if e.history_key]))
        .all()
    }
    # A key-less event needs its own identity or the deliberate cursor rewind duplicates it
    # on every sync — SQLite allows unlimited NULLs in a UNIQUE column, so the constraint does not
    # catch it. `_play_event` does permit `history_key=None`, so this path is contemplated.
    keyless = {
        (account, rating_key, viewed)
        for account, rating_key, viewed in session.query(
            WatchEvent.plex_account_id, WatchEvent.rating_key, WatchEvent.viewed_at
        ).filter(WatchEvent.history_key.is_(None))
    }
    trailers = _trailer_keys(plex)
    # The owner pressed Remove, which erased these people's plays. Plex still lists them.
    erased = {account for (account,) in session.query(User.plex_account_id).filter(User.removed_at.isnot(None))}
    added = 0
    for event in events:
        if event.history_key and event.history_key in known:
            continue
        account_id = canonical_account_id(event.plex_account_id, owner_account_id)
        if account_id in erased:
            continue
        # Stored, so that a trailer replaced by the real title is not read again as a play of it.
        is_trailer = event.rating_key in trailers or event.show_rating_key in trailers
        original = (event.plex_account_id, event.rating_key, as_utc(event.viewed_at))
        natural = (account_id, event.rating_key, as_utc(event.viewed_at))
        # A prior keyless row may still carry unresolved local ID1. The overlapping cursor must
        # neither duplicate that old evidence under a new identity nor rewrite it retrospectively.
        if not event.history_key and (original in keyless or natural in keyless):
            continue
        session.add(
            WatchEvent(
                plex_account_id=account_id,
                rating_key=event.rating_key,
                show_rating_key=event.show_rating_key,
                media_type=event.media_type,
                viewed_at=event.viewed_at,
                source="trailer" if is_trailer else "history",
                history_key=event.history_key,
            )
        )
        known.add(event.history_key)
        keyless.add(natural)
        added += not is_trailer

    # The cursor only ever moves FORWARD, to the newest play seen: `since` is a lower bound and the read is
    # newest-first, so a cursor parked at the oldest row of a full page would get the same page back.
    # CLAMPED to now. A PMS whose clock was ahead when it recorded a play — a NAS booting before NTP —
    # leaves one history row stamped in the future, and parking the cursor there means every later
    # read asks for `viewedAt >` a date that has not happened. The ingest then returns 0 for ever,
    # logs "0 new play(s)" as though all were well, and `if not events: return 0` means the cursor is
    # never re-examined. There is no UI to reset it.
    cursor = min(max(e.viewed_at for e in events), datetime.now(UTC))
    store.set(CURSOR_KEY, cursor.isoformat())
    logger.info("watch-events: {} new play(s) from the history log, cursor at {}", added, cursor.isoformat())
    return added


@dataclass(frozen=True)
class _StartEvent:
    """A session start, shaped like a `WatchEvent` so one scan can consider both."""

    plex_account_id: int
    viewed_at: datetime
    #: `(tmdb_id, media_type)` pairs, resolved before the event reaches the scan. Carried outright
    #: rather than as a rating key behind a flag — one field holding two id spaces is how the last
    #: key-space collision started.
    title_keys: frozenset[tuple[int, str]] = frozenset()


def played(session: Session, only: Among[int] | None = None) -> tuple[set[int], set[int]]:
    """The accounts and rating keys of every play a credit pass can scan, or of these Plex accounts' plays.

    What a pass has to look up, and no more: the pick and snapshot tables grow every night, and the pass
    runs each time anyone starts or stops a video.
    """
    floor = attribution_floor(session)
    accounts: set[int] = set()
    rating_keys: set[int] = set()
    for model, when in ((WatchEvent, WatchEvent.viewed_at), (WatchSession, WatchSession.started_at)):
        query = session.query(model.plex_account_id, model.rating_key, model.show_rating_key).distinct()
        if floor is not None:
            query = query.filter(when >= floor)
        if only is not None:
            query = query.filter(model.plex_account_id.in_(only))
        for account_id, rating_key, show_rating_key in query:
            accounts.add(account_id)
            rating_keys.update(k for k in (rating_key, show_rating_key) if k)
    return accounts, rating_keys


def delivery_snapshots(session: Session, only: Among[int] | None = None) -> list[RowDeliverySnapshot]:
    """Every delivery snapshot, oldest first, or the shared rows' and these Plex accounts' own."""
    query = session.query(RowDeliverySnapshot)
    if only is not None:
        theirs = select(User.id).where(User.plex_account_id.in_(only))
        query = query.filter(or_(RowDeliverySnapshot.shared.is_(True), RowDeliverySnapshot.user_id.in_(theirs)))
    return query.order_by(RowDeliverySnapshot.delivered_at, RowDeliverySnapshot.id).all()


def _delivered(session: Session, rating_keys: set[int] | None) -> Iterator[dict]:
    """The picks of every delivery snapshot, oldest first; only those with one of these rating keys, or all when None.

    SQLite reads the JSON, because loading every record to keep a few picks takes seconds on a big server.
    """
    pick = func.json_each(RowDeliverySnapshot.picks).table_valued("value")
    fields = [
        func.json_extract(pick.c.value, f"$.{name}").label(name) for name in ("rating_key", "tmdb_id", "media_type")
    ]
    query = (
        session.query(*fields)
        .select_from(RowDeliverySnapshot)
        .join(pick, true())
        .order_by(RowDeliverySnapshot.delivered_at, RowDeliverySnapshot.id)
    )
    if rating_keys is not None:
        # One JSON list, not bound values in batches: each batch would read every record again.
        keys = func.json_each(json.dumps(sorted(rating_keys))).table_valued("value", name="keys")
        query = query.filter(cast(fields[0], Integer).in_(select(keys.c.value)))
    return (row._asdict() for row in query)


def tmdb_by_rating_key(
    session: Session,
    rating_keys: Among[int] | None = None,
    snapshots: list[RowDeliverySnapshot] | None = None,
) -> dict[int, tuple[int, str]]:
    """Plex rating key -> `(tmdb_id, media_type)`, learned from the picks that carry both.

    Everything downstream keys on TMDB ids rather than rating keys, and this is why. A pick CARRIED
    FORWARD from a previous run is persisted with `rating_key = 0`: `context_builder._previous_picks`
    rebuilds it from the database with a placeholder and delivery remaps it to the library's real key,
    which never gets written back. On a real server that is **110,801 of 158,737 picks —
    70%**, and 3,122 of the 4,539 in the current delivery.

    So matching a watch event to a row on `rating_key` is blind to two thirds of what is actually on
    people's shelves.

    A title keeps its TMDB id across every delivery, and its FIRST delivery carries the real rating
    key — so this map is built once from the rows that have both, and answers for all the rest.

    The MEDIA TYPE travels with the id and is not optional. TMDB namespaces ids per type: movie 1399
    and show 1399 are different titles, both sequences start at 1, and they overlap heavily. Keying on
    the bare number is the same key-space collision as keying on a rating key, one layer down — a play
    of the film would credit the series, stamp its percentage onto it, and could mark it finished.

    Args:
        session: Open session.
        rating_keys: Only these keys, or every key when None.
        snapshots: every delivery snapshot, when the caller has already read them all.
    """
    query = (
        session.query(PickRow.rating_key, PickRow.tmdb_id, PickRow.media_type)
        # Playing a trailer stand-in is not watching the title.
        .filter(PickRow.rating_key != 0, PickRow.tmdb_id.isnot(None), PickRow.sources != TRAILER_SOURCE)
        .distinct()
    )
    if rating_keys is not None and not rating_keys:
        return {}
    queries = (
        [query]
        if rating_keys is None
        else [query.filter(PickRow.rating_key.in_(some)) for some in batched(sorted(rating_keys), _KEYS_PER_QUERY)]
    )
    found = {rating_key: (tmdb_id, media_type) for some in queries for rating_key, tmdb_id, media_type in some}
    wanted = None if rating_keys is None else set(rating_keys)
    delivered = (
        (pick for row in snapshots for pick in row.picks) if snapshots is not None else _delivered(session, wanted)
    )
    for pick in delivered:
        if pick.get("rating_key") and pick.get("tmdb_id") and pick.get("media_type") in ("movie", "show"):
            rating_key = int(pick["rating_key"])
            if wanted is None or rating_key in wanted:
                found[rating_key] = (int(pick["tmdb_id"]), pick["media_type"])
    return found


class RowMembership:
    """Delivered membership at playback time, independent of disposable run logs.

    Current ledger guards still refuse removed rows. A title rotated out of a still-live row
    may earn a late credit for a play inside its earlier delivery interval.

    `snapshots` is `delivery_snapshots` when the caller has already read them. `accounts` limits
    personal rows to those Plex accounts; None holds everyone's.
    """

    def __init__(
        self,
        session: Session,
        snapshots: list[RowDeliverySnapshot] | None = None,
        accounts: Among[int] | None = None,
    ) -> None:
        enabled = {slug for (slug,) in session.query(Collection.slug).filter(Collection.enabled.is_(True))}
        ledger = {(d.user_slug, d.collection_slug, d.library_key): d.rating_key for d in session.query(Delivery)}
        people = session.query(User).filter(User.removed_at.is_(None))
        if accounts is not None:
            people = people.filter(User.plex_account_id.in_(accounts))
        users = {u.id: u for u in people}
        self._per_person: dict[int, list[RowDeliverySnapshot]] = defaultdict(list)
        self._shared: list[RowDeliverySnapshot] = []
        self._shared_titles: dict[tuple[int, str], str] = {}
        for row in delivery_snapshots(session) if snapshots is None else snapshots:
            if row.collection_slug not in enabled:
                continue
            current_key = ledger.get((row.user_slug, row.collection_slug, row.library_key))
            if current_key is None or (row.ended_at is None and current_key != row.rating_key):
                continue
            if row.shared:
                if row.user_slug != f"{SHARED_SLUG_PREFIX}_{row.collection_slug}":
                    continue
                self._shared.append(row)
                for pick in row.picks:
                    key = self._key(pick)
                    if key is not None:
                        self._shared_titles[key] = str(pick.get("title") or "")
            else:
                user = users.get(row.user_id)
                if user is not None and user.slug == row.user_slug:
                    self._per_person[user.id].append(row)

    @staticmethod
    def _key(pick: dict) -> tuple[int, str] | None:
        if pick.get("tmdb_id") and pick.get("media_type") in ("movie", "show"):
            return int(pick["tmdb_id"]), pick["media_type"]
        return None

    @classmethod
    def _contains(cls, row: RowDeliverySnapshot, keys: set[tuple[int, str]], when: datetime) -> bool:
        return (
            row.delivered_at <= when
            and (row.ended_at is None or when < row.ended_at)
            and bool(keys & {key for pick in row.picks if (key := cls._key(pick)) is not None})
        )

    def visible_rows(self, user: User, keys: set[tuple[int, str]], when: datetime) -> list[str]:
        """Personal rows showing this title to this person at the supplied play time."""
        return sorted(
            {
                row.collection_slug
                for row in self._per_person.get(user.id, [])
                if self._contains(row, keys, as_utc(when))
            }
        )

    def visible_shared_rows(self, user: User, keys: set[tuple[int, str]], when: datetime) -> list[str]:
        """Shared rows whose recorded audience could see the title at the supplied play time."""
        return sorted(
            {
                row.collection_slug
                for row in self._shared
                if self._contains(row, keys, as_utc(when))
                and (row.audience is None or user.plex_account_id in row.audience)
                and user.plex_account_id not in row.muted
            }
        )

    def shared_pool(self) -> set[tuple[int, str]]:
        """All typed titles carried by retained shared delivery intervals."""
        return set(self._shared_titles)

    def shared_title(self, key: tuple[int, str]) -> str:
        """The newest recorded display title for a shared pick."""
        return self._shared_titles.get(key, "")


def attribution_floor(session: Session) -> datetime | None:
    """The oldest moment any event could still be attributed to anything.

    Nothing before the first pick we hold can be credited — there was no row to have been in — so
    every scan below is bounded by it. It also keeps `event_credits` from re-reading the entire event
    log on every reconcile, six times a day, against a table with no ceiling: 6,303 rows after one
    ingest on a real server, and growing by ~100 a day for ever.

    It is not only speed. The floor is the oldest pick row, while membership is read from
    `RowDeliverySnapshot.delivered_at`, which can be older, so removing a filter that applies this bound
    changes what gets credited. It has been shown to:

    * mint a shared-row credit from a play that predates every pick (`scan_plays`, `_session_starts`);
    * flip an abandonment into "finished", because `session_progress` returns the MAX percentage
      across all sittings and an ancient 95% sitting then outranks a recent 10% one;
    * suppress a withdrawal, since `scan_plays` also builds the `observed` set that
      `_withdraw_unwatched` refuses to touch.

    Pinned by `TestTheAttributionFloorIsCorrectnessNotJustSpeed`.
    """
    oldest = session.query(func.min(PickRow.created_at)).scalar()
    return oldest


def title_keys(row: WatchEvent | WatchSession, tmdb_of: dict[int, tuple[int, str]]) -> set[tuple[int, str]]:
    """The `(tmdb_id, media_type)` keys a play resolves to, through the episode's own key and its show's."""
    return {tmdb_of[k] for k in (row.rating_key, row.show_rating_key) if k and k in tmdb_of}


def _session_starts(
    session: Session,
    since: datetime | None = None,
    tmdb_of: dict[int, tuple[int, str]] | None = None,
    only: Among[int] | None = None,
) -> list[tuple[WatchSession, set[tuple[int, str]]]]:
    """Every session row with the title keys it resolves to — one entry per SITTING.

    The credit scan needs each sitting on its own, because membership is asked of the moment: a first
    sitting before the row existed says nothing about a second one that happened while the row was
    showing it.

    `tmdb_of` is passed in by the reconcile so the map is built ONCE per pass. Built here when absent,
    which keeps the function callable on its own.
    """
    tmdb_of = tmdb_by_rating_key(session) if tmdb_of is None else tmdb_of
    query = session.query(WatchSession)
    if since is not None:
        query = query.filter(WatchSession.started_at >= since)
    if only is not None:
        query = query.filter(WatchSession.plex_account_id.in_(only))
    out: list[tuple[WatchSession, set[tuple[int, str]]]] = []
    for row in query.all():
        keys = title_keys(row, tmdb_of)
        if keys:
            out.append((row, keys))
    return out


def session_progress(
    session: Session,
    since: datetime | None = None,
    tmdb_of: dict[int, tuple[int, str]] | None = None,
    only: Among[int] | None = None,
) -> dict[tuple[int, int, str], tuple[datetime, int | None]]:
    """`(plex_account_id, tmdb_id, media_type)` -> the earliest start we saw, and the furthest they got.

    The furthest across ALL sittings, not the last one: four sittings of one episode reaching 9%, 15%,
    57% and 100% is one watch that finished, and only the maximum says so. The earliest START is what
    the credit hangs on, because that is the moment the row was doing its job.

    Keyed by TMDB id AND media type, never by rating key: a carried-forward pick's `rating_key` is 0
    (70% of rows on a real server), and the type is required because TMDB namespaces its ids.
    """
    out: dict[tuple[int, int, str], tuple[datetime, int | None]] = {}
    for row, keys in _session_starts(session, since, tmdb_of, only):
        for tmdb_id, media_type in keys:
            slot = (row.plex_account_id, tmdb_id, media_type)
            started = row.started_at
            # A SERIES gets no percentage from a session, only the start. `row.percent` is how far
            # through that EPISODE they got, and the pick it resolves to is the whole show — so one
            # full episode of a sixty-episode series arrived as `max_percent = 100`, which the report
            # then rendered as "stops at 100%" and filed under 75%+. The dashboard would have stated,
            # as fact, that people abandon the show near the end when they quit after episode one.
            # NULL already means "we do not know how far", which is the truth here.
            percent = None if media_type == "show" else row.percent
            if slot not in out:
                out[slot] = (started, percent)
                continue
            prev_started, prev_percent = out[slot]
            out[slot] = (
                min(prev_started, started),
                max((p for p in (prev_percent, percent) if p is not None), default=None),
            )
    return out


def scan_plays(
    session: Session, tmdb_of: dict[int, tuple[int, str]] | None = None, only: Among[int] | None = None
) -> list[tuple[int, datetime, set[tuple[int, str]]]]:
    """Every credit-bearing play, oldest first: `(plex_account_id, when, resolved title keys)`. `only` limits it to
    these Plex accounts.

    One scan, two consumers — `event_credits` (personal rows) and `shared_credits` (shared rows) —
    because the sources, the key resolution and the ordering must be identical for the two to agree
    about what happened when. They differ only in which pool of titles they match against.

    A START is evidence a completion cannot be: someone who plays twenty minutes of a film and gives
    up never appears in Plex's history log at all, and by the time they finish it four days later the
    row has moved on. Sessions are folded in as first-class events so the credit lands on the moment
    the row worked.
    """
    # Everything below works in TMDB ids. A watch event carries a Plex rating key, and 70% of pick
    # rows carry `rating_key = 0` — see `tmdb_by_rating_key` for why — so the rating key is only
    # useful as a way to LOOK UP the tmdb id, never as the thing to match on.
    tmdb_of = tmdb_by_rating_key(session) if tmdb_of is None else tmdb_of
    floor = attribution_floor(session)
    # EVERY sitting, not just the earliest. `session_progress` collapses a title to its first start —
    # right for reporting a percentage, wrong here: once someone had any session predating the row, the
    # title could never be start-credited again, however many times they played it OFF the row
    # afterwards. That is exactly the population this feature exists to measure, because a partial
    # watch sets no Plex flag, so the engine keeps recommending it and there is no history-log row to
    # fall back on.
    starts = [
        _StartEvent(
            plex_account_id=row.plex_account_id,
            viewed_at=row.started_at,
            title_keys=frozenset(keys),
        )
        for row, keys in _session_starts(session, floor, tmdb_of, only)
    ]
    # `source='transfer'` rows are somebody ELSE's watches, copied onto this account by the
    # watching-account transfer to carry the true dates across. They are real watches for
    # recommendation purposes — recency, seeds, the already-watched filter — but they are NOT this
    # person pressing play on a Shortlist row, and every one of them predates the row that would be
    # credited. Counting them would mint credits for rows that did nothing, inflate
    # `row_effectiveness`, and (through `_CreditInputs.observed`) make those credits impossible to
    # withdraw afterwards.
    events = session.query(WatchEvent).filter(WatchEvent.source.not_in(NOT_THEIR_PLAY))
    if floor is not None:
        events = events.filter(WatchEvent.viewed_at >= floor)
    if only is not None:
        events = events.filter(WatchEvent.plex_account_id.in_(only))

    out: list[tuple[int, datetime, set[tuple[int, str]]]] = []
    for event in sorted([*events.all(), *starts], key=lambda e: e.viewed_at):
        # BOTH keys, resolved to `(tmdb_id, media_type)`: a pick for a series stores the show, the log
        # reports the episode played, and on real history 46 of 78 matches were reachable only via the
        # show. A session arrives already resolved.
        keys = set(event.title_keys) if isinstance(event, _StartEvent) else title_keys(event, tmdb_of)
        if keys:
            out.append((event.plex_account_id, event.viewed_at, keys))
    return out


def event_credits(
    session: Session,
    membership: RowMembership,
    scan: list[tuple[int, datetime, set[tuple[int, str]]]] | None = None,
) -> dict[tuple[int, int, str], tuple[datetime, frozenset[str]]]:
    """`(user_id, tmdb_id, media_type)` -> the EARLIEST play that a row can be credited for.

    Earliest, not latest, on purpose. The credit belongs to the moment the row got them to press play;
    a rewatch three weeks later is not when the recommendation worked, and taking the newest event
    would file the hit in the wrong week of the trend chart for ever.

    The join runs through `picks`, which is what turns a Plex rating key into the `(tmdb_id,
    media_type)` pair the reconcile keys on. Both of an episode's keys are tried: a pick for a series
    stores the SHOW's key while the log reports the episode played, and on 30 days of real history 46
    of 78 matches were reachable only that way.
    """
    users = {u.plex_account_id: u for u in session.query(User).filter(User.removed_at.is_(None)).all()}
    if not users:
        return {}

    scan = scan_plays(session) if scan is None else scan
    # Only the people the scan names: the picks table is the largest in the schema and is never pruned.
    players = [users[account_id].id for account_id in {account_id for account_id, _, _ in scan} if account_id in users]
    owned: dict[int, set[tuple[int, str]]] = defaultdict(set)
    for user_id, tmdb_id, media_type in (
        session.query(PickRow.user_id, PickRow.tmdb_id, PickRow.media_type)
        .filter(PickRow.user_id.in_(players))
        .distinct()
    ):
        owned[user_id].add((tmdb_id, media_type))

    out: dict[tuple[int, int, str], tuple[datetime, frozenset[str]]] = {}
    for account_id, when, keys in scan:
        user = users.get(account_id)
        if user is None:
            continue
        titles = keys & owned.get(user.id, set())
        if not titles:
            continue
        # Per key, not per event, matching `shared_credits`. One play resolves to as many as two keys
        # (the episode's and its show's), and asking membership with the whole set lets one title's
        # membership carry the other's credit. Only reachable when Plex has reused a metadata id, but
        # it costs nothing to ask the precise question.
        for tmdb_id, media_type in titles:
            rows = membership.visible_rows(user, {(tmdb_id, media_type)}, when)
            if not rows:
                continue
            slot = (user.id, tmdb_id, media_type)
            # The ROWS come out with the credit. `visible_rows` works out exactly which shelves were
            # showing the title, and throwing that away meant the stamp went onto every pick for the
            # person+title — including rows that had dropped it days earlier. `row_effectiveness`
            # filters on `collection_slug`, so those rows' hit rates were inflated by a play their
            # shelf could not have caused.
            if slot not in out or when < out[slot][0]:
                out[slot] = (when, frozenset(rows))
    return out


def shared_credits(
    session: Session,
    membership: RowMembership,
    scan: list[tuple[int, datetime, set[tuple[int, str]]]] | None = None,
) -> dict[tuple[int, str, int, str], datetime]:
    """`(user_id, row slug, tmdb_id, media_type)` -> the earliest play credited to that shared row.

    The twin of `event_credits`, and separate from it for one reason: the title pool. `event_credits`
    matches a play against the titles that person has a `picks` row for, and a shared row writes none
    — so every shared-row watch fell out of that intersection before membership was ever consulted.
    Here the pool is every title a live shared row has carried, and membership is asked of
    `visible_shared_rows`, which additionally tests the delivery snapshot's audience and mutes.

    Earliest play, same as `event_credits`: the credit belongs to the moment the row got them to press
    play, not to a rewatch three weeks later.
    """
    users = {u.plex_account_id: u for u in session.query(User).filter(User.removed_at.is_(None)).all()}
    pool = membership.shared_pool()
    if not users or not pool:
        return {}

    # Keyed PER ROW, not per title. Two shared rows can carry the same title in different windows, and
    # each must keep its OWN earliest qualifying play: an earlier structure kept one timestamp per
    # title and unioned the rows, so a row that only started showing the title later inherited the
    # earlier play's date and was credited for a play made before it carried it.
    out: dict[tuple[int, str, int, str], datetime] = {}
    for account_id, when, keys in scan_plays(session) if scan is None else scan:
        user = users.get(account_id)
        if user is None:
            continue
        titles = keys & pool
        if not titles:
            continue
        # Per key, not per event: an episode play resolves to both the episode's and the show's keys,
        # and two shared rows can hold one each. Asking with the whole set would credit both rows for
        # whichever title either of them had.
        for key in titles:
            for slug in membership.visible_shared_rows(user, {key}, when):
                slot = (user.id, slug, *key)
                if slot not in out or when < out[slot]:
                    out[slot] = when
    return out
