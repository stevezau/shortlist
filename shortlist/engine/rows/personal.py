"""Row construction: turn one user's history into ranked, delivered picks.

This module is the per-person orchestration: ``run_user`` walks a person's rows, warm or cold, and hands each
to the modules that do the work (``rows.settings``, ``rows.watched``, ``rows.pools``, ``rows.picking``,
``rows.delivery``; ``rows.shared`` is the shared-row counterpart). The ordering that keeps a row private —
deliver unpromoted, merge filters, promote last — lives in ``pipeline.py``; nothing here promotes.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from loguru import logger

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.context import EngineContext, emit
from shortlist.engine.models import (
    NO_AGENT_LIST,
    Candidate,
    CollectionDiff,
    MediaType,
    Pick,
    RowSpec,
    Seed,
    UserProfile,
    UserRunReport,
    WatchedItem,
)
from shortlist.engine.plex.delivery import row_marker
from shortlist.engine.requests import missing as requests_mod
from shortlist.engine.rows.delivery import (
    deliver_row,
    drop_cold_skipped_rows,
    has_history_row,
    leave_uncovered_libraries,
    remove_muted_and_retired,
    remove_row_and_forget,
    row_timer,
)
from shortlist.engine.rows.demand import keep_pool, record_demand
from shortlist.engine.rows.ledger import SOURCES_UNREADABLE, record_selection
from shortlist.engine.rows.picking import build_section_picks
from shortlist.engine.rows.placeholders import fill_season, fill_theme
from shortlist.engine.rows.pools import (
    RowPolicy,
    rating_key_resolver,
    run_now,
    unreadable_season,
    with_resolved_rating_key,
)
from shortlist.engine.rows.requested import build_requests_picks
from shortlist.engine.rows.settings import is_muted
from shortlist.engine.rows.targets import target_sections
from shortlist.engine.rows.titles import render_row_name, resolve_row_template, seed_source
from shortlist.engine.rows.trace import (
    cold_origin,
    record_cold_start_trace,
    record_history_trace,
    seeds_fed,
    why_cold_skipped,
    why_no_rows,
    why_nothing_rebuilt,
    why_season_row_empty,
)
from shortlist.engine.rows.trailers import build_trailer_picks
from shortlist.engine.rows.watched import library_resolvers
from shortlist.engine.rows.watchlist import build_watchlist_picks


class NothingToBuildFrom(RuntimeError):
    """Every row this person has due tonight has no working source. A failed person — but not one this run
    owes nothing: an out-of-season row of theirs still has to come off their Home."""


def _row_log_name(spec: RowSpec) -> str:
    """The row's name as the run log shows it: its template with the season or theme filled in."""
    return fill_theme(fill_season(spec.name_template, spec.season), spec.theme) or spec.slug


def _cold_start(
    policy: RowPolicy,
    library_of_watch: Callable[[WatchedItem], str],
    library_of_seed: Callable[[Seed], str],
) -> None:
    """Set up a person whose history is too thin to seed from: finished titles for rewatch rows, the
    status, and the history stage of their trace. Each row then builds its own cold picks per library."""
    ctx, user, report = policy.ctx, policy.user, policy.report
    specs = policy.gathered_specs()
    # The rule `_warm_start` applies: a season list that could not be read is a row whose every source is
    # down, and a person whose EVERY row is down is a failed user, not a quiet cold start.
    unreadable = [
        spec
        for spec in specs
        if (spec.season is not None or spec.theme is not None) and policy.season_titles(spec) is None
    ]
    if unreadable and len(unreadable) == len(specs):
        raise NothingToBuildFrom("; ".join(sorted(unreadable_season(ctx, spec) for spec in unreadable)))
    # A rewatch row is still built from what they finished, however little that is.
    policy.mark_finished_titles()
    report.status = "cold_start"
    # File the trace even though no TMDB/Trakt search ran: their (thin) watches as the first stage —
    # NO seeds, because nothing was searched from them (the point of cold start). The cold_start search
    # stage follows once the rows are built.
    record_history_trace(
        report,
        user.history,
        policy.specs,
        lambda _spec: [],
        policy.watched_movies,
        policy.watched_shows,
        library_of_watch=library_of_watch,
        library_of_seed=library_of_seed,
        ratings=policy.ratings,
    )
    emit(ctx, user.slug, "candidates", {"history": len(user.history), "seeds": 0})


