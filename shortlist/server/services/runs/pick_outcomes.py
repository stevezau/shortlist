"""Crediting watches to the picks that were delivered, and withdrawing credit for one unwatched again."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cached_property

from loguru import logger
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.models import TRAILER_SOURCE
from shortlist.engine.timestamps import as_utc
from shortlist.server.db.models import (
    PickRow,
    SharedRowWatch,
    User,
    WatchSession,
)
from shortlist.server.services.rows.delivery_snapshots import (
    current_pick_ids,
)
from shortlist.server.services.watching.events import (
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

#: A trailer row showed a stand-in: watching the real title once it arrives is no watch of that pick.
_NOT_A_TRAILER = PickRow.sources != TRAILER_SOURCE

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


def session_finished(offset_ms: int, duration_ms: int | None) -> bool:
    """Whether a playback this far through counts as finished, by the test pick credit uses."""
    percent = WatchSession(max_offset_ms=offset_ms, duration_ms=duration_ms).percent
    return percent is not None and percent >= FINISHED_PERCENT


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
            session.query(PickRow)
            .filter(PickRow.user_id == user.id, PickRow.id.in_(live_pick_ids_for_user), _NOT_A_TRAILER)
            .all()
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
                _NOT_A_TRAILER,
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
    _only: frozenset[int] | None

    @cached_property
    def progress(self) -> dict[tuple[int, int, str], tuple[datetime, int | None]]:
        """How far each title actually got, keyed the same way the events are. Stamped onto the pick
        so the report can separate "opened and closed" from "gave it a real go" without joining
        sessions on every read."""
        return session_progress(self._session, attribution_floor(self._session), self._tmdb_of, self._only)

    @cached_property
    def observed(self) -> dict[int, set[tuple[int, str]]]:
        """Every title we have WATCHED HAPPEN for each account — a session or a play-log entry. Used
        only to decide what `_withdraw_unwatched` must keep its hands off."""
        out: dict[int, set[tuple[int, str]]] = defaultdict(set)
        for account_id, _when, keys in self._scan:
            out[account_id] |= keys
        return out


def _credit_inputs(session: Session, *, snapshot_path: bool, only: frozenset[int] | None = None) -> _CreditInputs:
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
        only: Just these Plex accounts, with the credits a pass over everyone would give them.
    """
    accounts, rating_keys = played(session, only)
    snapshots = delivery_snapshots(session, only)
    membership = RowMembership(session, snapshots, accounts=None if snapshot_path else accounts)
    # A title's rating key can be recorded in somebody else's row only, so the map always reads every snapshot.
    tmdb_of = tmdb_by_rating_key(session, rating_keys, snapshots if only is None else None)
    scan = scan_plays(session, tmdb_of, only)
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
        _only=only,
    )


def reconcile_from_events(sessions: sessionmaker[Session], account_id: int | None = None) -> int:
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

    Args:
        sessions: Session factory.
        account_id: The Plex account that just played something, or None for everyone. A pass over everyone reads
            every play and every row ever delivered, so on a big server it takes many seconds.
    """
    changed = 0
    with sessions() as session:
        inputs = _credit_inputs(
            session, snapshot_path=False, only=None if account_id is None else frozenset({account_id})
        )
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
