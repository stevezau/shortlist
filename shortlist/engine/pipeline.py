"""Run orchestration: the leak-safe ordering of an engine run.

``run()`` reads top to bottom as the ordered sequence of phases it is: build the library indexes,
sweep unhidable rows, deliver every row UNPROMOTED, merge every share filter, promote, then request.
Row construction itself lives in ``rows.py``, ``shared_rows.py`` and the ``row_*.py`` modules;
this module owns only the ordering and the privacy
guarantees that depend on it.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime

import requests
from loguru import logger
from plexapi.collection import Collection

import shortlist.engine.rows as rows
from shortlist.engine import filter_flush, group_labels, row_cadence, row_settings, shared_rows
from shortlist.engine import requests as requests_mod
from shortlist.engine import seasons as seasons_mod
from shortlist.engine.clients.http_retry import describe_error, redact
from shortlist.engine.clients.plex_pms import TOP, ShelfWriteError, section_kind
from shortlist.engine.clients.plextv import FilterWriteRefused, PlexTvUser
from shortlist.engine.context import EngineContext, emit
from shortlist.engine.delivery import (
    is_name_freeing_helper,
    render_row_name,
    resolve_row_template,
    row_marker,
    sweep_broken_rows,
    target_sections,
)
from shortlist.engine.discover_watched import DiscoverWatched, read_discover_watched
from shortlist.engine.marker import log_title
from shortlist.engine.models import (
    LABEL_PREFIX,
    SHARED_SLUG_PREFIX,
    CollectionDiff,
    EngineConfig,
    HubAnchor,
    MediaType,
    OrphanDeleted,
    OwnedRow,
    RequestReport,
    RowDemoted,
    RowSpec,
    RowSwept,
    RunReport,
    ShelfRecord,
    TitleKey,
    UserProfile,
    UserRunReport,
    UserType,
    is_shared_label,
    owner_labels,
)
from shortlist.engine.placeholders import names_a_seed
from shortlist.engine.privacy import (
    RESTRICTED_FILTER_FIELDS,
    FilterParseError,
    FilterWriteUnconfirmed,
    clear_our_excludes,
    credited_for_account,
    row_group_labels,
    shared_label_audiences,
    shortlist_labels_in,
    sync_user_restrictions,
    unenforced_excludes,
    unhidden_rows_on_home,
    unhidden_rows_visible_to,
    voids_owner_restriction,
)
from shortlist.engine.request_config import resolve_request_config
from shortlist.engine.requests_row import collect_requests
from shortlist.engine.themes import ThemeSpec, load_theme
from shortlist.engine.threads import map_in_context
from shortlist.engine.watchlist_row import collect_watchlists, distrust_an_all_empty_read

#: How many accounts of one type the filter-enforcement spot-check may try before giving up.
_ENFORCEMENT_SPOT_CHECK_ATTEMPTS = 3

#: Plex takes ~25s to apply a share-filter change (measured, pms_share_filter_boolean_semantics.json), so
#: an account written more recently than this still shows its OLD filter to a spot-check. Not
#: `models.FLUSH_GAP_S` (the gap between two writes for the PMS to be pushed a notice) nor
#: `APPLY_WAIT_S` (how long a check polls for a change it has just made): this is the age at which an
#: unflushed account's Home may be read at all.
_FILTER_APPLY_S = 30.0


def _add_error(report: RunReport | UserRunReport, message: str) -> None:
    """Append ``message`` to a run's or a person's error."""
    report.error = f"{report.error} | {message}" if report.error else message


def _group_label_step(step: Callable[..., None], *args: object) -> None:
    """Run one group-label step. A failure costs credit and never more: no code or label that was not written
    earns anything, so the run goes on to the merge, the flush and the audit. Only the exception's type is
    logged (rule 9)."""
    try:
        step(*args)
    except Exception as e:
        logger.error("group labels: {} failed ({}); the run goes on without it", step.__name__, type(e).__name__)


def run(ctx: EngineContext, users: list[UserProfile], *, report: RunReport | None = None) -> RunReport:
    """Run the pipeline for every enabled user. Users are independent — one failure never
    stops the run (per-user try/except; plex-safety rule 6 resume-safety).

    Write ordering is leak-safe: rows are created/updated UNPROMOTED, then every user's
    share filters are merged, and only then are rows promoted onto shared Home — so a new
    collection is never PROMOTED before the exclusions that hide it exist. Unpromoted is not
    invisible (the Collections tab), which is why a person's first row is excluded as soon as it is
    written — see `_deliver_phase` and plex-safety rule 1.

    Args:
        ctx: The engine context.
        users: Who to build rows for.
        report: Filled in as the run goes, and returned. A caller that passes its own still holds what was
            recorded (deleted rows, filter writes) when the run raises, so it can audit it (rule 10).
    """
    if report is None:
        report = RunReport(started_at=datetime.now(UTC))
    report.dry_run = ctx.config.dry_run
    # The header a log reader needs BEFORE anything else: a run that dies in the index build, or is
    # scoped to nobody, otherwise leaves no trace of having started at all — only per-user stage
    # lines, of which there would be none. "Did 03:30 fire, and over what?" is answered here.
    logger.info(
        "run starting: {} user(s), dry_run={}, label prefix '{}'",
        len(users),
        ctx.config.dry_run,
        LABEL_PREFIX,
    )
    # Freshness rotates a row by a per-DAY phase, so it shifts day to day but stays reproducible
    # within a day (a re-run the same night doesn't reshuffle). Only overwrite the default 0 (which
    # disables rotation) so a caller/test can pin a specific day.
    if not ctx.run_day:
        ctx.run_day = report.started_at.toordinal()
    if ctx.run_at is None:
        # The same instant `run_day` is derived from, so the cadence and the idle hold cannot
        # disagree about which night this is.
        ctx.run_at = report.started_at

    # Tell the UI the full queue up front — cards can say "queued (3rd in line)"
    # instead of a bare "waiting…" while the indexes build.
    for position, user in enumerate(users, start=1):
        emit(ctx, user.slug, "queued", {"position": position})

    # Reading the libraries is the long, quiet phase between "queued" and the first per-user stage
    # (it walks every item in every library, ~thousands of PMS reads). Narrate it so the activity log
    # doesn't look frozen while it runs.
    emit(ctx, "Shortlist", "preparing", {})

    # The library list is the one read ahead of the sweep, which needs it too.
    sections = ctx.plex.sections()
    # BEFORE ANY USER WORK, and before the slow reads below that can fail: delete every row on the server that
    # Plex cannot hide. Fail closed.
    if not _sweep_phase(ctx, report):
        return report
    seed_index, library_index, owned_at_start = _read_server(ctx, users, sections, report)

    # Label casing + collection ids from the PMS — the source of truth survives restarts and covers users whose
    # delivery fails this run.
    stored_labels = {slug: row.label for slug, row in owned_at_start.items()}
    # A privacy sync (no users) claims nothing and writes no labels: claiming creates a code, and the backfill
    # and the trim write labels and filters.
    # Read with `owned_at_start`: the live listing grows as rows are created, so a later read would show every row
    # made this run as marked yet absent from the start-of-run enumeration.
    marked_at_start = _marked_or_none(ctx) if ctx.config.group_labels else None
    if users:
        believed = marked_at_start is not None and not group_labels.labels_unreadable(owned_at_start, *marked_at_start)
        _group_label_step(group_labels.claim_codes, ctx, users, owned_at_start, believed)
        _group_label_step(group_labels.remove_leftover_sentinels, ctx, report)

    # Missing-title demand, accumulated across users only when requests are on — the common case
    # (feature off) pays nothing for it. None -> run_user does no missing-title bookkeeping at all.
    requests_on = bool(ctx.config.requests and ctx.config.requests.enabled)
    demand: requests_mod.RowDemand = {}

    # Collection item-ordering is deferred to a best-effort pass AFTER promotion (see
    # _collection_order_phase): each (collection, ranked_keys) delivery records here, so the expensive
    # one-move-per-item ordering never runs inside the serial delivery write-lock and can't stall it.
    order_work: list[tuple] = []

    _load_season_titles(ctx, users, library_index)
    _load_theme_titles(ctx, users, library_index)
    _load_request_ledger(ctx, users)
    _load_watchlist_ledger(ctx, users)

    # Deliver every per-person and shared row UNPROMOTED — nothing is on anyone's Home yet.
    to_promote, shared_to_promote = _deliver_phase(
        ctx,
        users,
        seed_index,
        library_index,
        stored_labels,
        report,
        demand if requests_on else None,
        order_work,
        owned_at_start,
        marked_at_start,
    )
    # Set here as well as after the requests pass: a run that stops at the privacy read still ordered its rows.
    report.mdblist_rate_limited = ctx.mdblist_quota_spent
    if users:
        _group_label_step(group_labels.backfill_group_labels, ctx, report)
    # Every watched read of the run is over — the server's pre-fill and any the engine made itself — so
    # the history source's tally of titles dropped for want of a tmdb:// guid is complete. Said here,
    # before anything that can end the run early.
    ctx.history_source.log_unmatched_summary()

    # The hinge of the whole run: after this line every per-user card is terminal, and everything
    # that follows is server-wide. Without it the activity feed's last line is whichever person
    # happened to finish last, and the minutes of real work after them look like a hang.
    # `report.users` also holds each shared row's report; people are counted apart from them.
    slugs = {user.slug for user in users}
    done = _built(u for u in report.users if u.slug in slugs)
    emit(ctx, "Shortlist", "users_done", {"done": done, "total": len(users)})

    # Merge the excludes into every share filter BEFORE anything is promoted.
    emit(ctx, "Shortlist", "filters", {})
    _sweep_again_before_merge(ctx, report)
    filters_ok = _privacy_sync_phase(ctx, users, stored_labels, report)
    if filters_ok is None:
        # The plex.tv roster could not be read — no filters written, nothing promoted. The sweep
        # above already deleted rows, and the report (already populated) keeps that audit (rule 10).
        return report
    # After the merge and its read-back, before anything is promoted. False means an undo failed.
    if filters_ok and users and not ctx.config.users_scoped and ctx.config.group_labels and ctx.pms_for_user:
        filters_ok = _trim_phase(ctx, users, report)

    # Only now, with the exclusions in place, promote rows onto shared Home.
    emit(ctx, "Shortlist", "promoting", {})
    promoted = _promote_phase(ctx, to_promote, shared_to_promote, filters_ok, report)
    if filters_ok:
        ctx.on_promoted()

    # Converge everything the promote phase could NOT reach. Promotion only ever writes flags for
    # users in tonight's run, so a row belonging to anyone paused, disabled, deselected, errored or
    # cancelled keeps its flags. This walks the rest and takes them off the surfaces they should not hold.
    emit(ctx, "Shortlist", "converging", {})
    # `users=[]` is the privacy-sync shape (rule 1: sweep + merge only). It has no authority to
    # DELETE anyone's collection — it was never given a roster to judge against, and its own contract
    # says it can only ever make the server more private.
    converge_phase(ctx, promoted, report, may_delete=bool(users))
    emit(
        ctx,
        "Shortlist",
        "converged",
        {"demoted": len(report.converged or []), "removed": len(report.orphans_removed or [])},
    )

    # Order each row's items (the expensive one-move-per-item step) as a best-effort pass AFTER
    # promotion — rows are already delivered, hidden and live, so a slow PMS here degrades only the
    # ordering, never the run. Privacy-neutral (never touches a label, filter, or promotion).
    # The long one: one PMS round-trip per moved item, minutes on a big server. Silence here is
    # what made a healthy run look wedged.
    emit(ctx, "Shortlist", "ordering", {"collections": len(order_work)})
    _collection_order_phase(ctx, order_work)

    # Read-only look at the owner's own smart collections. A privacy sync (no users) does not run it.
    if users:
        _slow_smart_collection_phase(ctx, report)

    # Position the just-promoted rows in each library's Recommended shelf (must run after promotion —
    # a hub has to be promoted to be movable). Best-effort and privacy-neutral.
    if filters_ok:
        emit(ctx, "Shortlist", "shelves", {})
        order_phase(ctx, report)

    # Sonarr/Radarr requests, dead LAST — after every Plex write is done.
    if requests_on:
        wanted = requests_mod.wanted_count(demand.values(), ctx.handled_requests)
        emit(ctx, "Shortlist", "requesting", {"wanted": wanted})
    _request_phase(ctx, requests_on, demand, report)
    if report.requests is not None and report.requests.ratings_rate_limited:
        report.mdblist_rate_limited = True

    report.finished_at = datetime.now(UTC)
    people = [u for u in report.users if u.slug in slugs]
    # A failed shared row counts here too, so it stays visible on the feed's last line.
    failed = sum(1 for u in report.users if u.status == "error")
    elapsed = (report.finished_at - report.started_at).total_seconds()
    # Errors called out separately rather than left as "N/M" arithmetic — "3/40 ok" reads as a
    # disaster when 37 people were simply skipped, and as fine when 37 actually failed.
    logger.info(
        "run complete in {:.0f}s: people {}; shared rows {} (dry_run={})",
        elapsed,
        _outcome_tally(people),
        _outcome_tally([u for u in report.users if u.slug not in slugs]),
        ctx.config.dry_run,
    )
    # The last line of the feed, so "is it still going?" is answerable without reading the header.
    emit(
        ctx,
        "Shortlist",
        "finished",
        {"ok": _built(people), "failed": failed, "seconds": round(elapsed)},
    )
    return report


def _built(reports: Iterable[UserRunReport]) -> int:
    """How many of these reports ended with a row built."""
    return sum(1 for r in reports if r.status in ("ok", "cold_start"))


def _outcome_tally(reports: list[UserRunReport]) -> str:
    """``"40 ok, 1 failed, 5 skipped"`` — for the run's closing log line."""
    ok = _built(reports)
    failed = sum(1 for r in reports if r.status == "error")
    return f"{ok} ok, {failed} failed, {len(reports) - ok - failed} skipped"


# The real invalidation is the section SIGNATURE (item count + last-updated + Agregarr trailers): the moment the library
# changes, the key changes and this is bypassed. This TTL is only a backstop for the rare change the
# signature can't see (a 1-for-1 swap that doesn't bump updatedAt); 7 days matches the TMDB/Trakt
# caches — a 1-for-1 swap that never bumps updatedAt is rare enough that a fortnight-scale backstop
# still self-heals it, and the signature catches every real change immediately regardless.
INDEX_CACHE_TTL_S = 7 * 24 * 3600


def index_cache_key(section_key: object, signature: str) -> str:
    """The cross-run cache key of one library's index at one change signature."""
    # v3 key: the payload regained an envelope, this time to carry the genre tally beside the index.
    # A new prefix makes any older entry a clean miss (re-scan) rather than a parse crash — the same
    # move v2 made when it dropped the original {"index", "episodes"} envelope.
    return f"index3:{section_key}:{signature}"


def encode_index_entry(index: dict[int, int], genres: Mapping[str, int], *, tallied: bool) -> str:
    """The cached payload for one library: its index, and the genre tally taken from the same listing.

    ``tallied`` records whether a tally was TAKEN, which is not the same as whether it found anything.
    """
    return json.dumps({"index": {str(k): v for k, v in index.items()}, "genres": dict(genres), "tallied": tallied})


def decode_index_entry(raw: str) -> tuple[dict[int, int], dict[str, int], bool]:
    """``(index, genres, tallied)`` from `encode_index_entry`'s payload (JSON keys are strings)."""
    payload = json.loads(raw)
    return {int(k): v for k, v in payload["index"].items()}, payload.get("genres", {}), bool(payload.get("tallied"))


