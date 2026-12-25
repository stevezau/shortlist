"""Run persistence + audit — everything a finished run leaves behind in SQLite.

The run rows, per-user results, picks, the delivery ledger, the approval inbox, the `events` audit
trail (plex-safety rule 10) and the retention prunes that trim them. Written as plain functions
taking a session (or a session factory) so the retention pass can be driven by the
`maintenance.prune` job without going through a live `RunService`.

Nothing here talks to Plex. It reads a finished ``RunReport`` and writes what it says.
"""

from __future__ import annotations

import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cached_property

from loguru import logger
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.delivery import FREED_NAME_HELPER_KEY
from shortlist.engine.models import (
    SHARED_SLUG_PREFIX,
    FilterWritten,
    OrphanDeleted,
    RowDemoted,
    RowSwept,
    RunReport,
    TrimChanged,
    VerificationCleared,
    WriteEvent,
)
from shortlist.engine.requests import QUEUE_REASON_PREFIXES
from shortlist.engine.timestamps import as_utc
from shortlist.server.db.assistant_models import AssistantOperation
from shortlist.server.db.models import (
    Delivery,
    Event,
    PickRow,
    RequestCandidate,
    RowDeliverySnapshot,
    Run,
    RunLogLine,
    RunSharedRow,
    RunUser,
    SharedRowWatch,
    User,
    WatchEvent,
    WatchSession,
)
from shortlist.server.services import jobs
from shortlist.server.services.audit import RESTRICTION_RESTORED_SCOPE, Level, add_audit
from shortlist.server.services.delivery_snapshots import (
    close_snapshots,
    current_pick_ids,
    record_delivery_boundaries,
    record_snapshots,
)
from shortlist.server.services.plex_reachability import log_failure
from shortlist.server.services.run_outcomes import run_outcome_status, run_usages
from shortlist.server.services.watch_events import (
    RowMembership,
    attribution_floor,
    delivery_snapshots,
    event_credits,
    played,
    scan_plays,
    session_progress,
    shared_credits,
    tmdb_by_rating_key,
)

#: Watch history is kept this long, or for `runs.retention` when that is longer; "keep runs forever" (0) still
#: prunes it here. It is the one table here that grows with the whole server's viewing rather than with
#: Shortlist's own activity.
WATCH_RETENTION_MONTHS = 6

# Bounds the effectiveness report's MATURED cohort (a pick delivered more recently than this has not
# had a fair chance to be watched yet). It no longer gates whether a pick is credited: that is
# `reconcile_watched`'s "was it in their row at the time" test, which needs no clock.
HIT_WINDOW_DAYS = 30

#: How far through a FILM counts as having finished it, when all we have is live playback.
#:
#: Plex's own default watched threshold is ~90%, so a film we watched reach this WILL be flagged
#: watched by Plex, and the nightly sync would stamp `finished_at` from that flag anyway. Inferring
#: it here only makes the live pass agree with the conclusion already coming, so a film watched to the
#: end is not reported as given up on until that sync.
#:
#: Films only, and that needs no guard: `session_progress` returns None for a series, because one
#: episode's progress is not the show's (migration 0077).
FINISHED_PERCENT = 90


def _record_deliveries(session: Session, user_slug: str, breakdown: list[dict]) -> None:
    """Upsert this user's delivery-ledger rows from a run's per-(row, library) breakdown.

    The ledger is what lets a later reconcile find a collection it cannot re-derive a title for (a
    `{top_seed}` row renders differently every run). It is written here, on the persist path, so it
    stays in step with what the run actually delivered.

    Entries with no `rating_key` are skipped: legacy breakdowns predate the field, and a dry run never
    reaches this function at all. A row without a key is simply not in the ledger, which leaves the
    reconciles exactly where they were before it existed — the fallback still applies.
    """
    for entry in breakdown or []:
        rating_key = int(entry.get("rating_key") or 0)
        slug, library_key = entry.get("row_slug") or "", str(entry.get("library_key") or "")
        if not rating_key or not slug or not library_key:
            continue
        row = session.get(Delivery, (slug, user_slug, library_key))
        if row is None:
            row = Delivery(collection_slug=slug, user_slug=user_slug, library_key=library_key)
            session.add(row)
        row.rating_key = rating_key
        row.title = entry.get("row_title") or ""
        # Absent on an entry delivery never reached the description step with (and on legacy breakdowns):
        # keep the record rather than forget a value Plex may still hold.
        if "summary_written" in entry:
            row.summary_written = entry["summary_written"]
        if "title_sort_written" in entry:
            row.title_sort_written = entry["title_sort_written"]
        # Absent only on a breakdown written before seasons were recorded: leave the record as it was.
        if "season" in entry:
            row.season = entry["season"]
        row.updated_at = datetime.now(UTC)


def _forget_removed_deliveries(session: Session, user_slug: str, removed: list[dict]) -> None:
    """Drop the ledger rows for collections this run DELETED in-run (a muted/retired row, or one a
    cold start skipped), so the ledger stays a record of what IS on the server.

    The on-demand reconciles already do this via `collection_reconcile._forget_deliveries`; an in-run
    removal had no equivalent, so its ratingKey survived its collection. That matters because these
    paths REPEAT — a cold-skipped user is skipped again every night — and Plex reuses
    `metadata_items.id`, so a kept key can come to name a different collection. `promote_user_rows`
    reads this ledger too, so it is not only removals that a stale key would misdirect.
    """
    for entry in removed or []:
        slug, library_key = entry.get("row_slug") or "", str(entry.get("library_key") or "")
        if not slug or not library_key:
            continue
        row = session.get(Delivery, (slug, user_slug, library_key))
        if row is not None:
            close_snapshots(session, user_slug=user_slug, collection_slug=slug, libraries={library_key})
            session.delete(row)


def _why_json(why) -> list[dict]:
    """Serialize a missing title's provenance for storage + the API: [{user, row, seed, source, row_slug}].

    `row` is the RENDERED name the person sees; `row_slug` is the stable identity beside it, which is
    what resolves the row's Sonarr/Radarr target when the owner approves months later.
    """
    return [{"user": w.user, "row": w.row, "seed": w.seed, "source": w.source, "row_slug": w.row_slug} for w in why]


def _is_failure_detail(detail: str | None) -> bool:
    """Whether a detail describes a send that was ATTEMPTED and failed, rather than a threshold reason
    for one that was never attempted.

    The queue reasons are settings-derived and finite (`engine/requests.py`); anything else came from
    an exception while actually talking to Radarr/Sonarr, and is the fact worth keeping.
    """
    if not detail:
        return False
    return not detail.startswith(QUEUE_REASON_PREFIXES)


def _refresh_pending(row: RequestCandidate, m) -> None:
    """Update a still-pending inbox row with what this run now knows about the title."""
    row.title = m.title
    row.year = m.year
    row.imdb_id = m.imdb_id or row.imdb_id  # keep a known id if a later run couldn't re-fetch it
    # Same rule as imdb_id, and it is also what backfills rows queued before 0044: the first run to
    # re-surface the title fills the artwork in.
    row.poster_path = m.poster_path or row.poster_path
    row.overview = m.overview or row.overview  # same rule again — and the backfill for pre-0071 rows
    row.rating = m.rating
    row.vote_count = m.vote_count
    # Same keep-what-we-know rule as imdb_id above, and the backfill for rows queued before 0085: a
    # run that re-surfaces the title from a TMDB source fills the language in. A later run that only
    # saw it via Trakt must not blank it back to unknown, which would drop the inbox chip and, worse,
    # re-classify the title as preferred at the next gate.
    row.language = m.language or row.language
    row.demand = m.demand
    row.tags = sorted(m.tags)
    row.wanters = sorted(m.wanters)
    row.why = _why_json(m.why)
    # Keep the newest claim: that is the row whose target an approval would use now.
    row.row_slug = _row_slug(m) or row.row_slug
    # A queued title now always carries a reason ("over your per-run limit of 5"), so a plain
    # `m.detail or row.detail` would overwrite yesterday's REAL failure ("Sonarr returned HTTP 503")
    # with today's threshold note — erasing the only record that Sonarr was broken. A failure detail
    # is the more important fact, so it survives until a send actually succeeds.
    if m.detail and (not _is_failure_detail(row.detail) or _is_failure_detail(m.detail)):
        row.detail = m.detail
    row.excluded = m.excluded  # refresh the exclusion flag each run (a removed exclusion clears it)


def _candidate_row(m, run_id: int, *, status: str) -> RequestCandidate:
    """One inbox row for a missing title, in whichever state the run left it."""
    return RequestCandidate(
        tmdb_id=m.tmdb_id,
        media_type=m.media_type.value,
        title=m.title,
        year=m.year,
        imdb_id=m.imdb_id,
        poster_path=m.poster_path,
        overview=m.overview,
        rating=m.rating,
        vote_count=m.vote_count,
        language=m.language,
        demand=m.demand,
        tags=sorted(m.tags),
        wanters=sorted(m.wanters),
        why=_why_json(m.why),
        status=status,
        detail=m.detail,  # why it is not here yet: a threshold, or a real send failure
        excluded=m.excluded,  # on a Sonarr/Radarr exclusion list — flagged in the inbox
        arr_slug=m.arr_slug,  # set for auto-sent titles, so the inbox deep-links to the arr page
        row_slug=_row_slug(m),
        first_seen_run_id=run_id,
    )


def _row_slug(m) -> str | None:
    """Which row this title came from, for resolving its Sonarr/Radarr target on a later approval.

    Reads the slug the ENGINE recorded on the title, not the first `why` entry. Those diverged the
    moment `_merge_across_rows` began unioning provenance across rows: a title two rows wanted now
    carries both their slugs in `why`, and the one that matters is the row that actually CLAIMED it —
    the row whose Sonarr/Radarr target the run used, and the one a later approval must reuse.

    Falls back to the first recorded slug for a title that was never claimed (everything queued), and
    to None when there is no provenance at all — which sends the approval to the global config, the
    same behaviour as every row queued before per-row settings existed.
    """
    if m.row_slug:
        return m.row_slug
    return next((w.row_slug for w in (m.why or []) if w.row_slug), None)


def live_pick_ids(session: Session, *, user_id: int | None = None) -> dict[int, set[int]]:
    """Current delivered personal picks, retained independently of diagnostic run history."""
    return current_pick_ids(session, user_id=user_id)


@dataclass
class _Outcome:
    """Everything concluded about one (person, title), before any of it is written.

    Decided once and written by one writer (:func:`_apply_outcomes`), so the three columns cannot
    disagree: a percentage cannot walk backwards, a credit and its percentage cannot land on different
    delivery rows, and a completion cannot be dated before its own credit.
    """

    #: When the row got them to press play. Never moves once set: the hit belongs to the week it
    #: happened, and a rewatch three weeks later is not when the recommendation worked.
    watched_at: datetime | None = None
    finished_at: datetime | None = None
    #: Furthest observed, 0-100. None means no live session watched it happen — which is NOT 0%.
    max_percent: int | None = None
    #: The rows that may carry this credit. A row that had already dropped the title must not collect
    #: a hit its shelf could not have caused (`row_effectiveness` counts per `collection_slug`).
    slugs: frozenset[str] = frozenset()