def _warm_start(
    policy: RowPolicy,
    demand: requests_mod.RowDemand | None,
    library_of_watch: Callable[[WatchedItem], str],
    library_of_seed: Callable[[Seed], str],
) -> None:
    """Derive this person's seeds, build every row's candidate pool up front, and record what came
    back: the trace, the run counts, and (when requests are on) the titles no library holds.

    Raises when EVERY row's sources are down — that is a failed user, not a quiet "ok".
    """
    ctx, user, report = policy.ctx, policy.user, policy.report
    # Each library a row is split into is picked from its own spec (`library_groups`).
    specs = [
        library_spec
        for spec in policy.gathered_specs()
        for library_spec, _ in policy.library_groups(spec, target_sections(ctx.delivery_sections, spec))
    ]
    # Every watch that seeds one of tonight's rows, so the number means "how much of their history fed
    # tonight's rows" rather than one arbitrary row's slice.
    report.counts.seeds = len(seeds_fed(specs, policy.seeds_for))
    # The finished-title set, derived once: read by pools_for (0% hard-exclude) and the per-row
    # watched cap (>0). Must land BEFORE the first pool is built.
    policy.mark_finished_titles()
    record_history_trace(
        report,
        user.history,
        specs,
        policy.seeds_for,
        policy.watched_movies,
        policy.watched_shows,
        library_of_watch=library_of_watch,
        library_of_seed=library_of_seed,
        ratings=policy.ratings,
        run_at=ctx.run_at,
        resolve_tmdb_id=policy.resolve,
    )
    emit(ctx, user.slug, "candidates", {"history": len(user.history), "seeds": report.counts.seeds})
    for spec in specs:  # build every row's pool up front so counts and demand see them all
        policy.pools_for(spec)
    # Only if EVERY row's sources are down do we know nothing about this person: that's a failed
    # user, not a quiet "ok" that leaves yesterday's rows in place. One dead row among several
    # is just that one row.
    if policy.pool_failures and not policy.pool_cache:
        raise NothingToBuildFrom("; ".join(sorted(policy.pool_failures.values())))
    # Counts are the distinct union across pools (a title in two rows' pools is one candidate).
    pools = policy.pool_cache.values()
    report.counts.candidates = len({c.key for p in pools for c in p[0]})
    report.counts.in_library = len({c.key for p in pools for c in p[1]})
    if demand is not None:
        keep_pool(policy, *record_demand(policy, demand))
    report.status = "ok"