def _library_index(ctx: EngineContext, section, genre_counts: Counter[str] | None = None) -> dict[int, int]:
    """This section's ``tmdb_id -> ratingKey`` index — from the cross-run cache when unchanged.

    Keyed on the section + a change signature (item count + last-updated + Agregarr trailers, one small PMS
    read per section per run, `PlexClient.section_signature`); a signature change
    (a title added/removed/edited) misses and re-scans. JSON object keys are strings, so tmdb ids
    round-trip through ``str()``/``int()``. A missing signature or NullCache just always re-scans.

    ``genre_counts``, when given, is also filled with this section's genre tally. It has to ride the
    CACHE as well as the scan: genres come free from the listing, but only when the listing is
    actually fetched, and a cache hit fetches nothing — so a cached section would otherwise
    contribute an empty tally and silently skew the baseline toward whichever libraries happened to
    miss.
    """
    signature = ctx.plex.section_signature(section)
    cache_key = index_cache_key(section.key, signature) if signature else None
    if cache_key and (cached := ctx.index_cache.get(cache_key)):
        cached_index, cached_genres, tallied = decode_index_entry(cached)
        # A run with the dial OFF writes no tally under this same key. Serving that to a later run
        # with the dial ON is worse than useless: with every section cached the tally is empty and the
        # dial silently does nothing, and with only SOME sections re-scanned the baseline becomes
        # whichever libraries happened to miss — so movie candidates get scored against a TV-only
        # population and are demoted on arithmetic derived from the wrong library.
        #
        # Gated on `tallied`, which records that a tally was TAKEN — not on the tally being non-empty.
        # Those differ for a real library whose items simply carry no <Genre> children (or whose
        # `.genres` raises per item, which `build_library_index` suppresses): a full index and an
        # empty tally. Inferring from emptiness would make such a section miss on every single run,
        # for ever — a complete `section.all()` walk per run, which is exactly the "thousands of PMS
        # reads" `build_indexes` avoids. Entries written before this key existed carry no `tallied`,
        # so they miss once and self-heal.
        if genre_counts is None or tallied:
            if genre_counts is not None:
                genre_counts.update(cached_genres)
            emit(ctx, section.title, "indexed (cached)", {"items": len(cached_index)})
            return cached_index
    emit(ctx, section.title, "indexing", {})
    section_genres: Counter[str] = Counter()
    # Only ask for the tally when someone wants it. Passing `genre_counts=` unconditionally would
    # make the call signature-sensitive for every caller and stub, for a value nobody reads when the
    # dial is off — an owner who never enables this makes exactly the call they always did.
    if genre_counts is None:
        index = ctx.plex.build_library_index(section)
    else:
        index = ctx.plex.build_library_index(section, genre_counts=section_genres)
        genre_counts.update(section_genres)
    if cache_key:
        ctx.index_cache.set(
            cache_key,
            encode_index_entry(index, section_genres, tallied=genre_counts is not None),
            INDEX_CACHE_TTL_S,
        )
    emit(ctx, section.title, "indexed", {"items": len(index)})
    return index


def build_indexes(
    ctx: EngineContext, users: list[UserProfile], sections: list
) -> tuple[dict[int, int], dict[MediaType, dict[int, int]]]:
    """Build the library indexes a run reads from.

    Three indexes, because they answer different questions.

    Only the libraries the rows actually TARGET are read (their media type + ``library_keys``), so a
    library no row uses — a Sports library, a music library mis-typed as a show — is never scanned or
    shown in the activity log. The privacy sweep walks EVERY library independently (it deletes leaking
    rows regardless of targeting), so narrowing here never weakens hiding.

    `seed_index` (ratingKey -> tmdb_id, across every TARGETED library) turns what a user WATCHED into a
    TMDB id, and people watch films in "4K Movies" too. It is keyed by ratingKey, not by tmdb_id,
    because that is the direction it is READ in: the same film in two movie libraries is ONE tmdb id
    and TWO ratingKeys, so a tmdb-keyed index would keep only the last library scanned — and every
    watch in the other library would resolve to nothing, leaving that user seedless with an empty row
    and a run that still reported success. A watch in a library no row targets simply doesn't seed
    (nothing could be recommended from it anyway).

    `library_index` (per media type) decides what may be RECOMMENDED: a title is deliverable if it
    lives in ANY library of its type, since a row can target any of them. A pick in no delivery
    library could never be shown to anyone.

    `ctx.section_index` (per section key) decides WHERE a pick can go: a Plex collection lives in one
    library and can only hold that library's items (its ratingKeys), so delivering a row into a
    specific library needs that library's ratingKey for each pick.
    """
    seed_index: dict[int, int] = {}
    library_index: dict[MediaType, dict[int, int]] = {MediaType.MOVIE: {}, MediaType.SHOW: {}}
    section_index: dict[str, dict[int, int]] = {}
    # Read only the libraries some row targets (media type + library_keys). Retired rows are included
    # so a disabled row is still curated/indexed where it lives; the mute/retire CLEANUP scans every
    # library independently (row_delivery.remove_muted_and_retired), and the leak sweep covers everything else
    # independently too. A library no row uses (e.g. a Sports library) is skipped entirely.
    #
    # The EFFECTIVE specs — per_person_rows() synthesizes the legacy default row when rows aren't
    # managed, so an unconfigured run still reads every library (it targets them all).
    wanted_keys = {
        str(section.key)
        for spec in (*ctx.config.per_person_rows(), *ctx.config.shared_rows(), *ctx.config.retired_rows)
        for section in target_sections(sections, spec)
    }
    # WHICH libraries rows live in, and WHETHER to walk their contents, are two different questions.
    # One list for both would leave a run with no users — `engine_run(ctx, [])`, i.e. every
    # `privacy.sync` — with `delivery_sections = []`, and the shelf-ordering phase would iterate nothing
    # at all: even with the right rows to move, there would be no libraries to move them in, so a job
    # could never repair a large server's shelf.
    # Naming the sections is pure in-memory filtering of a list we already hold; it is the INDEXING
    # below that costs thousands of PMS reads, and that is what stays gated on there being users.
    ctx.delivery_sections = [section for section in sections if str(section.key) in wanted_keys]
    # Only when there is someone to recommend to. The indexes are read only inside run_user, so with
    # no users they are thousands of PMS reads thrown away, in front of the sweep, on the one path (a
    # closed gate) where the sweep and merge are the entire point.
    index_sections = ctx.delivery_sections if users else []
    # Only tally genres when something will actually read them. An owner who has never turned
    # genre avoidance on pays nothing — not even the dict churn.
    want_genres = ctx.config.genre_avoidance > 0
    for section in index_sections:
        kind = section_kind(section)
        index = _library_index(ctx, section, ctx.library_genre_counts[kind] if want_genres else None)
        seed_index.update({rating_key: tmdb_id for tmdb_id, rating_key in index.items()})
        # Every library of a deliverable type is both a recommendation source (union) and a possible
        # delivery target (its own per-section index) — a row picks which ones under library_keys.
        library_index[kind].update(index)
        section_index[str(section.key)] = index
    ctx.section_index = section_index
    return seed_index, library_index


def _load_season_titles(
    ctx: EngineContext, users: list[UserProfile], library_index: dict[MediaType, dict[int, int]]
) -> None:
    """Read, once for the whole run, every season a seasonal row builds for tonight (discussion #124).

    Only seasons a row in this run's scope actually builds — never an out-of-season row's — and only when
    there is someone to build for: a no-user run (every privacy sync) reads no list at all. A season
    that cannot be read is recorded, not raised: the rows that need it keep what they have, as a row
    whose sources are all down does, and every other row still builds.
    """
    if not users:
        return
    wanted = {
        spec.season.slug: spec.season
        for spec in ctx.config.rows
        if spec.season is not None and ctx.config.should_build(spec)
    }
    if not wanted:
        return
    catalogue = ctx.config.season_catalogue()
    for slug, season in wanted.items():
        catalogued = catalogue.get(slug)
        if catalogued is None:
            ctx.season_failures[slug] = "it is not a season this version knows"
            continue
        titles = _load_list(
            lambda catalogued=catalogued: seasons_mod.load_titles(ctx.tmdb, ctx.plex, catalogued, library_index),
            slug=slug,
            noun=f"the {season.name} list",
            failures=ctx.season_failures,
        )
        if titles is None:
            continue
        ctx.season_titles[slug] = titles
        _log_title_counts(f"{season.name} list", titles)
        if titles.missing_collections:
            logger.info(
                "{} list: built without {} — not in your library tonight",
                season.name,
                ", ".join(f"“{title}”" for title in titles.missing_collections),
            )


def _load_list[T](load: Callable[[], T], *, slug: str, noun: str, failures: dict[str, str]) -> T | None:
    """One season's or theme's titles, or None with the reason recorded in ``failures`` when they cannot be read."""
    try:
        return load()
    except Exception as e:
        # Redacted: it reaches the person's saved run error, and a TMDB or Plex error can carry a credential.
        failures[slug] = describe_error(e)
        logger.warning("{} could not be read ({}) — its rows keep what they have tonight", noun, type(e).__name__)
        return None


def _log_title_counts(name: str, titles: seasons_mod.SeasonTitles) -> None:
    logger.info(
        "{}: {} films and {} shows, {} of them in your libraries",
        name,
        len(titles.ids[MediaType.MOVIE]),
        len(titles.ids[MediaType.SHOW]),
        sum(len(items) for items in titles.in_library.values()),
    )


_MAX_PERSON_THEMES = 100  # distinct person themes read from TMDB in one run


def _someone_uses_row_theme(spec: RowSpec, users: list[UserProfile]) -> bool:
    """Whether anyone in this run is built from the row's own theme: an explore row gives each person their own
    and falls back to its theme only for someone without one, so a row whose whole run has one is not read."""
    if not spec.person_themes:
        return True
    own = {slug for slug, _ in spec.person_themes}
    return any(u.slug not in own and row_settings.wants_row(u, spec) for u in users)


def _scope_person_themes(ctx: EngineContext, users: list[UserProfile], wanted: dict[str, ThemeSpec]) -> None:
    """Trim every row's per-person themes to the people in THIS run, and to the per-run cap.

    A scoped run reads only its own people's themes. Over the cap, a person's theme is dropped from the row for
    this run, so they build from the row's own theme (read here too): a row that cannot read a theme must not
    freeze that person, and ordering by roster would freeze the same people every night.
    """
    in_run = {u.slug for u in users}
    read: set[str] = set()
    for index, spec in enumerate(ctx.config.rows):
        if not spec.person_themes or not ctx.config.should_build(spec):
            continue
        kept: list[tuple[str, ThemeSpec]] = []
        for user_slug, person_theme in spec.person_themes:
            if user_slug not in in_run:
                continue
            if person_theme.slug not in wanted and person_theme.slug not in read:
                if len(read) >= _MAX_PERSON_THEMES:
                    logger.warning(
                        "person theme {} not read: over the per-run cap of {}; they build from the row's theme",
                        person_theme.name,
                        _MAX_PERSON_THEMES,
                    )
                    if spec.theme:
                        wanted[spec.theme.slug] = spec.theme
                    continue
                read.add(person_theme.slug)
            kept.append((user_slug, person_theme))
        ctx.config.rows[index] = replace(spec, person_themes=tuple(kept))


def _person_themes_to_read(ctx: EngineContext) -> dict[str, ThemeSpec]:
    return {
        person_theme.slug: person_theme
        for spec in ctx.config.rows
        if ctx.config.should_build(spec)
        for _, person_theme in spec.person_themes
    }


def _load_theme_titles(
    ctx: EngineContext, users: list[UserProfile], library_index: dict[MediaType, dict[int, int]]
) -> None:
    """Read, once for the whole run, every theme an AI row builds tonight (#138), as seasons are read.

    A theme that cannot be read is recorded, not raised: its rows keep what they have, as a row whose
    sources are all down does, and every other row still builds. A no-user run reads nothing.
    """
    if not users:
        return
    wanted: dict[str, ThemeSpec] = {}
    for spec in ctx.config.rows:
        if ctx.config.should_build(spec) and spec.theme and _someone_uses_row_theme(spec, users):
            wanted[spec.theme.slug] = spec.theme
    _scope_person_themes(ctx, users, wanted)
    wanted.update(_person_themes_to_read(ctx))
    for slug, theme in wanted.items():
        loaded = _load_list(
            lambda theme=theme: load_theme(ctx.tmdb, ctx.plex, theme, library_index),
            slug=slug,
            noun=f"the {theme.name} theme",
            failures=ctx.theme_failures,
        )
        if loaded is None:
            continue
        ctx.theme_titles[slug] = loaded
        _log_title_counts(f"{theme.name} theme", loaded.titles)


def _load_request_ledger(ctx: EngineContext, users: list[UserProfile]) -> None:
    """Read who-asked-for-what once per run, shared by every person's requests row (issue #127).

    Built only when a requests row is DUE and a source is configured, so a server without one pays
    nothing and another row's scoped run reads nothing; and never fatal — an unreadable source leaves
    ``complete=False``, which stops the row REMOVALS but not the rest of the night. ``users=[]`` is the
    privacy-sync shape (sweep + merge only): nothing is built for anyone, so nothing is read.

    Resolved against the whole roster (``ctx.roster``), not the scoped ``users``: a tag two people
    render to is ambiguous whoever is in tonight's run, and a subset would credit the one in scope.
    Likewise against every ENABLED requests row's pattern, not only the due rows': one row due alone
    would otherwise hand a tag two rows' patterns name two people for to the one its own names.
    ``config.rows`` is every enabled row on a scoped run too; only the due rows are built from it.
    """
    request_rows = [spec for spec in ctx.config.rows if spec.requests_row]
    sources = ctx.config.request_sources
    if not users or not any(map(ctx.config.should_build, request_rows)) or sources is None or not sources.any():
        return
    patterns = frozenset(spec.requests_tag_pattern for spec in request_rows if spec.requests_tag_pattern)
    ctx.request_ledger = collect_requests(sources, ctx.roster or users, patterns=patterns)
    for problem in ctx.request_ledger.problems:
        logger.warning("requests row: {}", problem)


def _load_watchlist_ledger(ctx: EngineContext, users: list[UserProfile]) -> None:
    """Read each person's Plex watchlist from Seerr once per run, for the people a watchlist row is due for.

    Built only when a watchlist row is DUE and Seerr is configured, and only for people in that row's
    audience who have not muted it, so another row's scoped run reads nothing. Never fatal: a read that
    fails leaves that person out of ``ledger.read``, which stops their row being REMOVED but not the rest of
    the night. So does a read where everyone came back empty (``distrust_an_all_empty_read``). Accounts are
    resolved against the whole roster (``ctx.roster``), as the request ledger does.
    """
    watchlist_rows = [spec for spec in ctx.config.rows if spec.watchlist_row and ctx.config.should_build(spec)]
    target = ctx.config.request_sources.overseerr if ctx.config.request_sources else None
    if not watchlist_rows or target is None:
        return
    viewers = [user for user in users if any(row_settings.wants_row(user, spec) for spec in watchlist_rows)]
    if not viewers:
        return
    ledger = collect_watchlists(target, ctx.roster or users, viewers)
    slugs = {spec.slug for spec in watchlist_rows}
    delivered = {person for (person, row, _library), picks in ctx.previous_picks.items() if row in slugs and picks}
    distrust_an_all_empty_read(ledger, {user.plex_account_id for user in viewers if user.slug in delivered})
    ctx.watchlist_ledger = ledger


def _read_server(
    ctx: EngineContext, users: list[UserProfile], sections: list, report: RunReport
) -> tuple[dict[int, int], dict[MediaType, dict[int, int]], dict[str, OwnedRow]]:
    """The reads a run needs before it can build: the library indexes, Discover, and the rows already on the server."""
    seed_index, library_index = build_indexes(ctx, users, sections)
    owner_in_run = any(user.user_type is UserType.OWNER for user in users)
    if owner_in_run:
        ctx.discover_watched = read_discover_watched(ctx, sections)
        logger.info(
            "Discover watch state: checked {}, answered {}, matched {}, watched {}",
            ctx.discover_watched.checked,
            ctx.discover_watched.answered,
            ctx.discover_watched.matched,
            len(ctx.discover_watched.movies) + len(ctx.discover_watched.shows),
        )
    else:
        ctx.discover_watched = DiscoverWatched()
    # What the delivery libraries now hold — so the server can drop inbox candidates that have since
    # arrived on the server (grabbed elsewhere) instead of leaving them to linger forever.
    report.library_present = {
        TitleKey(tmdb_id, media_type) for media_type, idx in library_index.items() for tmdb_id in idx
    }
    return seed_index, library_index, ctx.plex.owned_collections()


def _sweep(ctx: EngineContext, deleted: dict[str, list[str]], *, listed: Mapping[str, list[str]] | None = None) -> None:
    """One `sweep_broken_rows` pass over the whole server, recording every deletion in `deleted`.

    ``listed`` is what an earlier pass of this run recorded: a dry run deletes nothing, so it finds those rows again
    and must not announce them twice.
    """

    def announce(slug: str, title: str) -> None:
        if not (ctx.config.dry_run and title in (listed or {}).get(slug, [])):
            ctx.on_write(RowSwept(slug, title))

    # The accumulator is filled as the walk goes, so rows deleted before any mid-walk failure
    # are still audited — a destructive write must never go unrecorded (rule 10).
    sweep_broken_rows(
        ctx.plex,
        ctx.config,
        # slug -> the marker its row's title must carry. Without this a shared-tag row would
        # survive for any user who gets no picks tonight, still showing them other people's.
        markers={slug: row_marker(account_id) for account_id, slug in ctx.known_slugs.items()},
        dry_run=ctx.config.dry_run,
        deleted=deleted,
        on_delete=announce,
    )


