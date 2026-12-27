"""The watched-title cache: read the PMS, keep each person's watched set in SQLite.

The watched set drives every recommendation and the dashboard's hit rate. Every sync and every run reads each
library in full (issue #108); the cache lets the pages that show the set answer without asking Plex.

**Un-watching.** Only a complete read deletes, and only when it PROVES it covered the whole library
(`WatchedRead.covers_window`): a truncated walk looks identical to one that finished. Two more limits:

* a pass that would drop more than half of what a library's read can speak for (`len(deletable) * 2 > cached`)
  asks the server a second time first;
* a watch is dropped only while its title is still on the server as a real item (`OnServer`), or when it
  is a play of an Agregarr trailer. A film that was deleted, or that is there only as a trailer, keeps its
  real watch, or it would be recommended again (#226);
* whole libraries removed from the server are swept by `forget_dead_sections`, which a section read
  cannot do, since it only ever replaces sections it successfully read. A watch of a title that is no
  longer a real item anywhere survives that sweep too.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from loguru import logger
from sqlalchemy import func
from sqlalchemy.orm import Session

from shortlist.engine.clients.plex_pms import FUTURE_WATCH_TOLERANCE, UNDATED, WatchedRead, is_undated
from shortlist.engine.models import MediaType, UserProfile, WatchedItem, is_human_rating
from shortlist.server.db.models import WatchedTitle, WatchEvent, WatchSyncState, utcnow
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.watching.on_server import OnServer

#: How far Plex's clock may be ahead of this host's before a copy's own scrobble reads as a later watch.
COPY_CLOCK_SKEW = timedelta(minutes=5)

#: The section key of a watch kept from a library the replacement Plex server has no match for. No server has it.
PREVIOUS_SECTION = "previous-"


@dataclass
class SyncOutcome:
    """What one section's sync actually cost, for the run log."""

    section_key: str
    fetched: int
    total: int