def run_user(
    ctx: EngineContext,
    user: UserProfile,
    seed_index: dict[int, int],
    library_index: dict[MediaType, dict[int, int]],
    stored_labels: dict[str, str],
    user_report: UserRunReport,
    demand: requests_mod.RowDemand | None = None,
    order_work: list[tuple] | None = None,
    swept: int = 0,
    on_first_row: Callable[[], None] | None = None,
) -> bool:
    """Deliver every per-person row this user is in the audience of. Candidates are computed once
    and reused across rows; each row curates and delivers with its own size/media/recipe. Returns
    True when this person is a candidate for promotion: at least one row was delivered, or a row this
    run covers is out of season, or seasonal and in season, and its collection may need hiding.

    When ``demand`` is provided (requests are on), the candidates this user wanted but no delivery
    library holds are folded into it, so the run-wide request pass can ask Sonarr/Radarr for them.
    """
    cfg = ctx.config

    user_report.diff = CollectionDiff()
    # Started here, not after the `specs` computation below: `remove_muted_and_retired` takes
    # `ctx.write_lock` (a Plex mutation, serialized across concurrent users), and that wait must land
    # inside `setup_s` like the other setup-time locks — otherwise it vanishes from both the row it
    # never reaches and the shared-setup total, understating the person's measured time by exactly the
    # lock contention this feature exists to explain. Runs on every call regardless of whether `specs`
    # ends up empty (see the `if not specs:` return below) — `user_report.setup_s` is only ever
    # assigned past that return, so a person with no active rows still reports `setup_s == 0.0`.
    setup_started = time.monotonic()
    remove_muted_and_retired(ctx, user, cfg, user_report)

    # Every row that could still have a COLLECTION under this user's label — the predicate `sole_row`
    # actually needs, since it licenses delivery to treat a title mismatch as an in-place rename and
    # that is only safe when one collection could plausibly be there.
    #
    # Deliberately NOT filtered by scope or by mute:
    #   * scope — every row has its own cron, so every scheduled run is scoped. Counting the built set
    #     made row A's 3am cron claim "this user has one row", find row B's collection alone in that
    #     library (all their rows share one label; only the title tells them apart) and rebuild it as
    #     row A. Row B destroyed nightly, reported as an ordinary delivery.
    #   * mute — `remove_muted_and_retired` runs just above and now reaches even a `{top_seed}` row,
    #     via its delivery-ledger ratingKey. But only when the ledger HAS one: a row delivered before
    #     the ledger existed, or one whose entry two rows both claim (dropped as ambiguous), is still
    #     left alone by design. Its collection is then still on the server, and excluding it here
    #     re-opens the same takeover through a different door.
    owned = [spec for spec in cfg.per_person_rows() if spec.is_for(user.plex_account_id)]
    specs = [s for s in owned if not is_muted(user, s) and cfg.should_build(s) and not s.dormant]
    # Each AI row as THIS person sees it, so the recipe, pool key and theme reads all see their theme (#138).
    specs = [s.for_person(user.slug) for s in specs]
    # An agent row the agent has not made this person a list for builds nothing; what is on Plex stays.
    listless = [s for s in specs if s.agent is not None and s.theme is None]
    specs = [s for s in specs if s not in listless]
    # Rows out of season (discussion #124) build nothing, but their collections still have to be HIDDEN,
    # and promotion is where a row's `off` placement is applied — to people this returns True for. So
    # someone whose only row is out of season is still a promotion candidate; otherwise the row they had
    # in season would stay on their Home until its next one. Only in a run that covers the row: a run
    # scoped to another row must not make this person a candidate and re-place every row they have.
    # The midnight `rows.visibility` pass hides it on the day it turns over whatever runs that night.
    dormant = [s for s in owned if not is_muted(user, s) and s.dormant and cfg.should_build(s)]
    # A seasonal row building tonight is owed the same pass: in a library where it finds nothing for this
    # season it delivers nothing, so that library keeps LAST season's collection, possibly promoted. Promotion
    # hides it (`pipeline.built_seasons`), but only for a person it reaches (#137 C-1).
    owes_hiding = bool(dormant) or any(s.season is not None for s in specs)
    # The same conditions, recorded per row rather than collapsed into one sentence. `reason`
    # explains the person; this attributes the decision to the ROW, which is what a rows-first run
    # view needs to place someone under the rows they were skipped for. Written on every path — a
    # user who builds successfully is in the tree too.
    user_report.rows_considered = {
        spec.slug: (
            "not_in_audience"
            if not spec.is_for(user.plex_account_id)
            else "muted"
            if is_muted(user, spec)
            else "out_of_season"
            if spec.dormant
            else "due"
            if cfg.should_build(spec)
            else "not_due"
        )
        for spec in cfg.per_person_rows()
    }
    if not specs:
        # Mark the STATUS too, not just the live event: the pipeline's terminal event said "skipped"
        # while the persisted row kept its default "pending", so a reload showed a user stuck
        # mid-run forever.
        user_report.status = "skipped"
        no_list = dict.fromkeys(ctx.agent_list_notes.get((user.slug, s.slug), NO_AGENT_LIST) for s in listless)
        user_report.reason = " ".join(no_list) if listless else why_no_rows(user, cfg)
        return owes_hiding
    emit(ctx, user.slug, "history", {})
    # Reuse a history the CALLER already filled, exactly as the shared-row path does. The server
    # pre-fills it from its watched-title cache, which turns the run's second complete per-user read
    # of the night into a no-op; a direct engine run leaves it empty and reads here as before.
    if not user.history:
        user.take_history(ctx.history_source.fetch(user))
    user_report.counts.history = len(user.history)

    # Decided BEFORE the policy is built, because a row set to skip a cold start is not this person's
    # row tonight at all: it must not seed a pool or appear in the trace.
    cold = len(user.history) < cfg.min_history
    # A read that failed cannot show someone is new. Where they already have a row built from their history,
    # leave it: a cold start would rewrite it as popular titles, or delete it where the row skips one.
    unread = cold and user.history_read_failed and has_history_row(ctx, user, specs)
    if unread:
        user_report.status = "error"
        user_report.error = (
            "Their watch history could not be read, so their rows were left as they were. "
            "The next run that can read it rebuilds them."
        )
        logger.warning("{}: {}", user.username, user_report.error)
        specs = [spec for spec in specs if spec.ledger_row]
        if not specs:
            return owes_hiding
    elif cold:
        due = specs
        # A DELTA, not a total: `remove_muted_and_retired` above appends to this same diff, so a
        # total would credit the skip with a muted row's deletion and tell the owner the skip removed
        # something when it removed nothing.
        deleted_before = len(user_report.diff.deleted) if user_report.diff else 0
        specs = drop_cold_skipped_rows(ctx, user, cfg, specs, user_report)
        if not specs:
            # Every row they have skips a cold start. Their status stays `cold_start`, NOT "skipped":
            # the reason there is no row is that their history is thin, and `user.cold_start` (which
            # run_persistence derives from exactly this status) is what the Users page reads to say so.
            # Reporting "skipped" would clear that flag and leave the UI unable to explain the absence.
            user_report.status = "cold_start"
            deleted_now = len(user_report.diff.deleted) if user_report.diff else 0
            user_report.reason = why_cold_skipped(user, cfg, due, deleted_now - deleted_before)
            # Nothing built, but a row of theirs out of season, or in season with last season's collection,
            # may still need hiding.
            return owes_hiding

    policy = RowPolicy(
        ctx=ctx,
        user=user,
        cfg=cfg,
        specs=specs,
        library_index=library_index,
        report=user_report,
        resolve=rating_key_resolver(seed_index),
    )
    policy.load_watched_breakdown()
    library_of_watch, library_of_seed = library_resolvers(ctx)

    # (media type, library key) -> the titles a cold-start person's rows were built with there.
    cold_built: dict[tuple[MediaType, str], set[int]] = {}
    cold_origins: dict[MediaType, set[str]] = {}
    try:
        if all(spec.ledger_row for spec in specs):
            # A requests or watchlist row is built from a ledger, not a pool: no seeds, no TMDB, no cold-start
            # fallback. A person whose only rows are ledger rows gathers nothing at all.
            if not unread:
                user_report.status = "cold_start" if cold else "ok"
        elif cold:
            _cold_start(policy, library_of_watch, library_of_seed)
        else:
            _warm_start(policy, demand, library_of_watch, library_of_seed)
    except NothingToBuildFrom as e:
        # A failed person, but kept a promotion candidate while a row of theirs is out of season: raising
        # took them out of promotion and left that row up. No type name in front: the message is either a
        # sentence or already names each source's own error type.
        user_report.status = "error"
        user_report.error = redact(str(e))
        logger.error("{}: pipeline failed ({})", user.username, user_report.error)
        return owes_hiding

    # Everything above is shared by every row this person has — the history read and the candidate
    # gather, which is where all AI spend happens. Closed here, before the first row is touched.
    user_report.setup_s = round(time.monotonic() - setup_started, 3)

    if not ctx.plex.sections_by_type():
        raise RuntimeError("no movie or show library found for delivery")

    # Cancelled while this person was still GATHERING — stop before writing anything to Plex.
    #
    # The only other check is at the top of `process`, which is enough at concurrency 1 but not at
    # 8: `pool.map` keeps eight people in flight, and each ran every Plex write to completion no
    # matter when Cancel was pressed. On a server answering a collection DELETE in ~17s that was
    # eight full row-writes — minutes of "Stopping…" with rows still being written. Here is the last
    # safe boundary before the writes begin: gathering is reads and LLM calls only, so stopping
    # costs nothing and leaves nothing half-applied. A person who has STARTED delivering still
    # finishes every row, which is the per-user transactionality a cancel must not break.
    if ctx.cancelled():
        user_report.status = "skipped"
        user_report.reason = "The run was cancelled before this person's rows were written."
        logger.info("{}: run cancelled before delivery — nothing written", user.slug)
        return False

    # One diff and label map for the whole user, accumulated across their rows (already holding any
    # muted-row deletions from above). Handed to delivery rather than returned from it: a row can
    # half-succeed across libraries, and a row that was created and labelled must reach
    # `stored_labels` even if a later write blows up — otherwise nobody's share filter excludes it
    # and it is visible to everyone (the leak we exist to fix).
    all_picks: list[Pick] = []
    delivered_any = False
    left_alone: list[str] = []  # why delivery wrote nothing for a row in a library

    for position, spec in enumerate(specs, start=1):
        with row_timer(user_report, spec.slug):
            # A per-row override lets this one person resize or restyle this one row; each field falls
            # through to the row's own setting when unset. Row beats global — the same direction the
            # name template and the curation recipe resolve in.
            override = user.row_overrides.get(spec.slug)
            k = (override.size if override and override.size else None) or spec.size or cfg.row_size
            targets = target_sections(ctx.delivery_sections, spec)
            if spec.theme is not None:
                targets = leave_uncovered_libraries(ctx, user, cfg, spec, targets, user_report)
            section_picks = _row_section_picks(policy, spec, targets, k, cold=cold)
            if cold and not spec.ledger_row and not spec.follows_finish:
                # Counted per library, and filed even when nothing was built: see `record_cold_start_trace`.
                for section in targets:
                    cold_origins.setdefault(section_kind(section), set()).add(cold_origin(spec))
                    built = cold_built.setdefault((section_kind(section), str(section.key)), set())
                    built.update(p.tmdb_id for p in (section_picks or {}).get(str(section.key), []))
            if section_picks is None:
                continue
            section_picks, picks = _stamp_row_picks(policy, spec, targets, section_picks)
            # Cancelled while this person was mid-delivery: stop before the NEXT row is written.
            #
            # Checking only before a person's first row is not enough at concurrency 8 — eight people are
            # mid-delivery when Cancel is pressed, and each finishing all of their rows on a PMS
            # answering in ~17s is minutes of a run that was asked to stop. A ROW is the real boundary:
            # it is delivered whole, so stopping between rows leaves nothing half-written and no
            # collection un-hidden. Within a row is where walking away would be unsafe, and that is
            # untouched.
            if ctx.cancelled():
                logger.info(
                    "{}: cancelled — stopping before '{}', rows already written are intact", user.slug, spec.slug
                )
                break
            emit(ctx, user.slug, "delivering", {"row": _row_log_name(spec), "picks": len(picks)})
            unwritten: dict[str, str] = {}
            if not deliver_row(
                policy,
                spec,
                picks,
                section_picks,
                sole_row=len(owned) == 1,
                stored_labels=stored_labels,
                order_work=order_work,
                on_first_row=on_first_row,
                unwritten=unwritten,
            ):
                # Cancelled while this row waited its turn for the write-lock — see `deliver_row`.
                break
            # The write is over. Without this line the person's newest one still says "writing" for as long as
            # their next row takes to gather, which can be longer than the write was.
            emit(ctx, user.slug, "delivered", {"row": _row_log_name(spec), "left": len(specs) - position})
            # Only once the row is on the server: `picks` is the record of what this person was actually
            # recommended, and a row a cancel stopped is not that, nor is a library delivery left alone.
            picks = [pick for pick in picks if pick.section_key not in unwritten]
            left_alone += unwritten.values()
            all_picks.extend(picks)
            delivered_any = delivered_any or bool(picks)

    record_cold_start_trace(user_report, cold_built, cold_origins)

    # Resolve the ratingKey of every pick before it is RECORDED, not just before it is delivered.
    #
    # A carried-forward pick is rebuilt from the database with `rating_key=0`
    # (`context_builder._previous_picks`), because the right key is per-library and only known once a
    # section is chosen. `delivery.deliver_rows` already corrects a COPY on its way to Plex, so
    # delivery was always right — but this list is what `runs.persistence` writes back, so every reused
    # pick was stored with 0. On a settled server that is most of them: 94.6% of one real run.
    #
    # Nothing depended on the stored value until the pick list grew artwork keyed on `rating_key`, at
    # which point the posters silently fell back to a placeholder for almost every row. Each pick
    # carries its own `section_key`, so the lookup here is unambiguous — unlike at delivery, where a
    # pick can be offered to several sections in turn.
    all_picks = [with_resolved_rating_key(ctx, pick) for pick in all_picks]
    user_report.picks = all_picks
    user_report.counts.picks = len(all_picks)
    _explain_empty_user(policy, specs, all_picks, swept, left_alone)
    return delivered_any or owes_hiding  # nothing delivered and nothing to hide -> nothing to promote


