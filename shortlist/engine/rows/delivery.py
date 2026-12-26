"""Writing built rows to Plex, always unpromoted, and taking rows down: the write lock, the ledger checks and
the removals."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager

from loguru import logger

from shortlist.engine.clients.plex_http import retry_idempotent
from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.clients.poster import PosterArtist
from shortlist.engine.context import EngineContext, emit
from shortlist.engine.models import (
    CollectionDiff,
    EngineConfig,
    Pick,
    RowSpec,
    TitleKey,
    UserProfile,
    UserRunReport,
    WrittenDetails,
    plex_sort,
)
from shortlist.engine.plex.delivery import RowDeliveryRetry, deliver_rows, remove_row
from shortlist.engine.rows.pools import RowPolicy
from shortlist.engine.rows.posters import draw_posters
from shortlist.engine.rows.settings import effective_cold_start, is_muted, rows_as_seen_by
from shortlist.engine.rows.targets import titles_only_others_build
from shortlist.engine.themes.themes import ThemeSpec


def _blank_row_cost() -> dict[str, float]:
    return {"duration_s": 0.0, "blocked_s": 0.0}


@contextmanager
def row_timer(report: UserRunReport, slug: str) -> Iterator[None]:
    """Time one row's own work, charging any write-lock wait inside it to that row.

    Stamps on EVERY exit. The delivery loop `break`s both on a cancel and on a row whose write was
    stopped, and an interrupted row still cost the time it spent — leaving it unstamped would make
    it indistinguishable from a row that was never recorded at all.
    """
    entry = report.row_timing.setdefault(slug, _blank_row_cost())
    report.lock_bucket = slug
    started = time.monotonic()
    try:
        yield
    finally:
        entry["duration_s"] += round(time.monotonic() - started, 3)
        report.lock_bucket = None


@contextmanager
def _timed_lock(ctx: EngineContext, report: UserRunReport) -> Iterator[None]:
    """Take the run's write lock, charging the WAIT to the report's current row bucket.

    At concurrency > 1 every Plex write is serialized, so a row's wall clock silently absorbs time
    spent waiting on OTHER people's writes — time that is not this row's work, and that makes two
    rows on a busy run incomparable. Recording it separately is what keeps the comparison honest.

    The cursor lives on the REPORT, never on ``ctx``: ctx is shared by the whole user pool, so an
    accumulator there would bill one person's wait to another person's row.
    """
    started = time.monotonic()
    with ctx.write_lock:
        bucket = report.lock_bucket
        if bucket is not None:
            report.row_timing.setdefault(bucket, _blank_row_cost())["blocked_s"] += round(time.monotonic() - started, 3)
        yield


def _ledger_entries(
    delivered_keys: Mapping[tuple[str, str, str], int], user_slug: str
) -> Iterator[tuple[str, str, int]]:
    """(row slug, section key, ratingKey) for every collection the delivery ledger gives this user."""
    for (slug, row_slug, section_key), key in delivered_keys.items():
        if slug == user_slug:
            yield row_slug, section_key, key


def _ledger_keys(
    ctx: EngineContext, user: UserProfile, spec: RowSpec, *, claimed_this_run: set[tuple[str, int]] | None = None
) -> dict[str, int]:
    """{section key -> ratingKey} for THIS user's copy of THIS row, from the delivery ledger.

    The only handle on a `{top_seed}` row, whose title was different every run and so matches nothing
    computed from config. See `remove_row` for why identity is safe here. `claimed_this_run` drops what this
    run has already delivered to (`_claimed_this_run`).
    """
    skip = claimed_this_run or set()
    return {
        section_key: key
        for row_slug, section_key, key in _ledger_entries(ctx.delivered_keys, user.slug)
        if row_slug == spec.slug and (section_key, key) not in skip
    }


def _other_rows_keys(
    ctx: EngineContext, user: UserProfile, spec: RowSpec, *, claimed_this_run: set[tuple[str, int]] | None = None
) -> dict[str, frozenset[int]]:
    """`other_rows_keys` for one user's row in a run."""
    return other_rows_keys(ctx.delivered_keys, user.slug, spec.slug, claimed_this_run=claimed_this_run)