def _decide_outcomes(
    session: Session,
    user: User,
    *,
    credits: dict[tuple[int, int, str], tuple[datetime, frozenset[str]]],
    progress: dict,
    latest_watch: dict[tuple[int, str], datetime],
    finished_keys: set[tuple[int, str]],
    live_pick_ids_for_user: set[int],
    membership: RowMembership | None = None,
) -> dict[tuple[int, str], _Outcome]:
    """Work out what is true for this person, from every source, without writing anything.

    Two ways a credit is justified, in priority order:

    1. **An event** — the play log or a live session, at a moment `RowMembership` confirms the title
       was in a row they could see. This is the real timestamp and it knows which rows.
    2. **The snapshot** — Plex flagged the title watched with no play behind it (marked by hand,
       bulk-marked, or watched before the log existed). This is a large share of a watched set, not a
       rare fallback.
    """
    desired: dict[tuple[int, str], _Outcome] = defaultdict(_Outcome)

    # 1. Event credits — the strongest evidence, and the only one that knows the exact moment.
    for (user_id, tmdb_id, media_type), (when, slugs) in credits.items():
        if user_id != user.id:
            continue
        out = desired[(tmdb_id, media_type)]
        out.watched_at = when if out.watched_at is None else min(out.watched_at, when)
        out.slugs |= slugs

    # 2. The snapshot path, for titles Plex calls watched with no event behind them. Bounded to rows
    #    currently on the person's shelf, and to a watch no earlier than THAT ROW first showed it —
    #    per row, because a `rewatch` row leading with titles they have already seen would otherwise
    #    inherit another row's older delivery and credit a watch from before it existed.
    if live_pick_ids_for_user and latest_watch:
        membership = membership or RowMembership(session)
        for pick in (
            session.query(PickRow).filter(PickRow.user_id == user.id, PickRow.id.in_(live_pick_ids_for_user)).all()
        ):
            key = (pick.tmdb_id, pick.media_type)
            watched = latest_watch.get(key)
            # A percentage is a fact ABOUT a credited watch, never a reason to invent one — and this
            # line is where that invariant is established, so step 4 below can stamp unconditionally.
            # `desired` is a defaultdict, so READING it here mints an entry. That is not a style nit:
            # an entry created on the reject path below survives, collects a percentage at step 4, and
            # passes the filter at the end — so a title this branch explicitly refused to credit came
            # out the far side as a "dropped" pick, dated to today's delivery. Membership decides the
            # credit; a bare lookup must never be what decides it exists.
            if watched is None or (key in desired and desired[key].watched_at is not None):
                continue
            if pick.collection_slug not in membership.visible_rows(user, {key}, watched):
                continue
            out = desired[key]
            out.watched_at = watched
            out.slugs |= {pick.collection_slug}

    # 3. Completion. Deliberately NOT membership-gated, and that is the whole reason it is a separate
    #    source: being watched is what makes the engine drop a title from a row, so by the time
    #    someone finishes a series months later the row has long since moved on. Re-testing membership
    #    would refuse to upgrade a single "started" to "finished", ever.
    #
    #    Covers two groups: titles credited in THIS pass (above), and titles credited in an earlier
    #    one that are only now complete — which is the normal shape for a series.
    already_credited = {
        (tmdb_id, media_type)
        for tmdb_id, media_type in session.query(PickRow.tmdb_id, PickRow.media_type)
        .filter(PickRow.user_id == user.id, PickRow.watched_at.isnot(None), PickRow.finished_at.is_(None))
        .distinct()
        .all()
    }
    for key in (set(desired) | already_credited) & finished_keys:
        completed = latest_watch.get(key, desired[key].watched_at)
        if completed is not None:
            desired[key].finished_at = completed

    # 4. Progress, from live sessions only. Series get none: an episode's percentage is not the
    #    show's, and one episode of sixty arriving as 100% told the dashboard people abandon shows
    #    just before the end.
    #
    #    Stamped unconditionally, which is safe ONLY because every key in `desired` already carries a
    #    credit or a completion by this point — see the `key in desired` guard in step 2. A future
    #    source that mints a bare entry would reintroduce a percentage on an uncredited title, which
    #    surfaces as a "dropped" pick nobody was ever recommended.
    for key in list(desired):
        found = progress.get((user.plex_account_id, key[0], key[1]))
        if found and found[1] is not None:
            desired[key].max_percent = found[1]
            # A film played to the end IS finished — see `FINISHED_PERCENT`. Without this the live
            # credit pass, whose whole point is to put the outcome up the moment playback stops,
            # could only ever report "watched, not finished", which `resolve_outcomes` renders as
            # "gave up".
            if found[1] >= FINISHED_PERCENT and desired[key].finished_at is None:
                desired[key].finished_at = desired[key].watched_at or found[0]

    return {
        key: out
        for key, out in desired.items()
        if out.watched_at is not None or out.max_percent is not None or out.finished_at is not None
    }


def _apply_outcomes(session: Session, user: User, desired: dict[tuple[int, str], _Outcome]) -> int:
    """Write the decided state onto every delivery row it belongs on. The ONLY writer.

    The report intersects at ROW level — `_landing` and `row_effectiveness` pick a cohort by
    `created_at` and count rows in it that also carry `watched_at` — so a credit on one delivery row
    and a percentage on another is invisible to it. Every row for the title gets the same answer here,
    subject to two bounds that are the point of the whole feature:

    * `created_at <= watched_at` — a delivery made after they watched it cannot be why they did;
    * `collection_slug in slugs` — only the rows that were actually showing it.
    """
    # ONE query for the user, grouped in Python — not one per title. This runs for every person on
    # every pass, against a single SQLite writer.
    by_title: dict[tuple[int, str], list[PickRow]] = defaultdict(list)
    if desired:
        for pick in (
            session.query(PickRow)
            .filter(
                PickRow.user_id == user.id,
                PickRow.tmdb_id.in_({tmdb_id for tmdb_id, _mt in desired}),
            )
            .all()
        ):
            by_title[(pick.tmdb_id, pick.media_type)].append(pick)

    wrote = 0
    for (tmdb_id, media_type), out in desired.items():
        for pick in by_title.get((tmdb_id, media_type), []):
            before = (pick.watched_at, pick.finished_at, pick.max_percent)
            eligible = (
                out.watched_at is not None
                and pick.created_at <= out.watched_at
                and (not out.slugs or pick.collection_slug in out.slugs)
            )
            if eligible and pick.watched_at is None:
                pick.watched_at = out.watched_at
            # Completion lands on any row already carrying a credit, whether or not this pass added
            # one — a series finished months after the row dropped it still finished.
            if out.finished_at is not None and pick.finished_at is None and (eligible or pick.watched_at is not None):
                # Never before this row's own credit.
                pick.finished_at = max(out.finished_at, pick.watched_at or out.finished_at)
            # Progress is monotonic and applies to any row of the title, credited or not: retention
            # deletes old sessions, so the maximum a session can report SHRINKS over time, and a fresh
            # short session must never overwrite a real earlier one.
            if out.max_percent is not None and (pick.max_percent is None or pick.max_percent < out.max_percent):
                pick.max_percent = out.max_percent
            # Counted, not assumed. `desired` is recomputed from the whole event log every pass, so
            # "this user has a credit" is true for everyone who has ever watched anything — using it
            # as "something changed" made one person pressing stop report all 47 users as credited
            # and told every open dashboard to refetch.
            if (pick.watched_at, pick.finished_at, pick.max_percent) != before:
                wrote += 1
    return wrote


def _decide_shared(
    user: User,
    *,
    shared: dict[tuple[int, str, int, str], datetime],
    existing: dict[tuple[str, int, str], SharedRowWatch],
    progress: dict,
    latest_watch: dict[tuple[int, str], datetime],
    finished_keys: set[tuple[int, str]],
) -> dict[tuple[str, int, str], _Outcome]:
    """What is true for this person on the SHARED rows, decided and written nowhere.

    The shared twin of `_decide_outcomes`, and much the smaller of the two because it has only ONE
    source. There is no snapshot path here on purpose: the snapshot asks "is this title on their shelf
    NOW and did Plex flag it watched", and for a shared row that question cannot distinguish the row
    doing its job from the title merely being popular — everyone sees a shared row, so every watch of
    every title on it would credit. An event with a timestamp is the only evidence that survives that.
    """
    desired: dict[tuple[str, int, str], _Outcome] = {}
    for (user_id, slug, tmdb_id, media_type), when in shared.items():
        if user_id != user.id:
            continue
        out = desired.setdefault((slug, tmdb_id, media_type), _Outcome())
        out.watched_at = when if out.watched_at is None else min(out.watched_at, when)

    # Completion, ungated on membership for the same reason as the personal path: finishing a series
    # months later happens long after the row moved on. Covers this pass's credits and any earlier
    # one still open.
    open_before = {key for key, row in existing.items() if row.watched_at is not None and row.finished_at is None}
    for key in set(desired) | open_before:
        title_key = (key[1], key[2])
        if title_key not in finished_keys:
            continue
        out = desired.setdefault(key, _Outcome())
        completed = latest_watch.get(title_key, out.watched_at)
        if completed is not None:
            out.finished_at = completed

    # Films only — an episode's percentage is not the series', so `session_progress` returns None for
    # a show and nothing is written.
    for key, out in desired.items():
        found = progress.get((user.plex_account_id, key[1], key[2]))
        if found and found[1] is not None:
            out.max_percent = found[1]
            # Same rule as the personal path — see `FINISHED_PERCENT`.
            if found[1] >= FINISHED_PERCENT and out.finished_at is None:
                out.finished_at = out.watched_at or found[0]

    return {k: v for k, v in desired.items() if any((v.watched_at, v.finished_at, v.max_percent))}


def _apply_shared(
    session: Session,
    user: User,
    desired: dict[tuple[str, int, str], _Outcome],
    existing: dict[tuple[str, int, str], SharedRowWatch],
    membership: RowMembership,
) -> int:
    """Write the decided shared-row state. The ONLY writer for `shared_row_watches`."""
    wrote = 0
    for key, out in desired.items():
        slug, tmdb_id, media_type = key
        row = existing.get(key)
        created = row is None
        if row is None:
            # A SAVEPOINT around the insert, because two passes can be computing this same credit at
            # once. `watch.reconcile` deliberately does not wait for a run (it writes no Plex state),
            # and both it and the run's own end-of-run reconcile recompute every credit from the same
            # event log — so whenever anyone stops a video mid-run, both produce the same new row and
            # the second one violates the four-column primary key.
            #
            # Read-then-insert cannot fix that: `existing` was read at the top of the pass. The loser must
            # not raise out: when the loser is the run, it would land in the run's own `except` and
            # mark a run that had built and delivered every row on Plex as ERROR.
            row = SharedRowWatch(
                user_id=user.id,
                collection_slug=slug,
                tmdb_id=tmdb_id,
                media_type=media_type,
                title=membership.shared_title((tmdb_id, media_type)),
            )
            try:
                with session.begin_nested():
                    session.add(row)
            except IntegrityError:
                # The other pass got there first. Its row is the same row — both computed it from the
                # same events — so take theirs and carry on into the update path below.
                row = session.get(SharedRowWatch, (user.id, slug, tmdb_id, media_type))
                if row is None:  # pragma: no cover — a conflict means it exists
                    continue
                created = False
            existing[key] = row
        before = (row.watched_at, row.finished_at, row.max_percent)
        if row.watched_at is None and out.watched_at is not None:
            row.watched_at = out.watched_at
        # Only onto a credited watch, and never before its own credit.
        if out.finished_at is not None and row.finished_at is None and row.watched_at is not None:
            row.finished_at = max(out.finished_at, row.watched_at)
        # Monotonic, same as `picks.max_percent`: retention deletes old sessions, so the maximum a
        # session can report shrinks over time and a fresh short one must not overwrite a real
        # earlier one.
        if out.max_percent is not None and (row.max_percent is None or row.max_percent < out.max_percent):
            row.max_percent = out.max_percent
        if created or (row.watched_at, row.finished_at, row.max_percent) != before:
            wrote += 1
    return wrote