def _sweep_phase(ctx: EngineContext, report: RunReport) -> bool:
    """Delete every row on the server that Plex cannot hide. Returns False (run aborts) on failure.

    This is server-wide, not per-user, and it is deliberately not inside the delivery loop. A row's
    hideability has nothing to do with whether its owner is enabled tonight, so scoping the
    sweep to `users` would let one click of "pause" — or `paused_all`, which makes `users` empty
    — turn a live leak into a permanent one, silently, with every run reporting green.

    It also runs before anything that can fail. TMDB rate-limits, plex.tv stops answering, the PMS
    times out; none of that may leave a row visible to everyone for another night. So it runs ahead of the
    library indexes and the Discover read.
    """
    try:
        _sweep(ctx, report.swept_rows)
    except Exception as e:
        # Fail closed. We cannot prove the server has no unhidable rows, so we do not write more.
        report.error = f"unhidable-row sweep failed: {describe_error(e)}"
        report.finished_at = datetime.now(UTC)
        logger.exception("could not sweep unhidable rows — refusing to write anything this run")
        return False
    return True


def _sweep_again_before_merge(ctx: EngineContext, report: RunReport) -> None:
    """Delete rows that became unhidable DURING delivery, before the merge reads the labels.

    Plex has created an unlabelled collection carrying one of our title markers mid-run. The merge reads it as an
    unreadable enumeration (`labels_unreadable`) and falls back to one exclude per person on every account, and the
    trim is skipped, until the next run's sweep deletes the stray. This pass deletes only; the merge still gates
    promotion, so a failure here is logged and the run goes on to a merge that fails safe as before.
    """
    # A dry run's first sweep reported these rows without deleting them, so this pass finds them again: record
    # only what it adds. Merged in `finally` so a mid-walk failure still leaves its deletes audited (rule 10).
    fresh: dict[str, list[str]] = {}
    try:
        _sweep(ctx, fresh, listed=report.swept_rows)
    except Exception as e:
        # The type only: the message can carry a URL with a token (rule 9).
        logger.warning(
            "could not check for rows that appeared during this run ({}); share filters are still updated",
            type(e).__name__,
        )
    finally:
        found = 0
        for slug, titles in fresh.items():
            recorded = report.swept_rows.setdefault(slug, [])
            for title in titles:
                if title not in recorded:
                    recorded.append(title)
                    found += 1
    if found:
        logger.warning(
            "{}{} row(s) appeared during this run that Plex could not hide; removed them before updating share filters",
            "[dry-run] " if ctx.config.dry_run else "",
            found,
        )


def _trim_phase(ctx: EngineContext, users: list[UserProfile], report: RunReport) -> bool:
    """Verify group excludes on the server, then trim person labels they cover. Returns False when a trim leaked
    (promotion is blocked this run).

    Runs after the end-of-run merge, its read-back and its flush. Nothing in here may end the run: the merge's
    writes still have to be persisted and audited. A failed read changes nothing, since the merge already made the
    server private. Any other failure is logged at ERROR and leaves the privacy checks removed; a trim that had
    already written to an account is then unconfirmed, so that account's verification is cleared (the next merge
    re-adds its person labels) and promotion is blocked.
    """
    try:
        roster = {remote.id: remote for remote in ctx.plextv.list_users()}
        owned = ctx.plex.owned_collections()
        marked_accounts = ctx.plex.marked_account_ids()
        marked_keys = set(ctx.plex.marked_collections())
    except Exception as e:
        logger.warning("trim skipped: could not read the server state ({})", type(e).__name__)
        return True
    believed = group_labels.believed_row_groups(owned, marked_accounts, marked_keys)
    if believed is None:
        logger.warning("trim skipped: a row of ours reads as unlabelled, so the label read is not believed")
        return True
    own_slugs = {**ctx.known_slugs, **{u.plex_account_id: u.slug for u in users}}
    audience = _server_audience(users, roster, own_slugs)
    try:
        return group_labels.verify_and_trim(ctx, audience, roster, owned, believed, report)
    except Exception as e:
        logger.error("verifying and trimming share filters failed ({}); nothing more is trimmed", type(e).__name__)
        unconfirmed = [
            account_id
            for account_id, trim in report.filter_trims.items()
            if not trim["verified"] and not trim["undone"]
        ]
        for account_id in unconfirmed:
            filter_flush.clear_group_verification(ctx, report, account_id)
        return not unconfirmed


def _deliver_phase(
    ctx: EngineContext,
    users: list[UserProfile],
    seed_index: dict[int, int],
    library_index: dict[MediaType, dict[int, int]],
    stored_labels: dict[str, str],
    report: RunReport,
    demand: requests_mod.RowDemand | None,
    order_work: list[tuple],
    owned_at_start: dict[str, OwnedRow],
    marked_at_start: tuple[set[int], set[int]] | None,
) -> tuple[list[UserProfile], list[tuple[RowSpec, UserProfile | None]]]:
    """Deliver every per-person and shared row, all UNPROMOTED. Returns the promotion candidates.

    A shared candidate carries no profile when its row was not built because it is out of season: it is
    promoted only so its `off` placement applies.
    """
    to_promote: list[UserProfile] = []
    # Whose rows were on the server before this run. Anyone else who ends up with a stored label got their
    # FIRST row tonight, and nobody's share filter excludes it yet. Until one does, that row is listed in
    # every shared account's Collections tab — collection mode "hide" does not cover that tab (measured,
    # tests/fixtures/pms_collections_tab_filter_visibility.json) — and the end-of-run merge waits for
    # every later person's delivery, an hour or more on a large library. So it is merged from inside the
    # same hold of the write lock that wrote it (`row_delivery.deliver_row`). A row that already existed was
    # excluded by an earlier merge.
    already_on_server = set(stored_labels)
    early_merges = {"stopped": False}

    def first_row_hider(who: str) -> Callable[[], None]:
        """Hide `who`'s first row once, from inside the delivery that wrote it. Never raises.

        Every row's delivery calls this under the write lock.
        """
        done = False

        def hide() -> None:
            nonlocal done
            if done or early_merges["stopped"]:
                return
            done = True
            try:
                merged = _exclude_first_rows(
                    ctx, users, stored_labels, report, who=who, start_rows=owned_at_start, start_marked=marked_at_start
                )
            except Exception:
                logger.exception("{}: could not hide a first row early — the end-of-run merge will", who)
                merged = False
            if not merged:
                early_merges["stopped"] = True

        return hide

    # A run killed between a row's label and its exclude leaves a row that looks hidden and is not, and the
    # sync queued at boot waits behind a resumed run. So the rows already on the server are merged before
    # anything is built. It writes only what is missing: nothing, on a normal night.
    if users and already_on_server and not ctx.cancelled() and not ctx.config.dry_run:
        try:
            with ctx.write_lock:
                _exclude_first_rows(
                    ctx,
                    users,
                    stored_labels,
                    report,
                    who="rows already on the server",
                    start_rows=owned_at_start,
                    start_marked=marked_at_start,
                )
        except Exception:
            logger.exception("could not check the existing rows' excludes early — the end-of-run merge will")

    def process(user: UserProfile) -> tuple[UserProfile, UserRunReport, bool]:
        user_report = UserRunReport(username=user.username, slug=user.slug)
        # Cancelled: skip this user's gather/rank/delivery entirely. Checked here (not mid-user) so
        # a user already in flight finishes cleanly — per-user transactionality means a cancel never
        # leaves a half-applied user. Queued users fall straight through as "skipped".
        if ctx.cancelled():
            user_report.status = "skipped"
            user_report.reason = "The run was cancelled before this person's turn."
            return user, user_report, False
        # A row swept for this user is part of their story this run — but the swept dict is the
        # run-level record, so a paused user's deletion is never lost just because they have no
        # UserRunReport.
        swept_titles = report.swept_rows.get(user.slug, [])
        hide_first_row = None if user.slug in already_on_server else first_row_hider(user.slug)
        started = time.monotonic()
        delivered = False
        try:
            # PMS timeouts are retried at the DELIVERY write (idempotent) inside run_user, never by
            # re-running the person's gather and ranking. A timeout that exhausts the delivery retries, or
            # one from a non-delivery PMS read, falls through here and fails just this user.
            delivered = rows.run_user(
                ctx,
                user,
                seed_index,
                library_index,
                stored_labels,
                user_report,
                demand,
                order_work,
                swept=len(swept_titles),
                on_first_row=hide_first_row,
            )
        except Exception as e:
            user_report.status = "error"
            user_report.error = describe_error(e)
            logger.exception("{}: pipeline failed", user.username)
        finally:
            if swept_titles:
                if user_report.diff is None:
                    user_report.diff = CollectionDiff(deleted=list(swept_titles))
                else:
                    user_report.diff.deleted = list(swept_titles) + user_report.diff.deleted
            user_report.duration_s = round(time.monotonic() - started, 2)
            # Persist this user's results NOW (before the terminal event that makes the UI refetch), so
            # each person appears as they finish rather than the whole roster only at run's end. Never
            # let a persistence hiccup sink the run — the end-of-run persist is the backstop.
            if ctx.on_user_done is not None:
                try:
                    ctx.on_user_done(user, user_report)
                except Exception:
                    logger.exception("{}: live-persist of user report failed (will persist at run end)", user.slug)
            # terminal per-user event — without it the UI can only resolve a user
            # when the whole run ends, so finished users kept spinning for minutes
            if user_report.status == "error":
                emit(ctx, user.slug, "error", {"seconds": int(user_report.duration_s)})
            elif user_report.status in ("skipped", "pending"):
                # Carry the reason on the live event too — the wizard's first-run screen is where a
                # new owner meets "skipped", and a bare word there reads as a failure (issue #3).
                emit(ctx, user.slug, "skipped", {}, user_report.reason)
            else:  # ok | cold_start
                emit(
                    ctx,
                    user.slug,
                    "done",
                    {"picks": len(user_report.picks or []), "seconds": int(user_report.duration_s)},
                )
        return user, user_report, delivered

    # Users are independent, so their READ + LLM work overlaps across a bounded pool while every Plex
    # and plex.tv WRITE is serialized inside run_user by ctx.write_lock — the leak-safe ordering is
    # untouched. `map_in_context` preserves order, so report.users and to_promote read exactly as they would
    # sequentially; concurrency=1 (the default) skips the pool entirely and stays fully sequential.
    if ctx.concurrency > 1 and len(users) > 1:
        with ThreadPoolExecutor(max_workers=ctx.concurrency) as pool:
            results = map_in_context(pool, process, users)
    else:
        results = [process(user) for user in users]
    for user, user_report, delivered in results:
        report.users.append(user_report)
        if delivered:
            to_promote.append(user)

    # Shared "popular on this server" rows: built once from aggregate history, delivered UNPROMOTED
    # like the per-person rows so promotion still happens only after the filters are merged.
    shared_to_promote: list[tuple[RowSpec, UserProfile | None]] = []
    # A cancelled run stops here too — no new shared rows once the user asked to stop. Nor does a
    # run scoped to particular people: their overlap is not "popular on this server", and publishing
    # it to everyone would let a hand-picked subset shape a public row. Shared rows rebuild on the
    # next full run, exactly like a row that's out of scope for a per-row scheduled run.
    build_shared = bool(users) and not ctx.cancelled() and not ctx.config.users_scoped
    shared_specs = [s for s in ctx.config.shared_rows() if ctx.config.should_build(s)] if build_shared else []
    # Out of season (discussion #124): nothing is built, but the collection is promoted with its `off`
    # placement so the row that was on screen in season comes off every surface. Whatever this run's
    # scope: it only clears that one collection's flags (shelf order is `order_phase`'s, which never
    # reads this list), so unlike a per-person candidate it re-places nothing else, and it backs up the
    # midnight pass on the nights after that pass stops looking.
    if users and not ctx.cancelled():
        shared_to_promote.extend((spec, None) for spec in ctx.config.shared_rows() if spec.dormant)
    # A new shared row is a first row too: it is hidden from every account outside its audience (and, with
    # `hide_shared_from_disabled`, from disabled accounts) only once a merge writes its exclude, and every early
    # merge above ran before it existed. Matched by label, not by key: the PMS read files a shared row under
    # `_shared_<slug>`, delivery under `shared_<slug>`.
    labels_on_server = {label.lower() for label in stored_labels.values()}
    for spec in shared_specs:
        if spec.dormant:
            continue
        is_new = not spec.label or spec.label.lower() not in labels_on_server
        _shared_report, agg = shared_rows.run_shared(
            ctx,
            spec,
            users,
            seed_index,
            stored_labels,
            report,
            order_work,
            on_first_row=first_row_hider(f"{SHARED_SLUG_PREFIX}_{spec.slug}") if is_new else None,
        )
        if agg is not None:
            shared_to_promote.append((spec, agg))
        elif spec.season is not None:
            # Nothing built for this season anywhere, so each library may still hold LAST season's collection,
            # promoted. Promotion is where that is hidden (`promote_shared_row`), as for a dormant row.
            shared_to_promote.append((spec, None))
    return to_promote, shared_to_promote


def _marked_or_none(ctx: EngineContext) -> tuple[set[int], set[int]] | None:
    """(accounts, ratingKeys) with a marker-carrying collection (cached with the run's listing), or None when it
    cannot be read. None never licenses a credit."""
    try:
        return ctx.plex.marked_account_ids(), set(ctx.plex.marked_collections())
    except Exception as e:
        logger.warning("could not read the title markers ({})", type(e).__name__)
        return None


def _exclude_first_rows(
    ctx: EngineContext,
    users: list[UserProfile],
    stored_labels: dict[str, str],
    report: RunReport,
    *,
    who: str,
    start_rows: dict[str, OwnedRow],
    start_marked: tuple[set[int], set[int]] | None,
) -> bool:
    """Merge the excludes for `who`'s just-created first row — a person's, or a new shared row's — into every
    account that must not see it. Returns False when plex.tv could not be read or written, so the caller stops
    trying early merges for the rest of the run.

    Additive only: `collections_known=False` and no departure evidence, so `sync_user_restrictions`
    removes nothing but a person's own label from their own filter. Best-effort — anything that fails
    here is written by `_privacy_sync_phase` at the end of the run, which still gates promotion.

    With group labels on, `start_rows` is the start-of-run enumeration, `start_marked` the title markers read at the
    same moment (never the live listing, which already holds the new row), and the new row is credited with its owner's
    group labels, which it is guaranteed to carry: delivery deletes a row whose group labels do not persist. An account
    whose filter already enforces one of them needs no write; a row whose owner has no code is credited nothing and
    gets its person label everywhere.
    """
    started = time.monotonic()
    try:
        roster = {remote.id: remote for remote in ctx.plextv.list_users()}
    except Exception as e:
        logger.warning("{}: could not read the plex.tv user list to hide a first row early ({})", who, type(e).__name__)
        return False
    own_slugs = {**ctx.known_slugs, **{u.plex_account_id: u.slug for u in users}}
    shared_labels = shared_label_audiences(ctx.config)
    written_accounts = 0
    row_groups = None if start_marked is None else group_labels.believed_row_groups(start_rows, *start_marked)
    if row_groups is not None:
        # The code the row was labelled with: delivery reads the profile, never the map a failed claim left ahead.
        owner_code = next((u.group_code for u in users if u.slug == who), None)
        if owner_code is not None and who in stored_labels:
            row_groups.setdefault(stored_labels[who].lower(), []).append(frozenset(row_group_labels(owner_code)))
    for user in _server_audience(users, roster, own_slugs):
        if user.plex_account_id in ctx.unmanaged_account_ids:
            continue
        own_slug = own_slugs.get(user.plex_account_id)
        group_code, credited = credited_for_account(
            row_groups,
            group_code=ctx.group_codes.get(user.plex_account_id),
            verified_code=ctx.group_verified.get(user.plex_account_id),
        )
        try:
            written = sync_user_restrictions(
                ctx.plextv,
                user,
                roster.get(user.plex_account_id),
                stored_labels,
                ctx.snapshots,
                own_label=stored_labels.get(own_slug) if own_slug else None,
                own_row_label=f"{LABEL_PREFIX}_{own_slug}" if own_slug else None,
                label_prefix=LABEL_PREFIX,
                shared_labels=shared_labels,
                hide_all_shared=(
                    ctx.config.hide_shared_from_disabled and user.plex_account_id in ctx.disabled_account_ids
                ),
                refused={},
                group_code=group_code,
                row_groups=credited,
                dry_run=ctx.config.dry_run,
            )
        except FilterWriteRefused:
            continue  # this one account's Plex settings refuse label filters; the end pass measures it
        except Exception as e:
            if isinstance(e, FilterWriteUnconfirmed):
                filter_flush.record_unconfirmed_write(ctx, report, user, e.diff)
            # Every failing write retries with backoff under the write lock, and every other delivery waits
            # on it. Stop here rather than repeat that for each account and each new person.
            logger.warning(
                "{}: stopped hiding a first row early at {} ({}) — the privacy sync at the end of the run will",
                who,
                user.username,
                type(e).__name__,
            )
            return False
        if written:
            written_accounts += 1
            filter_flush.record_filter_write(ctx, report, user, written)
            _record_restored_restriction(ctx, user, written, report)
    # Flushed here, per new person, and not once at the end of delivery: until the PMS applies the exclude the new
    # row shows in every other account's Collections tab, and a later write within the gap would be dropped. With
    # group labels a verified account already enforces the row's group excludes, nothing is written and this returns
    # at once.
    if not filter_flush.flush_filters(ctx, report):
        logger.warning("{}: could not flush the early merge — the privacy sync at the end of the run will", who)
        return False
    # Its own line: this runs inside the row's delivery, so its time is also in that row's timing — which would
    # otherwise read as Plex being slow.
    logger.info(
        "{}: excluded early — {} share filter(s) written in {:.1f}s",
        who,
        written_accounts,
        time.monotonic() - started,
    )
    return True