def other_rows_keys(
    delivered_keys: Mapping[tuple[str, str, str], int],
    user_slug: str,
    slug: str,
    *,
    claimed_this_run: set[tuple[str, int]] | None = None,
) -> dict[str, frozenset[int]]:
    """{section key -> ratingKeys} of this user's OTHER rows: the delivery ledger's, and what this run has
    already written for them (`_claimed_this_run`), which the ledger does not hold yet.

    Delivery never writes, rebuilds or deletes one of these, and no removal, rename or poster reset matches one
    by title: a title can be worn by another row's collection.
    """
    keys: dict[str, set[int]] = {}
    for row_slug, section_key, key in _ledger_entries(delivered_keys, user_slug):
        if row_slug != slug:
            keys.setdefault(section_key, set()).add(key)
    for section_key, key in claimed_this_run or ():
        keys.setdefault(section_key, set()).add(key)
    return {section_key: frozenset(found) for section_key, found in keys.items()}


def _names_without_a_record(
    ctx: EngineContext, user: UserProfile, cfg: EngineConfig, spec: RowSpec
) -> set[tuple[str, str]]:
    """{(section key, title)} of this user's other rows that the ledger records no collection for in that library."""
    recorded = {(row_slug, section_key) for row_slug, section_key, _ in _ledger_entries(ctx.delivered_keys, user.slug)}
    return {
        (section_key, name)
        for other in rows_as_seen_by(cfg, user)
        if other.slug != spec.slug
        for section_key, name in titles_only_others_build(ctx.delivery_sections, user, cfg, [other], spec)
        if (other.slug, section_key) not in recorded
    }


def _own_titles_tonight(ctx: EngineContext, theme: ThemeSpec) -> frozenset[TitleKey]:
    """The theme's own titles as loaded tonight; empty when it names none, could not be read, or lost a collection.

    Empty means "judge by kind only": a collection missing tonight (Kometa churn) drops its members from the
    list, and a read we cannot vouch for never authorises a delete.
    """
    found = ctx.theme_titles.get(theme.slug)
    return found.own if found is not None and found.own_complete else frozenset()


def _holds_any(ctx: EngineContext, section, titles: frozenset[TitleKey]) -> bool:
    index = ctx.section_index.get(str(section.key), {})
    # An empty index (an unmounted share, a library whose agent lost its ids) is a read we cannot vouch for.
    # Known gap, accepted: a library whose only own title is deleted or re-matched flips to "holds none".
    if not index:
        return True
    kind = section_kind(section)
    return any(media == kind and tmdb_id in index for tmdb_id, media in titles)


def leave_uncovered_libraries(
    ctx: EngineContext,
    user: UserProfile,
    cfg: EngineConfig,
    spec: RowSpec,
    targets: list,
    report: UserRunReport,
) -> list:
    """The libraries an AI row still builds in, after removing its copy from those its theme dropped.

    A theme covers only the kinds of title the AI named, so a row that once filled a TV library can lose
    it. So can a library that holds none of the theme's own titles (its picks and collection members): a
    heist list would otherwise fill a Sports library from genre matches alone. Delivery skips a library
    with no picks, which would leave the old collection frozen with stale titles; the guarded
    ``remove_row`` takes it out, and only where the delivery ledger says this row wrote one.
    """
    theme = spec.theme
    if theme is None:
        return targets
    own = _own_titles_tonight(ctx, theme)
    covered = [s for s in targets if section_kind(s) in theme.media and (not own or _holds_any(ctx, s, own))]
    uncovered = [s for s in targets if s not in covered]
    ledger = _ledger_keys(ctx, user, spec)
    for section in uncovered:
        if str(section.key) not in ledger:
            continue
        removed_in = remove_row_and_forget(ctx, user, cfg, spec, report, [section])
        if removed_in:
            logger.info(
                "{}{}: AI row '{}' left '{}' — its theme has no titles there",
                "[dry-run] " if cfg.dry_run else "",
                user.slug,
                spec.slug,
                getattr(section, "title", "") or section.key,
            )
    return covered


def has_history_row(ctx: EngineContext, user: UserProfile, specs: list[RowSpec]) -> bool:
    """Whether an earlier run delivered this person one of the ``specs`` that are built from their history."""
    slugs = {spec.slug for spec in specs if not spec.ledger_row}
    return any(
        person == user.slug and row in slugs for person, row, _library in (*ctx.previous_picks, *ctx.delivered_keys)
    )