#: How recent a credit must be for its ABSENCE to be read as an un-watch.
#:
#: A title goes missing from a watched-titles read for two very different reasons: the person
#: un-watched it, or it is no longer in the library at all. Nothing distinguishes them — the read is
#: "everything in this section with the watched flag set", and a deleted file is in no section. So an
#: unbounded withdrawal would erase a year of hit-rate history the first time the owner tidied up
#: their movies folder, silently, on the weekly pass.
#:
#: Bounding it keeps the case this exists for — Plex flags something watched wrongly and the person
#: corrects it, which happens within days — and leaves settled history alone. The same 30 days the
#: report already treats as a pick's fair chance.
UNWATCH_WITHDRAW_DAYS = HIT_WINDOW_DAYS


def _withdraw_unwatched(
    session: Session,
    user: User,
    latest_watch: dict[tuple[int, str], datetime],
    observed: set[tuple[int, str]],
    *,
    now: datetime,
) -> list[str]:
    """Take back credits that Plex's flag was the ONLY evidence for, once that flag is gone.

    Someone can un-watch a title, and Plex marks things watched wrongly often enough that correcting
    it is normal housekeeping — a stray scrobble from a phone that woke in a pocket, a client
    reporting a play for a trailer. Nothing here ever withdrew a credit, so one bad flag counted
    toward the hit rate for ever and the dashboard's headline could only ever drift upward.

    Two credits are NOT withdrawn, and the distinction is the whole point:

    * **Anything we watched happen.** A `watch_sessions` row or a play-log event means we saw them
      press play. Un-marking it in Plex afterwards does not undo that the row worked — the credit is
      a fact about a moment, not a mirror of a checkbox. This is also what protects a partial watch,
      which never sets the flag at all and would otherwise be withdrawn the instant it was credited.
    * **Anything outside this read.** See the caller: only a FULL re-read can tell "they un-watched
      it" from "this pass did not look".
    * **Anything settled.** See `UNWATCH_WITHDRAW_DAYS`: past that, a title missing from the read is
      far more likely to have left the library than to have been un-watched.

    Returns the titles withdrawn, sorted — the log names them, because the two columns this clears
    have no other copy and a wrong withdrawal is otherwise undiagnosable.
    """
    cutoff = now - timedelta(days=UNWATCH_WITHDRAW_DAYS)
    withdrawn: list[str] = []
    candidates = session.query(PickRow).filter(
        PickRow.user_id == user.id,
        # A percentage is playback we watched happen — the same evidence `observed` carries, but
        # recorded on the pick itself rather than derived from a snapshot taken at the top of this
        # pass. A live credit committed after `scan` was read but before this runs would otherwise
        # look unjustified, and a partial watch has no other source. It also means the percentage
        # never needs clearing below. What protects against a percentage outliving its credit (the
        # credited row deleted and its history cleared) is `resolve_outcomes`, which refuses to call
        # a percentage with no credit an outcome.
        PickRow.max_percent.is_(None),
        # Also drops uncredited picks. Older credits are settled history — see UNWATCH_WITHDRAW_DAYS.
        PickRow.watched_at >= cutoff,
    )
    for pick in candidates.all():
        key = (pick.tmdb_id, pick.media_type)
        if key in latest_watch or key in observed:
            continue
        pick.watched_at = None
        pick.finished_at = None
        withdrawn.append(pick.title or f"tmdb:{pick.tmdb_id}")
    return sorted(withdrawn)


@dataclass
class _CreditInputs:
    """Everything both credit passes need, built from ONE read of the play log.

    :func:`reconcile_from_events` and :func:`reconcile_watched` must see the SAME world — the cheap
    pass runs seconds after someone presses stop and the full one runs hours later over the same
    events, and a disagreement between them shows up as a credit that appears and then vanishes.

    `progress` and `observed` are LAZY, and that is not a micro-optimisation. `reconcile_from_events`
    fires on every single video stop and returns immediately when the play earned nobody a credit;
    building them eagerly would put `session_progress`, a slow read, on that path to be thrown away.
    Reading either attribute computes it once and caches it, so both callers still write
    `inputs.progress` and neither has to know.

    Holding the session is safe by construction: the object is created and dropped inside one
    `with sessions() as session:` block, and every field it derives is a pure read.
    """

    membership: RowMembership
    credits: dict[tuple[int, int, str], tuple[datetime, frozenset[str]]]
    shared: dict[tuple[int, str, int, str], datetime]
    _session: Session
    _tmdb_of: dict[int, tuple[int, str]]
    _scan: list[tuple[int, datetime, set[tuple[int, str]]]]

    @cached_property
    def progress(self) -> dict[tuple[int, int, str], tuple[datetime, int | None]]:
        """How far each title actually got, keyed the same way the events are. Stamped onto the pick
        so the report can separate "opened and closed" from "gave it a real go" without joining
        sessions on every read."""
        return session_progress(self._session, attribution_floor(self._session), self._tmdb_of)

    @cached_property
    def observed(self) -> dict[int, set[tuple[int, str]]]:
        """Every title we have WATCHED HAPPEN for each account — a session or a play-log entry. Used
        only to decide what `_withdraw_unwatched` must keep its hands off."""
        out: dict[int, set[tuple[int, str]]] = defaultdict(set)
        for account_id, _when, keys in self._scan:
            out[account_id] |= keys
        return out


def _credit_inputs(session: Session, *, snapshot_path: bool) -> _CreditInputs:
    """Read the play log once and derive everything the credit passes decide from.

    Membership is a question about the PAST — "was this in their row when they pressed play" —
    answered from the play log's exact timestamps against the delivery history in `picks` + `runs`.

    The snapshots are read once, the rating-key map covers only what was played, and `scan_plays` walks
    the whole event log, so each is built once per pass. The last two stay private to this object: they
    are how the credits are derived, not something a caller should re-derive its own answer from.

    Args:
        session: Open session.
        snapshot_path: Whether the caller also credits titles Plex flags watched with no play behind
            them. That asks about people with no play, so membership then holds everyone.
    """
    accounts, rating_keys = played(session)
    snapshots = delivery_snapshots(session)
    membership = RowMembership(session, snapshots, accounts=None if snapshot_path else accounts)
    tmdb_of = tmdb_by_rating_key(session, rating_keys, snapshots)
    scan = scan_plays(session, tmdb_of)
    return _CreditInputs(
        membership=membership,
        credits=event_credits(session, membership, scan),
        # Shared rows credit into their own table: they write no pick rows, so before this they were
        # invisible to watch tracking entirely — a title that lived only on a shared row credited
        # nothing at all.
        shared=shared_credits(session, membership, scan),
        _session=session,
        _tmdb_of=tmdb_of,
        _scan=scan,
    )


def reconcile_from_events(sessions: sessionmaker[Session]) -> int:
    """Apply the credits that PLAYBACK alone can justify, reading nothing from Plex. Returns the
    number of people whose picks changed.

    The cheap sibling of :func:`reconcile_watched`, for the moment a live session settles. Someone
    watches twenty minutes of a pick and stops; the row earned that, and until this existed the fact
    sat in `watch_sessions` until the next scheduled sync hours later — so the dashboard showed
    nothing, and the owner reasonably concluded tracking was broken.

    Deliberately NOT the full reconcile:

    * **No Plex reads.** Everything here is already in our database. The full pass re-reads every
      user's watched set from the PMS, which is minutes of work and pointless in response to one
      person pressing stop.
    * **No snapshot path.** That path exists for titles Plex flagged watched with no play behind
      them; by definition a settling session is not one of those.
    * **`history_depth` is not touched.** It means "how many titles this person has watched", answered
      by the history read this function deliberately skips. Writing it from an empty history is
      exactly the bug `reconcile_watched` documents — every user reading "0 titles watched".

    Idempotent, like every job handler: it recomputes from the same events and writes the same
    answers, and `_apply_outcomes` never moves a stamp that is already there.
    """
    changed = 0
    with sessions() as session:
        inputs = _credit_inputs(session, snapshot_path=False)
        # Before `inputs.progress` is read, so the lazy field is never computed on the path that
        # returns here — which is most stops, since most plays are not of anything we recommended.
        if not inputs.credits and not inputs.shared:
            return 0
        membership, credits, shared, progress = (
            inputs.membership,
            inputs.credits,
            inputs.shared,
            inputs.progress,
        )

        # Only the people an event actually names. The full pass walks every profile it was handed;
        # here that would be 47 users to apply at most one person's watch.
        touched = {user_id for user_id, _t, _m in credits} | {user_id for user_id, _s, _t, _m in shared}
        shared_rows: dict[int, dict[tuple[str, int, str], SharedRowWatch]] = defaultdict(dict)
        for row in session.query(SharedRowWatch).filter(SharedRowWatch.user_id.in_(touched)).all():
            shared_rows[row.user_id][(row.collection_slug, row.tmdb_id, row.media_type)] = row

        for user in session.query(User).filter(User.id.in_(touched), User.removed_at.is_(None)).all():
            desired = _decide_outcomes(
                session,
                user,
                credits=credits,
                progress=progress,
                latest_watch={},
                finished_keys=set(),
                # Empty: the snapshot path is what this argument drives, and it is deliberately not
                # run here. Passing the live set would credit a title Plex flagged watched, from a
                # function that never asked Plex anything.
                live_pick_ids_for_user=set(),
                membership=membership,
            )
            existing = shared_rows[user.id]
            shared_desired = _decide_shared(
                user, shared=shared, existing=existing, progress=progress, latest_watch={}, finished_keys=set()
            )
            if not desired and not shared_desired:
                continue
            wrote = _apply_outcomes(session, user, desired)
            wrote += _apply_shared(session, user, shared_desired, existing, membership)
            if wrote:
                changed += 1
        session.commit()
    return changed