def _row_section_picks(
    policy: RowPolicy,
    spec: RowSpec,
    targets: list,
    k: int,
    *,
    cold: bool,
) -> dict[str, list[Pick]] | None:
    """The picks for each library one row targets, or None when there is nothing to build or deliver.

    A requests or watchlist row is built from its ledger (and removes its own collections where it has
    nothing to show); every other row is curated from its own pool.
    """
    ctx, user = policy.ctx, policy.user
    if spec.requests_row:
        ledger = ctx.request_ledger
        if ledger is None:
            return None  # no source configured — the Rows page says so; nothing to build or remove
        if not ledger.complete:
            # A source that failed reads as "nothing there", so a partial ledger would rewrite the row with
            # only the titles that survived. Neither written nor removed; the run already logs each problem.
            logger.info(
                "{}: row '{}' left as it was — not every request source could be read", user.username, spec.slug
            )
            for section in targets:
                record_selection(
                    policy,
                    spec,
                    section,
                    decision=SOURCES_UNREADABLE,
                    size=k,
                    delivered=0,
                    candidates=0,
                    pick_order="newest",
                )
            return None
        section_picks = build_requests_picks(policy, spec, targets, k, ledger, now=run_now(ctx))
        return _picks_or_remove_empty(policy, spec, targets, section_picks, complete=True)
    if spec.trailer_row:
        if ctx.trailer_ledger is None:
            return None  # the libraries are not set up; nothing to build or remove
        section_picks = build_trailer_picks(policy, spec, targets, k, ctx.trailer_ledger)
        _empty_short_libraries(policy, spec, targets, section_picks, k)
        return _picks_or_remove_empty(policy, spec, targets, section_picks, complete=True)
    if spec.watchlist_row:
        watchlist = ctx.watchlist_ledger
        if watchlist is None:
            return None  # Seerr is not configured — the Rows page says so; nothing to build or remove
        section_picks = build_watchlist_picks(policy, spec, targets, k, watchlist)
        return _picks_or_remove_empty(
            policy, spec, targets, section_picks, complete=watchlist.complete_for(user.plex_account_id)
        )
    # A row built from a finish needs no history depth, so a new person has no cold start on it.
    cold = cold and not spec.follows_finish
    groups = [(spec, targets)] if cold else policy.library_groups(spec, targets)
    built = [_pooled_section_picks(policy, group_spec, sections, k, cold=cold) for group_spec, sections in groups]
    if all(picks is None for picks in built):
        return None
    merged = {key: picks for section_picks in built if section_picks for key, picks in section_picks.items()}
    return _drop_short_libraries(policy, spec, targets, merged, k)