def drop_cold_skipped_rows(
    ctx: EngineContext,
    user: UserProfile,
    cfg: EngineConfig,
    specs: list[RowSpec],
    report: UserRunReport,
) -> list[RowSpec]:
    """Drop the rows this cold-start user's config says not to build, removing any copy already on Plex.

    "Skip" has to mean GONE, not merely "not refreshed". Someone warm last month already has this row
    on their Home, and a history that thins out (or a failed Plex or plex.tv read) would otherwise strand it there
    for ever, going stale, with nothing that ever cleans it up — the row would outlive the taste it was
    built from. Removal only ever makes the server more private, so it is safe wherever it lands.

    Returns the rows that should still be built.
    """
    keep: list[RowSpec] = []
    for spec in specs:
        if spec.follows_finish:
            keep.append(spec)  # built from one finished title, however little else they have watched
            continue
        if spec.ledger_row:
            # A requests or watchlist row needs no history depth — it is built from what they asked for or
            # saved, not what they watched.
            keep.append(spec)
            continue
        if effective_cold_start(spec, cfg) != "skip":
            keep.append(spec)
            continue
        logger.info(
            "{}: row '{}' not built — {} watched titles, below the minimum of {}",
            user.username,
            spec.slug,
            len(user.history),
            cfg.min_history,
        )
        # Scans EVERY library, not the run's delivery sections, so a copy left in a library the row no
        # longer targets goes too.
        remove_row_and_forget(ctx, user, cfg, spec, report, ctx.plex.sections())
    return keep


def remove_row_and_forget(
    ctx: EngineContext,
    user: UserProfile,
    cfg: EngineConfig,
    spec: RowSpec,
    report: UserRunReport,
    sections: list,
) -> list[str]:
    """Remove this person's copy of one row from ``sections``: every per-person removal a run makes.

    Holds the write lock (a Plex mutation, and the collections-cache read and invalidation inside it, must be
    serialized when users run concurrently), finds the collection by title or by the delivery ledger's
    ratingKey, never takes a title another of their rows builds under (issue #121), audits the delete on the
    report and notes the ledger entries it made dead.

    The notes matter most on paths that REPEAT: a cold-skipped user is skipped again every night, so a key
    left behind is re-presented for as long as they stay cold, and Plex reuses ratingKeys.

    Returns:
        The section keys a collection was removed from.
    """
    if cfg.contents_only is True:  # a refresh after a watch never takes a row down; the next run does
        return []
    if report.diff is None:
        report.diff = CollectionDiff()
    removed_in: list[str] = []
    # A ratingKey this run has already written for another row is that row's now, whatever the ledger held.
    claimed = _claimed_this_run(report, other_than=spec.slug)
    try:
        with _timed_lock(ctx, report):
            # Filled in place (`removed_in`), so what was deleted is still read when a later library fails.
            remove_row(
                ctx.plex,
                user,
                cfg,
                spec,
                dry_run=cfg.dry_run,
                diff=report.diff,
                sections=sections,
                delivered_keys=_ledger_keys(ctx, user, spec, claimed_this_run=claimed),
                other_rows=rows_as_seen_by(cfg, user),
                other_rows_keys=_other_rows_keys(ctx, user, spec, claimed_this_run=claimed),
                removed_in=removed_in,
            )
    finally:
        # Also when a later library fails: what was deleted is gone, and Plex reuses its ratingKey.
        report.removed_deliveries.extend({"row_slug": spec.slug, "library_key": key} for key in removed_in)
    return removed_in


def remove_muted_and_retired(ctx: EngineContext, user: UserProfile, cfg: EngineConfig, report: UserRunReport) -> None:
    """Remove this user's rows that were muted or disabled since the last run.

    A row muted or switched off in the UI is gone from ``cfg.rows``, but its collection still sits on
    this person's Home (excluded from everyone else, so private — just not gone). Removing it makes
    "muted"/"disabled" mean *gone*. This runs before the "no active rows -> return" check so a user
    whose every row was switched off is still cleaned up, and only ever makes the server MORE private,
    so it happens regardless of whether the user has any row this time.
    """
    if cfg.contents_only:
        return
    muted = [s for s in cfg.per_person_rows() if s.is_for(user.plex_account_id) and is_muted(user, s)]
    retired = [s for s in cfg.retired_rows if not s.shared and s.is_for(user.plex_account_id)]
    for spec in (*muted, *retired):
        # EVERY library, not the run's (targeting-scoped) delivery_sections: a muted row whose library_keys
        # later dropped a library can still have a stale copy there. The ledger ratingKey is what reaches a
        # muted `{top_seed}` row, which cannot be title-matched. plex.sections() is cached, so this is cheap.
        remove_row_and_forget(ctx, user, cfg, spec, report, ctx.plex.sections())


def written_details(ctx: EngineContext, owner_slug: str, row_slug: str) -> dict[str, WrittenDetails]:
    """{section key -> what Shortlist last wrote to that collection's summary and sort title} for one
    row and owner (a person's slug, or a shared row's), from the delivery ledger."""
    return {
        section_key: record
        for (owner, row, section_key), record in ctx.delivered_details.items()
        if owner == owner_slug and row == row_slug
    }