class WatchCache:
    """Reads the PMS into `watched_titles`, and answers "what has this person watched?" from it."""

    # -- reading ------------------------------------------------------------------------

    def watched_set(self, session: Session, user_id: int) -> list[WatchedItem]:
        """This person's cached watched titles, newest first.

        Ordered by the TRUE watch date — `source_viewed_at` while it holds a copied one, else what
        Plex reported. Seeds come off the front of this list, so ordering by the Plex date alone
        would rank a transferred history by the day it was scrobbled rather than by when the person
        actually watched anything. See `WatchedTitle.source_viewed_at`.
        """
        rows = (
            session.query(WatchedTitle)
            .filter(WatchedTitle.user_id == user_id)
            .order_by(func.coalesce(WatchedTitle.source_viewed_at, WatchedTitle.viewed_at).desc())
            .all()
        )
        return [_to_item(row) for row in rows]

    def unreported_set(self, session: Session, user_id: int) -> list[WatchedItem]:
        """The cached watches no Plex read can return (see `_from_plex`)."""
        rows = session.query(WatchedTitle).filter(WatchedTitle.user_id == user_id)
        return [_to_item(row) for row in rows if not _from_plex(row)]

    # -- writing ------------------------------------------------------------------------

    def sync_section(
        self,
        session: Session,
        user: UserProfile,
        user_id: int,
        section_key: str,
        media_type: MediaType,
        read: Callable[[], WatchedRead | list[WatchedItem]],
        *,
        library: str = "",
        repair_dates=None,
        on_server: OnServer | None = None,
        now: datetime | None = None,
    ) -> SyncOutcome:
        """Bring one (person, library) up to date. `read()` performs the PMS call, a read of the whole library.

        `read` may return a `WatchedRead` (what the PMS client gives back) or a bare list of items.
        A bare list carries no coverage claim, so it never deletes — see `_read_items`.

        Args:
            library: The library's display name, for the watched page to group and filter on. Blank
                from a caller that doesn't know it, which never CLEARS a name already on record —
                see `_upsert`.
            repair_dates: ``f(show_keys) -> {rating_key: datetime}`` — the real watch date for shows
                Plex re-counted without re-dating (see `_shows_plex_recounted_but_did_not_redate`).
                Optional: without it those shows keep their stale date, which is what happened before
                this existed. Called at most once per section, and only when something actually
                changed, so a quiet night makes no request at all.
            on_server: What the person's libraries hold now, or None when that could not be read. A
                cached watch the read did not return is deleted only if it is an un-watch of a title
                still on the server, or a trailer play (see `_unwatched`). Without it nothing is deleted.
        """
        now = now or utcnow()
        state = _state(session, user_id, section_key)

        items, covers_window = _read_items(read())
        # Loaded once, after the HTTP read: a query per title would hold the cache's write lock for as many
        # round trips as the library has watched titles. Kept in step with every insert and delete below.
        rows, unmatched = _rows_with_unmatched(session, user_id, section_key, media_type)
        if repair_dates is not None:
            items = _repair_stale_show_dates(rows, section_key, items, repair_dates)

        # TWO conditions before this section may be REPLACED: cached titles the read did not return are
        # deleted. It is the only path here that destroys watch history, every sync may take it (issue #108), and
        # each condition answers a way it has been shown to go wrong:
        #
        # * `covers_window` — a PMS that omits `totalSize` and caps the container answers a short
        #   page with a 200, indistinguishable from "they un-watched all of it".
        # * a SECOND read agreeing, when the first would delete most of the section. `covers_window`
        #   is derived from the same response it validates, so a server that under-reports
        #   `totalSize` proves itself complete — and `totalSize="0"` is the extreme of that, erasing
        #   the section outright while reporting success. One extra request, only on the rare pass
        #   that would drop half a library, is the same shape as plex-safety rule 4's second read
        #   before an orphan delete. A server lying CONSISTENTLY still defeats it; a transient short
        #   answer, which is the realistic failure, does not.
        replace = covers_window
        refused_by_confirm = False
        if replace:
            candidates = _unreturned(rows, items)
            deletable = _unwatched(candidates, on_server)
            cached = sum(1 for row in rows.values() if _from_plex(row))
            # Judged on what would actually be deleted: a cached watch the sync keeps is not a loss.
            if len(deletable) * 2 > cached:
                items, replace, deletable = _confirm_shrink(
                    read,
                    items,
                    cached,
                    user.username,
                    section_key,
                    lambda fresh: _unwatched(_unreturned(rows, fresh), on_server),
                )
                refused_by_confirm = not replace
        if replace:
            # Delete what the read did NOT return (the un-watches) rather than deleting the section and
            # rebuilding it: a quiet night then writes nothing.
            #
            # Copied rows Plex was never told of are exempt (see `_from_plex`): no read can return them.
            if on_server is None:
                logger.warning(
                    "watch cache: {} section {}: could not tell which titles are still on the server, so {} "
                    "watch(es) the read did not return are kept",
                    user.username,
                    section_key,
                    len(candidates),
                )
            else:
                _delete(session, deletable, user.username, section_key)
                for row in deletable:
                    del rows[row.rating_key]
        elif not refused_by_confirm:
            # Only for genuine unproven coverage. `_confirm_shrink` has already said its piece, and
            # adding this line after it sent the operator hunting a `totalSize` problem that isn't
            # there — the read DID prove coverage; a second read disagreed with it.
            logger.warning(
                "watch cache: {} section {} — the complete read could not prove it saw the whole "
                "library, so this sync tops up without deleting",
                user.username,
                section_key,
            )

        for item in items:
            _upsert(session, user_id, section_key, media_type, item, library, rows=rows)
        session.flush()
        taken_over = _take_over_kept(session, user, [*rows.values(), *unmatched], media_type, items, rows, on_server)
        for row in taken_over:
            if row.section_key == section_key:
                del rows[row.rating_key]
        if taken_over:
            logger.info(
                "watch cache: {} section {}: dropped {} kept watch(es) the server now reports itself",
                user.username,
                section_key,
                len(taken_over),
            )

        total = len(rows)
        if state is None:
            state = WatchSyncState(user_id=user_id, section_key=section_key)
            session.add(state)
        # Only a PROVEN complete read stamps `last_full_at`: it records the READ, not the deletion.
        if covers_window:
            state.last_full_at = now
        else:
            state.last_incremental_at = now
        state.item_count = total
        session.flush()

        logger.debug(
            "watch cache: {} section {} -> {} fetched, {} cached",
            user.username,
            section_key,
            len(items),
            total,
        )
        return SyncOutcome(section_key=section_key, fetched=len(items), total=total)

    def forget_dead_sections(
        self,
        session: Session,
        user_id: int,
        live_section_keys: set[str],
        on_server: Mapping[MediaType, OnServer | None],
    ) -> int:
        """Drop cached titles and cursors for libraries the server no longer has.

        Nothing else ever removes these. A sync only replaces sections it successfully
        READ, so a library deleted from the PMS leaves its rows behind for ever — still counted in the
        watched set, still suppressing recommendations, for titles that no longer exist.

        NOT the same as a library someone simply isn't shared. That one raises `SectionNotShared`, is
        expected on every sync for every library a person doesn't have, and their history for it is
        still true — so it is deliberately left alone. Only libraries gone SERVER-wide are swept.

        The `WatchSyncState` goes with the titles, so nothing still claims the library was read.

        A watch is dropped with its library only when its title is a real item in a library this person
        can read, since the normal sync reads that copy. A row with a ``source_viewed_at`` is copied watch
        history that sync may not be able to read back, so it is kept too. A title that left
        the server, or is there only as an Agregarr placeholder, keeps its watch or it would be recommended
        again (#226). With no answer for the row's media type (``on_server`` None or missing), nothing of
        that type is dropped.

        Args:
            session: The open session.
            user_id: Whose cache.
            live_section_keys: The libraries the server still has.
            on_server: What this person's libraries hold now, per media type; None is "could not tell".

        Returns the number of cached titles dropped.
        """
        if not live_section_keys:
            # An empty library list is far likelier a PMS blip than a server with no libraries, and
            # acting on it would wipe every cached watch for this person. Do nothing.
            return 0
        dead = (
            session.query(WatchedTitle)
            .filter(WatchedTitle.user_id == user_id, WatchedTitle.section_key.notin_(live_section_keys))
            .all()
        )
        dropped = 0
        for row in dead:
            on_server_now = on_server.get(MediaType(row.media_type))
            if row.source_viewed_at is None and on_server_now is not None and _title_is_on_server(row, on_server_now):
                session.delete(row)
                dropped += 1
        session.query(WatchSyncState).filter(
            WatchSyncState.user_id == user_id, WatchSyncState.section_key.notin_(live_section_keys)
        ).delete(synchronize_session=False)
        if dropped:
            session.flush()
            logger.info("watch cache: dropped {} cached title(s) from libraries no longer on the server", dropped)
        return dropped