def _empty_short_libraries(
    policy: RowPolicy, spec: RowSpec, targets: list, section_picks: dict[str, list[Pick]], k: int
) -> None:
    """Count a trailer row's library with fewer titles than the row's minimum as having none, and say so."""
    floor = spec.fewest_titles(k)
    if not floor or policy.cfg.contents_only:
        return
    for section in targets:
        found = len(section_picks.get(str(section.key), []))
        if not 0 < found < floor:  # a library with no titles has nothing to explain
            continue
        section_picks[str(section.key)] = []
        logger.info(
            "{}{}: row '{}' is not shown in '{}': {} titles fit, and it needs {}",
            "[dry-run] " if policy.cfg.dry_run else "",
            policy.user.slug,
            spec.slug,
            getattr(section, "title", "") or section.key,
            found,
            floor,
        )
        _record_below_minimum(policy, spec, section, k, found=found, needed=floor)


def _drop_short_libraries(
    policy: RowPolicy, spec: RowSpec, targets: list, section_picks: dict[str, list[Pick]], k: int
) -> dict[str, list[Pick]] | None:
    """``section_picks`` without the libraries where fewer titles than the row's minimum fit (#333), taking the
    row down in each. None when that leaves nothing to deliver.

    A library missing from ``section_picks`` counts as none. That is right only because an AI row is picked whole
    (`RowPolicy.library_groups`), so a pool that could not be built has already returned.
    """
    ctx, user, cfg = policy.ctx, policy.user, policy.cfg
    floor = spec.fewest_titles(k)
    if not floor or spec.theme is None or cfg.contents_only:
        return section_picks
    vouched = _vouched_libraries(policy, spec, targets)
    kept = dict(section_picks)
    short = False
    for section in targets:
        key = str(section.key)
        found = len(kept.get(key, []))
        if found >= floor:
            continue
        if key not in vouched and (not found or (user.slug, spec.slug, key) in ctx.delivered_keys):
            logger.info(
                "{}: row '{}' was not taken out of '{}': {} titles fit, but not all of them could be read",
                user.slug,
                spec.slug,
                getattr(section, "title", "") or key,
                found,
            )
            continue
        if ctx.cancelled():
            break
        short = True
        kept.pop(key, None)
        logger.info(
            "{}{}: row '{}' is not shown in '{}': {} titles fit, and it needs {}",
            "[dry-run] " if cfg.dry_run else "",
            user.slug,
            spec.slug,
            getattr(section, "title", "") or key,
            found,
            floor,
        )
        if key in vouched:
            remove_row_and_forget(ctx, user, cfg, spec, policy.report, [section])
        _record_below_minimum(policy, spec, section, k, found=found, needed=floor)
    if short:
        # A row that keeps this one's titles out must not lose titles nobody was shown.
        ctx.built_this_run[(user.slug, spec.slug)] = {pick.key for picks in kept.values() for pick in picks}
        if not any(kept.values()):
            return None
    return kept


