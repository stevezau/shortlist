"""What a run records about a person's rows: the history trace and the sentences that say why a row is empty."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime

from loguru import logger

from shortlist.engine.clients.plex_pms import is_undated, section_kind
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    Candidate,
    EngineConfig,
    MediaType,
    Pick,
    RowSpec,
    Seed,
    TitleKey,
    UserProfile,
    UserRunReport,
    WatchedItem,
)
from shortlist.engine.rows.pools import list_titles
from shortlist.engine.rows.settings import is_muted
from shortlist.engine.rows.targets import target_sections
from shortlist.engine.timestamps import as_utc
from shortlist.engine.watching.history import (
    RatingsPolicy,
    group_watches,
)


def cold_origin(spec: RowSpec) -> str:
    """What a cold-start row is drawn from: "theme", "season" or "popular". The run page words itself from it."""
    if spec.theme is not None:
        return "theme"
    return "season" if spec.season is not None else "popular"


def record_cold_start_trace(
    report: UserRunReport, built: dict[tuple[MediaType, str], set[int]], origins: dict[MediaType, set[str]]
) -> None:
    """File a minimal search stage for a COLD-START user: no TMDB/Trakt search ran, so the trace has
    no gathers, and without at least one the run page shows no "How we picked" button and a cold user
    reads as skipped. One synthetic ``cold_start`` source per media kind, so each library tab shows its
    own step; the delivered-picks stage shows the titles themselves.

    Args:
        report: The person's report.
        built: (media type, library key) -> the titles their rows were built with in that library. The
            source counts the fullest library of its kind.
        origins: media type -> what those rows were drawn from (`cold_origin`).
    """
    counts: dict[MediaType, int] = {}
    for (kind, _section_key), titles in built.items():
        counts[kind] = max(counts.get(kind, 0), len(titles))
    for kind, count in counts.items():
        source = {
            "source": "cold_start",
            "status": "ok",
            "contributed": count,
            "detail": "",
            "drawn_from": sorted(origins.get(kind, ())),
        }
        report.trace.setdefault("gathers", []).append({"pool": f"{kind.value} · cold_start", "sources": [source]})


TRACE_HISTORY_SAMPLE = 40  # most recent watches to record in the trace (display only — full count is in counts)


def seeds_fed(specs: list[RowSpec], seeds_for: Callable[[RowSpec], list]) -> list:
    """Every watch that seeds one of ``specs``, once each: the widest spec's first, so its weights are the ones
    shown. A union, not the widest single set: a library split off its row (`RowPolicy.library_groups`) follows
    its own watches, which the row's own seeds can leave out."""
    seen: set[tuple[int | None, MediaType]] = set()
    fed = []
    for spec_seeds in sorted((seeds_for(spec) for spec in specs), key=len, reverse=True):
        for seed in spec_seeds:
            if (seed.tmdb_id, seed.media_type) not in seen:
                seen.add((seed.tmdb_id, seed.media_type))
                fed.append(seed)
    return fed


