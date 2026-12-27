"""What one row's settings resolve to: each ``effective_*`` value, whether it shows today and who builds it."""

from __future__ import annotations

import zlib
from datetime import date, datetime

from shortlist.engine.models import (
    EngineConfig,
    RowSpec,
    UserProfile,
)
from shortlist.engine.rows.placeholders import names_a_seed
from shortlist.engine.themes import seasons as seasons_mod


def effective_row_sources(spec: RowSpec, default_sources: list[str]) -> tuple[str, ...]:
    """The candidate sources a row actually gathers from, sorted (so identical sets share one pool).

    A row uses its own ``candidate_sources`` or the global default — the setting is the single source
    of truth for every row, shared or per-person. ``llm_web`` (a live web search + an LLM call) finds
    taste matches TMDB-similar misses. It is gated by ``_web_search_capable`` (needs a curator + a search
    backend), and is OFF unless it's in the sources list — remove it there to control the per-person
    Exa/LLM cost.
    """
    sources = spec.candidate_sources or default_sources
    if spec.seasons or spec.theme is not None or getattr(spec, "agent", None) is not None:
        # An AI row (#138) is filled from its theme in code, so it never pays for a web search either.
        # Not on a seasonal row (discussion #124). Web search asks "what to watch if you liked X" per
        # watched title, which is not seasonal, so nearly everything it proposed — and was paid for —
        # would be filtered out of the season. The row editor says so beside the sources.
        sources = [source for source in sources if source not in ("llm_web", "ai_similar")]
    if spec.theme is not None or getattr(spec, "agent", None) is not None:
        sources = [source for source in sources if source != "library_similar"]
    return tuple(sorted(sources))


def effective_max_seeds(spec: RowSpec, default_max_seeds: int) -> int:
    """How many watched titles seed this row: its own budget, else the run's.

    Module-level so every caller resolves it the same way: the same expression inlined twice is how two
    "identical" fallbacks drift apart. (A shared row has no seed budget: it is built from watch counts.)
    """
    return spec.max_seeds if spec.max_seeds is not None else default_max_seeds


def wide_taste_applies(
    spec: RowSpec, *, favourite_count: int, older_count: int, default_sources: list[str], default_max_seeds: int
) -> bool:
    """Whether a per-person row's AI web search is told the person's whole viewing profile (#152).

    Pure, so a run (`RowPolicy.uses_wide_taste`) and the history-mix endpoint decide it identically.
    """
    return (
        (favourite_count > 0 or older_count > 0)
        and "llm_web" in effective_row_sources(spec, default_sources)
        and effective_max_seeds(spec, default_max_seeds) != 1
    )


def effective_cold_start(spec: RowSpec, cfg: EngineConfig) -> str:
    """What this row does for a cold-start user: ``"popular"`` (top-rated fallback) or ``"skip"``.

    Row first, then the run's default — the same direction every other inheritable row setting
    resolves in. Anything unrecognised reads as ``"popular"``, so a bad value can only ever leave the
    pre-existing behaviour in place; it can never silently delete somebody's row.
    """
    value = spec.cold_start if spec.cold_start is not None else cfg.cold_start
    return "skip" if value == "skip" else "popular"


def row_is_shown(show_days: list[int] | None, now: datetime) -> bool:
    """Is a row carrying this day schedule shown on ``now``'s date? (issue #102)

    The whole of "When it appears" reduces to this one answer, and it is deliberately the ONLY place
    a weekday is interpreted. Takes ``now`` rather than reading the clock so it stays pure — the
    engine never looks at a clock, and the server evaluates this once when it builds each row's spec.

    Args:
        show_days: ISO weekdays (1=Monday .. 7=Sunday) the row is shown on. Empty/None -> every day,
            which is what every row carries after the upgrade migration, so an upgrade changes
            nothing.
        now: The moment to judge, in the server's local time — the same clock every other Shortlist
            schedule runs on.

    Returns:
        True if the row should be on its configured surfaces today.
    """
    # `not show_days` rather than `is None`: an empty list and a missing value mean the same thing,
    # and the safe reading of "no schedule" is the one that SHOWS the row. There is deliberately no
    # way to spell "never" here — that is what switching the row off is for.
    return not show_days or now.isoweekday() in show_days