def _record_unhideable(
    ctx: EngineContext,
    user: UserProfile,
    remote: PlexTvUser | None,
    owned: dict[str, OwnedRow],
    collections_known: bool,
    report: RunReport,
) -> None:
    """Check what an account we could not write a hide-list for can actually SEE, and record it.

    Only for accounts Plex genuinely refuses (a managed account with a parental profile) — every other
    empty write is either a no-op or already handled as a blocker upstream.

    Deliberately NOT a promotion blocker. Nothing we can do would hide these rows, so stopping the run
    would punish every other user on the server for one account's Plex settings, permanently. The
    honest response is to tell the owner, who can set that account's Restriction Profile to None (the
    path Plex's own documentation gives) or disable it in Shortlist.

    Never raises: this is a diagnostic on top of a sync that already succeeded, and a failed read here
    must not fail the run. An account it cannot look through is recorded in `report.privacy_unchecked`,
    because the run page reads an account it is not told about as hiding every row.

    `owned` is this phase's own FRESH PMS enumeration, not `ctx.delivered_keys`. The ledger is loaded
    when the context is built, so on a first run it holds nothing and every account would measure as
    clean — silence indistinguishable from the bug.
    """
    if remote is None or not remote.restriction_profile:
        return
    if ctx.pms_for_user is None:
        # No way to read the server as one account (the server always wires one; a bare engine may not).
        report.privacy_unchecked.append(user.username)
        return
    if not collections_known or not owned:
        # We could not establish which rows exist, so "sees none of ours" would be an artefact of the
        # failed read, not a finding — and it would be PERSISTED, clearing last night's real one from
        # the badge and the alert. The docstring of `unhidden_rows_visible_to` refuses exactly this
        # (plex-safety rule 4); honouring it means not calling it at all here.
        logger.warning(
            "{}: could not check what this '{}' account can see — the collections read did not "
            "produce a usable picture, so this run reports nothing rather than a false all-clear",
            user.username,
            remote.restriction_profile,
        )
        report.privacy_unchecked.append(user.username)
        return
    try:
        as_them = ctx.pms_for_user(user)
        if as_them is None:
            # No token could be minted for this account, so we cannot look AS them. Said out loud
            # for the same reason as the failed-collections-read above: silence here is read
            # downstream as "sees none of ours". Not a rare cell — `home_user_server_token` refuses a
            # PIN-protected Home user, which is the archetype of a parental-profile account.
            logger.warning(
                "{}: could not check what this '{}' account can see — no token could be obtained for "
                "it, so this run reports nothing rather than a false all-clear",
                user.username,
                remote.restriction_profile,
            )
            report.privacy_unchecked.append(user.username)
            return
        exposed = unhidden_rows_visible_to(as_them, owned, user.slug)
    except Exception as e:
        logger.warning("{}: could not check what this account can see ({})", user.username, type(e).__name__)
        report.privacy_unchecked.append(user.username)
        return
    if not exposed:
        logger.debug("{}: '{}' account, and it sees none of our rows", user.username, remote.restriction_profile)
        return
    report.unhideable_rows[user.plex_account_id] = {"username": user.username, "found": exposed}
    logger.warning(
        "{}: Plex refuses a hide-list for this '{}' account AND it can see {} row(s) that are not "
        "its own — set its Restriction Profile to None (disabling the account in Shortlist does NOT "
        "help: that removes THEIR row, not their view of everyone else's)",
        user.username,
        remote.restriction_profile,
        len(exposed),
    )


def _leave_sharing_alone(ctx: EngineContext, user: UserProfile, remote: PlexTvUser | None, report: RunReport) -> None:
    """Strip Shortlist's excludes from an account the owner asked us not to manage, and audit it.

    Never raises and never blocks promotion. Everything this does REMOVES an exclusion of ours from
    one named account's filter, so a failure leaves that account more private than the owner asked
    for — the safe direction, and the next run retries it. Letting it escape would do the opposite:
    one 503 on an account nobody wants managed would stop every other user's row being promoted.
    """
    try:
        written = clear_our_excludes(ctx.plextv, user, remote, label_prefix=LABEL_PREFIX, dry_run=ctx.config.dry_run)
    except FilterWriteRefused as e:
        # PERMANENT. plex.tv refuses label filters outright while a parental profile is set, so "we
        # will try again tonight" is a lie — the account keeps our excludes until somebody clears the
        # profile in Plex. Recorded rather than only logged, because the owner has flipped a switch
        # whose UI promises the excludes come out, and nothing else would tell them it didn't.
        report.left_alone_failures[user.plex_account_id] = (
            f"{user.username}: plex.tv refused the write ({redact(str(e))})"
        )
        logger.warning(
            "{}: plex.tv will not accept a filter write for this account, so Shortlist's excludes "
            "STAY on it — clear its Plex restriction profile if you want them gone",
            user.username,
        )
        return
    except Exception as e:
        if isinstance(e, FilterWriteUnconfirmed):
            filter_flush.record_unconfirmed_write(ctx, report, user, e.diff)
        report.left_alone_failures[user.plex_account_id] = f"{user.username}: {describe_error(e)}"
        logger.warning(
            "{}: could not remove Shortlist's excludes from this left-alone account ({}) — retried next run",
            user.username,
            type(e).__name__,
        )
        return
    if written:
        # Audited like any other share write (rule 10): this one widens what an account sees, which only
        # it and the group-label trim do.
        filter_flush.record_filter_write(ctx, report, user, written)
        _record_restored_restriction(ctx, user, written, report)


def _record_restored_restriction(
    ctx: EngineContext, user: UserProfile, written: dict[str, tuple[str, str]], report: RunReport
) -> None:
    """Note an account whose OWN Plex restriction this write switched back on (#116).

    Only for a real write: a dry run computes the same diff and changes nothing on Plex, so recording it
    would have the notice claim a repair that never happened, every night in safe mode.
    """
    if ctx.config.dry_run:
        return
    if any(
        voids_owner_restriction(before, LABEL_PREFIX) and not voids_owner_restriction(after, LABEL_PREFIX)
        for before, after in written.values()
    ):
        report.restrictions_restored[user.plex_account_id] = user.username


def _verify_filters_enforced(
    ctx: EngineContext,
    audience: list[UserProfile],
    roster: Mapping[int, PlexTvUser],
    owned: dict[str, OwnedRow],
    collections_known: bool,
    report: RunReport,
) -> None:
    """Look through a real account's eyes and check our exclusions are actually being APPLIED.

    The gap this closes. The read-back above proves plex.tv STORED the filter string; nothing proved
    Plex acts on it. Those are different failures, and only the second one reaches the people using
    the server: a filter that is present and ignored looks perfect from every screen Shortlist has.
    Reported on discussion #88 — six Plex Home accounts, no restriction profile on any of them, each
    seeing all six per-person rows — which is precisely the shape no existing check could see. Every
    other look-through-their-eyes check (`_record_unhideable`) is gated on the account having a
    restriction profile, so the accounts we successfully write filters for had no verification at all.

    A CANARY, not an audit, and the distinction is what makes it affordable. "Does Plex enforce our
    exclusions for this kind of account on this server" is a property of the server and the account
    type, not of each person — so one account per `user_type` is enough to catch a systemic failure,
    at a cost of at most `_ENFORCEMENT_SPOT_CHECK_ATTEMPTS` reads per type rather than one per account
    (plus, for an account with no share token of its own, the plex.tv switch-and-exchange that fetching one
    costs). A 48-account server already spends minutes in this phase; rule 6.

    NOT a gate, deliberately. The automatic Privacy Check that blocked writes was removed at the
    owner's request on 2026-07-16 and this does not reinstate it: it never blocks a write, never
    blocks promotion, and never raises. It measures and tells the owner, which is the same answer
    `_record_unhideable` already gives for the accounts Plex refuses.

    Never raises: a diagnostic that fails must not fail the run that produced it.
    """
    if ctx.token_for_user is None or ctx.config.dry_run:
        return
    if not collections_known or not owned:
        # Same refusal as `_record_unhideable`: with no reliable picture of which rows exist, "sees
        # none of ours" would be an artefact of the failed read rather than a finding.
        return
    seen_types: set[str] = set()
    # A spot-check needs ONE working account per type, so a failure moves to the next candidate.
    # Without a cap that retry is the whole roster: on a server where these reads are broken (PMS
    # down, tokens stale) a 46-user run pays 46 sequential hub reads to learn nothing. Give up after
    # a few and let the run get on with it. Giving up is per TYPE, and what the run may then claim is
    # settled at the bottom of this function — a type that never produced a reading must not be
    # reported as clean on the strength of a different type that did.
    attempts: dict[str, int] = {}
    # Types passed over only because this run just wrote them. Still owed a reading before the run may
    # claim that type is clean.
    skipped_types: set[str] = set()
    last_failure: dict[str, str] = {}  # why the latest attempt of a type gave no reading; never error text
    for user in audience:
        if user.user_type is UserType.OWNER or user.plex_account_id in ctx.unmanaged_account_ids:
            continue
        remote = roster.get(user.plex_account_id)
        if remote is None or remote.restriction_profile:
            continue  # profiled accounts are `_record_unhideable`'s job, and have a different remedy
        kind = str(user.user_type)
        applied_at = filter_flush.write_applied_at(report, user.plex_account_id, _FILTER_APPLY_S)
        if applied_at is not None and ctx.clock() < applied_at:
            # Written seconds ago, and Plex takes ~25s to apply a change (measured, #116): its Home would
            # still show the OLD filter. The first run after the #116 fix writes exactly the accounts that
            # were leaking, so sampling them raised "Plex is ignoring the filter" on the repair itself.
            skipped_types.add(kind)
            continue
        if kind in seen_types:
            continue
        # Only an account that HAS our exclusions can demonstrate they are being ignored. One with
        # none is either brand new or nothing has been written for it yet, and it would report an
        # exposure that no filter ever claimed to prevent.
        if attempts.get(kind, 0) >= _ENFORCEMENT_SPOT_CHECK_ATTEMPTS:
            continue
        try:
            carries_ours = any(
                shortlist_labels_in(remote.filters.get(f, ""), LABEL_PREFIX) for f in RESTRICTED_FILTER_FIELDS
            )
        except FilterParseError as e:
            # Unreadable is an attempt with no reading: this account's type is not claimed as clean.
            attempts[kind] = attempts.get(kind, 0) + 1
            last_failure[kind] = type(e).__name__
            continue
        if not carries_ours:
            continue
        attempts[kind] = attempts.get(kind, 0) + 1
        try:
            token = ctx.token_for_user(user)
            if token is None:
                last_failure[kind] = "no token"
                continue  # try the next account of this type
            exposed = unhidden_rows_on_home(ctx.plex.user_hubs(token), owned, user.slug)
        except Exception as e:
            last_failure[kind] = type(e).__name__
            logger.debug(
                "{}: could not spot-check whether the filter is enforced ({})", user.username, last_failure[kind]
            )
            continue
        seen_types.add(kind)  # only a check that actually RAN counts as covering this type
        if exposed:
            report.filters_not_enforced[user.plex_account_id] = {"username": user.username, "found": exposed}
            logger.error(
                "{}: this account's share filter carries Shortlist's exclusions and Plex is showing "
                "it {} row(s) belonging to other people anyway — the exclusions are stored but not "
                "being applied ({} account)",
                user.username,
                len(exposed),
                kind,
            )
        else:
            logger.debug("{}: filter enforcement confirmed for {} accounts", user.username, kind)

    for kind in sorted(attempts.keys() - seen_types):
        logger.warning(
            "could not check whether Plex enforces share filters for {} accounts: {} account(s) tried, "
            "none could be read (last: {})",
            kind,
            attempts[kind],
            last_failure[kind],
        )

    # What this run is entitled to CLAIM, which is not the same as what it looked at. A finding always
    # publishes. An empty result may only publish as "all clear" when every account type that spent
    # attempts actually produced a reading — otherwise one type's success speaks for a type whose
    # whole budget went on failures, the run persists `filters_not_enforced: {}`, and the "Plex is
    # ignoring the privacy filter" card CLEARS while the leak is live. `attempts` is per type and
    # this flag is one bool for the run, which is exactly how that slips past.
    fully_covered = bool(seen_types) and (set(attempts) | skipped_types) <= seen_types
    report.filters_enforcement_measured = bool(report.filters_not_enforced) or fully_covered