def record_history_trace(
    report: UserRunReport,
    history: list,
    specs: list[RowSpec],
    seeds_for,
    watched_movies: set[int],
    watched_shows: Mapping[int, tuple[int, int | None]],
    library_of_watch=lambda _item: "",
    library_of_seed=lambda _seed: "",
    ratings: RatingsPolicy | None = None,
    run_at: datetime | None = None,
    resolve_tmdb_id: Callable[[WatchedItem], int | None] | None = None,
) -> None:
    """File the history/seeds/watched stage of the trace: the most recent watches, the seeds derived
    from them (every one that seeds any of ``specs``, `seeds_fed`), and a watched summary. Display only.

    ``library_of_watch``/``library_of_seed`` resolve each item to its Plex library's display name so
    the UI can group by real library — a server can have several movie or TV libraries with custom
    names, so grouping by media type alone would be wrong. Both default to "" (unknown), which the UI
    falls back to a media-type label for.

    ``ratings`` is recorded, not applied — the seeds handed in were already filtered by it. It is
    here so a watch that did NOT become a seed can say why: a title silently missing from the seed
    list is the single hardest thing to explain about a run, and "they rated it 1 star" is the whole
    answer. It must be the SAME verdict the run filtered with, passed in rather than recomputed here:
    recomputing it from a threshold made the trace answer over the full history while the rows
    answered over their slices, so the explanation could name a title the run had kept, or stay
    silent about one it had dropped.

    Its summary is filed whole (`history.ratings`) because the OUTCOME cannot be read backwards from
    the watch list: no rated-out titles means the setting is off, or nobody rated anything low, or
    every rating on the account was tool-written and disbelieved — three very different runs that
    otherwise render as the same silence. Omitted entirely when no policy is passed, because the UI
    already degrades gracefully on a run that predates this: recording a DEFAULT there would publish
    "ratings were off" — a confident, possibly false statement — in place of "we didn't record it".

    Only ever per-person rows reach here. Shared rows are built by `run_shared` from several people's
    pooled history, deliberately without `disliked` (one person's rating must not reshape a row
    everyone sees), and file their own `history` stage, a watch tally with no ratings summary.
    """
    recent = sorted(history, key=lambda i: i.watched_at, reverse=True)[:TRACE_HISTORY_SAMPLE]
    disliked = ratings.blocked if ratings else set()
    seeds = seeds_fed(specs, seeds_for)
    # True per-library watched totals over the FULL history — NOT the recent sample. The sample is
    # time-ordered and capped, so a heavy-TV watcher's Movies tab would sample only a handful of recent
    # movies; and a per-MEDIA total can't tell two same-type libraries apart (a "Movies" and a "4K
    # Movies" library would show the same number). Each watch is resolved to its library and distinct
    # titles are counted per media type (a show's episodes share one title, so they count once).
    by_library: dict[str, dict[str, set]] = {}
    for item in history:
        bucket = by_library.setdefault(library_of_watch(item), {"movie": set(), "show": set()})
        bucket[item.media_type.value].add(item.tmdb_id if item.tmdb_id is not None else item.title)
    report.trace["history"] = {
        "total": len(history),
        "recent": [
            {
                "title": i.title,
                "media": i.media_type.value,
                "library": library_of_watch(i),
                "year": i.year,
                "watched_at": i.watched_at.isoformat() if i.watched_at else None,
                # Their own Plex rating, 0..10, and whether it is what kept this watch out of the
                # seeds. `rating` is shown whenever they gave one; `rating_blocked` is the narrower
                # claim that it ACTED — false for a rating above the threshold, for a tool-written
                # one, and whenever the feature is off.
                "rating": i.user_rating,
                # The PAIR, matching what the exclusion is keyed on — an id-only lookup here would
                # label a show "rated low" because a movie shares its TMDB number, printing a
                # confident false reason next to a title the person never rated.
                "rating_blocked": i.tmdb_id is not None and (i.tmdb_id, i.media_type) in disliked,
            }
            for i in recent
        ],
        "watched_movies": len(watched_movies),
        "watched_shows": len(watched_shows),
        "watched_by_library": {
            lib: {"movie": len(b["movie"]), "show": len(b["show"])} for lib, b in by_library.items()
        },
    }
    if ratings is not None:
        # The rating policy this run actually used — not what Settings says now. A run is read weeks
        # later, and a setting changed since would otherwise rewrite the history of what happened.
        report.trace["history"]["ratings"] = {
            "enabled": ratings.enabled,
            "threshold": ratings.threshold,
            "trusted": ratings.trusted,
            # Both counted over the WHOLE history, unlike `rating_blocked` above, which can only speak
            # for the bounded recent sample. The UI has to say which scope it is quoting: the two
            # numbers on that card do not describe the same set of titles.
            "blocked": len(ratings.blocked),
            "rated": ratings.rated,
            "rated_human": ratings.rated_human,
        }
    # How long before THIS RUN each seed was last watched. `recency_days` counts back from their newest
    # watch instead (it is what the weight decays with), so labelled "days ago" it read every seed short by
    # however long they had been away. Grouped as `derive_seeds` groups. None when nothing dates the
    # watch; absent on a direct engine call, which has no run time to count from.
    last_watched = {
        key: max(item.watched_at for item in copies) for key, copies in group_watches(history, resolve_tmdb_id).items()
    }
    run_moment = as_utc(run_at)

    def days_ago(seed: Seed) -> int | None:
        last = as_utc(last_watched.get(TitleKey(seed.tmdb_id, seed.media_type)))
        if run_moment is None or last is None or is_undated(last):
            return None
        return max(0, (run_moment - last).days)

    report.trace["seeds"] = [
        {
            "title": s.title,
            "media": s.media_type.value,
            "library": library_of_seed(s),
            "tmdb_id": s.tmdb_id,
            "weight": round(s.weight, 3),
            # What the UI says beside the bar, "watched 4x, last seen 3 days ago". The weight is the decay of
            # `recency_days` alone; `watch_count` is shown, never scored.
            "watch_count": s.watch_count,
            "recency_days": s.recency_days,
            **({"days_ago": days_ago(s)} if run_moment is not None else {}),
        }
        for s in sorted(seeds, key=lambda s: s.weight, reverse=True)
    ]