def _section_rows(session: Session, user_id: int, section_key: str) -> dict[int, WatchedTitle]:
    """Every cached row of this (person, library), by rating key."""
    rows = session.query(WatchedTitle).filter(WatchedTitle.user_id == user_id, WatchedTitle.section_key == section_key)
    return {row.rating_key: row for row in rows}


def _rows_with_unmatched(
    session: Session, user_id: int, section_key: str, media_type: MediaType
) -> tuple[dict[int, WatchedTitle], list[WatchedTitle]]:
    """`_section_rows`, plus the watches kept from libraries the replacement server has no match for.

    One query, because every person's every library comes through here on every sync.
    """
    keys = (section_key, previous_section(media_type.value))
    found = (
        session.query(WatchedTitle).filter(WatchedTitle.user_id == user_id, WatchedTitle.section_key.in_(keys)).all()
    )
    rows = {row.rating_key: row for row in found if row.section_key == section_key}
    return rows, [row for row in found if row.section_key != section_key]


def previous_section(media_type: str) -> str:
    return f"{PREVIOUS_SECTION}{media_type}"


def as_kept(row: WatchedTitle, section_key: str) -> None:
    """Make `row` a watch a sync never deletes (see `_from_plex`), under the cache's "no key" identity."""
    row.source_viewed_at = row.viewed_at = row.source_viewed_at or row.viewed_at
    row.section_key = section_key
    row.rating_key = -row.tmdb_id