def reconcile_watched(
    sessions: sessionmaker[Session],
    profiles,
    live_picks: dict[int, set[int]] | None = None,
) -> None:
    """Mark the picks a person actually watched — the hit rate, and the whole point of the app.

    **A pick is credited only if the title was in one of their LIVE rows at the time.** Crediting on a 30-day
    clock from delivery with no membership test would credit a title
    the row had dropped weeks earlier — they could not have watched it from a shelf that no longer
    showed it, so ~27 of those 30 days were only ever measuring "they found it some other way". This
    cannot be done by asking "is it in the row now" at the far end of a run: the engine drops titles
    the person has watched, so the rebuild removes a title *because* it was watched, and every real
    hit would score zero. Hence `live_picks` — a snapshot taken BEFORE the rebuild (see
    `RunService.start_run`), which is what was on their shelf during the window they were watching in.

    `history_depth` is refreshed here too.

    `finished_at` is stamped alongside, and answers the harder question. `watched_at` comes from
    Plex's binary flag, which for a SERIES flips on the first finished episode — so it scores one
    episode of a 60-episode show like a whole film. See `WatchedItem.is_finished` for the threshold and
    why it is ours to choose rather than Plex's to report.

    Completion is deliberately NOT gated on membership: once a pick is credited, the title leaves the
    row (that is what being watched does), so re-testing membership when they finish a series months
    later would refuse to upgrade a single "started" to "finished".

    A new credit is carried onto every delivery row of that title by :func:`_apply_outcomes`, subject
    to its two bounds — `created_at <= watched_at` (a delivery made after they watched cannot be why)
    and `collection_slug in slugs` (only rows that were actually showing it). The membership test
    decides IF; those bounds decide where the report can see it.

    Args:
        sessions: Session factory; one session covers the whole reconcile, committed per person.
        profiles: The profiles whose `history` this pass read. An empty history contributes nothing.
        live_picks: What was in each person's rows before this run rebuilt them, from
            :func:`live_pick_ids`. Computed fresh when omitted — correct for the standalone watch
            sweep, which rebuilds no rows, and wrong for a run, which already has.
    """
    with sessions() as session:
        # The same world the cheap pass sees — see `_credit_inputs`. `live_picks` below is the old
        # snapshot path, kept only for the watches that produced no event (a title Plex marked watched
        # with no play recorded) and therefore still have to be asked about as of now.
        inputs = _credit_inputs(session, snapshot_path=True)
        membership, credits, shared, progress, observed = (
            inputs.membership,
            inputs.credits,
            inputs.shared,
            inputs.progress,
            inputs.observed,
        )
        shared_rows: dict[int, dict[tuple[str, int, str], SharedRowWatch]] = defaultdict(dict)
        for row in session.query(SharedRowWatch).all():
            shared_rows[row.user_id][(row.collection_slug, row.tmdb_id, row.media_type)] = row
        # The snapshot path is not redundant beside events: a title marked watched by hand, bulk-marked,
        # or watched before the log existed never generated one. Events run first and win where they
        # have an answer; this catches the rest.
        live = live_picks if live_picks is not None else live_pick_ids(session)
        users_by_slug = {u.slug: u for u in session.query(User)}
        for profile in profiles:
            user = users_by_slug.get(profile.slug)
            if user is None:
                continue
            # Only when this pass actually READ their history: a scoped run (see
            # `builds_anything_for`) leaves every out-of-scope profile empty, and writing that
            # would show "0 titles watched" for most people. An empty history with no prior value still
            # writes 0, which is the truth for someone who has none.
            if profile.history or "history_depth" not in (user.prefs or {}):
                user.prefs = {**(user.prefs or {}), "history_depth": len(profile.history)}

            latest_watch: dict[tuple[int, str], datetime] = {}
            # Titles they have FINISHED, not merely started (`WatchedItem.is_finished`). A movie is
            # always here; a series only once every episode is watched.
            finished_keys: set[tuple[int, str]] = set()
            for item in profile.history:
                if item.tmdb_id is None:
                    continue
                key = (item.tmdb_id, str(item.media_type))
                when = as_utc(item.watched_at)
                if key not in latest_watch or when > latest_watch[key]:
                    latest_watch[key] = when
                if item.is_finished:
                    finished_keys.add(key)

            # DECIDE, then WRITE. Not gated on `latest_watch`: that is Plex's binary flag, and the two
            # cases this feature exists for do not set it — a title the row has since dropped, and a
            # partial watch, which never flips the flag at all.
            desired = _decide_outcomes(
                session,
                user,
                credits=credits,
                progress=progress,
                latest_watch=latest_watch,
                finished_keys=finished_keys,
                live_pick_ids_for_user=live.get(user.id, set()),
                membership=membership,
            )
            _apply_outcomes(session, user, desired)

            # PER PERSON, never per batch, and only for someone whose history actually came back.
            # Withdrawal acts on ABSENCE and cannot be undone, so it runs only when THIS person's own
            # read proved it saw everything — `history_complete`, stamped by `refresh_watched`.
            #
            # Never a roster-wide flag: `ShareTokenWatchSource.fetch` swallows an unreadable library as
            # "nothing watched there" and returns the other libraries' titles, which looks exactly like a
            # complete read, and every credited pick in that library would lose its credit.
            #
            # An EMPTY history is excluded from the other direction: a read that failed and a person
            # who has watched nothing are indistinguishable here, and wrongly wiping real history is
            # far worse than leaving one stale credit for someone who un-watched their only title.
            if profile.history_complete and profile.history:
                # A show whose watched episodes were deleted (#173) is in `played_earlier`, not
                # `history`, and keeps its credit: Plex still counts it as played. Un-marking each
                # episode leaves the same counters (pms_show_counters_after_deleting_episodes.json),
                # so that keeps the credit too, on purpose — the engine also treats the show as
                # started. Only a series-level un-watch clears them and withdraws the credit.
                played_earlier = {(w.tmdb_id, str(w.media_type)) for w in profile.played_earlier if w.tmdb_id}
                gone = _withdraw_unwatched(
                    session,
                    user,
                    latest_watch,
                    observed.get(user.plex_account_id, set()) | played_earlier,
                    now=datetime.now(UTC),
                )
                if gone:
                    # WHICH, not just how many. `watched_at`/`finished_at` have no other copy, so this
                    # line is the entire forensic trail if it ever takes back something it shouldn't
                    # — the standard plex-safety rule 10 already sets for writes that reach Plex.
                    # DISTINCT titles, not one entry per row. A title is delivered by many runs, so
                    # a single withdrawal is typically 8+ pick rows for the same show, and the raw
                    # list read "Rabbit Hole, Rabbit Hole, Rabbit Hole, ..." — which buries the one
                    # thing this line exists to say. The COUNT stays row-based: that is what was
                    # actually written.
                    logger.info(
                        "watch-sync: withdrew {} un-watched credit(s) for {}: {}",
                        len(gone),
                        user.username,
                        ", ".join(sorted(set(gone))),
                    )

            existing = shared_rows[user.id]
            _apply_shared(
                session,
                user,
                _decide_shared(
                    user,
                    shared=shared,
                    existing=existing,
                    progress=progress,
                    latest_watch=latest_watch,
                    finished_keys=finished_keys,
                ),
                existing,
                membership,
            )
            # Per person, so SQLite's write lock is released between people instead of held from
            # the first to the last — loop-side writers fail after the 5s busy_timeout otherwise.
            session.commit()


def persist_user_live(
    sessions: sessionmaker[Session],
    persist_lock: threading.Lock,
    run_id: int,
    profile,
    user_report,
    dry_run: bool,
) -> None:
    """Persist ONE user's results as they finish (called from the engine's worker threads), so the
    run page shows each person on completion rather than the whole roster only at run's end. Its
    commits are serialized (SQLite single-writer) and it never re-writes a user already stored, so
    the end-of-run `persist_report` stays a safe backstop + reconciler. A shared-row/unknown slug
    has no user row here and is handled only at run end."""
    with persist_lock, sessions() as session:
        user = session.query(User).filter_by(slug=profile.slug).first()
        if user is None:
            return
        if session.query(RunUser).filter_by(run_id=run_id, user_id=user.id).first() is not None:
            return
        _persist_user_report(session, run_id, user, user_report, dry_run)
        session.commit()


def _masked(error: str | None) -> str | None:
    """An error as it may be stored: exception text can carry a tokened URL (plex-safety rule 9)."""
    return redact(error) if error else error


def persist_report(sessions: sessionmaker[Session], run_id: int, report, *, status: str | None = None) -> None:
    """Persist a run's outcome. `status` overrides the report's own (a cancelled run is stored as
    `aborted`)."""
    with sessions() as session:
        run = session.get(Run, run_id)
        users_by_slug = {u.slug: u for u in session.query(User).all()}
        # Whoever the live per-user persist already wrote.
        stored = set(session.scalars(select(RunUser.user_id).where(RunUser.run_id == run_id)))
        # Skipped is its OWN outcome, not a success: a skipped user built nothing, and folding
        # them into `ok` made a run where every single person was skipped report "3 succeeded ·
        # all succeeded" above three rows badged "Skipped".
        ok = errors = skipped = 0
        # A shared row is nobody, so it is counted apart from the three counters of people.
        shared = dict.fromkeys(("ok", "error", "skipped"), 0)
        for user_report in report.users:
            user = users_by_slug.get(user_report.slug)
            if user is None:
                # A SHARED row files its report under `shared_<slug>`, which is nobody's user
                # slug — so this `continue` silently dropped it: a real Plex collection was
                # created, labelled and promoted with no run record and NO AUDIT EVENT at all
                # (plex-safety rule 10), and a failed shared row produced an errored run with
                # nothing to show for it.
                if user_report.slug.startswith(f"{SHARED_SLUG_PREFIX}_"):
                    shared[user_report.status if user_report.status in shared else "ok"] += 1
                    # The event is the AUDIT record (rule 10) and stays. The row beside it is the
                    # queryable one: the event carries status and diff titles, but not the trace,
                    # breakdown, token spend or picks, so "why did this row pick that" had no answer.
                    _persist_shared_row_report(session, run_id, user_report, report.dry_run)
                    _emit_shared_row_event(session, run_id, user_report, report.dry_run)
                continue
            if user_report.status == "error":
                errors += 1
            elif user_report.status == "skipped":
                skipped += 1
            else:
                ok += 1
            # Skip anyone already written by the live per-user persist — still counted above for
            # the finalize stats. This backstops users the live path missed (e.g. it errored).
            if user.id not in stored:
                _persist_user_report(session, run_id, user, user_report, report.dry_run)
                stored.add(user.id)
        audit_exclusions_skipped(session, report, dry_run=report.dry_run, run_id=run_id)
        audit_server_writes(session, report, dry_run=report.dry_run, run_id=run_id)
        audit_hub_orderings(session, report, dry_run=report.dry_run, run_id=run_id)
        # Filed first: the audit event and the run stats both say how many titles truly wait.
        requests_waiting = persist_request_queue(session, run_id, report)
        _emit_request_events(session, run_id, report, waiting=requests_waiting)
        if report.error:
            _add_event(session, "run", "error", run_id, error=_masked(report.error))
        _finalize_run(run, report, status, ok, errors, skipped, requests_waiting, shared)
        _emit_restored_restriction_events(session, report)
        session.commit()
    # Retention is applied AFTER this transaction commits, as its own `maintenance.prune` job.
    # Sharing this transaction would let a failed bulk delete across runs/run_users/run_log_lines/picks
    # take the persist down with it, discarding the results of a run that had already written to Plex.
    # Housekeeping must never be able to cost a run its record.
    _queue_retention_prune(sessions)


def audit_server_writes(
    session: Session, report: RunReport, *, dry_run: bool, run_id: int | None = None, job: str | None = None
) -> None:
    """Add the events for what a pass did to Plex and plex.tv (plex-safety rule 10), and store what it verified.

    The one list of what is still read off the report at the end, shared by a saved run, a failed run and a job
    that persists no run. Sweep deletes, share-filter writes, trims, demotions, orphan deletes and cleared
    verifications are not here: each was recorded as it happened (`WriteRecorder`). Each emitter adds nothing
    for an empty list.
    """
    audit_group_labels(session, report, dry_run=dry_run, run_id=run_id, job=job)
    persist_group_verifications(session, report, dry_run=dry_run)
    audit_converge_failures(session, report, dry_run=dry_run, run_id=run_id, job=job)


def audit_failed_run(sessions: sessionmaker[Session], run_id: int, report: RunReport) -> None:
    """Record what a run that raised had already done to Plex, which `persist_report` will never see.

    The retry finds that work done, so it is recorded now or never (rule 10). People's rows are saved as each
    person finishes; a shared row is only in the report.
    """
    with sessions() as session:
        for user_report in report.users:
            if user_report.slug.startswith(f"{SHARED_SLUG_PREFIX}_"):
                _persist_shared_row_report(session, run_id, user_report, report.dry_run)
                _emit_shared_row_event(session, run_id, user_report, report.dry_run)
        audit_exclusions_skipped(session, report, dry_run=report.dry_run, run_id=run_id)
        audit_server_writes(session, report, dry_run=report.dry_run, run_id=run_id)
        audit_hub_orderings(session, report, dry_run=report.dry_run, run_id=run_id)
        _emit_restored_restriction_events(session, report)
        session.commit()


def _emit_restored_restriction_events(session: Session, report: RunReport) -> None:
    for account_id, username in report.restrictions_restored.items():
        add_audit(session, RESTRICTION_RESTORED_SCOPE, "info", account_id=account_id, username=username)


def _queue_retention_prune(sessions: sessionmaker[Session]) -> None:
    """Queue the retention pass. Never raises — the run is already persisted and safe."""
    try:
        jobs.enqueue(sessions, "maintenance.prune")
    except Exception as e:
        log_failure("could not queue the retention prune; the next run will", e, "WARNING")