def deliver_row(
    policy: RowPolicy,
    spec: RowSpec,
    picks: list[Pick],
    section_picks: dict[str, list[Pick]],
    *,
    sole_row: bool,
    stored_labels: dict[str, str],
    order_work: list[tuple] | None,
    on_first_row: Callable[[], None] | None = None,
    unwritten: dict[str, str] | None = None,
) -> bool:
    """Write one person's row to Plex (`deliver_with_retry`). False when a cancel stopped the write.

    ``unwritten`` collects the libraries delivery left alone, and why (`deliver_rows`)."""
    ctx, user, cfg, user_report = policy.ctx, policy.user, policy.cfg, policy.report
    artist = drawn_posters(ctx, user, picks, cfg, spec, section_picks)

    def deliver(retry_state: RowDeliveryRetry) -> None:
        claimed_this_run = _claimed_this_run(user_report)
        deliver_rows(
            ctx.plex,
            user,
            picks,
            cfg,
            spec,
            sole_row=sole_row,
            # {section key -> ratingKey} for THIS row and user: which object delivery should
            # retitle rather than rebuild when the title has moved on.
            #
            # Minus anything THIS RUN has already delivered to. Plex ratingKeys are rowids and
            # get reused: the sweep can free row A's id at the top of a run, row B create and
            # be handed it, and row A then match B's brand-new collection and retitle it. The
            # breakdown is the record of what this run has already written, so excluding it
            # closes that window outright.
            delivered_keys=_ledger_keys(ctx, user, spec, claimed_this_run=claimed_this_run),
            other_rows_keys=_other_rows_keys(
                ctx, user, spec, claimed_this_run=_claimed_this_run(user_report, other_than=spec.slug)
            ),
            other_rows_names=_names_without_a_record(ctx, user, cfg, spec),
            dry_run=cfg.dry_run,
            stored_labels=stored_labels,
            diff=user_report.diff,
            sections=ctx.delivery_sections,
            section_index=ctx.section_index,
            section_picks=section_picks,
            breakdown=user_report.breakdown,
            poster_artist=artist,
            order_work=order_work,
            on_write=lambda counts: emit(ctx, user.slug, "delivering", counts),
            # Inside this lock hold, before the row's next library is written.
            on_label_stored=on_first_row,
            written_details=written_details(ctx, user.slug, spec.slug),
            retry_state=retry_state,
            plex_sort=plex_sort(spec),
            unwritten=unwritten,
        )

    delivered = deliver_with_retry(
        ctx,
        user_report,
        who=user.username,
        row_slug=spec.slug,
        libraries=len(section_picks),
        deliver=deliver,
    )
    if unwritten:
        user_report.left_alone[spec.slug] = " ".join(dict.fromkeys(unwritten.values()))
    return delivered


def drawn_posters(
    ctx: EngineContext,
    profile: UserProfile,
    picks: list[Pick],
    cfg: EngineConfig,
    spec: RowSpec,
    section_picks: dict[str, list[Pick]],
) -> PosterArtist | None:
    """`draw_posters` for one row of this run, before it queues for the write-lock; nothing once cancelled."""
    if ctx.cancelled() or cfg.contents_only:  # a refresh leaves posters alone
        return None
    return draw_posters(
        profile,
        picks,
        cfg,
        spec,
        sections=ctx.delivery_sections,
        section_index=ctx.section_index,
        section_picks=section_picks,
        artist=ctx.poster_artist,
    )