def _vouched_libraries(policy: RowPolicy, spec: RowSpec, targets: list) -> set[str]:
    """The libraries where everything that decides which titles fit an AI row was read. What could not be read gives
    few titles too, and must never take a row down."""
    titles = policy.season_titles(spec)
    if titles is None or titles.missing_collections or titles.empty_collections or titles.lists_empty:
        return set()
    if policy.genres_unreadable or not any(titles.in_library.values()):
        return set()
    # A cold start gathers nothing.
    gathered = policy.gathers.get(policy.pool_key(spec)) if policy.gathers else None
    unnamed = gathered.stats.unnamed_media if gathered is not None else set()
    # An empty index is an unmounted share, or an agent that lost its ids.
    index = policy.ctx.section_index
    return {str(s.key) for s in targets if section_kind(s) not in unnamed and index.get(str(s.key))}


def _record_below_minimum(policy: RowPolicy, spec: RowSpec, section: Any, k: int, *, found: int, needed: int) -> None:
    """Say on this library's ``selection`` entry why the row is not in it, adding one where it has none."""
    library = getattr(section, "title", str(section.key))
    selection = policy.report.trace.get("selection") or []
    entry = next((e for e in selection if e["row"] == spec.slug and e["library"] == library), None)
    below = {"found": found, "needed": needed}
    if entry is not None:
        entry.update(delivered=0, below_min=below)
        return
    record_selection(
        policy,
        spec,
        section,
        decision="rebuilt",
        size=k,
        delivered=0,
        candidates=found,
        pick_order=spec.pick_order,
        below_min=below,
    )