def why_no_rows(user: UserProfile, cfg: EngineConfig) -> str:
    """Plain-English reason this person had no per-person row to build.

    "Skipped" on its own reads as a bug — a beta user turned their only row into a shared row, saw
    every user skipped with no collections created, and filed it as broken (issue #3). The answer is
    always in the configuration, so say which part of it.
    """
    per_person = cfg.per_person_rows()
    if not per_person:
        shared = len(cfg.shared_rows())
        return (
            "There are no per-person rows to build. Every enabled row is a shared row, built once from "
            "what several people have watched. Add a per-person row (Rows → New row) to give people "
            "their own."
            if shared
            else "No rows are enabled, so there was nothing to build."
        )
    if not any(spec.is_for(user.plex_account_id) for spec in per_person):
        return "This person isn't in the audience of any per-person row."
    if all(is_muted(user, spec) for spec in per_person if spec.is_for(user.plex_account_id)):
        return "Every per-person row they're in is muted for this person."
    if all(spec.dormant for spec in per_person if spec.is_for(user.plex_account_id) and not is_muted(user, spec)):
        return "Their rows are out of season, so they stay hidden until their next season starts."
    return "None of this person's rows were due to rebuild in this run."


def why_nothing_rebuilt(selection: list[dict]) -> str | None:
    """Why this person's rows hold exactly what they held last night, as one sentence.

    The run page shows a carried-forward person their picks and nothing else, so a second run of the
    night reads as a run that silently did nothing — the owner's question about run #2 was literally
    "should it say because they watched nothing since the last run? it's not clear". The trace page
    has always explained it per row; this is the same answer at the level the run page asks it.

    None as soon as anything was actually rebuilt: there is then a change on the page to look at, and
    a sentence about the rows that did not move is noise. A cold-start row is `cold_start` here, not
    one of these two, so it returns None as well. So does a row taken down for being below its minimum.

    Args:
        selection: The user's `trace["selection"]` entries, one per (row, library).

    Returns:
        The sentence, or None when this person had something rebuilt.
    """
    decisions = [str(entry.get("decision") or "") for entry in selection]
    if not decisions or any(decision not in ("held_idle", "carried_forward") for decision in decisions):
        return None
    if any(entry.get("below_min") for entry in selection):
        return None
    # Counted as ROWS, which is the word the sentence uses. `selection` holds one entry per
    # (row, library), so one row spanning a movie and a TV library is two entries — counting those
    # tells someone with a single row that two of their rows did something.
    by_decision: dict[str, set[str]] = {}
    for entry in selection:
        by_decision.setdefault(str(entry.get("decision") or ""), set()).add(str(entry.get("row") or ""))
    held = len(by_decision.get("held_idle", set()))
    waiting = len(by_decision.get("carried_forward", set()))
    if not waiting:
        return "Nothing watched since their rows were last built, so last run's titles were kept."
    if not held:
        return "None of their rows were due tonight, so last run's titles were kept."
    return (
        f"Nothing was re-picked for them tonight: {waiting} {'row was' if waiting == 1 else 'rows were'} "
        f"not due to rebuild, and {held} {'was' if held == 1 else 'were'} held because they haven't "
        "watched anything since."
    )


#: What a row's titles are called, one and many, by its ``media``.
_TITLE_NOUNS = {"movie": ("film", "films"), "show": ("show", "shows"), "both": ("title", "titles")}


def _season_in_row_libraries(ctx: EngineContext, spec: RowSpec) -> set[tuple[int, MediaType]]:
    """Tonight's season's (or theme's) titles that this row's own libraries hold, of the kinds each library holds."""
    season = list_titles(ctx, spec)
    held: set[tuple[int, MediaType]] = set()
    if season is None:
        return held
    for section in target_sections(ctx.delivery_sections, spec):
        kind = section_kind(section)
        index = ctx.section_index.get(str(section.key), {})
        held |= {(tmdb_id, kind) for tmdb_id in season.ids.get(kind, frozenset()) if tmdb_id in index}
    return held