def acting_rating(ratings: Iterable[float | None]) -> float | None:
    """The one rating shown for a title's copies: the lowest a person typed, else the lowest."""
    rated = [rating for rating in ratings if rating is not None]
    return min([rating for rating in rated if is_human_rating(rating)] or rated, default=None)


def _take_over_kept(
    session: Session,
    user: UserProfile,
    kept: Iterable[WatchedTitle],
    media_type: MediaType,
    items: list[WatchedItem],
    rows: Mapping[int, WatchedTitle],
    on_server: OnServer | None,
) -> list[WatchedTitle]:
    """Delete the kept watches this read's own record of the title covers, so its plays are not counted twice.

    Returns the deleted rows.
    """
    if on_server is None:  # a trailer play can't be told from a watch
        return []
    live: dict[int, list[WatchedItem]] = {}
    for item in items:
        if item.tmdb_id and item.rating_key and item.rating_key not in on_server.placeholders:
            live.setdefault(item.tmdb_id, []).append(item)
    covered = []
    for row in kept:
        # Negative keys only: versions 1.2 to 1.7 left copied rows Plex can't report too, under real keys.
        if row.rating_key != -(row.tmdb_id or 0) or row.media_type != media_type.value or _from_plex(row):
            continue
        item = next((item for item in live.get(row.tmdb_id, ()) if _covers(item, row, media_type)), None)
        if item is not None:
            covered.append((row, item))
    if not covered:
        return []
    copied, last_copy = _history_copies(session, user.plex_account_id)
    deleted = []
    for row, item in covered:
        if item.rating_key in copied:
            continue  # undoing the copy deletes its record, and the person's own watch must outlive that
        if last_copy is not None and row.viewed_at < item.watched_at <= last_copy + COPY_CLOCK_SKEW:
            rows[item.rating_key].source_viewed_at = row.viewed_at  # Plex holds only the day of the copy
        session.delete(row)
        deleted.append(row)
    session.flush()
    return deleted


def _covers(item: WatchedItem, kept: WatchedTitle, media_type: MediaType) -> bool:
    """Whether the new server's record says everything the kept one does.

    One that says less leaves both, which every reader merges. So a film watched before and again since counts
    both plays.
    """
    if item.watched_at < kept.viewed_at:
        return False
    if is_human_rating(kept.user_rating) and not is_human_rating(item.user_rating):
        return False
    if media_type is MediaType.SHOW:
        return (item.viewed_leaf_count or 0) >= (kept.viewed_leaf_count or 0)
    return item.watch_count >= kept.watch_count


def _history_copies(session: Session, account_id: int) -> tuple[set[int], datetime | None]:
    """The titles "copy watch history" wrote for this account on this server, and when it last ran."""
    copies = (
        session.query(WatchEvent.rating_key, WatchEvent.show_rating_key, WatchEvent.created_at)
        .filter(WatchEvent.plex_account_id == account_id, WatchEvent.source == "transfer")
        .all()
    )
    # A copy made on a replaced server has its keys below zero, so it names nothing here.
    return {show or key for key, show, _ in copies}, max((made for *_, made in copies), default=None)