def row_shown_today(
    show_days: list[int] | None,
    season_slugs: list[str] | None,
    lead_days: int,
    after_days: int,
    now: datetime,
    *,
    catalogue: seasons_mod.Catalogue,
) -> bool:
    """Is a row on its surfaces on ``now``'s date, by its day schedule AND its seasons? (#102, #124)

    The one place the two combine. A seasonal row is hidden outside its seasons whatever its days say,
    and inside a season its days narrow it further. A row with no seasons answers exactly as
    ``row_is_shown``, so every existing row is unchanged.
    """
    if not row_is_shown(show_days, now):
        return False
    return (
        not season_slugs
        or seasons_mod.shown_on(season_slugs, lead_days, after_days, now.date(), catalogue=catalogue) is not None
    )


def effective_seed_window(spec: RowSpec) -> int:
    """How many recent watches this row may cycle between. 1 = always the most recent.

    No global to inherit, unlike `max_seeds`: whether a row rotates is part of what that row is.
    """
    return max(1, spec.seed_window or 1)


def follows_a_watch(spec: RowSpec, template: str) -> bool:
    """Whether this row is about one watch: its title names it (``{top_seed}``), or it cycles between
    several. ``template`` is the title template the row resolves to."""
    return names_a_seed(template) or effective_seed_window(spec) > 1


def effective_refresh_days(spec: RowSpec, template: str, cfg: EngineConfig) -> int:
    """How often this row re-selects its titles, in days — forced to nightly for a row that follows a watch.

    Such a row is ABOUT recency: at the default of 8 days it re-checks its seed barely once a week, so it goes
    on claiming "Because you watched X" long after the person moved on, and a cycling row advances a step a
    fortnight instead of a day.

    Forced rather than merely defaulted, and forced over an explicit stored value too, because the row editor
    HIDES the cadence control for these rows — honouring a slow value someone saved before that would leave a
    row stuck with nothing in the UI to explain it or undo it.
    """
    if follows_a_watch(spec, template):
        return 1
    return spec.refresh_days if spec.refresh_days is not None else cfg.refresh_days


def effective_idle_hold_days(spec: RowSpec, cfg: EngineConfig) -> int:
    """How long this row may wait out an idle owner, in days: its own ceiling, else the run's.

    Forced to 0 — never held — for a row that CYCLES its seed (``seed_window > 1``). That rotation
    advances one step per refresh night by design and is driven by the cadence, not by new watches,
    so holding it does not delay a rebuild, it stops the feature. ``effective_refresh_days`` forces
    the same row to nightly for the mirror-image reason.

    A ``{top_seed}`` row is deliberately NOT forced off, though it is forced to a nightly cadence.
    That forcing exists so the row keeps answering to the watch its title names — and ADDING a watch
    is the only way to move the seed forward, so someone who has watched nothing cannot have done it.
    This is also the row the wizard creates on every install, so excluding it would leave the setting
    with almost nothing to act on.

    An UN-watch is the exception, and it is handled where the hold is decided rather than here: it
    moves ``last_watch_at`` backwards, which reads as idle, so ``has_seed_moved`` is checked alongside
    ``recipe_changed`` and outranks the hold.

    ``is not None``, not truthiness: a stored 0 means "always rebuild this row on cadence", which a
    truthiness test would silently replace with a high global.

    Shared rows need no guard here: ``_shared_row`` is a separate builder that never reaches this
    function, and "has their owner watched anything" is not a question a row with no single owner can
    answer. The row editor hides the control for them to match, not to enforce.
    """
    if effective_seed_window(spec) > 1:
        return 0
    return spec.idle_hold_days if spec.idle_hold_days is not None else cfg.idle_hold_days