def _privacy_sync_phase(
    ctx: EngineContext, users: list[UserProfile], stored_labels: dict[str, str], report: RunReport
) -> bool | None:
    """Merge Shortlist's excludes into every share filter. Returns whether promotion may proceed, or
    None when the plex.tv roster could not be read (the run must abort — nothing promoted)."""
    # The PMS is the source of truth for which rows exist, so ask it again before writing any
    # share filter. Whatever happened above — a delivery that failed half-way, a crash, a row left
    # by an older version — every row that EXISTS must be excluded on every other user's share.
    # A row missing from this map is a row nobody's filter hides.
    #
    # Delivery keeps the collections cache warm (append-on-create) for speed, so force a FRESH PMS
    # read here: this privacy-critical enumeration must not depend on the in-process cache being a
    # complete mirror of the server — it reads the server itself, unconditionally.
    sync_failed = False
    # Whether `stored_labels` is a COMPLETE picture of what is on the server. Only a successful fresh
    # enumeration earns it, and only then may a dead shared-row exclude be pruned — "I could not read
    # the collections" and "that collection is gone" are indistinguishable, and one of those readings
    # un-hides a live row.
    collections_known = False
    # Bound BEFORE the try: the enumeration below can raise, and `owned` is read again further down by
    # the unhideable-rows check. Left unbound, that failure path raises NameError inside the privacy
    # phase — turning a handled "could not read the collections" into an unhandled crash.
    owned: dict[str, OwnedRow] = {}
    # Read in a DRY RUN too. The enumeration is read-only, and skipping it made `--dry-run` report the
    # merges while silently omitting the exclude REMOVALS a live run would make — a preview that is
    # missing the only destructive half is worse than no preview (rule 8).
    # The SECOND source `dead_private` needs before it removes another account's private-row exclude:
    # which accounts still have a collection here according to the TITLE MARKER, which is not read
    # through `collection.labels` and so cannot fail the same way (rule 4). None until proven —
    # not knowing must never license a removal. Mapped to slugs once `own_slugs` exists, below.
    marked_accounts: set[int] | None = None
    marked_keys: set[int] = set()
    try:
        ctx.plex.invalidate_collections_cache()
        owned = ctx.plex.owned_collections()
        stored_labels.update({slug: row.label for slug, row in owned.items()})
        collections_known = True
        # Same cached listing the enumeration above walked, so this costs no extra PMS reads.
        marked_accounts = ctx.plex.marked_account_ids()
        marked_keys = set(ctx.plex.marked_collections())
        if not owned:
            # A successful read that returned NOTHING. Correct to carry on — nothing is promoted that
            # shouldn't be, and the prune declines to act on it (privacy.py) — but silent otherwise,
            # and it defers every legitimate un-hide by a cycle. "I added Sarah to the Popular row and
            # she still can't see it" has to be answerable from the log.
            logger.warning(
                "the PMS reported NO shortlist collections — share-filter excludes will be merged but "
                "none removed this pass, since an empty read cannot prove a row is gone"
            )
    except Exception as e:
        # We can no longer enumerate what exists, so we cannot promise the filters cover it.
        # Sync with what we know, but promote nothing: an unpromoted row is not on anyone's
        # Home screen, and the next run will put this right.
        sync_failed = True
        report.error = f"could not re-read collections before the privacy sync: {describe_error(e)}"
        logger.exception("could not re-read collections before the privacy sync — nothing will be promoted")

    # Sync EVERY account that shares this server — not the users we happened to process.
    #
    # A row is visible to anyone whose share filter doesn't exclude it. Plex does not care that we
    # consider its owner "not enabled in Shortlist" or "not in tonight's run". Syncing only the
    # processed users is how, on a live server, 45 of 48 accounts ended up able to see three other
    # people's private rows: only the three Shortlist managed had excludes written at all. It is also
    # why a single-user run (building just one person's row) would mint a row that nobody's filter
    # hides — the other accounts would never have an exclude written for it.
    #
    # We ask plex.tv who can see the server rather than trusting our own user table, because the
    # audience is Plex's fact, not ours.
    try:
        roster = {remote.id: remote for remote in ctx.plextv.list_users()}
    except Exception as e:
        # The sweep above has already DELETED rows. Returning (rather than letting this escape) is
        # what keeps those deletions in the audit trail (rule 10).
        report.error = f"could not read the plex.tv user list: {describe_error(e)}"
        report.finished_at = datetime.now(UTC)
        # Any restriction the early merge reported as working again is unconfirmed without this read.
        report.restrictions_restored.clear()
        logger.exception("could not read the plex.tv user list — no filters written, nothing promoted")
        return None

    # This fresh read is the read-back for `_exclude_first_rows`, which has none of its own: a restriction
    # it reported as working again that plex.tv did not keep is withdrawn here (and re-written below).
    for account_id in list(report.restrictions_restored):
        remote = roster.get(account_id)
        try:
            confirmed = remote is not None and not any(
                voids_owner_restriction(remote.filters.get(f, ""), LABEL_PREFIX) for f in RESTRICTED_FILTER_FIELDS
            )
        except FilterParseError:
            confirmed = False  # a filter nothing can read proves no restriction is back
        if not confirmed:
            report.restrictions_restored.pop(account_id)

    # Whose row is whose, by ACCOUNT ID. Never by name: people rename themselves, and two display
    # names can slugify to the same string — either would quietly hand one account another's row.
    # The profiles the adapter handed us are authoritative (their slug is the one in Shortlist's own
    # records); `known_slugs` covers everyone else Shortlist knows but isn't processing tonight. An
    # account in neither owns no row, and is therefore excluded from every one of them.
    own_slugs = {**ctx.known_slugs, **{u.plex_account_id: u.slug for u in users}}
    # Marker evidence, keyed the way the prune compares: slug, not account id. Stays None when the
    # enumeration failed, which is what stops `dead_private` acting on an unknown.
    marker_present_slugs = (
        None if marked_accounts is None else {slug for account, slug in own_slugs.items() if account in marked_accounts}
    )

    audience = _server_audience(users, roster, own_slugs)
    # None (legacy: one exclude per person) when group labels are off or the enumeration failed.
    # Nor when a row of ours reads as unlabelled: that read is not believed (`labels_unreadable`).
    row_groups = (
        group_labels.believed_row_groups(owned, marked_accounts, marked_keys)
        if ctx.config.group_labels
        and collections_known
        and marked_accounts is not None
        # After an uninstall there is nothing to hide until a person's row exists again.
        and (not ctx.config.uninstalled or group_labels.has_private_row(owned, marked_accounts))
        else None
    )
    # Every CONFIGURED shared row: label -> its audience (None = public, seen by all). This is the
    # authoritative "what is a shared row", so the exclusion classifies by config, never by the
    # label string — a private row is never mistaken for a shared one, and a stale shared collection
    # not in the config is excluded (hidden) rather than treated as public.
    shared_labels = shared_label_audiences(ctx.config)
    reports = {r.slug: r for r in report.users}
    # account_id -> {field: expected} for every write this run, verified in ONE roster read after the
    # loop (below) instead of a full GET /api/users per write (which was O(A²) on a change night).
    to_verify: dict[int, dict[str, str]] = {}
    # Reaching this loop IS the measurement: every profiled account in the audience gets checked
    # inside it. Recorded before the loop rather than after, so a crash part-way still counts as
    # having looked — what must never be recorded as a measurement is a run that died BEFORE here
    # (in the sweep or delivery), because its empty findings would otherwise clear a live alert.
    report.unhideable_measured = True
    # One plex.tv write per account, throttled and backing off on a 429 (rule 6) — minutes on a
    # 40-account server. Counted out loud so the feed shows it moving rather than sitting on
    # "filters" for the duration.
    try:
        for position, user in enumerate(audience, start=1):
            emit(ctx, "Shortlist", "filters", {"done": position, "total": len(audience)})
            user_report = reports.get(user.slug)
            if user.plex_account_id in ctx.unmanaged_account_ids:
                # The owner told Shortlist to leave this account's Plex sharing alone. It gets no excludes
                # and keeps none of ours, so it can see other people's rows — which is the whole point of
                # the setting, and is why this is NOT `_record_unhideable`'s business: that badge means
                # "Plex refuses to hide these", and reporting a chosen state as a fault would train the
                # owner to ignore the one that is a fault.
                _leave_sharing_alone(ctx, user, roster.get(user.plex_account_id), report)
                filter_flush.clear_group_verification(ctx, report, user.plex_account_id)
                report.privacy_left_alone.append(user.username)
                continue
            group_code, credited = credited_for_account(
                row_groups,
                group_code=ctx.group_codes.get(user.plex_account_id),
                verified_code=ctx.group_verified.get(user.plex_account_id),
            )
            try:
                own_slug = own_slugs.get(user.plex_account_id)
                refused: dict[str, str] = {}
                written = sync_user_restrictions(
                    ctx.plextv,
                    user,
                    roster.get(user.plex_account_id),  # .get: a user Shortlist knows may be off the share
                    stored_labels,
                    ctx.snapshots,
                    own_label=stored_labels.get(own_slug) if own_slug else None,
                    own_row_label=f"{LABEL_PREFIX}_{own_slug}" if own_slug else None,
                    label_prefix=LABEL_PREFIX,
                    shared_labels=shared_labels,
                    collections_known=collections_known,
                    departed_slugs=ctx.departed_slugs,
                    marker_present_slugs=marker_present_slugs,
                    # A disabled (opted-out) Shortlist account gets even public shared rows hidden, so
                    # disabling someone removes them from Shortlist entirely. Non-Shortlist accounts that
                    # merely share the server aren't in disabled_account_ids, so they still see public rows.
                    hide_all_shared=(
                        ctx.config.hide_shared_from_disabled and user.plex_account_id in ctx.disabled_account_ids
                    ),
                    refused=refused,
                    group_code=group_code,
                    row_groups=credited,
                    dry_run=ctx.config.dry_run,
                )
                if refused:
                    # A field Plex itself cannot read (a literal `&` in one of the owner's labels). Reported, NOT
                    # a blocker (owner decision 2026-09-13): the other field was still written if it could be,
                    # and blocking would take everyone else's rows off Home every night for one label name.
                    reason = "; ".join(
                        f"{'Movies' if field == 'filterMovies' else 'TV'}: {refused[field]}"
                        for field in sorted(refused)
                    )
                    report.unreadable_filters[user.plex_account_id] = {"username": user.username, "found": reason}
                    logger.error("{}: {}", user.username, reason)
                if written:
                    # Every share we touch, audited by account id — most of these accounts have no
                    # UserRunReport to record it on (rule 10).
                    filter_flush.record_filter_write(ctx, report, user, written)
                    _record_restored_restriction(ctx, user, written, report)
                    if not ctx.config.dry_run:
                        # {field: expected merged value} — read back once, after every write, below.
                        to_verify[user.plex_account_id] = {field: after for field, (_before, after) in written.items()}
                if user_report is not None:
                    # Written now or earlier in the run, for a person who just got their first row.
                    user_report.privacy_synced = user.plex_account_id in report.filter_writes
                if not written:
                    # Nothing was written for this account. For a profiled managed account that is
                    # expected (Plex refuses label filters) — but "expected" was doing too much work: the
                    # code assumed such an account sees nothing, so there was nothing to hide. Measured on
                    # a real server, an `older_kid` account saw three collections. So find out.
                    _record_unhideable(ctx, user, roster.get(user.plex_account_id), owned, collections_known, report)
            except FilterWriteRefused as e:
                # plex.tv permanently refused the write (422). Safe to skip ONLY for an account with a
                # parental PROFILE: Plex declines label restrictions while one is set.
                #
                # "Such an account sees zero collections anyway, so there is nothing an exclude would have
                # hidden" is NOT the justification, and `privacy.py` says so with a measurement: true of
                # `little_kid`, not of `older_kid`, one of which listed three collections on a real
                # server (2026-08-11, #76). What makes the skip acceptable is narrower: nothing we can write
                # would hide these rows, so blocking the run would punish everyone else permanently for one
                # account's Plex settings. So skip, but MEASURE — `_record_unhideable` below reports what
                # the account can really see, which is the only honest version of "expected".
                #
                # Keyed on the profile, NOT on `restricted` — plex.tv reports that for every Plex Home
                # account, profile or not. Since privacy.py now attempts the write for profile-less managed
                # accounts, they reach this handler for the first time; treating their 422 as a known-safe
                # skip would let the run promote every private row while that account holds no excludes at
                # all. That is #20's leak, re-opened, with the check that should catch it turned off.
                # `not profile_known` is the "we could not find out" case, kept separate from "no
                # profile". Both look like an empty string otherwise — so a permanent `/api/home/users`
                # outage would make every profiled account an unknown failure and block promotion for the
                # entire server, nightly, until someone disabled those users by hand (#14's shape again).
                # When the profile is unknown, fall back to the pre-#20 behaviour and trust `restricted`.
                #
                # Asked PER ACCOUNT: a 200 carrying an empty or partial roster is not knowledge about
                # somebody it never mentioned, and treating it as such re-created the very server-wide
                # block this guard exists to prevent.
                remote_user = roster.get(user.plex_account_id)
                profiles_known = ctx.plextv.home_profile_known(user.plex_account_id)
                if remote_user and (remote_user.restriction_profile or (not profiles_known and remote_user.restricted)):
                    logger.warning(
                        "{}: plex.tv refused the filter write for a '{}' account — expected, skipping",
                        user.username,
                        remote_user.restriction_profile or "restricted, profile unknown",
                    )
                    # Measured here too, not just on the `not written` path above. The reachable cell is
                    # `restricted=0` with a profile set — the endpoint-disagreement case privacy.py
                    # deliberately allows through — which lands here instead, and was the one skip in the
                    # phase that reported nothing at all. (A profile-unknown account early-returns inside
                    # `_record_unhideable`, so this costs nothing for the other arm — which is why that arm
                    # is recorded here instead: no exclude written and nobody looked.)
                    _record_unhideable(ctx, user, remote_user, owned, collections_known, report)
                    if not remote_user.restriction_profile:
                        report.privacy_unchecked.append(user.username)
                else:
                    sync_failed = True
                    report.promotion_blockers.append(
                        f"{user.username} (plex account {user.plex_account_id}): {redact(str(e))}"
                    )
                    report.privacy_write_failed.append(user.username)
                    logger.error(
                        "{}: plex.tv 422 on an account with NO parental profile — blocking promotion, "
                        "because nothing else would stop their rows going public",
                        user.username,
                    )
            except Exception as e:
                # One user's filter not being written means the rows are not private. Nothing gets
                # promoted this run — including for users whose own sync succeeded.
                sync_failed = True
                if isinstance(e, FilterWriteUnconfirmed):
                    filter_flush.record_unconfirmed_write(ctx, report, user, e.diff)
                message = f"privacy sync for {user.username}: {describe_error(e)}"
                # Named, not just counted: this is the reason nothing gets promoted, so it has to reach
                # the operator's screen rather than only the container log.
                report.promotion_blockers.append(
                    f"{user.username} (plex account {user.plex_account_id}): {redact(str(e))}"
                )
                report.privacy_write_failed.append(user.username)
                if user_report is not None:
                    user_report.status = "error"
                    _add_error(user_report, message)
                else:
                    _add_error(report, message)
                logger.exception("{}: privacy sync failed", user.username)

        # Verify every filter write persisted — ONCE, with a single fresh roster read, strictly before any
        # promotion (the caller promotes only when this returns True). A missing shortlist exclude means a
        # row would be visible to someone it shouldn't, so it fails the whole sync (blocks promotion) exactly
        # as the old per-user read-back-and-raise did — just without a full roster fetch per account.
        # Run even when something already failed: it is read-only, and it is what confirms (or withdraws) every
        # restriction this pass reports as working again (#116) — a pass another account blocked still wrote.
        if to_verify:
            try:
                fresh = {r.id: r for r in ctx.plextv.list_users()}
            except Exception as e:
                sync_failed = True
                # Nothing written this pass is confirmed, so no restriction may be reported as working again.
                for account_id in to_verify:
                    report.restrictions_restored.pop(account_id, None)
                _add_error(report, f"could not verify filters: {type(e).__name__}")
                logger.exception("could not read the plex.tv roster to verify filter writes — nothing promoted")
            else:
                for account_id, expected_fields in to_verify.items():
                    remote2 = fresh.get(account_id)
                    for fieldname, expected in expected_fields.items():
                        got = remote2.filters[fieldname] if remote2 is not None else ""
                        # ENFORCED, not merely present (#116): plex.tv hands back whatever it stored, and an
                        # exclude behind a `|` is stored perfectly and applied never. A filter we cannot parse
                        # proves nothing either, so it counts as every exclude missing.
                        wanted_here = shortlist_labels_in(expected, LABEL_PREFIX)
                        try:
                            missing = unenforced_excludes(got, wanted_here)
                        except FilterParseError:
                            missing = wanted_here
                        if missing:
                            sync_failed = True
                            # plex.tv accepted the write and did not keep it: the owner's restriction is NOT back.
                            report.restrictions_restored.pop(account_id, None)
                            msg = f"read-back missing excludes {missing} on {fieldname} for account {account_id}"
                            stamp = reports.get(own_slugs.get(account_id, ""))
                            if stamp is not None:
                                stamp.status = "error"
                                _add_error(stamp, msg)
                            else:
                                _add_error(report, msg)
                            logger.error("privacy verify: {}", msg)
    finally:
        # Plex applies a filter write only when plex.tv pushes it a notice, and a write soon after the previous one gets
        # none. One flush per pass makes the PMS apply every write above, the last accounts' included. It also runs
        # when something above raised: whatever was written before that must still be applied.
        if not filter_flush.flush_filters(ctx, report):
            sync_failed = True
            report.promotion_blockers.append("share-filter writes could not be flushed to the server")

    # Stored is not the same as enforced. Runs after the read-back and OUTSIDE its `sync_failed`
    # guard, because a run that could not write one account's filter is exactly a run whose other
    # accounts are worth spot-checking. Reports only — it cannot change `sync_failed` (see the
    # function's own docstring on why this is not the removed write gate).
    _verify_filters_enforced(ctx, audience, roster, owned, collections_known, report)

    return not sync_failed


def live_delivered_keys(ctx: EngineContext, report: RunReport) -> dict[tuple[str, str, str], int]:
    """The delivery ledger with THIS run's own deliveries laid over the top.

    ``(user_slug, row_slug, library_key) -> ratingKey``. ``ctx.delivered_keys`` is a SNAPSHOT taken
    when the context was built — before this run delivered anything — so a row created tonight (a
    first delivery, or a repair that recreates one: wrong type, or refusing every add) has a ratingKey
    the snapshot cannot know. The overlay replays the adapter's ledger write in ITS order: forget what
    the run removed, then record what it delivered. Recording alone is not the same write — Plex
    ratingKeys are rowids and get reused, so an id freed by an in-run removal can be handed to a
    collection created later in the same run, and keeping the dead entry claims one collection for two
    rows.

    Shared rows come through here too: their report is filed under `shared_<row slug>`, the same
    string the ledger's `user_slug` holds for them, so the overlay replaces rather than duplicates.

    A dry run carries ``rating_key: 0`` and contributes nothing, which is right — it created no
    collection.
    """
    keys: dict[tuple[str, str, str], int] = dict(ctx.delivered_keys)
    for user in report.users:
        for entry in user.removed_deliveries or []:
            keys.pop((user.slug, entry.get("row_slug") or "", str(entry.get("library_key") or "")), None)
    for user in report.users:
        for entry in user.breakdown or []:
            rating_key = int(entry.get("rating_key") or 0)
            row_slug, library_key = entry.get("row_slug") or "", str(entry.get("library_key") or "")
            if rating_key and row_slug and library_key:
                keys[(user.slug, row_slug, library_key)] = rating_key
    return keys