# Key prefixes nothing reads any more. Renaming a cache namespace strands every row under the old
# name: no code can reach them again, but they keep their TTL and sit in the file the nightly backup
# copies whole. Expiry alone clears them eventually; naming the retired prefixes clears them now.
_RETIRED_CACHE_PREFIXES = ("websearch:", "index2:")


def prune_expired_cache(session: Session) -> int:
    """Drop cache rows whose TTL has passed, plus any left behind by a renamed key namespace.

    `DbCache.get` filters on `expires_at`, but nothing ever DELETED an expired row, so the table
    only grew. `library_index` is the worst of them: its key deliberately changes whenever the
    library changes, so every library edit stranded a whole-library JSON blob that could never be
    read again — in the same file the nightly backup copies in full and keeps ten of.

    Retired prefixes are the same problem arriving a different way: the row is live by its TTL and
    dead by its key. Matching on the key rather than `kind` is required — the old and new web-search
    namespaces share `kind='websearch'`, so a kind-wide delete would take the live rows too.
    """
    from shortlist.server.db.models import CacheRow

    removed = session.query(CacheRow).filter(CacheRow.expires_at < time.time()).delete(synchronize_session=False)
    if removed:
        logger.info("pruned {} expired cache row(s)", removed)
    for prefix in _RETIRED_CACHE_PREFIXES:
        # `startswith(autoescape=True)`, never a hand-built LIKE: in LIKE, `_` matches ANY character,
        # so a future prefix such as `library_index:` would over-match — and this loop DELETES. An
        # assert would not do as a guard either, since `python -O` strips it.
        stranded = (
            session.query(CacheRow)
            .filter(CacheRow.key.startswith(prefix, autoescape=True))
            .delete(synchronize_session=False)
        )
        if stranded:
            logger.info("pruned {} cache row(s) under the retired '{}' key namespace", stranded, prefix)
            removed += stranded
    return removed


def prune_runs(session: Session, retention_months: int) -> int:
    """Delete runs older than `retention_months`, returning how many went. 0 = keep forever.

    What is pruned: the run row, its per-user results/traces, and its activity log — the storage
    hog (~100 KB per user per run in trace blobs).

    What is NOT, and must never be:

    * **picks** — the impact ledger. Their `run_id` is nulled, not the row deleted, so the
      dashboard's history survives a run being pruned.
    * **deliveries** — the record of which Plex collection is which row for which person. It is
      keyed by SLUG rather than by foreign key precisely so it outlives runs and rows; deleting
      it would strand real collections on real users' servers with nothing left that knows to
      clean them up.
    * **shared_row_watches** — the impact ledger for SHARED rows, and kept for the same reason as
      `picks`. It is deliberately NOT on the watch-table ceiling below: that ceiling exists because
      `watch_events`/`watch_sessions` grow with every play by every account on the server, while this
      is bounded by (people x titles a shared row has recommended) and is the only record that a
      shared row ever worked.
    """
    # Watch history ages out FIRST, on its own ceiling, before any of the run bookkeeping below. It is
    # not tied to a run and it grows with every play by every account on the server rather than with
    # Shortlist's own activity — so behind the run guards it grew without bound in three reachable
    # states: `runs.retention = 0` ("keep run history for ever", a supported setting), no run old
    # enough to prune yet, and after `DELETE /api/runs`, which is offered as a way to RECLAIM space.
    watch_cutoff = datetime.now(UTC) - timedelta(days=max(retention_months, WATCH_RETENTION_MONTHS) * 30)
    # `source='transfer'` rows are EXEMPT. They are not plays that happened here — they are a
    # watching-account transfer's copy of the source's true watch dates, and they are the only carrier
    # of those dates: `stamp_true_dates` reads them back from this table so `WatchSync` can re-run it
    # once the target's `watched_titles` rows exist. Most are years old by construction, so the
    # six-month ceiling deletes them almost in full — and a prune landing between the transfer and the
    # target's first watch sync leaves `source_viewed_at` NULL for ever, silently, which is exactly the
    # failure that column exists to prevent.
    #
    # They are also not what the ceiling is for: it bounds rows that grow with every play by every
    # account, while these are bounded by titles-on-one-account and are written once.
    (
        session.query(WatchEvent)
        .filter(WatchEvent.viewed_at < watch_cutoff, WatchEvent.source != "transfer")
        .delete(synchronize_session=False)
    )
    session.query(WatchSession).filter(WatchSession.started_at < watch_cutoff).delete(synchronize_session=False)
    session.query(RowDeliverySnapshot).filter(
        RowDeliverySnapshot.ended_at.isnot(None), RowDeliverySnapshot.ended_at < watch_cutoff
    ).delete(synchronize_session=False)

    if retention_months <= 0:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=retention_months * 30)
    old = session.query(Run.id).filter(Run.started_at < cutoff).all()
    old_ids = [rid for (rid,) in old]
    if not old_ids:
        return 0
    return delete_runs(session, old_ids)


def delete_runs(session: Session, run_ids: list[int] | None) -> int:
    """Delete runs and their per-run records, returning how many runs went. None means every run.

    Picks are kept and only detached: they are the history of what each person was given. The per-run
    tables are deleted by name because `run_users` has no ON DELETE CASCADE.
    """

    def of_those_runs(model, run_id_column):
        query = session.query(model)
        return query if run_ids is None else query.filter(run_id_column.in_(run_ids))

    _keep_assistant_outcomes(session, of_those_runs(Run, Run.id).filter(Run.trigger == "assistant").all())
    of_those_runs(PickRow, PickRow.run_id).update({PickRow.run_id: None}, synchronize_session=False)
    for model in (RunUser, RunLogLine, RunSharedRow):
        of_those_runs(model, model.run_id).delete(synchronize_session=False)
    return of_those_runs(Run, Run.id).delete(synchronize_session=False)


def _keep_assistant_outcomes(session: Session, runs: list[Run]) -> None:
    """Keep how each assistant run ended on its operation, which outlives the run record.

    Done as the record is removed, the one point every way a run can settle passes through.
    """
    if not runs:
        return
    operation_ids = {run.id: (run.stats or {}).get("assistant_actor", {}).get("operation_id") for run in runs}
    usages = run_usages(session, operation_ids)
    for run in runs:
        operation = session.get(AssistantOperation, operation_ids[run.id]) if operation_ids[run.id] else None
        if operation is not None:
            # An underscore key is never disclosed in a receipt.
            operation.result = {**operation.result, "_run_status": run_outcome_status(run, usages[run.id])}


def prune_events(session: Session, retention_months: int) -> int:
    """Trim the audit trail, returning how many events went. 0 = keep forever, the default.

    Separate from run retention on purpose: `events` is the answer to "what changed on whose
    share at 03:31" (plex-safety rule 10), so it is the one thing an operator may want to keep
    far longer than the run detail around it.
    """
    if retention_months <= 0:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=retention_months * 30)
    return session.query(Event).filter(Event.ts < cutoff).delete(synchronize_session=False)


def _add_event(
    session: Session, scope: str, level: Level, run_id: int | None, *, dry_run: bool | None = None, **fields
):
    """Append one audit Event, injecting the run_id (and dry_run, where relevant) that every
    emitter shares (plex-safety rule 10). Callers pass only their distinctive message fields."""
    extra = {"dry_run": dry_run} if dry_run is not None else {}
    add_audit(session, scope, level, run_id=run_id, **extra, **fields)


def _emit_shared_row_event(session: Session, run_id: int, user_report, dry_run: bool) -> None:
    """The audit record for a shared row — it has no user, so it gets no RunUser row.

    Rule 10: every write, real or dry-run, leaves a structured event with its diff. "What changed
    on the shared row at 03:31" must be answerable from the UI.
    """
    _add_event(
        session,
        "run.shared",
        "error" if user_report.status == "error" else "info",
        run_id,
        dry_run=dry_run,
        row=user_report.slug,
        status=user_report.status,
        picks=len(user_report.picks),
        error=_masked(user_report.error),
        # A shared row gets no RunUser row, so this event is the ONLY place its outcome is
        # recorded — without the reason, "why did my shared row build nothing" is answerable
        # from the container log and nowhere else (issue #3).
        reason=user_report.reason,
        diff=user_report.diff.__dict__ if user_report.diff else {},
    )


def _pick_dicts(user_report) -> list[dict]:
    """A shared row's picks as JSON, matching the field set `get_run` renders for a user's picks.

    Kept out of the `picks` TABLE on purpose: `PickRow.user_id` is non-nullable and RESTRICT-keyed to
    a real account, and nullable-user pick rows would leak titles nobody watched into every per-user
    hit-rate and history query.
    """
    return [
        {
            # The ids come FIRST because they are what makes this blob joinable. Without them a
            # shared row's picks — which live only here, never in `picks` — could not be matched to a
            # watch event at all: the event arrives carrying a rating key, and this carried title and
            # year. Title matching is the kind of guess that has bitten this codebase before.
            "tmdb_id": p.tmdb_id,
            # TMDB ids are namespaced PER TYPE — movie 1399 is not show 1399 — so the id alone does
            # not identify a title: a shared-row credit matches on `(tmdb_id, media_type)`, so without
            # this it silently never matches.
            "media_type": p.media_type.value,
            "rating_key": p.rating_key,
            "rank": p.rank,
            "title": p.title,
            "reason": p.reason,
            "seed_title": p.seed_title,
            "sources": list(p.sources),
            "affinity": p.affinity,
            "year": p.year,
            "rating": p.rating,
        }
        for p in user_report.picks
    ]


def _persist_shared_row_report(session: Session, run_id: int, user_report, dry_run: bool) -> None:
    """One shared row's `run_shared_rows` record, and its delivery-ledger entries.

    The ledger write is not incidental. `_record_deliveries` was only ever called from
    `_persist_user_report`, which a shared row never reached — so a shared row's collections were
    absent from the ledger entirely, and a later reconcile had no ratingKey to find a row whose title
    it cannot re-derive. `delivery.py` already files them under this same `shared_<slug>` key.
    """
    slug = user_report.slug.removeprefix(f"{SHARED_SLUG_PREFIX}_")
    breakdown = user_report.breakdown or []
    # As RENDERED this run, from what was actually delivered — a row renamed later must not rewrite
    # what a past run says it built. Falls back to the slug when nothing was delivered (a skip).
    row_title = next((entry.get("row_title") or "" for entry in breakdown if entry.get("row_title")), slug)
    # Upsert: `persist_report` is a backstop that can run over a row a live path already wrote, and a
    # second INSERT on the same (run_id, collection_slug) would raise and cost the whole persist.
    row = session.get(RunSharedRow, (run_id, slug))
    if row is None:
        row = RunSharedRow(run_id=run_id, collection_slug=slug)
        session.add(row)
    row.row_title = row_title
    row.status = user_report.status
    row.error = _masked(user_report.error)
    row.reason = user_report.reason
    row.reason_code = user_report.reason_code
    row.duration_ms = int(user_report.duration_s * 1000)
    row.llm_tokens = user_report.llm_tokens
    row.llm_tokens_by_step = dict(user_report.llm_tokens_by_step)
    row.exa_searches = user_report.exa_searches
    row.diff = user_report.diff.__dict__ if user_report.diff else {}
    row.breakdown = breakdown
    row.trace = user_report.trace
    row.picks = _pick_dicts(user_report)
    # Stamped HERE, as the row is persisted, which is the moment its contents are on Plex. See the
    # column's own comment for why `Run.started_at` is the wrong clock.
    row.delivered_at = datetime.now(UTC)
    if not dry_run:
        _forget_removed_deliveries(session, user_report.slug, user_report.removed_deliveries)
        _record_deliveries(session, user_report.slug, breakdown)
        record_snapshots(session, run_id, user_report.slug, breakdown, user_id=None)