def why_season_row_empty(
    ctx: EngineContext,
    spec: RowSpec,
    *,
    seen: set[tuple[int, MediaType]] | None = None,
    audience: str = "",
    several: bool = False,
) -> str | None:
    """Plain-English reason a seasonal row built nothing tonight, naming the season — for the same reason
    `why_no_rows` exists: an empty row reported `ok` reads as a bug, and thin seasons (Mother's Day holds 2
    films on a 10,000-film server) make it routine (#137).

    Args:
        ctx: The run, for tonight's season titles and this row's libraries.
        spec: A seasonal row that ended with no picks.
        seen: A per-person row's: what this person has already watched (`zero_pct_exclusions`).
        audience: A shared row's: why its audience gave it nothing, completing "has been watched by …".
        several: This sentence is joined to another empty seasonal row's, so "this row" would not say which:
            the row is named by its season instead.

    Returns:
        The sentence, or None for a season that could not be read tonight, which is reported as that.
    """
    # An AI row (#138) reads the same way, from its theme: its empty night is not the rebuild schedule's doing.
    named = spec.theme if spec.theme is not None else spec.season
    if named is None or list_titles(ctx, spec) is None:
        return None
    season = f"{named.emoji or ''} {named.name}".strip()
    one, many = _TITLE_NOUNS.get(spec.media, _TITLE_NOUNS["both"])
    libraries = f"the {named.name} row's libraries" if several else "this row's libraries"
    held = _season_in_row_libraries(ctx, spec)
    if not held:
        return f"No {season} {many} are in {libraries}, so it had nothing to show tonight."
    if audience:
        return f"No {season} {one} in {libraries} {audience}, so it had nothing to show tonight."
    if seen is not None and held <= seen:
        return f"No {season} {many} are left for them. They've seen {f'all {len(held)}' if len(held) > 1 else 'it'}."
    return f"None of the {len(held)} {season} {many} in {libraries} could be picked for them tonight."


def why_cold_skipped(user: UserProfile, cfg: EngineConfig, specs: list[RowSpec], removed: int) -> str:
    """Plain-English reason a cold-start user got no row, for the same reason `why_no_rows` exists:
    a bare status word reads as a failure, and this one is a deliberate setting.

    Args:
        user: The person, for their history count.
        cfg: The run's config, for the threshold they fell short of.
        specs: The rows this run was going to build for them — not every row they are in.
        removed: How many COLLECTIONS this skip deleted — a delta measured across it, never a total,
            since the muted/retired sweep appends to the same diff earlier in the run. A row lives in
            one collection per library, so this counts copies, and it is 0 for a row that was left
            alone (unrenderable title, no ledger key) or that had nothing on Plex to begin with.
    """
    # Scoped to THIS run's rows, not "every row they're in": each row has its own cron, so a
    # scheduled run usually carries one, and their other rows build on their own schedules.
    one_row = len(specs) == 1
    removal = ""
    if removed:
        copies = "copy" if removed == 1 else "copies"
        was = "was" if removed == 1 else "were"
        removal = f", so {removed} {copies} of {'it' if one_row else 'them'} already on Plex {was} removed"
    return (
        f"Not enough watch history yet: {len(user.history)} of {cfg.min_history} titles. "
        f"The {'row' if one_row else f'{len(specs)} rows'} due in this run "
        f"{'is' if one_row else 'are'} not built until then{removal}. "
        f"{'It is' if one_row else 'They are'} built once this person has {cfg.min_history} watched titles."
    )


def log_row_provenance(
    user: UserProfile,
    spec: RowSpec,
    section,
    picks: list[Pick],
    pool: list[Candidate],
    too_loose: list[Candidate],
    wanted: int,
) -> None:
    """Explain a finished row in the log: what went in, and what was rejected as too loose.

    A beta user reported a medical-drama row full of fantasy, and answering "why?" meant querying
    TMDB by hand — nothing in the log said where any pick came from or how strong the claim was. One
    DEBUG block per row makes the same question answerable from a downloaded log.
    """
    label = f"{user.username}/{spec.slug}@{getattr(section, 'title', '?')}"
    if not picks:
        logger.debug("{}: no picks — {} candidates, none worth delivering", label, len(pool))
        return
    logger.debug("{}: {} picks from {} candidates (row size {})", label, len(picks), len(pool), wanted)
    for pick in picks:
        logger.debug(
            "  #{} {} — {} · {} · affinity {:.2f}",
            pick.rank,
            pick.title,
            f"seed {pick.seed_title}" if pick.seed_title else "no seed",
            "+".join(pick.sources) or "source not recorded",
            pick.affinity,
        )
    if len(picks) < wanted:
        # The row is deliberately short: the floor kept the tail out. Say so, or it reads as a bug — a short
        # row is the floor working, not the pipeline failing. A title carried from an earlier night can be
        # below the floor and still in the row, so it is not named as rejected.
        delivered = {p.key for p in picks}
        rejected = [c for c in too_loose if c.key not in delivered]
        logger.info(
            "{}: row is {} short of {} — {} candidate(s) were too loosely related to deliver{}",
            label,
            wanted - len(picks),
            wanted,
            len(rejected),
            f" (closest rejected: {max(rejected, key=lambda c: c.affinity).title})" if rejected else "",
        )
