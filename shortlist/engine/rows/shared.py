"""Shared ("Popular on <server>") rows: one row built from everyone's history. Built and delivered
UNPROMOTED; ``pipeline.py`` promotes."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_pms import is_undated, section_kind
from shortlist.engine.context import EngineContext, emit
from shortlist.engine.models import (
    LABEL_PREFIX,
    NO_AGENT_LIST,
    SHARED_SLUG_PREFIX,
    CollectionDiff,
    MediaType,
    Pick,
    RowSpec,
    SharedRowChanged,
    SkipReason,
    TitleKey,
    UserProfile,
    UserRunReport,
    WatchedItem,
    everyone_profile,
    is_blocked,
    plex_sort,
)
from shortlist.engine.picking.title_match import release_year
from shortlist.engine.plex.delivery import RowDeliveryRetry, deliver_rows, remove_row_collections
from shortlist.engine.rows import movie_night
from shortlist.engine.rows.delivery import deliver_with_retry, drawn_posters, written_details
from shortlist.engine.rows.order import apply_order
from shortlist.engine.rows.pools import list_titles, rating_key_resolver, run_now
from shortlist.engine.rows.targets import target_sections
from shortlist.engine.rows.trace import TRACE_HISTORY_SAMPLE, why_season_row_empty

#: Why a shared row with a theme is skipped. Stored on the run; the assistant matches it by text.
SHARED_AI_ROW_REASON = "An AI row has to be built per person. Make it a per-person row."


def run_shared(
    ctx: EngineContext,
    spec: RowSpec,
    users: list[UserProfile],
    seed_index: dict[int, int],
    stored_labels: dict[str, str],
    report,
    order_work: list[tuple] | None = None,
    on_first_row: Callable[[], None] | None = None,
    library_index: dict[MediaType, dict[int, int]] | None = None,
) -> tuple[UserRunReport, UserProfile | None]:
    """Deliver one shared 'popular on this server' row from AGGREGATE history.

    Owns its own report row and its own error handling, so one shared row failing never stops the
    others and never leaves the run unaudited. Returns ``(user_report, agg)`` — the synthetic
    profile is a promotion candidate when a row was delivered, else None.

    `on_first_row` is called each time one of this row's libraries stores its label, before the next
    library is written — so a new row is hidden from everyone outside its audience first
    (`pipeline._deliver_phase`). It must not raise.
    """
    started = time.monotonic()
    slug = f"{SHARED_SLUG_PREFIX}_{spec.slug}"
    user_report = UserRunReport(username=f"Shared · {spec.slug}", slug=slug)
    report.users.append(user_report)
    try:
        if spec.movie_night:
            agg = _movie_night(
                ctx,
                spec,
                users,
                seed_index,
                library_index or {},
                stored_labels,
                user_report,
                slug,
                order_work,
                on_first_row,
            )
        else:
            agg = _shared_row(ctx, spec, users, seed_index, stored_labels, user_report, slug, order_work, on_first_row)
    except Exception as e:  # one shared row's failure never stops the next (rule 6 resume-safety)
        user_report.status = "error"
        user_report.error = describe_error(e)
        logger.exception("shared row '{}': failed", spec.slug)
        agg = None
    finally:
        user_report.duration_s = round(time.monotonic() - started, 2)
        # A shared row has no per-user terminal event, so a skip left the activity feed showing it
        # mid-flight forever and its reason nowhere on screen (issue #3). Emit its outcome like any
        # other participant in the run.
        if user_report.status == "skipped":
            emit(ctx, slug, "skipped", {}, user_report.reason)
        ctx.on_write(SharedRowChanged(user_report))
    return user_report, agg


def _shared_row(
    ctx: EngineContext,
    spec: RowSpec,
    users: list[UserProfile],
    seed_index: dict[int, int],
    stored_labels: dict[str, str],
    user_report: UserRunReport,
    slug: str,
    order_work: list[tuple] | None = None,
    on_first_row: Callable[[], None] | None = None,
) -> UserProfile | None:
    """Build and deliver the shared row's picks (the body ``run_shared`` guards).

    A row with a theme is per-person only (#138): it is skipped here, never built as an ordinary shared row. The one
    exception is an agent row for everyone (#291), filled from the list the agent wrote (`_agent_list`).

    A title only qualifies once at least ``spec.min_watchers`` distinct people in the audience have
    watched it, so no single person's viewing can reach a public row. Reasons are aggregate-framed —
    never "because you watched X", since there is no single "you".
    """
    agent_row = spec.agent == "everyone"
    if not agent_row and (spec.theme is not None or spec.agent is not None):
        logger.warning("shared row '{}' has a theme, which only a per-person row can follow; skipped", spec.slug)
        user_report.status = "skipped"
        user_report.reason = SHARED_AI_ROW_REASON
        user_report.reason_code = SkipReason.INCOMPATIBLE_SHARED_TEMPLATE
        return None
    cfg = ctx.config
    audience = [u for u in users if spec.is_for(u.plex_account_id)]
    if not audience:
        user_report.status = "skipped"
        user_report.reason = "Nobody in this row's audience is enabled, so there was no history to build it from."
        user_report.reason_code = SkipReason.NO_ENABLED_AUDIENCE
        return None

    if agent_row:
        # Returns before any history is touched: an agent row for everyone reads nobody's viewing.
        return _agent_list(ctx, spec, stored_labels, user_report, slug, order_work, on_first_row)

    base_resolve = rating_key_resolver(seed_index)

    def resolve(item: WatchedItem) -> int | None:
        return item.tmdb_id or base_resolve(item)

    # Count DISTINCT watchers per title across the audience; keep only titles enough people watched.
    watchers: dict[tuple[int, MediaType], set[int]] = {}
    example: dict[tuple[int, MediaType], WatchedItem] = {}
    since = run_now(ctx) - timedelta(days=spec.popular_days) if spec.popular_days else None
    undated = 0
    for user in audience:
        # Reuse the history run_user already fetched: fetching it again would cost one PMS call per person per
        # shared row. Fall back to a fetch only when it's empty (a user with genuinely none, or whose per-user
        # pass errored before fetching).
        user_history = user.history or [item for item in ctx.history_source.fetch(user) if not item.only_played_earlier]
        for item in user_history:
            if since is not None:
                if is_undated(item.watched_at):
                    undated += 1
                    continue
                if item.watched_at < since:
                    continue
            tmdb_id = resolve(item)
            if tmdb_id is None:
                continue
            key = (tmdb_id, item.media_type)
            watchers.setdefault(key, set()).add(user.plex_account_id)
            example.setdefault(key, item)
    if undated:
        logger.info(
            "shared row '{}': {} watch(es) with no date are not counted in its last {} days",
            spec.slug,
            undated,
            spec.popular_days,
        )
    # Hard floor of 2, regardless of config: a public row must never be shaped by one person's
    # viewing, so a title needs at least two distinct watchers even if the row was set to 1.
    threshold = max(2, spec.min_watchers)
    agg_history = [example[key] for key, who in watchers.items() if len(who) >= threshold]
    user_report.counts.history = len(agg_history)

    agg = everyone_profile(slug=slug, history=agg_history)
    if not agg_history:
        user_report.status = "skipped"
        # The commonest cause by far is a shared row whose audience is smaller than the floor, where
        # it is arithmetically unreachable — so say which it is rather than leaving someone to
        # conclude the app is broken (issue #3).
        #
        # "in this row's audience" is the honest phrase, NOT "enabled": `users` has already been
        # narrowed to people who are enabled AND not paused, then narrowed again by spec.audience.
        # Saying "only 1 user is enabled" to someone looking at ten enabled users on the Users page
        # is exactly the kind of confidently-wrong explanation that sends them back to the tracker.
        who = f"{len(audience)} {'person' if len(audience) == 1 else 'people'}"
        window = f" in the last {spec.popular_days} days" if spec.popular_days else " yet"
        user_report.reason = (
            f"No title has been watched by {threshold} or more of the {who} in this row's audience{window}. "
            f"A shared row is built only from titles several people have watched, so it needs {threshold} "
            f"of them with some viewing in common."
            if len(audience) >= threshold
            else f"A shared row needs at least {threshold} people with overlapping viewing, but only {who} "
            f"{'is' if len(audience) == 1 else 'are'} in this row's audience and active in runs (enabled, "
            f"not paused), so it can never build. Add more people to the audience, or make this a "
            f"per-person row so each of them gets their own."
        )
        user_report.reason_code = (
            SkipReason.INSUFFICIENT_COMMON_HISTORY
            if len(audience) >= threshold
            else SkipReason.INSUFFICIENT_ACTIVE_AUDIENCE
        )
        logger.info("shared row '{}': no title watched by >= {} people yet", spec.slug, threshold)
        return None

    # "Popular on this server" is a COUNT, not a recommendation — so nothing is searched for and no
    # LLM is asked.
    #
    # Deriving SEEDS from the pooled history and running the same TMDB-similar + web-search
    # pipeline a per-person row uses would be wrong here. `_gather_pool` excludes the seeds from its own results (a
    # recommendation you have already watched is the thing a row shouldn't surface), and here the
    # seeds ARE the popular titles — so the most-watched titles on the server were structurally
    # barred from the row named after them, and every pick was a similar-title suggestion hard-stamped
    # "Popular on this server". A plain count answers this exactly, so no TMDB or AI call is made.
    # The owner's server-wide block list still applies, in this one place: blocking simply keeps the
    # title out, which is what the setting claims to do. Never the union of everyone's personal blocks:
    # a shared row is public, and one person's block must not reshape what everyone else sees.
    blocked = set(cfg.blocked_shared_seeds)
    season = list_titles(ctx, spec)
    if spec.season is not None and season is None:
        user_report.status = "skipped"
        user_report.reason = (
            f"The {spec.season.name} films could not be read tonight, so this seasonal row was left as it was. "
            "It rebuilds on the next run that can read them."
        )
        return None
    ranked_titles = sorted(
        (
            (key, len(who))
            for key, who in watchers.items()
            if len(who) >= threshold
            and not is_blocked(blocked, *key)
            # A seasonal shared row counts its season's titles and nothing else.
            and (season is None or season.contains(key[0], key[1]))
        ),
        # Watcher count, then title as a stable tiebreak so a re-run reproduces the same row rather
        # than reshuffling everything that drew level.
        key=lambda kv: (-kv[1], example[kv[0]].title.lower()),
    )
    # Record WHY the row looks like this: there is no search to leave a trace, but a tally has
    # plenty to show.
    user_report.trace["history"] = {
        "total": len(agg_history),
        "recent": [
            {
                "title": f"{example[key].title}: {n} people watched it",
                "media": key[1].value,
                "library": "",
                "year": example[key].year,
                "watched_at": None,
                "rating": None,
                "rating_blocked": False,
            }
            for key, n in ranked_titles[:TRACE_HISTORY_SAMPLE]
        ],
        "watched_movies": sum(1 for key, _ in ranked_titles if key[1] is MediaType.MOVIE),
        "watched_shows": sum(1 for key, _ in ranked_titles if key[1] is MediaType.SHOW),
        "watched_by_library": {},
    }
    k = spec.size
    targets = target_sections(ctx.delivery_sections, spec)
    library_names = {str(section.key): getattr(section, "title", "") or "" for section in targets}
    # Built PER LIBRARY, exactly like a per-person row: each targeted library gets its own full k from
    # its own contents, so a 'both' row can never come back all-movies-no-shows.
    section_picks: dict[str, list[Pick]] = {}
    for section in targets:
        kind = section_kind(section)
        sec_idx = ctx.section_index.get(str(section.key), {})
        sec_picks: list[Pick] = []
        for (tmdb_id, media_type), count in ranked_titles:
            if media_type is not kind:
                continue
            # In THIS library, or it is not on offer: the row is what the server has and people
            # watched, never something it would have to acquire.
            rating_key = sec_idx.get(tmdb_id)
            if rating_key is None:
                continue
            item = example[(tmdb_id, media_type)]
            sec_picks.append(
                Pick(
                    tmdb_id=tmdb_id,
                    rating_key=rating_key,
                    title=item.title,
                    rank=len(sec_picks) + 1,
                    # The real number, not a fixed label. It is the entire reason the title is here,
                    # and a constant "Popular on this server" would be untrue of every pick it sat on.
                    reason=f"{count} people watched it",
                    media_type=media_type,
                    collection_slug=spec.slug,
                    section_key=str(section.key),
                    library=library_names.get(str(section.key), ""),
                    # No `sources`: the reason already says "19 people watched it", which IS the
                    # provenance, and a second line reading "suggested by watched" only repeated it
                    # more clumsily. seed_* stay None too, so a {top_seed} name template still has
                    # nothing to surface and a shared row can never be titled after one person.
                    year=item.year,
                )
            )
            if len(sec_picks) >= k:
                break
        if sec_picks:
            # `pick_order` is presentation and still applies. "Highest rated" has no score to sort on
            # here — no TMDB lookup happens — so it leaves the popularity order alone, which is the
            # honest fallback for a row whose ranking IS the count.
            section_picks[str(section.key)] = apply_order(
                sec_picks, spec.pick_order, row_slug=spec.slug, user_slug="", run_day=ctx.run_day
            )
    if spec.season is not None and not any(section_picks.values()):
        who = f"{len(audience)} {'person' if len(audience) == 1 else 'people'}"
        user_report.reason = why_season_row_empty(
            ctx, spec, audience=f"has been watched by {threshold} or more of the {who} in its audience yet"
        )
    return _deliver_shared(ctx, spec, agg, section_picks, stored_labels, user_report, slug, order_work, on_first_row)


def _agent_list(
    ctx: EngineContext,
    spec: RowSpec,
    stored_labels: dict[str, str],
    user_report: UserRunReport,
    slug: str,
    order_work: list[tuple] | None,
    on_first_row: Callable[[], None] | None,
) -> UserProfile | None:
    """An agent row for everyone: the agent's titles in its order, cut to size per library.

    A library the list has nothing for loses this row's collection (`_leave_uncovered`). Every skip leaves what
    is on Plex alone.
    """
    if spec.theme is None:
        user_report.status = "skipped"
        user_report.reason = NO_AGENT_LIST
        return None
    found = ctx.theme_titles.get(spec.theme.slug)
    if found is None:
        user_report.status = "skipped"
        user_report.reason = "This row's list could not be read tonight, so the row was left as it was."
        return None
    items = {(int(item["id"]), media): item for media, listed in found.titles.in_library.items() for item in listed}
    blocked = set(ctx.config.blocked_shared_seeds)
    wanted = [
        pick
        for pick in spec.theme.picks
        if TitleKey(pick.tmdb_id, pick.media) in found.own and not is_blocked(blocked, pick.tmdb_id, pick.media)
    ]
    targets = target_sections(ctx.delivery_sections, spec)
    section_picks: dict[str, list[Pick]] = {}
    for section in targets:
        kind = section_kind(section)
        sec_idx = ctx.section_index.get(str(section.key), {})
        sec_picks: list[Pick] = []
        for listed in wanted:
            rating_key = sec_idx.get(listed.tmdb_id)
            if listed.media is not kind or rating_key is None:
                continue
            item = items[(listed.tmdb_id, listed.media)]
            sec_picks.append(
                Pick(
                    tmdb_id=listed.tmdb_id,
                    rating_key=rating_key,
                    title=str(item.get("title") or item.get("name") or ""),
                    rank=len(sec_picks) + 1,
                    reason=listed.reason or "",
                    media_type=kind,
                    collection_slug=spec.slug,
                    section_key=str(section.key),
                    library=getattr(section, "title", "") or "",
                    year=release_year(item),
                )
            )
            if len(sec_picks) >= spec.size:
                break
        if sec_picks:
            section_picks[str(section.key)] = apply_order(
                sec_picks, spec.pick_order, row_slug=spec.slug, user_slug="", run_day=ctx.run_day
            )
    if not section_picks:
        user_report.status = "skipped"
        user_report.reason = "None of this row's list is in its libraries, so the row was left as it was."
        return None
    agg = everyone_profile(slug=slug, history=[])
    delivered = _deliver_shared(
        ctx, spec, agg, section_picks, stored_labels, user_report, slug, order_work, on_first_row
    )
    if user_report.status == "ok" and found.own_complete:
        uncovered = [s for s in targets if str(s.key) not in section_picks and ctx.section_index.get(str(s.key))]
        _leave_uncovered(ctx, spec, uncovered, user_report, slug)
    return delivered


def _movie_night(
    ctx: EngineContext,
    spec: RowSpec,
    users: list[UserProfile],
    seed_index: dict[int, int],
    library_index: dict[MediaType, dict[int, int]],
    stored_labels: dict[str, str],
    user_report: UserRunReport,
    slug: str,
    order_work: list[tuple] | None,
    on_first_row: Callable[[], None] | None,
) -> UserProfile | None:
    """A movie night (`rows.movie_night`). Every skip leaves what is on Plex alone."""

    def skip(reason: str) -> None:
        user_report.status = "skipped"
        user_report.reason = reason

    audience = [u for u in users if spec.is_for(u.plex_account_id)]
    if spec.audience is None or len(audience) < len(spec.audience) or len(audience) < 2:
        skip("Someone chosen for this movie night is paused or switched off, so the row was left as it was.")
        return None
    if spec.mood and not spec.night_picks:
        skip("This movie night has no saved list for its mood. End it and make it again.")
        return None
    night = movie_night.eligible(ctx, spec, audience, seed_index=seed_index, library_index=library_index)
    if night.unreadable:
        names = ", ".join(night.unreadable)
        skip(f"Could not read what {names} has watched or can see, so the row was left as it was.")
        return None
    wanted = movie_night.arrange(night, spec.night_picks, only_chosen=bool(spec.mood))
    targets = target_sections(ctx.delivery_sections, spec)
    section_picks: dict[str, list[Pick]] = {}
    for section in targets:
        key = str(section.key)
        sec_picks: list[Pick] = []
        for title, reason in wanted:
            if (rating_key := title.copies.get(key)) is None:
                continue
            sec_picks.append(
                Pick(
                    tmdb_id=title.tmdb_id,
                    rating_key=rating_key,
                    title=title.title,
                    rank=len(sec_picks) + 1,
                    reason=reason,
                    media_type=section_kind(section),
                    collection_slug=spec.slug,
                    section_key=key,
                    library=getattr(section, "title", "") or "",
                    year=title.year,
                )
            )
            if len(sec_picks) >= spec.size:
                break
        if sec_picks:
            section_picks[key] = sec_picks
    if not section_picks:
        skip("No film here is one everyone chosen can watch and none of them has seen.")
        return None
    delivered = _deliver_shared(
        ctx,
        spec,
        everyone_profile(slug=slug, history=[]),
        section_picks,
        stored_labels,
        user_report,
        slug,
        order_work,
        on_first_row,
    )
    if user_report.status == "ok":
        uncovered = [s for s in targets if str(s.key) not in section_picks and ctx.section_index.get(str(s.key))]
        _leave_uncovered(ctx, spec, uncovered, user_report, slug)
    return delivered


def _leave_uncovered(ctx: EngineContext, spec: RowSpec, sections: list, user_report: UserRunReport, slug: str) -> None:
    """Remove this row's collection from libraries its new list has nothing for, as a per-person AI row does.

    Delivery skips a library with no picks, which would leave the last list there under its old name. Only
    collections under this row's own label go. The caller has ruled out reads that cannot be vouched for.
    """
    if not sections or ctx.config.contents_only:
        return
    gone: list[tuple[str, str]] = []
    try:
        with ctx.write_lock:
            removed = remove_row_collections(
                ctx.plex,
                label=spec.label or f"{LABEL_PREFIX}_{slug}",
                displays=None,
                dry_run=ctx.config.dry_run,
                in_sections={str(section.key) for section in sections},
                gone=gone,
            )
        if user_report.diff is not None:
            user_report.diff.deleted.extend(removed)
    finally:
        # Also when a later library fails: what was deleted is gone, and Plex reuses its ratingKey.
        user_report.removed_deliveries.extend({"row_slug": spec.slug, "library_key": key} for key, _ in gone)


def _deliver_shared(
    ctx: EngineContext,
    spec: RowSpec,
    agg: UserProfile,
    section_picks: dict[str, list[Pick]],
    stored_labels: dict[str, str],
    user_report: UserRunReport,
    slug: str,
    order_work: list[tuple] | None,
    on_first_row: Callable[[], None] | None,
) -> UserProfile | None:
    """Write a shared row's picks to Plex, unpromoted, and report it."""
    cfg = ctx.config
    picks = [pick for sp in section_picks.values() for pick in sp]
    user_report.diff = CollectionDiff()
    emit(ctx, slug, "delivering", {"picks": len(picks)})
    artist = drawn_posters(ctx, agg, picks, cfg, spec, section_picks)
    unwritten: dict[str, str] = {}

    def deliver(retry_state: RowDeliveryRetry) -> None:
        deliver_rows(
            ctx.plex,
            agg,
            picks,
            cfg,
            spec,
            sole_row=True,  # one shared row per label
            dry_run=cfg.dry_run,
            stored_labels=stored_labels,
            diff=user_report.diff,
            sections=ctx.delivery_sections,
            section_index=ctx.section_index,
            section_picks=section_picks,
            breakdown=user_report.breakdown,
            poster_artist=artist,
            order_work=order_work,
            on_write=lambda counts: emit(ctx, slug, "delivering", counts),
            on_label_stored=on_first_row,
            written_details=written_details(ctx, slug, spec.slug),
            retry_state=retry_state,
            plex_sort=plex_sort(spec),
            unwritten=unwritten,
        )

    delivered = deliver_with_retry(
        ctx, user_report, who=slug, row_slug=spec.slug, libraries=len(section_picks), deliver=deliver
    )
    if unwritten:
        user_report.left_alone[spec.slug] = " ".join(dict.fromkeys(unwritten.values()))
    if delivered:
        # Only once delivery returned: a failed row must not be saved listing picks it never wrote.
        user_report.picks = [pick for pick in picks if pick.section_key not in unwritten]
        user_report.counts.picks = len(user_report.picks)
        user_report.status = "ok"
        if unwritten and not user_report.picks:
            # "ok" is what counts a shared row as delivered, and nothing reached Plex.
            user_report.status = "skipped"
            user_report.reason = " ".join(unwritten.values())
    else:
        user_report.status = "skipped"
        user_report.reason = "The run was cancelled before this row was written."
    # A cancelled row is still offered for promotion: without it a seasonal row reads as built nowhere and is
    # hidden as out of season, so cancelling a run would take down a row that is on screen.
    return agg if picks else None