def deliver_with_retry(
    ctx: EngineContext,
    user_report: UserRunReport,
    *,
    who: str,
    row_slug: str,
    libraries: int,
    deliver: Callable[[RowDeliveryRetry], None],
) -> bool:
    """Run one row's Plex writes under the write-lock and with an idempotent retry, for a person's row and a
    shared row alike.

    ``deliver`` makes one attempt (a ``deliver_rows`` call) and may be called again. ``who`` and ``row_slug``
    name the row in the log, ``libraries`` is how many it writes to.

    Returns False when the run was cancelled while this row was QUEUED for the write-lock. The attempt that
    saw the cancel wrote nothing; an EARLIER attempt of the same row may have written part of it before
    timing out, and that part keeps its audit entry.

    write_lock: the Plex collection writes AND the shared stored_labels mutation inside deliver_rows
    must be serial across users — the leak-safe half of Stage 3 parallelism. Timed on both sides so a
    slow run can be split into lock-CONTENTION (waiting behind another user's write) vs real WORK
    (this row's own PMS calls) — the two look identical in wall-clock otherwise, and only the second
    is fixable by making the writes cheaper.

    Delivery is upsert-idempotent (the same adds, removals and sort land on the same result), so a PMS
    timeout retries JUST this write, NOT the expensive gather+curate that produced the picks. Each
    attempt re-acquires the write-lock and this ladder's backoff happens outside it. It is the only retry
    of the membership, sort and smart-rule writes. Label, poster, text-field and delete writes also retry
    in place, with the lock held. Retrying the whole person instead would re-run the LLM and the full
    gather on a single Plex hiccup.
    """
    # A delivery RETRY re-runs deliver_rows for the whole row, which appends one breakdown entry
    # per library — so a mid-row timeout (library 1 delivered, library 2 stalls) would record
    # library 1 twice on the retry. Reset the per-row breakdown to its pre-attempt length on each
    # attempt so the audit stays idempotent too, not just the Plex writes (rule 10). user_report.diff is
    # not reset, so a retried delivery can count a kept title in it twice; the run page reads the
    # per-library breakdown.
    breakdown_mark = len(user_report.breakdown)
    retry_state = RowDeliveryRetry()
    cancelled = False

    def _deliver_locked() -> None:
        nonlocal cancelled
        lock_wait_start = time.monotonic()
        # Timed, not bare, like every write lock taken inside the per-row loop: an untimed wait there makes
        # one row look slower than its sibling. The setup-time locks (`remove_muted_and_retired`,
        # `drop_cold_skipped_rows`, `record_demand`) charge no row: no row timer is open yet, and
        # `setup_started` in `run_user` starts before the first of them, so their waits land inside `setup_s`.
        with _timed_lock(ctx, user_report):
            # THE boundary a cancel actually needs. Every row's writes serialize on this one lock, so
            # at concurrency 8 seven people are parked right here when Cancel is pressed — already past
            # the caller's check, each one still writing a full row as its turn comes. On a PMS
            # answering in ~17s that is the minutes of "Stopping…" the checks above could not explain,
            # because the code that would have stopped them ran before they started queuing.
            #
            # Safe because we hold the lock and this attempt has written nothing: returning here is
            # indistinguishable from never having been called. `retry_idempotent` retries on
            # exceptions only, so a clean return is final.
            if ctx.cancelled():
                cancelled = True
                logger.info("{}: cancelled while '{}' waited for the write-lock — stopping here", who, row_slug)
                return
            # AFTER the cancel check, not before it. On a retry this truncation is only safe because
            # the attempt below re-appends; a cancel landing during the backoff would otherwise return
            # having deleted the audit entry for a library the FIRST attempt really did write —
            # leaving a collection on someone's Plex with no `events` row and no ledger entry (rule
            # 10). The next run then cannot find it by key, and for a {top_seed} row (whose title
            # differs nightly) builds a second one beside the orphan.
            del user_report.breakdown[breakdown_mark:]  # drop any entries a prior failed attempt appended
            work_start = time.monotonic()
            deliver(retry_state)
            logger.debug(
                "{}: row '{}' delivery — waited {:.1f}s for write-lock, wrote {} librar(ies) in {:.1f}s",
                who,
                row_slug,
                work_start - lock_wait_start,
                libraries,
                time.monotonic() - work_start,
            )

    try:
        retry_idempotent(_deliver_locked, label=f"{who} delivery of {row_slug!r}")
    finally:
        # Separate from the replaceable UI breakdown: even a final uncertain attempt must not
        # leave an older snapshot eligible beyond a replacement we already confirmed.
        present = {(e.get("row_slug"), str(e.get("library_key"))) for e in user_report.breakdown[breakdown_mark:]}
        for (_account, _owner, row, library), entry in retry_state.confirmations.items():
            if (row, library) not in present:
                # A later retry can fail before reaching another library that already succeeded.
                # Its unattempted confirmation is still valid; popped/uncertain ones are absent.
                user_report.breakdown.append(entry)
        user_report.delivery_boundaries.extend(retry_state.boundaries.values())
    return not cancelled


def _claimed_this_run(user_report, *, other_than: str | None = None) -> set[tuple[str, int]]:
    """(library_key, ratingKey) pairs this run has already delivered to for this user, for any row or, with
    ``other_than``, for every row but that one.

    Delivery may retitle a collection the ledger names — so a key that has ALREADY been written this
    run must not be offered to a second row, or the later row takes over the earlier one's brand-new
    collection. Reachable because Plex ratingKeys are reused rowids and the sweep frees ids mid-run.
    """
    return {
        (str(entry.get("library_key") or ""), int(entry.get("rating_key") or 0))
        for entry in (user_report.breakdown or [])
        if entry.get("rating_key") and (other_than is None or entry.get("row_slug") != other_than)
    }