def _picks_or_remove_empty(
    policy: RowPolicy, spec: RowSpec, targets: list, section_picks: dict[str, list[Pick]], *, complete: bool
) -> dict[str, list[Pick]] | None:
    """A ledger row's picks, removing its collection from each library where it has nothing to show.

    The one kind of row that REMOVES its collection when it has nothing to show: leaving it would keep
    watched titles sitting in it. Only on a COMPLETE read: a source outage reads as "nothing there" for
    everyone, and must never take everyone's row down.
    """
    if complete:
        for section in targets:
            if section_picks.get(str(section.key)):
                continue
            remove_row_and_forget(policy.ctx, policy.user, policy.cfg, spec, policy.report, [section])
    if not any(section_picks.values()):
        return None
    return section_picks


def _pooled_section_picks(
    policy: RowPolicy,
    spec: RowSpec,
    targets: list,
    k: int,
    *,
    cold: bool,
) -> dict[str, list[Pick]] | None:
    """The picks for each of ``targets`` from this row's own pool, or None when every source it uses is down."""
    ctx, user = policy.ctx, policy.user
    pool_for_row: list[Candidate] = []
    taste: set[tuple[int, MediaType]] = set()
    if not cold:
        # This row's own pool: its sources, its media and its libraries — already narrowed to
        # all three BEFORE the pre-rank truncation, so nothing this row could show was cut by
        # candidates it could never show.
        pools = policy.pools_for(spec)
        if pools is None:
            return None  # every source this row uses is down; its siblings still deliver
        gathered, _, pool_for_row = pools
        taste = {c.key for c in gathered} if spec.rewatch else set()
        row_label = _row_log_name(spec)
        emit(ctx, user.slug, "curating", {"candidates": len(pool_for_row), "row": row_label})
    return build_section_picks(policy, spec, targets, k, cold=cold, pool_for_row=pool_for_row, taste=taste)


def _stamp_row_picks(
    policy: RowPolicy,
    spec: RowSpec,
    targets: list,
    section_picks: dict[str, list[Pick]],
) -> tuple[dict[str, list[Pick]], list[Pick]]:
    """Stamp each pick with its row and library, and record the title delivery will write per library.

    Returns the stamped ``section_picks`` and every pick flattened.
    """
    user, cfg, user_report = policy.user, policy.cfg, policy.report
    # Stamp each pick with the row AND the library it belongs to, so the user page can group picks
    # per row and the effectiveness report can split a multi-library row into one line per library.
    library_names = {str(section.key): getattr(section, "title", "") or "" for section in targets}
    section_picks = {
        key: [replace(p, collection_slug=spec.slug, section_key=key, library=library_names.get(key, "")) for p in sp]
        for key, sp in section_picks.items()
    }
    # Record the exact title delivery will write for EACH library, so the promote phase can apply
    # this row's placement/pin. Per library, because a {top_seed} OR {library_name} title differs
    # library to library. Must match delivery's `render_row_name(..., library_name) + marker` — same
    # section title in, or promote would look for a row delivery never wrote (it'd stay unhidden).
    #
    # Stamped BEFORE the write, and deliberately not rolled back when a cancel stops that write.
    # The two directions are not symmetric: an entry for a row we did not write is inert (no
    # collection on the server carries that title), while a MISSING one for a row that IS there
    # from a previous run drops it to `_promote_one`'s no-spec branch, which forces
    # `recommended=False` whatever the row's placement says — flipping a visibility flag against
    # the owner's configuration. Withholding it is the more dangerous of the two.
    title_template = resolve_row_template(spec, user, cfg)
    marker = row_marker(user.plex_account_id)
    picks = [pick for sp in section_picks.values() for pick in sp]
    for section_key, sp in section_picks.items():
        if sp:
            # This library's own picks when they carry a seed, else the ROW's — the same order
            # delivery uses (issue #84). It has to render byte-identically or promote looks
            # for a title delivery never wrote, and the row stays unhidden.
            seed_picks = seed_source(sp, picks)
            title = render_row_name(
                title_template,
                user,
                seed_picks,
                library_name=library_names.get(section_key, ""),
                fallback_name=spec.fallback_name,
            )
            if not title:
                # No name for this person in this library, so delivery will not write the row
                # either (issue #84). Stamping the empty string would map the bare marker onto
                # this row's spec, and every OTHER unnameable row of theirs would collide on
                # that same key — handing promote one arbitrary spec for all of them.
                continue
            key = (section_key, title + marker)
            # Two of this person's rows rendering ONE title in one library is unrecoverable
            # silently: they share a label and a per-account marker, so delivery's title match
            # hands the second row the first row's collection and overwrites its membership —
            # one row simply vanishes, and this map collapses to whichever stamped last.
            # Borrowing the row's seed made this reachable in a new shape (two rows whose
            # templates render alike, both seedless in this library). Nothing can be done
            # about it here without breaking lockstep with delivery, which renders the same
            # title independently — but a collision that names itself in the log is one
            # somebody can act on.
            if user_report.placement_titles.get(key, spec.slug) != spec.slug:
                logger.warning(
                    "{}: rows '{}' and '{}' both render '{}' in '{}' — they share one "
                    "collection there, and only the last one written survives. Give one of "
                    "them a distinct name.",
                    user.username,
                    user_report.placement_titles[key],
                    spec.slug,
                    title,
                    library_names.get(section_key, section_key),
                )
            user_report.placement_titles[key] = spec.slug
    return section_picks, picks