def _from_plex(row: WatchedTitle) -> bool:
    """Whether Plex knows this watch, so that a read which omits it says something.

    It does not know a row that carries one date in both columns. Two things make one: versions 1.2 to 1.7 could
    copy history without scrobbling, and replacing the Plex server keeps every watch this way (`as_kept`). Such a
    row is never deleted as un-watched, and never counted against the size of a library either, which would put
    the two sides of the shrink comparison on different populations. A scrobbled copy is dated the day of the
    copy by Plex, so its two dates differ and an un-watch drops it like any other.
    """
    return row.source_viewed_at is None or row.viewed_at != row.source_viewed_at


def _unreturned(rows: Mapping[int, WatchedTitle], items: list[WatchedItem]) -> list[WatchedTitle]:
    """The cached rows the read did not return: candidates for deletion."""
    # Keyed exactly as `_upsert` WRITES them, `_cache_key`, not `item.rating_key`: an item the PMS gave
    # no `ratingKey` is stored under its negated tmdb_id, so a set built from `rating_key` alone leaves
    # every such row out and they would all be candidates on every pass.
    keys = {_cache_key(item) for item in items}
    return [row for key, row in rows.items() if key not in keys and _from_plex(row)]


def _confirm_shrink(
    read,
    items: list[WatchedItem],
    cached: int,
    username: str,
    section_key: str,
    deletable: Callable[[list[WatchedItem]], list[WatchedTitle]],
) -> tuple[list[WatchedItem], bool, list[WatchedTitle]]:
    """Ask the server a second time before dropping most of a library.

    ``deletable(items)`` says which cached rows a read's ``items`` would delete.

    Returns `(items, replace, deletable)` — the CONFIRMING read's items and its rows when it agrees, so
    the delete acts on the fresher answer, and `replace=False` (with no rows) when it does not. A read
    that RAISES is a refusal: the likeliest real outcome here is a second full library read failing
    against a PMS that just answered short, and that is evidence against the first answer.
    """
    try:
        second, second_covers = _read_items(read())
    except Exception as e:
        log_failure(
            f"watch cache: {username} section {section_key}: the read returned {len(items)} of {cached} cached "
            "titles and the confirming read failed; keeping them rather than treating it as a mass un-watch",
            e,
            "WARNING",
        )
        return items, False, []
    # The same measure that fired the guard: what the second read would delete, not how long it is.
    # A read can be longer than the cache and still agree that most of it is gone.
    second_deletable = deletable(second)
    second_deletions = len(second_deletable)
    if second_covers and second_deletions * 2 > cached:
        logger.info(
            "watch cache: {} section {} — {} of {} cached titles are gone, confirmed by a second read",
            username,
            section_key,
            second_deletions,
            cached,
        )
        return second, True, second_deletable
    logger.warning(
        "watch cache: {} section {}: the read returned {} items against {} cached titles but a second "
        "read returned {}; keeping them rather than treating the first as a mass un-watch",
        username,
        section_key,
        len(items),
        cached,
        len(second),
    )
    # Keep whichever answer saw MORE — nothing is being deleted either way, and the richer read is
    # the better thing to upsert from.
    return (second if len(second) > len(items) else items), False, []


def _read_items(result) -> tuple[list[WatchedItem], bool]:
    """Normalise what `read()` handed back into (items, covers_window).

    A bare list is treated as NOT covering its window. That is the safe default and it is the honest
    one: a caller that returns a plain list has made no claim about how much of the window it read,
    and the only thing the flag gates is deletion. Test doubles and any future history source that
    yields plain items therefore top up without ever removing anything.
    """
    items = getattr(result, "items", result)
    return list(items), bool(getattr(result, "covers_window", False))