def _cost_blob(user_report) -> dict | None:
    """The per-row cost record for `RunUser.cost`, in integer milliseconds, or None when nothing
    was measured.

    None rather than `{}` on the empty case: an empty blob is indistinguishable from a real
    measurement of zero, and a person who never reached the shared gather (no rows due for them)
    has nothing recorded rather than a zero cost.
    """
    if not user_report.row_timing and not user_report.pool_costs and not user_report.setup_s:
        return None
    return {
        "setup_ms": int(user_report.setup_s * 1000),
        "rows": {
            slug: {"duration_ms": int(cost["duration_s"] * 1000), "blocked_ms": int(cost["blocked_s"] * 1000)}
            for slug, cost in user_report.row_timing.items()
        },
        "pools": [
            {
                "label": pool["label"],
                "tokens": pool["tokens"],
                "exa_searches": pool["exa_searches"],
                "duration_ms": int(pool["duration_s"] * 1000),
                "rows": list(pool["rows"]),
            }
            for pool in user_report.pool_costs
        ],
    }


def _trace_with_dry_run_picks(user_report, dry_run: bool) -> dict:
    """The user's trace, carrying a dry run's picks under ``"picks"``.

    A dry run writes no `PickRow` (`previous_picks` carries those forward, and a rehearsal must not seed
    tomorrow's run), so without this a practice run — "Try it" on an AI row — had nothing to show.
    `get_run` serves them from here for dry runs only.
    """
    if not dry_run:
        return user_report.trace
    return {**(user_report.trace or {}), "picks": _pick_dicts(user_report)}


def _persist_user_report(session: Session, run_id: int, user: User, user_report, dry_run: bool) -> None:
    """One user's RunUser row, their picks (non-dry-run only), and their run.user audit event."""
    user.cold_start = user_report.status == "cold_start"
    session.add(
        RunUser(
            run_id=run_id,
            user_id=user.id,
            status=user_report.status,
            error=_masked(user_report.error),
            reason=user_report.reason,
            duration_ms=int(user_report.duration_s * 1000),
            llm_tokens=user_report.llm_tokens,
            llm_tokens_by_step=dict(user_report.llm_tokens_by_step),
            exa_searches=user_report.exa_searches,
            diff=user_report.diff.__dict__ if user_report.diff else {},
            breakdown=user_report.breakdown,
            trace=_trace_with_dry_run_picks(user_report, dry_run),
            rows_considered=user_report.rows_considered or {},
            cost=_cost_blob(user_report),
        )
    )
    if not dry_run:
        # Forget BEFORE recording: a row removed and then re-delivered in the same run (a repair that
        # recreates it) must end up with the entry the delivery just wrote, not without one.
        record_delivery_boundaries(session, user, user_report.delivery_boundaries)
        _forget_removed_deliveries(session, user.slug, user_report.removed_deliveries)
        _record_deliveries(session, user.slug, user_report.breakdown)
        for pick in user_report.picks:
            session.add(
                PickRow(
                    run_id=run_id,
                    user_id=user.id,
                    tmdb_id=pick.tmdb_id,
                    media_type=pick.media_type.value,
                    rating_key=pick.rating_key,
                    rank=pick.rank,
                    collection_slug=pick.collection_slug,
                    section_key=pick.section_key,
                    library=pick.library,
                    title=pick.title,
                    reason=pick.reason,
                    sources=",".join(pick.sources),
                    affinity=pick.affinity,
                    seed_tmdb_id=pick.seed_tmdb_id,
                    seed_title=pick.seed_title,
                    rating=pick.rating,
                    year=pick.year,
                    recipe=pick.recipe,
                    built_at=pick.built_at,
                    lead_seed_tmdb_id=pick.lead_seed_tmdb_id,
                    lead_seed_title=pick.lead_seed_title or None,
                )
            )
        record_snapshots(session, run_id, user.slug, user_report.breakdown, user_id=user.id)
    _add_event(
        session,
        "run.user",
        "error" if user_report.status == "error" else "info",
        run_id,
        dry_run=dry_run,
        user=user_report.slug,
        status=user_report.status,
        diff=user_report.diff.__dict__ if user_report.diff else {},
        privacy_synced=user_report.privacy_synced,
        llm_tokens=user_report.llm_tokens,
        exa_searches=user_report.exa_searches,
        error=_masked(user_report.error),
    )


def audit_exclusions_skipped(session: Session, report: RunReport, *, dry_run: bool, run_id: int | None = None) -> None:
    """Add one `row.exclusions_skipped` event per person and row whose no-repeat or keep-out rules were set aside.

    The engine does that when honouring them would leave a row with nothing new to pick (#138): the row still
    delivers, and this says why it repeated titles it was told to avoid. Engine code cannot write events, so the
    report carries the row slugs and this turns them into events.

    Args:
        session: An open session; the caller owns the commit.
        report: The run's report; nothing is added when no person has any.
        dry_run: Whether the run only previewed.
        run_id: The persisted run.
    """
    for user_report in report.users:
        for row_slug in user_report.exclusions_skipped:
            _add_event(
                session,
                "row.exclusions_skipped",
                "info",
                run_id,
                dry_run=dry_run,
                user=user_report.slug,
                row=row_slug,
                reason="Skipping the no-repeat and keep-out rules for this person tonight: following them would "
                "have left the row with nothing new to pick.",
            )


def audit_converge_failures(
    session: Session, report: RunReport, *, dry_run: bool, run_id: int | None = None, job: str | None = None
) -> None:
    """Record that converge could not finish, so a row it should have taken down may still be showing."""
    if report.converge_failures:
        origin = {"job": job} if job is not None else {}
        failed = report.converge_failures
        _add_event(session, "run.converge_incomplete", "warning", run_id, dry_run=dry_run, failed=failed, **origin)


@dataclass(frozen=True)
class _WriteAudit:
    """The audit event one write belongs on. Writes with the same ``key`` in one pass share one event: ``merge``
    takes the stored message and returns the fields that change."""

    key: tuple
    scope: str
    level: Level
    fields: dict
    merge: Callable[[dict], dict]


def _write_audit(write: WriteEvent) -> _WriteAudit:
    match write:
        case RowSwept():
            # The sweep is SERVER-wide, and deleting someone's row is the most destructive thing a pass does.
            return _WriteAudit(
                ("run.sweep",),
                "run.sweep",
                "warning",
                {
                    "reason": "row was broken beyond repair in place: no share filter could hide it (wrong "
                    "type for its library, or no shortlist label at all, an orphan from an interrupted "
                    "run), or it shared a collection tag with other people's rows and held their picks. Keys "
                    "starting 'freed-name helper:' are not rows: a helper a stopped run left behind while "
                    "freeing a row's name",
                    "deleted": {write.slug: [write.title]},
                },
                lambda old: {
                    "deleted": {**old["deleted"], write.slug: [*old["deleted"].get(write.slug, []), write.title]}
                },
            )
        case FilterWritten():
            # Changing someone's Plex share permissions is the most sensitive thing Shortlist does. A write
            # plex.tv never answered may or may not be stored: say so, as the uninstall audit does.
            fields = {field: {"before": before, "after": after} for field, (before, after) in write.fields.items()}

            def rewritten(old: dict) -> dict:
                # The earliest `before` stands, so the event says what the account started as.
                kept = {
                    name: {"before": old["fields"].get(name, value)["before"], "after": value["after"]}
                    for name, value in fields.items()
                }
                return {"fields": {**old["fields"], **kept}, "verified": False if write.unconfirmed else None}

            return _WriteAudit(
                ("run.privacy_sync", write.account_id),
                "run.privacy_sync",
                "info",
                {
                    "plex_account_id": write.account_id,
                    "username": write.username,
                    "fields": fields,
                    **({"verified": False} if write.unconfirmed else {}),
                },
                rewritten,
            )
        case TrimChanged():
            trim = write.trim
            undone = bool(trim.get("undone"))
            undo_error = trim.get("undo_error")
            stands = {
                "step": "trim_undo_failed" if undo_error else "trim_undo" if undone else "trim",
                "plex_account_id": write.account_id,
                "username": trim["username"],
                "fields": {
                    field: {"before": before, "after": after} for field, (before, after) in trim["fields"].items()
                },
                "removed": trim["removed"],
                "verified": trim["verified"],
                **({"undo_error": undo_error} if undo_error else {}),
            }
            return _WriteAudit(
                ("run.privacy_sync", write.account_id, "trim"),
                "run.privacy_sync",
                "error" if undone or undo_error else "info",
                stands,
                lambda old: stands,
            )
        case RowDemoted():
            # Info, not warning: each demotion is the intended effect of a setting or a correction that only
            # hides more.
            return _WriteAudit(
                ("run.demote",),
                "run.demote",
                "info",
                {"demoted": [write.entry]},
                lambda old: {"demoted": [*old["demoted"], write.entry]},
            )
        case OrphanDeleted():
            # The one irreversible thing converge does, so it has its own scope: "what was destroyed at 03:31"
            # must be answerable without reading through demotions.
            return _WriteAudit(
                ("run.orphan_delete",),
                "run.orphan_delete",
                "warning",
                {
                    "reason": "its label names no one Shortlist knows (the person was removed from the server or "
                    "from Shortlist) and the roster read was complete, so the collection was deleted",
                    "deleted": [write.entry],
                },
                lambda old: {"deleted": [*old["deleted"], write.entry]},
            )
        case VerificationCleared():
            return _WriteAudit(
                ("run.privacy_check",),
                "run.privacy_check",
                "info",
                {"cleared": [write.account_id]},
                lambda old: {"cleared": [*old["cleared"], write.account_id]},
            )


class WriteRecorder:
    """`EngineContext.on_write` for the server: each write is stored the moment it is made, so a pass that raises,
    or a process that is killed, keeps the record of what it had already done (plex-safety rule 10).

    Most of the accounts and rows these name are NOT in the run's user list — people the server is merely shared
    with, paused and disabled people — so they have no RunUser row to carry the audit.

    Called from the engine's worker threads. A write the database would not take is kept and saved with the next
    one, or by `save` at the end of the pass.
    """

    def __init__(
        self, sessions: sessionmaker[Session], *, dry_run: bool, run_id: int | None = None, job: str | None = None
    ) -> None:
        """Args:
        sessions: The app's session factory.
        dry_run: Whether the pass only previews.
        run_id: The persisted run, or None when a job runs the pass.
        job: The job kind running the pass. Omitted from a run's event.
        """
        self._sessions = sessions
        self._dry_run = dry_run
        self._run_id = run_id
        self._job = job
        self._unsaved: list[WriteEvent] = []
        self._events: dict[tuple, int] = {}  # `_WriteAudit.key` -> the event this pass stored for it
        self._lock = threading.Lock()

    def __call__(self, write: WriteEvent) -> None:
        with self._lock:
            self._unsaved.append(write)
        try:
            self.save()
        except Exception as e:
            log_failure("could not record a Plex write yet; it is kept and tried again", e, "WARNING")

    def save(self) -> None:
        """Store every write not stored yet; raises when the database will not take them."""
        with self._lock:
            if not self._unsaved:
                return
            events = dict(self._events)
            with self._sessions() as session:
                for write in self._unsaved:
                    self._store(session, write, events)
                session.commit()
            self._events = events
            self._unsaved.clear()

    def _store(self, session: Session, write: WriteEvent, events: dict[tuple, int]) -> None:
        if isinstance(write, VerificationCleared):
            user = session.scalar(select(User).where(User.plex_account_id == write.account_id))
            # The engine clears an account left alone every night, whether or not anything was stored for it.
            if user is None or user.group_verified_code is None:
                return
            if not self._dry_run:
                user.group_verified_code = None
        audit = _write_audit(write)
        stored = session.get(Event, events[audit.key]) if audit.key in events else None
        if stored is not None:
            changes = audit.merge(stored.message)
            # A change to None says the key no longer applies.
            dropped = {name for name, value in changes.items() if value is None}
            stored.message = {
                name: value for name, value in {**stored.message, **changes}.items() if name not in dropped
            }
            stored.level = audit.level
            return
        origin = {"job": self._job} if self._job is not None else {}
        event = add_audit(
            session, audit.scope, audit.level, run_id=self._run_id, dry_run=self._dry_run, **audit.fields, **origin
        )
        session.flush()
        events[audit.key] = event.id