def _explain_empty_user(
    policy: RowPolicy,
    specs: list[RowSpec],
    all_picks: list[Pick],
    swept: int,
    left_alone: list[str],
) -> None:
    """Set the reason a person got nothing, and log the line an operator is asked about most."""
    ctx, user, cfg, user_report = policy.ctx, policy.user, policy.cfg, policy.report
    # Only when nothing else already explains this person: the skip and cancellation reasons are more
    # specific than anything this can say, and they are set before the rows are walked. A seasonal row that
    # built nothing comes first: it leaves no selection entry, so the sentence below cannot see it. Only for a
    # person who got NOTHING: the Runs page reads this reason as "why they got nothing", in place of their pick
    # counts (`recent-runs.tsx`, `person-panel.tsx`, `run-user-trace.tsx`), so an empty seasonal row beside a row
    # that delivered must not set it.
    if user_report.reason is None and not all_picks:
        short = {e["row"] for e in user_report.trace.get("selection") or [] if e.get("below_min")}
        empty = [
            spec for spec in specs if (spec.season is not None or spec.theme is not None) and spec.slug not in short
        ]
        seen = policy.zero_pct_exclusions() if empty else set()
        several = len(empty) > 1
        reasons = [why for spec in empty if (why := why_season_row_empty(ctx, spec, seen=seen, several=several))]
        reasons += [f"Their row was left as it was. {why}" for why in policy.held_for_setup.values()]
        reasons += left_alone
        if short:
            reasons.append("Fewer titles fit than a row's minimum, so it isn't shown.")
        user_report.reason = " ".join(dict.fromkeys(reasons)) or None
    if user_report.reason is None:
        user_report.reason = why_nothing_rebuilt(user_report.trace.get("selection") or [])
    if not all_picks:
        # "My row is empty / hasn't changed" is the most common thing an operator gets asked, and
        # the answer is always somewhere in this chain — no watch history, no seeds from it, no
        # candidates from the sources, or nothing of the candidates actually in their libraries.
        # Without the counts this line said only that it happened, sending the operator to the trace.
        counts = user_report.counts
        # The removal paths above record into `diff.deleted` (a dry run too, where it is a preview),
        # so "left as they are" is only true when this run removed nothing for the person. The sweep of
        # unhideable rows is added to that diff by the caller afterwards, so it comes in as `swept`.
        removed = (len(user_report.diff.deleted) if user_report.diff else 0) + swept
        if removed:
            verb = "would remove" if cfg.dry_run else "removed"
            outcome = f"{verb} {removed} row(s) this run; any other rows are left as they are"
        else:
            outcome = "existing rows are left as they are"
        logger.warning(
            "{}: no picks produced — {} (history={} seeds={} candidates={} in_library={}){}",
            user.username,
            outcome,
            counts.history,
            counts.seeds,
            counts.candidates,
            counts.in_library,
            f" — {user_report.reason}" if user_report.reason else "",
        )