def _unwatched(rows: list[WatchedTitle], on_server: OnServer | None) -> list[WatchedTitle]:
    """The rows, out of those the read did not return, that may be deleted.

    A read that no longer returns a title means one of three things. It was un-watched, which needs the
    title to still exist as a real item. It was a play of an Agregarr trailer, which the read drops on
    purpose, so the row's rating key is a current placeholder's. Or it left the server: a deleted film's
    watch must survive, because Agregarr then adds a trailer for it, and Plex never carries the old watch
    onto that trailer (proven on PMS 1.43.6: a trailer edition and an S00E00 placeholder both read
    unwatched), so a forgotten watch has the film recommended again (#226).

    A row with no tmdb_id cannot be placed on the server, so it is deletable whenever the read did not
    return it.

    None is "could not tell", which deletes nothing.
    """
    if on_server is None:
        return []
    return [row for row in rows if _title_is_on_server(row, on_server) or row.rating_key in on_server.placeholders]


def _title_is_on_server(row: WatchedTitle, on_server: OnServer) -> bool:
    """Whether a cached watch's title is a real item on the server, or cannot be placed there (no tmdb_id).

    The rule `_unwatched` and the dead-library sweep share. `_unwatched` adds a placeholder's own rating
    key; the sweep never does, because a row from a gone library has no live key.
    """
    return row.tmdb_id is None or row.tmdb_id in on_server.titles


def _delete(session: Session, rows: list[WatchedTitle], username: str, section_key: str) -> None:
    """Delete `rows` and log what went."""
    for row in rows:
        session.delete(row)
    if rows:
        session.flush()
        logger.info(
            "watch cache: {} section {} — dropped {} un-watched title(s): {}",
            username,
            section_key,
            len(rows),
            ", ".join(row.title for row in rows[:5]),
        )


def _state(session: Session, user_id: int, section_key: str) -> WatchSyncState | None:
    return (
        session.query(WatchSyncState)
        .filter(WatchSyncState.user_id == user_id, WatchSyncState.section_key == section_key)
        .one_or_none()
    )


def _shows_plex_recounted_but_did_not_redate(rows: Mapping[int, WatchedTitle], items: list[WatchedItem]) -> set[int]:
    """Shows whose episode count went UP while the show's own date stood still.

    That combination has exactly one cause: the episodes were MARKED rather than played. Plex updates
    a show's own `lastViewedAt` when the show is played and not when its episodes are marked, so a
    series someone finishes by ticking "mark as watched" keeps whatever date it had — a partly-watched
    series finished today still reads as finished months ago (issue #108, reported after the first
    round of fixes).

    That date is not cosmetic: it is the recency half of a seed's weight, halving every ~45 days. A
    series marked watched today but dated two years ago weighs about zero, so it never seeds — the
    person finishes a show and Shortlist cannot use it to find them anything similar.

    Only titles with a PREVIOUS cached count qualify, and this is the load-bearing guard rather than
    an optimisation. A show being seen for the first time has no count to have risen from, so
    "it went up" would be true of every row on a first sync, a rebuilt cache, or a newly added
    library — and re-dating those to now would tell Shortlist that everything in a person's history
    was watched today. That is far worse than the stale date this repairs: a wrong OLD date makes one
    show seed weakly, a wrong NEW date makes their whole back catalogue seed at full strength.
    """
    counted = {
        item.rating_key: item for item in items if item.rating_key is not None and item.viewed_leaf_count is not None
    }
    if not counted:
        return set()
    stale: set[int] = set()
    for row in (rows[key] for key in counted if key in rows):
        item = counted[row.rating_key]
        if row.viewed_leaf_count is None or item.viewed_leaf_count <= row.viewed_leaf_count:
            continue  # nothing new was watched or marked
        # `viewed_at`, never `source_viewed_at`. The question here is whether the date PLEX reports
        # stood still, so it has to be compared against the last date Plex gave us. A transferred row
        # carries the ORIGINAL account's historical date in `source_viewed_at`, which is always older
        # than the replica's stamp — so mixing the two clocks made `item.watched_at > cached_date`
        # true every pass and a transferred account's marked-watched shows were silently never
        # repaired. `_to_item` still prefers `source_viewed_at`, so the transfer's true date keeps
        # winning everywhere it should.
        cached_date = row.viewed_at
        if cached_date is None or item.watched_at > cached_date:
            continue  # Plex moved the date too, so they PLAYED it and Plex is already right
        stale.add(row.rating_key)
    return stale