def built_seasons(ctx: EngineContext, report: RunReport | None = None) -> dict[tuple[str, str, str], str]:
    """``(user_slug, row_slug, library_key) -> the season that collection was last built for``.

    A seasonal row that finds nothing for its new season in a library delivers nothing there, so that library
    keeps last season's collection — its title and its films (#137 C-1). Promotion hides a collection whose
    answer here is not tonight's season (`_unless_built_for_another_season`).

    Three sources, later ones winning: the season part of the stored picks' recipe (`row_cadence.recipe_season`),
    the delivery ledger's record, and — given ``report`` — what THIS run delivered or removed, laid over the
    ledger in the order `live_delivered_keys` replays it. The recipe covers PER-PERSON collections delivered
    before the ledger recorded seasons (0096); a shared row stores no picks recipe, so its deliveries from
    before then have no record at all and are promoted as before. The ledger outlives pruned picks; the run's
    own deliveries are newer than both.

    A key absent from all three is a collection nothing describes. It is promoted exactly as before, so no
    row loses its place on the night the record starts being kept.

    Args:
        ctx: The engine context: ``previous_recipes`` and ``delivered_seasons``.
        report: The run in progress, or None outside a run (`rows.visibility`, `user.restore`).

    Returns:
        ``slug@anchor`` per collection, or "" for one built while its row followed no season.
    """
    built = {key: row_cadence.recipe_season(recipe) for key, recipe in ctx.previous_recipes.items()}
    built.update(ctx.delivered_seasons)
    for user in report.users if report is not None else []:
        for entry in user.removed_deliveries or []:
            built.pop((user.slug, entry.get("row_slug") or "", str(entry.get("library_key") or "")), None)
    for user in report.users if report is not None else []:
        for entry in user.breakdown or []:
            row_slug, library_key = entry.get("row_slug") or "", str(entry.get("library_key") or "")
            if int(entry.get("rating_key") or 0) and row_slug and library_key and "season" in entry:
                built[(user.slug, row_slug, library_key)] = entry["season"]
    return built


def _unless_built_for_another_season(spec: RowSpec | None, built: str | None, collection) -> RowSpec | None:
    """``spec``, or the same row out of season when this collection was built for another season or year.

    Judged by `RowSeason.holds`: the same season, recorded for a day no further from tonight's than the window
    is wide. A season whose date the owner moved by no more than that still holds this showing's films, so its
    collection stays shown.

    Out of season is DORMANT, which `_promote_one` hides whatever the placement says: last season's
    collection is treated exactly like a row between seasons until a run builds tonight's season into it.
    Hiding is the only write this leads to.

    Args:
        spec: The row the collection was matched to, or None.
        built: Its `built_seasons` record. None — nothing records what it holds — is never a mismatch, so
            such a collection is promoted as it always was.
        collection: For the log line.
    """
    if spec is None or spec.season is None or built is None or spec.season.holds(built):
        return spec
    logger.info(
        "{}: built for {}, not tonight's {} — kept hidden until a run builds {} into it",
        log_title(collection.title),
        built or "no season",
        spec.season.built_for,
        spec.season.name,
    )
    return replace(spec, season=None)


def identity_map(keys: dict[tuple[str, str, str], int]) -> dict[str, dict[int, str]]:
    """Ledger tuples -> ``{user_slug: {ratingKey: row_slug}}``, dropping anything ambiguous.

    A ratingKey claimed by TWO rows is left OUT rather than arbitrated to whichever entry the dict
    happened to hold last. `Delivery`'s primary key is (row, user, library), so a ratingKey is not
    unique across rows, and a stale entry surviving an out-of-band delete plus Plex's rowid reuse
    produces exactly this. A dropped key falls through to the title map, which is what
    ``user.restore`` does for the same reason.

    Keyed per user because the map is only ever consulted for collections already found under that
    user's own label, so two people cannot collide.
    """
    # ROWS, not entries: one row legitimately holds the same ratingKey in two ledger rows only if the
    # data is odd, but counting entries would ALSO drop a key a single row claims twice — narrowing the
    # map for no safety gain. The rule is "two rows disagree", so count distinct rows.
    claims: dict[tuple[str, int], set[str]] = {}
    for (user_slug, row_slug, _lib), rating_key in keys.items():
        if rating_key:
            claims.setdefault((user_slug, rating_key), set()).add(row_slug)
    out: dict[str, dict[int, str]] = {}
    for (user_slug, row_slug, _lib), rating_key in keys.items():
        if rating_key and len(claims[(user_slug, rating_key)]) == 1:
            out.setdefault(user_slug, {})[rating_key] = row_slug
    return out


def _promote_phase(
    ctx: EngineContext,
    to_promote: list[UserProfile],
    shared_to_promote: list[tuple[RowSpec, UserProfile | None]],
    filters_ok: bool,
    report: RunReport,
) -> set[int]:
    """Promote delivered rows onto shared Home — never before the excludes that hide them exist.

    Promotion runs across EVERY delivery library, not just one per type: promote() is the only call
    that GUARANTEES a collection is hidden from that library's normal browse view (modeUpdate) — the
    hide at creation is best-effort, and only for new rows — and a row can now be delivered into any
    library (library_keys). A row promoted in only the lowest-key library would sit unhidden — and
    browse-visible to everyone — in whatever other library it actually landed in.

    Returns the ratingKeys actually promoted, so the converge phase can tell "this row was set
    correctly tonight" from "nothing has touched this row in weeks" and only walk the remainder.
    A collection skipped by an exception mid-loop is correctly absent, so converge picks it up."""
    promoted: set[int] = set()
    ledger = identity_map(live_delivered_keys(ctx, report))
    # With this run's deliveries over the ledger: a row the run just built for a new season is promoted,
    # while the ledger it started from still names the last one.
    built_for = built_seasons(ctx, report)
    # When SOME row is hidden today, an unidentifiable collection might BE that row — and promotion's
    # no-spec fallback shows what it cannot identify, which would undo the midnight schedule for the
    # rest of the day. So the run stops guessing exactly when guessing could over-show, and keeps the
    # fallback on every server that schedules nothing (where guessing is what stops rows vanishing).
    hidden_today = any_row_hidden_today(ctx.config)
    for position, user in enumerate(to_promote, start=1):
        emit(ctx, "Shortlist", "promoting", {"done": position, "total": len(to_promote)})
        user_report = next((r for r in report.users if r.slug == user.slug), None)
        if ctx.config.dry_run:
            logger.info("[dry-run] {}: would promote row to shared Home", user.username)
            continue
        if not filters_ok:
            # Say WHICH account blocked it and why — "a privacy sync failed this run" on its own
            # explains nothing.
            why = "; ".join(report.promotion_blockers) or (report.error or "the share-filter sync did not complete")
            logger.warning(
                "{}: promotion skipped — the row stays hidden because Plex would not accept a share "
                "filter this run, so it cannot be proven private. Blocked by: {}",
                user.username,
                why,
            )
            continue
        try:
            # `into=promoted`, not `promoted |= ...`: a PMS failure part-way through this user must
            # still leave behind the ratingKeys already promoted, or converge would see them as
            # untouched and demote rows this run had just correctly set.
            # `placement_keys` as well as titles: a `{top_seed}` title cannot be re-rendered without
            # picks, so a row this run did not REBUILD (a scoped run, a row with no picks) stamps no
            # title and would fall to `_promote_one`'s no-spec branch — which SHOWS it. That is how a
            # 03:30 run put a row the midnight schedule had just hidden back onto Friends' Home.
            promote_user_rows(
                ctx,
                user,
                user_report.placement_titles if user_report else {},
                placement_keys=ledger.get(user.slug, {}),
                into=promoted,
                skip_unmatched=hidden_today,
                built_for=built_for,
            )
        except Exception as e:
            if user_report is not None:
                user_report.status = "error"
                _add_error(user_report, f"promote: {describe_error(e)}")
            logger.exception("{}: promote failed", user.username)

    # Promote the shared rows too — public, so everyone with library access sees them.
    for spec, _agg in shared_to_promote if not ctx.config.dry_run and filters_ok else []:
        shared_report = next((r for r in report.users if r.slug == f"{SHARED_SLUG_PREFIX}_{spec.slug}"), None)
        try:
            promote_shared_row(ctx, spec, into=promoted, built_for=built_for)
        except Exception as e:
            if shared_report is not None:
                shared_report.status = "error"
                _add_error(shared_report, f"promote: {describe_error(e)}")
            logger.exception("shared row '{}': promote failed", spec.slug)

    return promoted


def promote_shared_row(
    ctx: EngineContext, spec: RowSpec, *, into: set[int], built_for: Mapping[tuple[str, str, str], str]
) -> None:
    """Put a SHARED row's one public collection on the surfaces its placement asks for.

    ``built_for`` is `built_seasons`: a seasonal row's collection built for another season is kept hidden.

    Every library, not just the first: a shared row whose ``library_keys`` narrowed leaves its
    collection in the library it walked away from, which promotion would otherwise never revisit.

    Split out of ``_promote_phase`` so the scheduled-visibility tick converges shared rows through
    the identical code path a run uses — a second implementation of "where does this row go" is how
    the two drift apart.

    Writes into ``into`` as it goes rather than returning a set, for the same reason
    ``promote_user_rows`` takes one: a PMS failure part-way through must still leave behind the
    ratingKeys already promoted, or converge sees them as untouched and demotes rows this pass had just
    correctly set. A local set unioned on return would discard exactly those.
    """
    for section in ctx.plex.sections():
        for collection in ctx.plex.find_owned_collections(section, spec.label):
            if ctx.config.dry_run:
                # HERE, not in the callers (plex-safety rule 8). `PlexClient.promote` has no dry-run
                # branch of its own, and an outside-only guard is exactly what let a `SHORTLIST_DRY_RUN`
                # un-pause preview the hiding and perform the showing once `user.restore` became a
                # second caller of `promote_user_rows`. This function is written to be reused.
                logger.info("[dry-run] {}: would promote shared row '{}'", log_title(collection.title), spec.slug)
                continue
            built = built_for.get((f"{SHARED_SLUG_PREFIX}_{spec.slug}", spec.slug, str(section.key)))
            _promote_one(ctx, collection, _unless_built_for_another_season(spec, built, collection))
            into.add(int(collection.ratingKey))


def any_row_hidden_today(config: EngineConfig) -> bool:
    """Whether any per-person row is placed nowhere today — by its schedule, out of season, or switched off.

    Every promotion that cannot identify a collection needs this answer: while some row is hidden, an
    unidentifiable collection might BE that row, so it is left alone rather than shown.

    Args:
        config: The run's engine config, with today's day schedule already resolved into placements.

    Returns:
        True when at least one per-person row is `off` for its owner or for everyone else.
    """
    return any(
        spec.dormant or spec.placement == "off" or spec.effective_friends_placement == "off"
        for spec in config.per_person_rows()
    )


def promote_user_rows(
    ctx: EngineContext,
    user: UserProfile,
    placement_titles: dict[tuple[str, str], str] | None = None,
    *,
    placement_keys: dict[int, str] | None = None,
    into: set[int] | None = None,
    skip_unmatched: bool = False,
    only_row: str | None = None,
    built_for: Mapping[tuple[str, str, str], str],
) -> set[int]:
    """Put every collection under one user's label onto the surfaces its row asks for.

    Split out of ``_promote_phase`` so that un-pausing someone can reuse it. A paused user's rows were
    only DEMOTED (the collections and their labels survive, so every other account's exclude still
    matches), which makes restoring them a re-promote rather than a rebuild — and the flags to set are
    exactly the ones a run would have set.

    Which row a collection belongs to is answered from two sources, and IDENTITY WINS:

    * ``placement_keys`` — {Plex ratingKey -> row slug}, from the delivery ledger. Authoritative, and
      the only thing that works for a ``{top_seed}`` row, whose title is different every run and so
      matches nothing computed. The restore path passes it.
    * ``placement_titles`` — {(section key, delivered title) -> row slug}, recorded live by a run. What
      ``_promote_phase`` passes, where it is complete by construction.

    With neither, a static-titled row still matches via the rendered-title fallback below, and only a
    ``{top_seed}`` row with no ledger entry falls to ``_promote_one``'s no-spec branch — which shows it
    on its own audience's Home, not at the row's configured placement, which is why the ledger is
    consulted first. Unless ``skip_unmatched``: then it is left exactly as it is. ``_promote_phase`` and
    ``user.restore`` set it whenever a row is hidden today (``any_row_hidden_today``), because the
    unidentified collection might be that row; ``rows.visibility`` always sets it.

    ``only_row`` narrows the pass to one row's collections: every other one, unidentified ones included,
    is left exactly as it is. ``rows.visibility`` sets it when the row editor queued it for one row.

    ``built_for`` is `built_seasons`, with the run's own deliveries laid over it when a run calls this. A
    seasonal row's collection built for another season is hidden rather than promoted (#137 C-1). Required,
    with no default: a run that forgot its overlay would hide every row it had just rebuilt for a new season.

    Returns the ratingKeys touched (in a dry run, the ones it would touch), and writes them into ``into`` as it
    goes when given one — so a caller that catches a mid-loop PMS failure still knows which collections were
    already set. Raises on a PMS failure; the caller owns how that is reported.
    """
    # Which row produced each of this user's collections, so promotion honours that row's placement
    # (Home / Library). Keyed by the exact title delivery wrote and recorded per library
    # during this user's run (a {top_seed} title differs per library).
    # `per_person_rows()`, NOT `config.rows`: with no rows configured it synthesizes the legacy default
    # spec, which is what every other phase builds from (build_indexes, delivery). Reading the raw
    # list here meant an unmanaged-rows config had an EMPTY map, so every title lookup missed and every
    # collection fell to the no-spec fallback — placement silently ignored.
    # As this person sees them: an explore row's title follows THEIR theme, as delivery rendered it.
    effective_rows = [spec.for_person(user.slug) for spec in ctx.config.per_person_rows()]
    spec_by_slug = {spec.slug: spec for spec in effective_rows}
    # Keyed (section key, title), never title alone: two of one person's rows may share a title when they
    # build in different libraries (issue #121), and a title-only map handed one of them both collections.
    placements = {key: spec_by_slug[slug] for key, slug in (placement_titles or {}).items() if slug in spec_by_slug}
    # Fallback for rows that EXIST but got no picks this run (so they're absent from placement_titles):
    # a STATIC-titled row's title is stable, so map it to its spec by that title — otherwise
    # _promote_one would fall to the everywhere-visible default and yank a "Library only" row onto Home
    # for this one run. Dynamic ({top_seed}) titles can't be predicted without picks, so those keep the
    # safe hide-everywhere fallback. A seasonal row renders tonight's season here, so in season it maps
    # like a static row; out of season its template cannot render and it is skipped (the ledger, or
    # `skip_unmatched`, decides it). resolve_row_template is the shared source of truth for the template
    # precedence delivery also uses — they must not drift.
    marker = row_marker(user.plex_account_id)
    sections = ctx.plex.sections()
    static_rows = [
        (spec, template)
        for spec in effective_rows
        if spec.is_for(user.plex_account_id)
        and not names_a_seed(template := resolve_row_template(spec, user, ctx.config))
    ]
    # Two passes, so a row's title in a library it BUILDS in always beats another row's leftover there.
    # First the libraries each row targets today; then EVERY library of its media type, because its
    # collections may still sit in a library it was narrowed away from, and since promotion reaches
    # those, an unmatched one would take the no-spec fallback every run rather than never being
    # touched. A synthesized title matching no collection is inert, and setdefault leaves the recorded
    # per-library titles (placement_titles) winning. A {library_name} title differs per library, which
    # is the other reason this is per library.
    for leftovers in (False, True):
        for spec, title_template in static_rows:
            own = target_sections(sections, spec)
            scope = target_sections(sections, replace(spec, library_keys=[])) if leftovers else own
            own_keys = {str(s.key) for s in own}
            for section in scope:
                if leftovers and str(section.key) in own_keys:
                    continue
                name = render_row_name(title_template, user, [], library_name=getattr(section, "title", "") or "")
                # `{top_seed}` templates never reach here (filtered above), so the only way this is
                # empty is a template that renders to nothing — and mapping the bare marker would
                # claim every unnamed collection of this person's for this one spec.
                if not name:
                    continue
                key = (str(section.key), name + marker)
                held = placements.get(key)
                if not leftovers and held is not None and held.slug != spec.slug:
                    # Two rows building in ONE library under one title. First in Rows-page order wins,
                    # which is arbitrary from the owner's side and means one row's schedule silently
                    # governs the other's collection. Delivery already warns on its own side of this.
                    logger.warning(
                        "rows '{}' and '{}' both render '{}' in {} — the first decides that "
                        "collection's placement, so their day schedules cannot differ there",
                        held.slug,
                        spec.slug,
                        name,
                        getattr(section, "title", "") or "this library",
                    )
                placements.setdefault(key, spec)

    promoted = into if into is not None else set()
    # Every row the user has, in every library — they can have several rows (all sharing their label),
    # and promoting only one would leave the others invisible to the one person meant to see them.
    # EVERY library, not just the ones a row currently targets: `delivery_sections` is narrowed to
    # targeted libraries, so a row whose `library_keys` was narrowed left its old collection stranded in
    # the dropped library — never re-promoted (out of scope) and never demoted either, keeping whatever
    # surfaces it last claimed indefinitely. The sweep and the removal paths already walk
    # `plex.sections()` for exactly this reason.
    # Identity beats a title — but a ratingKey is only trusted for a row this user is actually in the
    # audience for. The title path applies that check above; without the same one here, a ledger entry
    # left by a row whose audience later shrank (and whose reconcile failed) would promote it back with
    # that row's placement. `spec_by_slug` is already per-person-only, so a shared row cannot leak in.
    by_key = {
        key: spec_by_slug[slug]
        for key, slug in (placement_keys or {}).items()
        if slug in spec_by_slug and spec_by_slug[slug].is_for(user.plex_account_id)
    }
    for section in ctx.plex.sections():
        for collection in ctx.plex.find_owned_collections(section, user.label):
            # Identity first: a ratingKey cannot be wrong, a title can be stale or unrenderable.
            spec = by_key.get(int(collection.ratingKey)) or placements.get((str(section.key), collection.title))
            if only_row is not None and (spec is None or spec.slug != only_row):
                continue
            if spec is None and skip_unmatched:
                # For a RUN, `_promote_one`'s no-spec branch showing the row is the safe direction —
                # under-showing makes people's rows silently disappear. For a caller converging a
                # SCHEDULE it is the opposite: a `{top_seed}` row whose ledger key is missing matches
                # nothing, and promoting it would put a row scheduled OFF onto Home — the exact
                # inverse of what was asked. Leaving it exactly as it is cannot do that.
                # WARNING, not debug: for the schedule pass this means a row will silently never
                # hide, every night, until somebody notices. Naming the collection is what makes it
                # findable — the usual cause is a delivery-ledger entry that went missing.
                # `log_title`, not the raw title: every delivered collection carries ~64 zero-width
                # marker characters, and a warning meant to make a collection FINDABLE cannot be a
                # line nobody can match by eye.
                logger.warning(
                    "{}: no row matched it, so its surfaces are left as they are — neither a day schedule "
                    "nor an un-pause can apply to it until its delivery record is rebuilt",
                    log_title(collection.title),
                )
                continue
            if spec is not None:
                built = built_for.get((user.slug, spec.slug, str(section.key)))
                spec = _unless_built_for_another_season(spec, built, collection)
            if ctx.config.dry_run:
                # The dry-run guard lives HERE, not in the callers (plex-safety rule 8): `PlexClient.promote`
                # has no dry-run branch of its own. The key is still returned, so a preview counts the row.
                logger.info("[dry-run] {}: would promote for {}", log_title(collection.title), user.username)
            else:
                _promote_one(ctx, collection, spec, user.user_type)
            promoted.add(int(collection.ratingKey))
    return promoted