def audit_group_labels(
    session: Session, report: RunReport, *, dry_run: bool, run_id: int | None = None, job: str | None = None
) -> None:
    """Audit the group-label side of a pass (plex-safety rule 10).

    One `run.group_labels` event per label write (backfill adds and removes, privacy-check collections deleted,
    code conflicts), and one `run.privacy_check` event for what the pass verified, skipped and flushed. Each adds
    nothing when the pass had nothing to say.
    """
    origin = {"job": job} if job is not None else {}
    for entry in report.group_label_writes:
        conflict = entry["action"] == "conflict"
        failed = entry.get("error") is not None
        _add_event(
            session,
            "run.group_labels",
            "error" if conflict else "warning" if failed else "info",
            run_id,
            dry_run=dry_run,
            action=entry["action"],
            section_key=entry.get("section_key"),
            label=entry.get("label"),
            rating_keys=entry.get("rating_keys", []),
            applied=entry["applied"],
            error=entry.get("error"),
            **({"code": entry["code"], "slugs": entry["slugs"]} if conflict else {}),
            **origin,
        )
    flushed = report.filter_flushed
    if report.group_verifications or report.trim_skipped or flushed:
        _add_event(
            session,
            "run.privacy_check",
            "info",
            run_id,
            dry_run=dry_run,
            verified=dict(report.group_verifications),
            skipped=dict(report.trim_skipped),
            flushed=flushed,
            **origin,
        )


def persist_group_verifications(session: Session, report: RunReport, *, dry_run: bool) -> None:
    """Store the codes the engine verified this pass, and delete the records it cleared.

    A dry run verifies nothing real, so it stores nothing. The engine lists a record to clear when an account's
    sharing is left alone, a trim leaks or is not flushed, or a write is unconfirmed; a code change clears it in
    `group_codes.claim_group_code`. A trim also deletes the record itself before it writes, and lists it here as
    verified again only after a clean check. Cleared records are applied first.
    """
    if dry_run:
        return
    wanted = set(report.group_verifications) | set(report.group_verifications_cleared)
    if not wanted:
        return
    users = {u.plex_account_id: u for u in session.query(User).filter(User.plex_account_id.in_(wanted))}
    for account_id in report.group_verifications_cleared:
        if account_id in users:
            users[account_id].group_verified_code = None
    for account_id, code in report.group_verifications.items():
        if account_id in users:
            users[account_id].group_verified_code = code


def audit_hub_orderings(
    session: Session, report: RunReport, *, dry_run: bool, run_id: int | None = None, job: str | None = None
) -> None:
    """Add one event per Recommended-shelf record: a library we moved rows in, or a placement we did not apply.

    Moving a managed hub shifts every collection's position on a server-wide shelf that a co-managing tool
    (Kometa) also cares about, so "what changed on the shelf at 03:31" has to be answerable (plex-safety
    rule 10). A run's events are `run.hub_*`; a job persists no run and writes `shelf.*`.

    An unplaced record gets its OWN scope. `_shelf_contention` reads `shelf.order`/`run.hub_order` within a
    bounded event budget looking for rows moved over and over; one stale anchor writes a record every pass,
    so sharing the scope would let a setting nobody has fixed crowd out the evidence contention needs. A row
    with nothing built in a library yet (`nothing_built`) is expected there, so it is info, not a warning.

    Args:
        session: An open session; the caller owns the commit.
        report: The pass's report; one event per `hub_orderings` entry.
        dry_run: Whether the pass only previewed its moves.
        run_id: The persisted run, or None when a job ran the pass.
        job: The job kind that ran the pass. Omitted from a run's event, as on `run.sweep`.
    """
    origin = {"job": job} if job is not None else {}
    for entry in report.hub_orderings:
        # `verified` is the whole point of the record. "We asked" and "it happened" are different
        # facts — a co-managing tool (agregarr, Kometa) reorders the same shelf on its own clock — and an
        # audit that only ever said the first would report a shelf owned by another tool as a
        # successful reorder. An unplaced entry asked Plex for nothing, so it carries no `verified`.
        verified = entry.verified
        unplaced = not entry.placed
        nothing_built = entry.nothing_built
        failed = (unplaced and not nothing_built) or verified is False
        # A dry run asked Plex for nothing, so it is a preview either way, never a warning.
        level: Level = "warning" if failed and not dry_run else "info"
        fields = {
            "library": entry.library,
            "anchor": entry.anchor,
            "moved": entry.moved,
            # How many hubs the pass repositioned in TOTAL. A bottom-build writes to the backbone as
            # well as to our rows, and `moved` names only ours — so without this the feed understates
            # what reached Plex (plex-safety rule 10).
            "repositioned": entry.repositioned,
            "verified": verified,
            "reason": entry.reason,
            # The row that could not be placed, when the record is about one. Kept apart from
            # `anchor`, which everywhere else names what we anchored TO (rule 10).
            "row": entry.row,
            **({"nothing_built": True} if nothing_built else {}),
            **origin,
        }
        fields["dry_run"] = dry_run
        # Spelled out at each call: `test_plex_write_scopes` reads the scopes off the writers.
        if run_id is None:
            _add_event(session, "shelf.unplaced" if unplaced else "shelf.order", level, run_id, **fields)
        else:
            _add_event(session, "run.hub_unplaced" if unplaced else "run.hub_order", level, run_id, **fields)


def _requests_warnings(requests) -> list[str]:
    """What the run page says beside "Requested": settings gaps, and why the whole pass failed if it did."""
    if requests is None:
        return []
    failed = [f"The request pass failed: {requests.error}"] if requests.error else []
    return [*requests.warnings, *failed]


def _emit_request_events(session: Session, run_id: int, report, waiting: int = 0) -> None:
    # Ran out of quota ordering a row or gating requests, so ratings fell back to TMDB. Drives the quota alert.
    if report.mdblist_rate_limited:
        _add_event(session, "requests.rate_limited", "warning", run_id, dry_run=report.dry_run)
    # Not under a `run.` scope: the bell counts errors outside it, and no other alert covers a failed pass.
    if report.requests is not None and report.requests.error:
        _add_event(session, "requests.failed", "error", run_id, dry_run=report.dry_run, detail=report.requests.error)
    # Sonarr/Radarr requests. Adding a title to a download app is a real outward-facing
    # write (it consumes disk and bandwidth), so every request — and every skip — is audited
    # with the app's own outcome message, dry-run included (plex-safety rule 10 spirit).
    if report.requests is not None and report.requests.warnings:
        for msg in report.requests.warnings:
            _add_event(session, "requests.incomplete_config", "warning", run_id, dry_run=report.dry_run, detail=msg)
    if report.requests is not None and report.requests.ratings_unavailable:
        _add_event(session, "requests.ratings_unavailable", "warning", run_id, dry_run=report.dry_run)
    # A run that asked for nothing still emits an event: otherwise "Shortlist has sent Radarr nothing
    # for five days" leaves no trace in the app beyond one INFO line in the
    # container log. Record the shape of the zero: how many titles cleared the base floors, how many
    # the rating gate got to rate, and what that cost. A gate that stopped short of the pool is the
    # actionable case (raise max_per_run / lower the floor); one that rated everything and still
    # passed nothing means the floors themselves are too high for this library.
    # Fires on `wanted`, not on `pool_size`: a run that wanted 702 titles and passed none of them
    # through the base floors is the MOST actionable shape there is (loosen min_demand or the year
    # window), and keying on the pool skipped exactly that case. `wanted == 0` stays silent — nothing
    # was missing, which is not a problem to report.
    if report.requests is not None and report.requests.wanted and not report.requests.considered:
        # How many people's demand fed this pass, and the floor it had to clear. Demand counts
        # DISTINCT wanters, so a run covering fewer people than the floor cannot fill the pool no
        # matter what the settings say — a one-user manual run against `min_demand=2` is guaranteed
        # to land here. That is not a warning and it is not the owner's floors: it is the run's own
        # scope, so it is recorded as INFO and `notifications._requests_found_nothing` skips it.
        population = len(report.users)
        unreachable = report.requests.demand_floor > population
        _add_event(
            session,
            "requests.none_qualified",
            "info" if unreachable else "warning",
            run_id,
            dry_run=report.dry_run,
            wanted=report.requests.wanted,
            pool_size=report.requests.pool_size,
            dropped_by_language=report.requests.dropped_by_language,
            examined=report.requests.examined,
            lookups_spent=report.requests.lookups_spent,
            exhausted_pool=report.requests.examined >= report.requests.pool_size,
            users=population,
            demand_floor=report.requests.demand_floor,
            demand_unreachable=unreachable,
            ratings_unavailable=report.requests.ratings_unavailable,
        )
    # Written when the pass queued OR sent anything. `outcomes` holds only what was asked of an Arr, so
    # gating on it alone left a night that queued 51 titles for approval with no audit record at all.
    if report.requests is None or not (report.requests.outcomes or report.requests.queued):
        return
    _add_event(
        session,
        "run.requests",
        "info",
        run_id,
        dry_run=report.dry_run,
        considered=report.requests.considered,  # qualifying: cleared the rating/vote thresholds
        queued=len(report.requests.queued),
        # `queued` includes titles already requested or already in the library, which wait nowhere;
        # `waiting` is the part that actually reached the Requests inbox.
        waiting=waiting,
        sent=len(report.requests.sent),
        outcomes=[
            {
                "tmdb_id": o.tmdb_id,
                "title": o.title,
                "media_type": o.media_type.value,
                "status": o.status,
                "detail": o.detail,
            }
            for o in report.requests.outcomes
        ],
    )