def run_year(run_day: int) -> int:
    """The calendar year this run belongs to — what "how old is this title" is measured against.

    Derived from ``run_day`` rather than read from the clock so ranking stays reproducible and the
    whole run agrees with itself: a run that starts at 23:59 on 31 December must not age half the
    roster's candidates against one year and half against the next.

    ``run_day`` is 0 for a direct engine call (the server always sets it). Falling back to today
    rather than to 0 keeps the setting working for CLI and library callers — `recency_factor` reads
    a 0 as "no opinion", which would have made this silently do nothing there.
    """
    return date.fromordinal(run_day).year if run_day > 0 else date.today().year


def seed_cycle_offset(row_slug: str, owner_slug: str, run_day: int) -> int:
    """Which step of the cycle a row is on tonight.

    A STABLE crc32 phase, never Python's per-process-salted ``hash`` — the same reasoning as
    ``is_refresh_night``: a phase that moved every restart would re-pick the seed on every run and
    rebuild the row each time. Adding the phase to the day staggers people, so a server does not
    re-derive every cycling row on the same night.
    """
    return run_day + zlib.crc32(f"{row_slug}|{owner_slug}".encode())


def effective_recency(spec: RowSpec, cfg: EngineConfig) -> float:
    """How much this row weights a title's release date: its own value, else the run's.

    Module-level for exactly the reason ``effective_max_seeds`` is.

    ``is not None``, not truthiness: a stored 0.0 is a choice ("ignore release date on THIS row"),
    not an absent one, and collapsing the two is what makes a high global silently win.
    """
    return spec.recency if spec.recency is not None else cfg.recency


def effective_recent_count(spec: RowSpec, cfg: EngineConfig) -> int:
    """How many recent watched titles the web-search source searches for this row: its own budget,
    else the run's. Module-level for the same reason as ``effective_max_seeds``; a per-person override
    is layered on top of it by ``RowPolicy.effective_recent_count``.
    """
    return spec.recent_count if spec.recent_count is not None else cfg.recent_count


def effective_favourite_count(spec: RowSpec, cfg: EngineConfig) -> int:
    """How many long-time favourites the web-search source searches for this row: its own, else the run's."""
    return spec.favourite_count if spec.favourite_count is not None else cfg.favourite_count


def effective_older_count(spec: RowSpec, cfg: EngineConfig) -> int:
    """How many older watches the web-search source searches for this row: its own, else the run's."""
    return spec.older_count if spec.older_count is not None else cfg.older_count


def rows_as_seen_by(cfg: EngineConfig, user: UserProfile) -> list[RowSpec]:
    """Every per-person row with this person's own theme, so a sibling row claims the title it really wears (#121)."""
    return [spec.for_person(user.slug) for spec in cfg.per_person_rows()]


def is_muted(user: UserProfile, spec: RowSpec) -> bool:
    override = user.row_overrides.get(spec.slug)
    return bool(override and override.muted)


def wants_row(user: UserProfile, spec: RowSpec) -> bool:
    """Whether this person gets this row at all: in its audience and not muted. Scope and season are separate."""
    return spec.is_for(user.plex_account_id) and not is_muted(user, spec)


def builds_anything_for(user: UserProfile, cfg: EngineConfig) -> bool:
    """Whether this run will build any per-person row for this person.

    The conditions `run_user` applies before it does any work — in the audience, not muted, in this
    run's scope and in season. Public because the server needs the answer BEFORE the run, to
    skip pre-filling watch history for someone the engine would only skip: a whole per-user PMS read
    saved. The gate belongs to the engine, so the server asks rather than keeping its own copy —
    a second copy is a rule that drifts silently the next time this one changes.

    Shared rows are excluded on purpose: they are built once for the server, not per person, so
    nobody's history is read on their account.
    """
    return any(wants_row(user, spec) and cfg.should_build(spec) and not spec.dormant for spec in cfg.per_person_rows())