def _repair_stale_show_dates(
    rows: Mapping[int, WatchedTitle], section_key: str, items: list[WatchedItem], repair_dates
) -> list[WatchedItem]:
    """Give the shows Plex re-counted but did not re-date their real date, from their episodes.

    Never moves a date BACKWARDS. The episode answer replaces the show's date only when it is newer:
    a show can hold episodes watched long ago beside a recent play, and the show's own row is right
    in that case.

    Dates are best-effort. A failure here logs and returns the items untouched — they keep the stale
    date, which is exactly the behaviour before this existed, and no read is lost over it.
    """
    stale = _shows_plex_recounted_but_did_not_redate(rows, items)
    if not stale:
        return items
    try:
        dates = repair_dates(stale)
    except Exception as e:
        log_failure(
            f"watch cache: section {section_key}: could not date {len(stale)} re-counted show(s) from their episodes",
            e,
            "WARNING",
        )
        return items
    if not dates:
        return items
    out = []
    repaired = 0
    for item in items:
        # Gated on OUR `stale` set, not merely on what the callback returned. The "must have a
        # previous cached count" rule is computed here and is the one thing standing between this and
        # re-dating a whole back catalogue, so it is enforced here too rather than trusted to a
        # different module's key handling.
        when = dates.get(item.rating_key) if item.rating_key in stale else None
        if when is not None and when > item.watched_at:
            repaired += 1
            out.append(replace(item, watched_at=when))
        else:
            out.append(item)
    if repaired:
        logger.info(
            "watch cache: section {} — took the real watch date from the episodes of {} marked-watched show(s)",
            section_key,
            repaired,
        )
    return out


def _cache_key(item: WatchedItem) -> int | None:
    """The stable per-section identity to upsert on.

    Plex's `ratingKey` when there is one — it is the item's own id within the library. When there
    isn't (a source that doesn't report one), fall back to the NEGATED tmdb_id: real rating keys are
    always positive, so a negative can only ever be this fallback and the two can never collide.
    Without the fallback such a title is dropped, and the cache silently holds less than the direct
    read did.
    """
    if item.rating_key:
        return item.rating_key
    return -item.tmdb_id if item.tmdb_id else None