#: A read or write Plex never answered, as opposed to one it refused.
_PMS_UNANSWERED = (requests.exceptions.ConnectionError, requests.exceptions.Timeout)
#: Unanswered calls in a row before a best-effort pass gives up. The client has already retried each read, so
#: three is a server that is down, and one slow collection or two is not.
PMS_GONE_AFTER = 3


def _converged_row(section, collection, label: str, reason: str | None = None) -> dict:
    """One `RunReport.converge_demotions` / `orphan_deletions` entry: what converge acted on, and where.

    Read from objects the walk already holds, so recording costs no PMS request. A deletion has no
    `reason` — every orphan is deleted for the same one.
    """
    entry = {
        "label": label,
        "title": collection.title,
        "rating_key": int(collection.ratingKey),
        "library_key": str(section.key),
        "library": section.title,
    }
    if reason is not None:
        entry["reason"] = reason
    return entry


def converge_phase(
    ctx: EngineContext, promoted: set[int], report: RunReport, *, may_delete: bool | None = None
) -> None:
    """Take rows this run did not promote off the surfaces they should no longer hold.

    Promotion is write-only and reaches a collection only when its owner is in tonight's run. So a
    row belonging to anyone paused, disabled, deselected in a scoped run, errored or cancelled keeps
    whatever flags it last got. For each such collection of ours:

    * a paused person's row, or a switched-off shared row, comes off every surface;
    * a row whose owner Shortlist no longer knows is deleted when ``may_delete`` and
      ``ctx.may_delete_orphans`` both allow it, and otherwise comes off every surface;
    * any other row comes off the owner's Home, unless it is the owner's own or a shared row placed
      there. The owner is never restricted (rule 5), so no ``label!=`` exclude can hide a row there.

    Walks ``plex.sections()`` (every library), not ``delivery_sections``, because a row stranded in a
    library no enabled row still targets is exactly the case promotion cannot see.
    """
    if not ctx.owner_slug:
        # No owner known (direct engine runs, some tests): every label would look foreign and we would
        # demote the owner's own legitimate row. Do nothing rather than guess.
        logger.debug("converge: owner slug unknown — skipping")
        return
    # Labels ALLOWED on the owner's Home. Not just the owner's own row: a SHARED row is one public
    # collection labelled `shortlist__shared_<rowslug>`, and it legitimately sits on the owner's Home
    # whenever its placement asks for it (_promote_one gives user_type=None `home=spec.show_home`).
    # Matching only the owner's label demoted every shared row on every pass that did not rebuild it
    # — which is most of them: a no-user run, a scoped cron run, a cancelled run, a sync check.
    allowed = {f"{LABEL_PREFIX}_{ctx.owner_slug}".lower()}
    allowed |= {spec.label.lower() for spec in ctx.config.rows if spec.shared and spec.show_home and spec.label}
    paused_labels = {f"{LABEL_PREFIX}_{slug}".lower() for slug in ctx.paused_slugs}
    live_shared = {spec.label.lower() for spec in ctx.config.shared_rows() if spec.label}
    # Neither depends on the collection being examined — hoisted out of the loop below rather than
    # rebuilt (rebuilding `known` re-lowercased every slug Shortlist has, per collection scanned).
    allowed_to_delete = ctx.may_delete_orphans if may_delete is None else (may_delete and ctx.may_delete_orphans)
    known = {slug.lower() for slug in ctx.known_slugs.values()}
    demoted: list[str] = []
    deleted: list[str] = []

    def demote(section, collection, label: str, *, write: Callable[[], bool], would: str, why: str) -> None:
        """Take one row off a surface and record it; a dry run only says and records what it would do."""
        if ctx.config.dry_run:
            logger.info("[dry-run] {}: would {}", log_title(collection.title), would)
        else:
            with ctx.write_lock:
                if not write():
                    return
        demoted.append(label)
        demotion = _converged_row(section, collection, label, reason=why)
        report.converge_demotions.append(demotion)
        ctx.on_write(RowDemoted(demotion))

    def converge_one(section, collection) -> bool:
        """Apply this pass to one collection. False when it is left alone without asking the server anything."""
        if int(collection.ratingKey) in promoted:
            return False
        label = next(iter(owner_labels(t.tag for t in collection.labels)), None)
        if label is None:
            return False  # not ours (rule 4)

        # A DISABLED shared row's collection is retired the same way. `retired_rows` only
        # covers PER-PERSON rows (`row_delivery` filters `not s.shared`), so switching a shared row
        # off left its collection claiming Friends' Home and the Recommended shelf for ever.
        # Non-owners stop seeing it (their filter excludes any label the config no longer
        # declares shared) but the OWNER has no filter, so it sat on their server unchanged.
        retired_shared = is_shared_label(label) and label.lower() not in live_shared

        # A PAUSED user's row comes off EVERY surface, not just the owner's Home. Pause means
        # "stop showing it", and a paused person is by definition absent from every run, so
        # this is the only place it can happen. The collection and its label stay, so
        # everyone else's exclude still matches and unpausing is a re-promote, not a rebuild.
        if label.lower() in paused_labels or retired_shared:
            reason = "row switched off" if retired_shared else "paused"
            # Read first, exactly as the own-home branch does: a preview must list what would
            # actually change, not every candidate considered.
            if ctx.plex.claims_any_surface(collection):
                demote(
                    section,
                    collection,
                    label,
                    write=lambda: ctx.plex.demote_all(collection, reason=reason),
                    would="take off every surface",
                    why="shared_row_switched_off" if retired_shared else "paused",
                )
            return True

        # ORPHAN: a per-person label whose user Shortlist no longer knows. Deleting is what
        # clears it out of the Collections tab; demoting only takes it off the shelves and
        # leaves it there.
        #
        # Deleting does not by itself clear the exclude on other accounts' filters: the merge
        # removes a private-row exclude only once the collection is gone AND its owner is
        # recorded as departed (`privacy.sync_user_restrictions`).
        #
        # Gated on `may_delete_orphans` AND a non-empty roster, both deliberately. Deleting is
        # the one irreversible action here, and "I could not read the users" is
        # indistinguishable from "this user does not exist" — so an incomplete picture hides
        # rather than destroys.
        # DELETE authority belongs to the CALLER, not the context. `ctx.may_delete_orphans`
        # only says "the roster read succeeded, so the picture is complete"; it does not say
        # this particular pass is entitled to destroy something (`privacy.sync` is not).
        own_slug = label[len(LABEL_PREFIX) + 1 :].lower()
        is_orphan = bool(known) and not is_shared_label(label) and own_slug not in known

        if is_orphan and not allowed_to_delete:
            if ctx.plex.claims_any_surface(collection):
                demote(
                    section,
                    collection,
                    label,
                    write=lambda: ctx.plex.demote_all(collection, reason="unknown owner"),
                    would="take off every surface (unknown owner)",
                    why="unknown_owner",
                )
            return True

        if is_orphan:
            # Read before deleting, as the sweep does: afterwards the object refers to nothing on
            # the server.
            deletion = _converged_row(section, collection, label)
            if ctx.config.dry_run:
                logger.info("[dry-run] {}: would DELETE (no such user)", log_title(collection.title))
            else:
                with ctx.write_lock:
                    ctx.plex.delete_owned_collection(collection)
            deleted.append(label)
            report.orphan_deletions.append(deletion)
            ctx.on_write(OrphanDeleted(deletion))
            return True

        if label.lower() in allowed:
            return False  # legitimately on the owner's Home
        # Read the hub even in dry-run: the preview an operator reads before running for real
        # has to be the actual list, not every candidate we considered.
        if ctx.plex.reads_as_on_owner_home(collection):
            demote(
                section,
                collection,
                label,
                write=lambda: ctx.plex.demote_own_home(collection),
                would="demote off the owner's Home (converge)",
                why="on_owner_home",
            )
        return True

    def walk() -> None:
        """Every collection in every library. One failure costs that collection only; a server that has stopped
        answering ends the pass, rather than repeating each read's retries for every row left."""
        failed = unanswered = 0
        for section in ctx.plex.sections():
            try:
                collections = section.collections()
            except Exception as e:
                failed += 1
                unanswered += isinstance(e, _PMS_UNANSWERED)
                logger.warning("converge: could not list '{}' ({})", section.title, type(e).__name__)
                collections = []
            for collection in collections:
                if unanswered >= PMS_GONE_AFTER:
                    break
                try:
                    if converge_one(section, collection):
                        unanswered = 0
                except Exception as e:
                    failed += 1
                    unanswered = unanswered + 1 if isinstance(e, _PMS_UNANSWERED) else 0
                    logger.warning(
                        "converge: could not finish '{}' in '{}' ({})",
                        log_title(collection.title),
                        section.title,
                        type(e).__name__,
                    )
            if unanswered >= PMS_GONE_AFTER:
                logger.warning("converge: Plex stopped answering, so the pass ended early — next run retries")
                break
        if failed:
            report.converge_failures += failed
            logger.warning("converge: {} read(s) or write(s) failed — next run retries them", failed)

    try:
        walk()
    except Exception:
        # Best-effort: the run's real work is already done and this only ever removes visibility, so a
        # PMS wobble here must not fail the run. Next run converges again.
        report.converge_failures += 1
        logger.exception("converge: could not list the libraries — next run retries")
    if deleted:
        report.orphans_removed = sorted(deleted)
        logger.warning(
            "converge: removed {} orphaned collection(s) whose user no longer exists ({})",
            len(deleted),
            ", ".join(sorted(set(deleted))),
        )
    if demoted:
        report.converged = sorted(demoted)
        logger.warning(
            "converge: corrected {} stranded row(s) ({})",
            len(demoted),
            ", ".join(sorted(set(demoted))),
        )


def _promote_one(
    ctx: EngineContext, collection: Collection, spec: RowSpec | None, user_type: UserType | None = None
) -> None:
    """Promote one collection with its row's placement, respecting the user type.

    Every person gets their OWN collection, so all three Plex flags are chosen per collection from
    whose row it is: the owner's uses Home, everyone else's uses Friends' Home, and the
    Recommended-shelf flag comes from that same side of the row's placement. That is what keeps
    someone else's row off the owner's Home — and lets the owner keep their own row on the
    Recommended shelf without dragging everyone else's onto it.

    MANAGED users go with SHARED, not with the owner. Plex's own docs are explicit: Home
    (``promotedToOwnHome``) "applies to the server owner", while Shared Users' Home
    (``promotedToSharedHome``) "applies to all shared users, INCLUDING managed users"
    (https://support.plex.tv/articles/manage-recommendations/). Routing a managed user through the
    owner flag would hide their row from them and put it on the owner's Home instead.
    """
    if is_name_freeing_helper(collection.title):
        return  # debris from a stopped run, not a row: the next sweep deletes it
    if spec is not None and spec.dormant:
        # Out of season is off, whatever the placement says. The server resolves it that way, but the
        # engine promotes people and shared rows ONLY to hide dormant rows, so it does not rely on that.
        ctx.plex.promote(collection, shared=False, home=False, recommended=False)
        return
    if spec is None:
        # No spec could be matched to this title. This is NOT a rare path — the title->spec map
        # misses routinely (the full-stack suite reaches it for every collection), so whatever this
        # branch does is what most rows get. It therefore keeps each audience's own Home flag: making
        # it claim nothing hid every row in the integration suite, which on a real server means
        # people's rows silently disappearing. Under-showing here is NOT the safe direction.
        #
        # `recommended=False` is still deliberate. That flag is the one surface where the OWNER sees
        # every row (no share filter can hide it from them), so defaulting it on
        # would force rows onto the owner's shelf regardless of placement, including rows switched fully
        # off. Home flags stay per-audience: each only ever shows the row to its own owner.
        if user_type is UserType.OWNER:
            ctx.plex.promote(collection, shared=False, home=True, recommended=False)
        else:
            # SHARED, MANAGED or a shared row — covered by Shared Users' Home, never the owner's.
            ctx.plex.promote(collection, shared=True, home=False, recommended=False)
        return
    if user_type in (UserType.SHARED, UserType.MANAGED):
        home = False
        shared = spec.show_friends_home
        recommended = spec.show_friends_library
    elif user_type is None:
        # A SHARED row: ONE public collection for everyone rather than one per person, so it carries
        # both Home flags and the union of the two Recommended settings — there is no "whose row is
        # this" to split on.
        home = spec.show_home
        shared = spec.show_friends_home
        recommended = spec.show_library
    else:
        # The OWNER's own collection — only the owner side of the placement. A managed user went
        # with SHARED above, which is what Plex's own docs say.
        home = spec.show_home
        shared = False
        recommended = spec.show_owner_library
    ctx.plex.promote(collection, shared=shared, home=home, recommended=recommended)


def _slow_smart_collection_phase(ctx: EngineContext, report: RunReport) -> None:
    """Record smart collections that make every collection change in a big show library slow.

    Only libraries some row targets count: a slow rule elsewhere costs the run nothing. Read-only and
    best-effort: a failed read leaves the report unmeasured (None) and never fails the run.
    """
    try:
        found = ctx.plex.slow_smart_collections()
    except Exception as exc:
        logger.warning("smart collection check skipped: {}", redact(str(exc)))
        return
    if isinstance(found, list):
        targeted = {str(section.key) for section in ctx.delivery_sections}
        report.slow_smart_collections = [c for c in found if c.section_key in targeted]


def _collection_order_phase(ctx: EngineContext, order_work: list[tuple]) -> None:
    """Order each delivered row's items to its ranked list — the expensive one-move-per-item step, run
    ONCE here, AFTER promotion. Best-effort and privacy-neutral: rows are already delivered, hidden and
    promoted, so a slow or unresponsive PMS during ordering degrades only the visual order, never the
    run or the leak-safe guarantee. Serial (never concurrent) so it can't stampede the PMS; a per-row
    failure is logged and skipped, and the next run re-applies the order."""
    if ctx.config.dry_run or not order_work:
        return
    # A user retried after a mid-delivery timeout can append the same collection twice; ordering it
    # twice is harmless (the second pass finds it in order -> 0 moves) but wasteful, so de-dupe by
    # ratingKey, keeping the last (most recent) ranked list for each.
    deduped: dict[int, tuple] = {}
    for collection, wanted_keys in order_work:
        deduped[collection.ratingKey] = (collection, wanted_keys)
    total = 0
    # Counted out loud, exactly like `filters` and `promoting` above: this is one PMS round-trip per
    # MOVED ITEM, so a cold rollout spends minutes here. The phase announced itself once and then
    # went silent for the duration, which is the wedged look the tail narration exists to remove.
    # The total is the DEDUPED count, not `len(order_work)` — the announce in `run()` reports the
    # latter, and a delivery retried after a timeout appends the same collection twice.
    for position, (collection, wanted_keys) in enumerate(deduped.values(), start=1):
        emit(ctx, "Shortlist", "ordering", {"done": position, "total": len(deduped)})
        try:
            total += ctx.plex.order_collection(collection, wanted_keys)
        except Exception as e:  # cosmetic — a stall here must never fail an already-delivered run
            logger.warning(
                "ordering '{}' failed ({}) — left in delivery order", log_title(collection.title), describe_error(e)
            )
    logger.info("ordered {} collection(s), {} move(s) total", len(deduped), total)