def persist_request_queue(session: Session, run_id: int, report) -> int:
    """Save the titles a run wanted but did not auto-send, for the owner to approve by hand.

    Real runs only — a dry run is a preview and must not mutate the inbox. One row per
    (tmdb_id, media_type): a re-surfaced title refreshes the live facts of a still-pending row;
    a title already sent or rejected is left alone, so a download-in-progress isn't re-queued and
    a dismissed suggestion can't reappear every night.

    A pending title that has since ARRIVED in the library (grabbed elsewhere) is dropped, so the
    inbox never lingers on titles the owner already has. Same for one an ARR now tracks (added
    by hand, by another tool, or before the sent-ledger existed): while it downloads — or
    forever, if unaired — it's absent from Plex, so only the arr-presence prune can catch it.

    Returns:
        How many queued titles are now WAITING in the inbox because of this run (newly filed or
        refreshed pending rows). Queued titles already sent or already present wait nowhere.
    """
    if report.requests is None or report.dry_run:
        return 0
    waiting: set[tuple[int, str]] = set()
    existing = {(r.tmdb_id, r.media_type): r for r in session.query(RequestCandidate).all()}
    # Drop pending candidates the library now holds; leave sent/rejected alone (owner-actioned).
    # `arr_present` is best-effort: empty when a check was skipped or failed.
    present = report.library_present | report.requests.arr_present
    # A title this run SENT is never pruned, however the presence checks read it: the send is the
    # newer fact, and filing it as `sent` is the whole reason a downloading title isn't re-requested
    # tomorrow night. Without this the sent pass below re-inserts the key the prune just deleted.
    sent_keys = {m.key for m in report.requests.sent}
    for key in [k for k, r in existing.items() if r.status == "pending" and k in present and k not in sent_keys]:
        session.delete(existing.pop(key))
    # The deletes go out BEFORE any insert below. SQLAlchemy orders a flush by mapper, not by the
    # order you called it in, so INSERTs for a table precede its DELETEs — and one key that is both
    # pruned and re-filed then trips the UNIQUE constraint, losing the ENTIRE report, not just the
    # inbox row (issue #104). Nothing below re-files a pruned key any more; this keeps it that way.
    session.flush()
    for m in report.requests.queued:
        key = m.key
        if key in present:
            # The library or an Arr already has it — the prune above is the right answer, and
            # re-queueing would put the row straight back for the next run to delete again.
            continue
        row = existing.get(key)
        if row is None:
            # Registered, not just added: a key reaching this loop twice would otherwise insert
            # twice and lose the ENTIRE report to the UNIQUE constraint. The engine dedupes before
            # this point, but the barrier belongs on both sides of that contract (issue #104).
            existing[key] = _candidate_row(m, run_id, status="pending")
            session.add(existing[key])
            waiting.add(key)
        elif row.status == "pending":
            _refresh_pending(row, m)
            waiting.add(key)

    # The titles this run AUTO-SENT are filed as `sent` too. Without this the ledger only knew
    # about titles the owner sent by hand, so an auto-sent title still downloading was "missing"
    # again tomorrow: it out-ranked everything by demand, re-consumed one of `max_per_run` every
    # single night, and the queue starved on the same few titles forever.
    # The Arr's answer per auto-sent title, so the sent log records the outcome ("requested",
    # "already in Radarr", …), not just that it went.
    auto_outcomes = {o.key: o for o in report.requests.outcomes}
    for m in report.requests.sent:
        key = m.key
        row = existing.get(key)
        outcome = auto_outcomes.get(key)
        if row is None:
            new_row = _candidate_row(m, run_id, status="sent")
            new_row.sent_at = datetime.now(UTC)
            if outcome is not None:
                new_row.detail = outcome.detail
            existing[key] = new_row  # same barrier as the queued pass above
            session.add(new_row)
        else:
            # Only on the TRANSITION: a title re-surfaced by a later run is not a second send,
            # and re-stamping would keep sliding it into the current window for ever.
            if row.status != "sent":
                row.sent_at = datetime.now(UTC)
            row.status = "sent"
            if outcome is not None:
                row.detail = outcome.detail
            if m.arr_slug:  # keep an existing slug if this pass somehow didn't resolve one
                row.arr_slug = m.arr_slug
            waiting.discard(key)
    return len(waiting)


def kept_stats(stats: dict | None) -> dict:
    """The queue-time stats keys a run keeps when it finishes, by either road (finalised or errored).

    `assistant_*` is the assistant handoff; `scope` lets the early requests-row poll tell what the run covered
    (#191); `requested` is what "Run again" repeats. One helper for both writers so they cannot drift.
    `expected_*` stay dropped: the Runs page falls back to `run.users` once a run is done.
    """
    return {
        key: value
        for key, value in (stats or {}).items()
        if key.startswith("assistant_") or key in ("scope", "requested")
    }


def privacy_measurements(report: RunReport) -> dict:
    """What a pass actually looked at of who can see whose rows, under the keys `Run.stats` uses.

    A key is present only when this pass measured it, so an empty value is a finding that clears an alert and an
    absent one says nothing. A saved run and the privacy sync both store exactly this.
    """
    stats: dict = {}
    # Present ONLY when the pass reached the privacy phase and actually looked. Readers pick the
    # latest run or privacy sync carrying this key and treat it as the truth, so writing it unconditionally meant a
    # run that died in the sweep phase published an empty finding and silently cleared a live alert
    # and every badge. Absent now means "this run did not measure", which is what they already
    # assumed it meant.
    if report.unhideable_measured:
        stats["unhideable_rows"] = dict(report.unhideable_rows)
        # Same measured-flag discipline, same reason: the privacy loop that fills it ran, so empty is a
        # finding that clears the alert (#116 — filters Plex itself cannot read).
        stats["unreadable_filters"] = dict(report.unreadable_filters)
        # Accounts the privacy loop could not vouch for, written empty too: absent reads as "not recorded",
        # which the run page shows as not fully measured, never as "nobody".
        stats["privacy_unchecked"] = list(report.privacy_unchecked)
        stats["privacy_write_failed"] = list(report.privacy_write_failed)
        stats["privacy_left_alone"] = list(report.privacy_left_alone)
    # Accounts whose filter Shortlist wrote and Plex is not applying. Written on every run that
    # actually MEASURED, empty included — that empty dict is what lets a fixed server clear the
    # alert. Keyed on the measured flag rather than on emptiness, because the notification reads the
    # newest run carrying the key: writing only when non-empty pinned an undismissable error card
    # through every clean run that followed one bad night.
    if report.filters_enforcement_measured:
        stats["filters_not_enforced"] = dict(report.filters_not_enforced)
    return stats


def _finalize_run(
    run: Run,
    report,
    status: str | None,
    ok: int,
    errors: int,
    skipped: int = 0,
    requests_waiting: int = 0,
    shared: dict[str, int] | None = None,
) -> None:
    # `report.ok` — not `errors == 0`. A run-level failure (the sweep could not run, so we
    # refused to write) has no per-user error to count, and must never report success.
    run.status = status or ("ok" if report.ok else "error")
    run.finished_at = datetime.now(UTC)
    # Run-total AI cost, summed from every user (real + shared). by_step merges each user's
    # {llm_web: n} so the run header can show WHERE the tokens went. (Since the curate step was
    # removed, llm_web — web-search title discovery — is the only paid AI path left.)
    tokens_by_step: dict[str, int] = {}
    for user_report in report.users:
        for step, n in user_report.llm_tokens_by_step.items():
            tokens_by_step[step] = tokens_by_step.get(step, 0) + n
    # Titles added to / rotated out of everyone's rows this run (summed across users' diffs), so
    # the runs list can show at a glance how much actually changed on Plex.
    titles_added = sum(len(u.diff.added) for u in report.users if u.diff)
    titles_removed = sum(len(u.diff.removed) for u in report.users if u.diff)
    stats = {
        "users_ok": ok,
        "users_error": errors,
        # Built nothing, but nothing went wrong — see RunUser.reason for which case it was.
        "users_skipped": skipped,
        "shared_ok": (shared or {}).get("ok", 0),
        "shared_error": (shared or {}).get("error", 0),
        "shared_skipped": (shared or {}).get("skipped", 0),
        "dry_run": report.dry_run,
        "rows_swept": sum(
            len(titles) for key, titles in report.swept_rows.items() if not key.startswith(FREED_NAME_HELPER_KEY)
        ),
        "shares_updated": sum(1 for write in report.filter_writes.values() if not write.get("unconfirmed")),
        "titles_added": titles_added,
        "titles_removed": titles_removed,
        "titles_requested": report.requests.requested if report.requests else 0,
        "requests_warnings": _requests_warnings(report.requests),
        # How many are WAITING for the owner. Without it "0 requested" reads as a failure even when
        # the run worked perfectly and simply put five titles in the inbox for approval.
        "requests_queued": len(report.requests.queued) if report.requests else 0,
        # The part of `requests_queued` that really sits in the Requests inbox. The rest was already
        # requested or already in the library, so "N waiting for approval" would be false for it.
        "requests_waiting": requests_waiting,
        # What "0 requested" was arrived at from — see RequestReport. Kept beside the count because a
        # zero on its own is unreadable, and the run page is where it gets read.
        "requests_wanted": report.requests.wanted if report.requests else 0,
        # Per row, because the aggregates cannot answer the question the feature exists to make
        # answerable: WHICH row was starved. Written only when there is something to say — a run with
        # requests off, or one that never reached the request phase, records no empty dicts.
        **(
            {
                "requests_by_row": {
                    slug: {
                        "pool": report.requests.pool_by_row.get(slug, 0),
                        "examined": report.requests.examined_by_row.get(slug, 0),
                        "considered": report.requests.considered_by_row.get(slug, 0),
                        "claimed": report.requests.claimed_by_row.get(slug, 0),
                        "sent": report.requests.sent_by_row.get(slug, 0),
                    }
                    for slug in report.requests.pool_by_row
                }
            }
            if report.requests and report.requests.pool_by_row
            else {}
        ),
        "requests_pool": report.requests.pool_size if report.requests else 0,
        "requests_examined": report.requests.examined if report.requests else 0,
        "requests_lookups": report.requests.lookups_spent if report.requests else 0,
        "requests_ratings_unavailable": bool(report.requests and report.requests.ratings_unavailable),
        "llm_tokens": sum(u.llm_tokens for u in report.users),
        # The output share of that total, which the provider bills at a higher rate. Absent on runs
        # recorded before it was measured — the UI then shows the total alone.
        "llm_output_tokens": sum(u.llm_output_tokens for u in report.users),
        "llm_tokens_by_step": tokens_by_step,
        "ai_posters_made": report.ai_posters_made,
        "ai_posters_failed": report.ai_posters_failed,
        "exa_searches": sum(u.exa_searches for u in report.users),
        # Cache hits served from the shared web-search cache (`WEB_SEARCH_CACHE_TTL_S`). Reported so the UI can read
        # "1 searched · N from cache" — without it a fully-cached run shows a bare exa_searches:1
        # and looks like the source did nothing (it didn't: the cache did the work).
        "exa_cache_hits": sum(u.exa_cache_hits for u in report.users),
        # Which sources failed, and for how many people. Written only by a run that gathered for somebody, empty
        # included: the bell reads the newest run carrying the key, so a clean run clears it and a run that never
        # searched does not.
        **(
            {"failed_sources": dict(Counter(source for u in report.users for source in u.failed_sources))}
            if any(u.pool_costs or u.failed_sources for u in report.users)
            else {}
        ),
        "error": _masked(report.error),
        # Every account whose share filter Plex refused this run. These are the reason nothing
        # was promoted, so the UI can say so instead of leaving "Failed" unexplained (issue #1).
        "promotion_blockers": list(report.promotion_blockers),
    }
    if report.trim_ran:
        stats["privacy_trim"] = {
            "trimmed": len(report.filter_trims),
            "skipped": dict(report.trim_skipped),
            "undone": sum(1 for t in report.filter_trims.values() if t.get("undone")),
        }
    # Accounts Plex refuses a hide-list for that can nonetheless SEE other people's rows. Not a
    # blocker — nothing we do hides them — so the run succeeds and this is how the owner finds out.
    #
    stats.update(privacy_measurements(report))
    # Written only on a run that measured, empty included: the notification reads the newest run carrying the key.
    if report.slow_smart_collections is not None:
        stats["slow_smart_collections"] = [
            {
                "section_key": c.section_key,
                "section_title": c.section_title,
                "rating_key": c.rating_key,
                "title": c.title,
            }
            for c in report.slow_smart_collections
        ]
    # Accounts the owner left alone whose excludes could not be taken back off. Written only when
    # non-empty: an empty key would read as a measurement on every run that never got this far.
    if report.left_alone_failures:
        stats["left_alone_failures"] = {
            str(account): _masked(why) for account, why in report.left_alone_failures.items()
        }
    # Assigned whole rather than mutated in place: `stats` is a JSON column, and an in-place edit
    # after assignment would not reliably mark it dirty.
    # `scope` rides along so the early requests-row poll can tell what a finished run covered (#191);
    # `expected_*` stay dropped, because the Runs page falls back to `run.users` once a run is done.
    run.stats = {**stats, **kept_stats(run.stats)}