def _upsert(
    session: Session,
    user_id: int,
    section_key: str,
    media_type: MediaType,
    item: WatchedItem,
    library: str = "",
    *,
    rows: dict[int, WatchedTitle] | None = None,
) -> None:
    """Insert or refresh one title. Keyed on `rating_key`, which is Plex's own stable id within a
    section, so reading a title again updates its row rather than duplicating it.

    ``rows`` is the section's cache by that key, loaded here when the caller holds none. A row created here
    is added to it, because one read can list a title twice.
    """
    rating_key = _cache_key(item)
    if rating_key is None:
        # Nothing stable to key on at all. Dropping is right: an unkeyed row could never be updated
        # or deduped, so it would accumulate a fresh copy on every single sync.
        return
    if rows is None:
        rows = _section_rows(session, user_id, section_key)
    row = rows.get(rating_key)
    if row is None:
        row = rows[rating_key] = WatchedTitle(user_id=user_id, section_key=section_key, rating_key=rating_key)
        session.add(row)
    # BEFORE the assignments below overwrite it: the date guard needs to know whether anything new
    # was watched or marked since last time, and `viewed_leaf_count` is about to be replaced.
    previous_leaf_count = row.viewed_leaf_count
    row.tmdb_id = item.tmdb_id
    row.media_type = media_type.value
    # Only when the caller knows it. Writing "" unconditionally would let any caller that doesn't
    # pass a name (an older test, a future one-off backfill) silently blank a name already on record,
    # and the page would lose the library line until the next sync put it back.
    if library:
        row.library = library
    row.title = item.title or ""
    row.year = item.year
    row.watch_count = item.watch_count or 1
    # None, not 0: for a movie there are no episodes to count, which is not the same claim as
    # "none of its episodes were watched" — and the finished-show check reads these directly.
    row.viewed_leaf_count = item.viewed_leaf_count
    row.leaf_count = item.leaf_count
    # Written unconditionally, INCLUDING when it is None — an un-rating has to be able to clear the
    # column. Guarding this with `if item.user_rating is not None` would make a rating permanent:
    # someone who thumbs-downs a title and then changes their mind would keep the old value for ever,
    # and their row would stay quietly shaped by a judgement they withdrew.
    row.user_rating = item.user_rating
    # A WORSE date never overwrites a better one. Two ways that happens, and both put back the exact
    # symptom of #108 within a night, silently, with no other copy of the good value.
    #
    # 1. The epoch. A show marked watched has no `lastViewedAt` of its own and is dated from its
    #    newest watched episode; when that episode read fails the reader honestly degrades to 1970,
    #    and writing that here would rewrite a correct date back to "finished 20697d ago".
    #
    # 2. Plex's still-stale show date, on a quiet night. This is subtler and it defeated the repair
    #    entirely. `_repair_stale_show_dates` only fires while the count is RISING, and this function
    #    then persists the new count — so the next sync sees an unchanged count, does not repair, and
    #    Plex reports the same stale show date it always did. Writing it through reverted the repair
    #    after exactly one night, every night, for ever. An unchanged count means Plex has learnt
    #    nothing new about this show, so its date carries no new information and must not win.
    #
    # A FALLING count still writes through: that is an un-mark, and the date should follow it back.
    # And a cached date in the FUTURE is never "better": it was written before the reader stopped
    # believing such stamps (#162), and keeping it would pin that title as the newest watch for ever.
    # A first insert still records whatever it has, epoch included — it is all that is known.
    incoming = item.watched_at or utcnow()
    cached = row.viewed_at
    keep_cached = (
        cached is not None
        and incoming < cached
        and cached <= utcnow() + FUTURE_WATCH_TOLERANCE
        and (
            is_undated(incoming)
            or (
                media_type is MediaType.SHOW
                and previous_leaf_count is not None
                and item.viewed_leaf_count == previous_leaf_count
            )
        )
    )
    if not keep_cached and cached != incoming:
        # A date Plex moved FORWARD on a copied row is the person watching it themselves, so the copied date stops
        # standing for it. `stamp_true_dates` puts it back when the newer date was only a repeat copy's write.
        if cached is not None and incoming > cached + COPY_CLOCK_SKEW:
            row.source_viewed_at = None
        row.viewed_at = incoming


def _to_item(row: WatchedTitle) -> WatchedItem:
    return WatchedItem(
        title=row.title,
        media_type=MediaType(row.media_type),
        # The true date, not the scrobble date — same reason `watched_set` orders on it. Everything
        # downstream (recency windows, "because you recently watched X") reads this field.
        watched_at=row.source_viewed_at or row.viewed_at or UNDATED,
        tmdb_id=row.tmdb_id,
        year=row.year,
        # The negative fallback key is ours, not Plex's — hand back None rather than a rating key
        # that would 404 against the PMS.
        rating_key=row.rating_key if row.rating_key > 0 else None,
        watch_count=row.watch_count or 1,
        viewed_leaf_count=row.viewed_leaf_count,
        leaf_count=row.leaf_count,
        user_rating=row.user_rating,
        section_key=row.section_key,
    )