def _row_keys_by_slug(ctx: EngineContext, report: RunReport, section_key: str) -> dict[str, set[int]]:
    """row slug -> the Plex ratingKeys that row's collections have in this library: the DURABLE
    delivery ledger, with THIS run's own deliveries laid over the top.

    The ledger is the base, not this run's report, on purpose: a run with no users (`engine_run(ctx, [])`,
    every `privacy.sync`) delivered nothing, and still has a shelf to order. Past runs wrote the ledger,
    so it answers for them too.

    The overlay of this run's own deliveries, and why it replays both the forget and the record steps
    in that order, lives in `live_delivered_keys` — this function is only about grouping the result
    per library.
    """
    keys = live_delivered_keys(ctx, report)
    out: dict[str, set[int]] = {}
    for (_user_slug, row_slug, key), rating_key in keys.items():
        if key == section_key and rating_key:
            out.setdefault(row_slug, set()).add(rating_key)
    return out


def order_phase(ctx: EngineContext, report: RunReport) -> None:
    """Place each library's Shortlist rows in its Recommended shelf, per that row's own placement.

    Each row carries its placement per library (``RowSpec.hub_anchors``); a row with none configured
    defaults to the top. There is no global per-library default any more — it was a second source of
    truth for the same decision, and it disagreed with the screen that set it: "Wherever Plex puts
    them" wrote no entry, and no entry anywhere meant "top of the shelf", while the moment one
    library WAS configured every other one silently meant "leave alone".
    """
    if not ctx.config.manage_shelf_order:
        # The owner turned shelf ordering off (a co-managing tool like agregarr/Kometa owns the order),
        # so leave the Recommended shelf exactly as it is — deliver + hide + promote still ran above.
        logger.debug("shelf ordering is off — leaving the Recommended shelf order to Plex / a co-managing tool")
        return
    _apply_shelf_anchors(ctx, report)


def _anchor_of(entry: HubAnchor) -> tuple[str, str]:
    """The ``(anchor_row, anchor_title)`` this entry is placed against, at most one of them set, by
    `HubAnchor`'s precedence: ``to_top`` ignores both, and ``anchor_row`` wins over ``anchor_title``."""
    if entry.to_top:
        return "", ""
    if entry.anchor_row:
        return entry.anchor_row, ""
    return "", entry.anchor_title


def _shelf_sequence(
    rows_here: list[RowSpec],
    key: str,
    keys_by_slug: dict[str, set[int]],
    section_title: str,
    names: dict[str, str],
    report: RunReport,
) -> list[tuple[str, object]]:
    """The wanted arrangement of this library's shelf, top first, as ``place_rows`` takes it.

    Two entries per row: a POSITION marker — ``("anchor", title)``, ``("anchor_before", title)`` or
    ``("top", "")`` — followed by that row's block, ``("rows", ratingKeys)``. A row's collections are a
    SET: one per person, nobody sees anyone else's, so their order among themselves is not a thing to
    maintain.

    It is one sequence, not a series of ``move(after=…)`` calls: an anchored move halves the float gap
    between two hubs, so a shelf dies after ~50 of them. ``place_rows`` builds the whole shelf from the
    bottom instead.
    """
    placements: dict[str, HubAnchor] = {}
    for spec in rows_here:
        # NO entry means the shipped default: on, at the top. Not "leave it alone" — Plex appends a
        # new hub at the BOTTOM, so a new row nothing positions starts out of sight. Opting out is
        # `enabled=False`, which the owner sets deliberately per row.
        #
        entry = spec.hub_anchors.get(key) or HubAnchor(to_top=True)
        if not entry.enabled:
            continue
        if not keys_by_slug.get(spec.slug):
            if spec.dormant:
                continue  # out of season: it has nothing here by design
            # Nothing delivered for this row here yet. Said out loud and recorded, because an
            # unplaced row does not stay put — Plex appends new hubs at the bottom.
            logger.info(
                "hub order: row '{}' has nothing recorded in {} yet, so it is not placed this run",
                spec.slug,
                section_title,
            )
            report.hub_orderings.append(
                ShelfRecord(
                    library=section_title,
                    repositioned=0,
                    placed=False,
                    row=names.get(spec.slug, spec.slug),
                    reason="row not in the delivery ledger, so it was not placed this run",
                    # Expected for a row nobody qualifies for yet, so it is recorded without a warning.
                    nothing_built=True,
                )
            )
            continue
        placements[spec.slug] = entry

    if not placements:
        return []

    # Row order: a row placed relative to ANOTHER row follows (or precedes) it; everything else keeps
    # the owner's own row order. A cycle is impossible to honour, so it is reported and the rows fall
    # back to declaration order rather than being dropped — an unplaced row sinks to the bottom.
    declared = [spec.slug for spec in rows_here if spec.slug in placements]

    def follows(slug: str, ancestor: str) -> bool:
        """Whether ``slug`` is somewhere in ``ancestor``'s chain of followers.

        The sibling scan below needs the whole SUBTREE, not the direct children: with two rows
        following one row and one of them carrying a follower of its own, scanning past direct
        children only inserted the second sibling INSIDE the first one's subtree, breaking that
        deeper row's "right after <row>" silently.
        """
        seen: set[str] = set()
        current = target_of(slug)
        while current and current not in seen:
            if current == ancestor:
                return True
            seen.add(current)
            current = target_of(current)
        return False

    def target_of(slug: str) -> str:
        """The row this one is placed against, or "" — a row naming ITSELF included.

        The editor refuses self-reference for the row being saved but deliberately tolerates one
        further down a chain it did not create, so it reaches here and must not be followed.
        """
        target, _title = _anchor_of(placements[slug])
        return target if target and target != slug and target in placements else ""

    # Built by INSERTION, not by settling a fixpoint. A row is placed next to its target's group as
    # soon as that target has a place, so "after X" is expressed by construction — immediately so,
    # unless two rows name the same target, which no single arrangement can satisfy for both; they
    # then sit together on the named side in the owner's row order. Asking
    # for it as an index could not express two rows following one target — that is unsatisfiable for
    # two distinct positions, so the loop oscillated, burned its passes, and reported the owner's
    # perfectly legal config as a placement cycle before dropping both followers ABOVE their target.
    order: list[str] = []
    pending = list(declared)
    while pending:
        progress = False
        for slug in list(pending):
            target = target_of(slug)
            if not target:
                order.append(slug)  # a landmark of its own, or none — keeps the owner's row order
            elif target in order:
                at = order.index(target)
                if placements[slug].before:
                    # Immediately above the target — which is the target's own index, so an earlier
                    # sibling that also sits above it stays above this one, in the owner's row order.
                    order.insert(at, slug)
                else:
                    at += 1
                    # Below the target, and below everything already following it — its whole
                    # subtree, so several rows sharing one target keep the order the Rows page has
                    # them in without either of them landing inside the other's chain.
                    while at < len(order) and follows(order[at], target) and not placements[order[at]].before:
                        at += 1
                    order.insert(at, slug)
            else:
                continue  # its target has no place yet — settle that first
            pending.remove(slug)
            progress = True
        if not progress:
            # Nothing left can be resolved, so the remainder point at each other. A cycle cannot be
            # honoured; dropping the rows would let them sink to the bottom, so they take the owner's
            # row order — recorded, not just logged, because a setting doing nothing has to be
            # answerable from the UI (plex-safety rule 10).
            logger.warning(
                "hub order: the row placements in {} refer to each other in a loop — using your row order instead",
                section_title,
            )
            report.hub_orderings.append(
                ShelfRecord(
                    library=section_title,
                    repositioned=0,
                    placed=False,
                    row=", ".join(names.get(slug, slug) for slug in pending),
                    reason="these rows are placed relative to each other in a loop. Put them in row order instead",
                )
            )
            order.extend(pending)
            pending = []

    def marker_for(slug: str) -> tuple[str, str]:
        """This row's POSITION marker: its own landmark, or the one at the head of its chain.

        A row placed relative to ANOTHER row names no landmark itself, so it has to adopt whatever
        the chain it belongs to ends at. `order` above has already put chain members next to each
        other in the right sequence, and `place_rows` accumulates repeated markers for one anchor in
        sequence order, so repeating the head's marker realises the whole chain.

        Every block gets its own marker: a block without one would take whatever position the block
        before it had.

        A chain that leads nowhere Shortlist places — the head is on Top, or names a row whose own
        placement is off, or one with nothing in this library yet — means the top of the shelf, in
        your row order. NOT "left alone": Plex appends new hubs at the bottom.
        """
        seen: set[str] = set()
        current = slug
        while current not in seen:
            seen.add(current)
            entry = placements[current]
            target, title = _anchor_of(entry)
            if title:
                return ("anchor_before" if entry.before else "anchor", title)
            if not target or target == current or target not in placements:
                break
            current = target
        return (TOP, "")

    # One POSITION marker per block, always, and never de-duplicated. `place_rows` accumulates
    # repeats of the same anchor correctly, whereas dropping a repeated marker made that block
    # inherit whatever position the block before it had.
    sequence: list[tuple[str, object]] = []
    for slug in order:
        sequence.append(marker_for(slug))
        sequence.append(("rows", keys_by_slug[slug]))
    return sequence


def _apply_shelf_anchors(ctx: EngineContext, report: RunReport) -> None:
    """Put each library's Recommended shelf into the arrangement the owner configured."""
    names = {spec.slug: (spec.name_template or ctx.config.row_name_template or spec.slug) for spec in ctx.config.rows}
    for section in ctx.delivery_sections:
        key = str(section.key)
        rows_here = [spec for spec in ctx.config.rows if target_sections([section], spec)]
        if not rows_here:
            continue
        keys_by_slug = _row_keys_by_slug(ctx, report, key)
        sequence = _shelf_sequence(rows_here, key, keys_by_slug, section.title, names, report)
        if not sequence:
            logger.debug("hub order: nothing to place in {} — leaving its shelf alone", section.title)
            continue
        _apply_placement(ctx, report, section, sequence)


def _apply_placement(ctx: EngineContext, report: RunReport, section, sequence: list[tuple[str, object]]) -> None:
    """One best-effort placement call plus its audit.

    A shelf reorder is cosmetic and privacy-neutral — the hubs are already promoted and already
    covered by the share-filter excludes, and the only Plex call made here changes a position — so a
    failure never fails the run; the next run re-applies it.
    """
    try:
        with ctx.write_lock:
            result = ctx.plex.place_rows(
                section,
                sequence=sequence,
                dry_run=ctx.config.dry_run,
            )
        # One record per anchor we could not use, naming it. `place_rows` refuses only the rows
        # pointed at that anchor and places the rest, so several can be refused in one pass and the
        # owner needs to know WHICH of their settings is doing nothing — the single joined `anchor`
        # string could not say.
        for title in result.refused:
            report.hub_orderings.append(
                ShelfRecord(
                    library=section.title, repositioned=0, placed=False, anchor=title, reason="anchor not found"
                )
            )
        # Then the pass itself, gated on WORK rather than on our titles: a bottom-build moves the
        # backbone too, and when our only row here is already the shelf's last hub the move loop skips
        # it — so `moved` comes back empty while real hub moves went to Plex. Gating on `moved` left
        # those unaudited, including the `verified: False` shape this whole change exists to fix
        # (plex-safety rule 10). Both facts can hold at once — hubs moved AND a placement refused —
        # so this runs alongside the loop above rather than instead of it.
        if not result.skipped and (result.moved or result.repositioned):
            report.hub_orderings.append(result.record(section.title))
    except Exception as e:
        cause, moves = (e.__cause__ or e, e.repositioned) if isinstance(e, ShelfWriteError) else (e, None)
        logger.warning("{}: hub ordering failed ({}) — left Plex's order", section.title, describe_error(cause))
        # A raise can land MID-SEQUENCE: some hubs moved, the rest not. Recorded, because the events
        # feed otherwise says the run touched no shelf at all (plex-safety rule 10).
        report.hub_orderings.append(
            ShelfRecord(
                library=section.title,
                repositioned=moves,
                placed=False,
                reason=f"the shelf write failed part-way ({type(cause).__name__}), so the order is left as Plex has it",
            )
        )


def _rows_to_request(ctx: EngineContext, demand: requests_mod.RowDemand) -> list[requests_mod.RowRequest]:
    """This run's rows that actually wanted something, each with its own effective request config.

    In SPEC ORDER, not demand order — the order decides both the even-split remainder and which row
    claims a title several rows want, and spec order is the owner's own row ordering, which they
    control by dragging rows. A demand-ordered list would hand the tie-break to whichever row happened
    to surface the most titles that night.

    Rows the run did not build contribute no demand and are simply absent, so a per-row scheduled run
    divides its slots between its own rows only.
    """
    rows: list[requests_mod.RowRequest] = []
    for spec in ctx.config.per_person_rows():
        row_demand = demand.get(spec.slug)
        if not row_demand:
            continue
        cfg = resolve_request_config(ctx.config.requests, spec.request_overrides)
        rows.append(requests_mod.RowRequest(spec.slug, cfg, row_demand))
    return rows


def _request_phase(ctx: EngineContext, requests_on: bool, demand: requests_mod.RowDemand, report: RunReport) -> None:
    """Sonarr/Radarr requests for picks the library lacks — dead LAST, after every Plex write is done.

    It touches no Plex object, and running it here (not before the privacy sync) keeps its "never
    affects visibility" guarantee literally true: a slow or hung download app cannot delay the
    share-filter merge that hides freshly-delivered rows. It runs only on real user runs — a
    no-users run gathers no demand — and respects dry_run itself.

    A stopped run skips it: an add cannot be undone, and the demand covers only the people reached so far. The
    next run finds the same missing titles again. A stop during the sends leaves the rest in the inbox.
    """
    if requests_on and demand and ctx.cancelled():
        logger.info("the run was stopped — no requests are sent")
    elif requests_on and demand:
        try:
            report.requests = requests_mod.request_missing(
                ctx.config.requests,
                ctx.tmdb,
                _rows_to_request(ctx, demand),
                dry_run=ctx.config.dry_run,
                already_handled=ctx.handled_requests,
                mdblist=ctx.mdblist,
                acquisition_guard=ctx.acquisition_guard,
                recently_refused=ctx.refused_requests,
                cancelled=ctx.cancelled,
            )
        except Exception as e:
            # A wholesale request-pass failure (e.g. building a client) is a footnote, never a run
            # failure — every Plex write already completed above.
            logger.exception("request pass failed — rows are unaffected")
            report.requests = RequestReport(error=describe_error(e))


def _server_audience(processed: list[UserProfile], roster: dict, known_slugs: dict[int, str]) -> list[UserProfile]:
    """Everyone who can see this server — the audience the rows must be hidden from.

    Shortlist's own user list is not the answer: it holds the people we build rows FOR, while the
    people rows must be hidden FROM is every account the server is shared with. A user Shortlist has
    never heard of still sees every row whose label their filter doesn't exclude.

    Accounts are matched by plex ACCOUNT ID, never by name. `known_slugs` is the adapter's durable
    account -> slug map (the server's users table), so a user who renames
    themselves keeps the slug their row's label was built from. Rebuilding the profile from their
    current username instead would hand them a different slug, and `desired_excludes` would then
    decide their own row belonged to someone else and hide it from them.

    The owner is included here and skipped by `sync_user_restrictions` (Plex cannot restrict the
    owner — rule 5).
    """
    known = {u.plex_account_id: u for u in processed}
    audience = list(processed)
    for account_id, remote in roster.items():
        if account_id in known:
            continue
        audience.append(
            UserProfile(
                username=remote.username,
                plex_account_id=account_id,
                user_type=remote.user_type,
                # The slug Shortlist already gave this account — NOT one derived from their current
                # name. Empty for an account Shortlist has never seen, in which case UserProfile
                # derives one; that is safe precisely because such an account owns no row for the
                # derived slug to be wrong about.
                slug=known_slugs.get(account_id, ""),
            )
        )
    return audience
