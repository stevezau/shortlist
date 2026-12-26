"""Whether a row rebuilds tonight or reuses what it holds: refresh nights, the idle hold, a moved seed and the
recipe that says its settings changed."""

from __future__ import annotations

import hashlib
import zlib
from datetime import datetime

from shortlist.engine.models import (
    BlockedSeed,
    Candidate,
    EngineConfig,
    MediaType,
    Pick,
    RowSpec,
    UserProfile,
)
from shortlist.engine.rows.placeholders import names_a_seed
from shortlist.engine.rows.pools import RowPolicy
from shortlist.engine.rows.settings import effective_cold_start, effective_max_seeds, effective_seed_window
from shortlist.engine.rows.titles import named_seed_pick, resolve_row_template
from shortlist.engine.themes import seasons as seasons_mod
from shortlist.engine.themes.themes import theme_content_hash
from shortlist.engine.timestamps import as_utc


def is_refresh_night(row_slug: str, owner_slug: str, run_day: int, refresh_days: int) -> bool:
    """Whether this row rebuilds today, vs redelivering last run's picks unchanged.

    ``refresh_days`` IS the cadence, in days: 0 = never refresh once built (a frozen, pinned row),
    1 = every night, N = every N days.

    A per-(row, owner) phase — a STABLE crc32, never Python's per-process-salted ``hash`` — spreads
    refreshes across the cycle so the whole server never re-curates (and re-writes to Plex) on one
    night. ``run_day <= 0`` (direct engine calls and tests, which pass no day) always refreshes.
    """
    if run_day <= 0:
        return True
    if refresh_days <= 0:
        return False
    if refresh_days == 1:
        return True
    phase = zlib.crc32(f"{row_slug}|{owner_slug}".encode()) % refresh_days
    return run_day % refresh_days == phase


def held_for_idle(
    prior: list[Pick],
    last_watch: datetime | None,
    run_at: datetime | None,
    hold_days: int,
) -> bool:
    """Whether to skip this row's refresh night because its owner has watched nothing since it was
    last built — the per-person half of the cadence (issue #109).

    ``refresh_days`` asks "is it this row's night?"; this asks "is there anything new to say?". A
    row rebuilt against an unchanged watch set spends a real Plex membership write (16.5s per
    collection on a large TV library) to swap its weakest third for titles chosen from the same
    taste, on behalf of someone who has not watched anything since.

    A HOLD, never a freeze. ``hold_days`` is the CEILING: past it the row rebuilds however idle the
    person is. Without that bound this would do the opposite of what it is for — the row nobody
    watches is the one that most needs to look different when they next open Plex, and freezing it
    is how it stays unclicked for ever.

    Four things read as "not held", all of them falling back to the plain cadence rather than
    inventing behaviour:

    * ``hold_days <= 0`` — the setting is off, which is the default on every install.
    * no ``prior`` — a first build has nothing to hold, and holding would deliver an empty row.
    * no ``run_at`` — direct engine calls and tests pass none, exactly as they pass no ``run_day``,
      and ``is_refresh_night`` treats that as "always refresh". The two have to agree.
    * no ``built_at`` on any prior pick — picks written before the stamp existed. Same convention as
      ``recipe``: unknown never forces a decision. Holding on unknown would silently freeze every
      row on every server for the ceiling's length the moment this shipped.

    The row is as old as its NEWEST stamp. A row's picks normally share one, but a carry-forward
    night can pad in a title that left the library and a half-written run can mix two — taking the
    oldest would rebuild a row that was in fact just built.

    Args:
        prior: last run's still-valid picks for this row+library, carrying their ``built_at`` stamps.
        last_watch: the most recent thing this person watched, or None if they have watched nothing.
        run_at: when this run started; None on direct engine calls.
        hold_days: the ceiling in days, 0 = off.

    Returns:
        True to skip tonight's refresh and redeliver the row unchanged.
    """
    if hold_days <= 0 or run_at is None or not prior:
        return False
    built = max((as_utc(p.built_at) for p in prior if p.built_at is not None), default=None)
    if built is None:
        return False
    # CALENDAR days, the unit `is_refresh_night` counts in (`date.toordinal()`). An exact 24-hour
    # multiple would make the two halves of one decision disagree about what a day is: a run starting
    # even two minutes earlier in UTC than the one that stamped the row would not expire the ceiling
    # that night, and a local-time cron springing forward does that to every row at once, once a year.
    if (as_utc(run_at).date() - built.date()).days >= hold_days:
        return False
    watched = as_utc(last_watch)
    return watched is None or watched <= built


def reusable_prior(
    prior: list[Pick],
    kind: MediaType,
    sec_idx: dict[int, int],
    watched: set[tuple[int, MediaType]],
    pct: float,
    *,
    keep_watched: bool = False,
    started: frozenset[tuple[int, MediaType]] = frozenset(),
    recently_finished: frozenset[tuple[int, MediaType]] = frozenset(),
    season: seasons_mod.SeasonTitles | None = None,
) -> list[Pick]:
    """Last run's picks for this library still valid to redeliver, in their original rank order: right
    media type, still in the library, and — for a 0%-watched row — not since watched.

    "Watched" here is whatever `RowPolicy.zero_pct_exclusions` says, which since 1.2 means STARTED,
    not merely finished. Without that, a show someone began after the last run kept its place in
    their row until the next rebuild — however long that row's `refresh_days` cadence is.

    ``keep_watched`` exempts a REWATCH row from that last rule. Its picks are already-finished titles
    by design, so the 0%-row filter discarded every one of them — and since a rewatch row inherits the
    default `watched_pct` of 0.0, that was the normal case, not an edge one. The row then never took a
    carry-forward branch at all: its `refresh_days` was inoperative, the anti-immediate-repeat guard never
    ran, and it re-wrote to Plex on nights nothing had changed.

    ``started`` drops shows the person has begun, and is checked at EVERY `pct`, unlike the rule
    above. A rewatch row passes the shows begun and not finished (`rewatchable_titles`), so a carried
    pick that no longer qualifies leaves. An "only series they haven't started" row above 0% took no
    filter at all here — and above 0% is exactly the configuration the row editor recommends for it
    ("this only changes anything if you've allowed already-watched titles above"). So the row went on
    showing a series they had since started, for up to a fortnight, in its documented setup.

    ``recently_finished`` is a rewatch row's cooldown, also checked at every `pct`. A pick they have
    just watched again leaves the row tonight rather than at its next rebuild: the cooldown promises
    not to show them what they finished last night, and that includes a title the row led them to.

    ``season`` is a seasonal row's season as read tonight: a pick the list no longer holds leaves the row
    now, since only a new season forces a rebuild.
    """
    out: list[Pick] = []
    for p in prior:
        if p.media_type is not kind or p.tmdb_id not in sec_idx:
            continue
        if pct <= 0 and not keep_watched and p.key in watched:
            continue
        if p.key in started or p.key in recently_finished:
            continue
        if season is not None and not season.contains(p.tmdb_id, p.media_type):
            continue
        out.append(p)
    return out


def title_names_a_watch(spec: RowSpec, user: UserProfile, config: EngineConfig) -> bool:
    """Whether this row's TITLE claims a particular watch, and so has to keep answering to it.

    Reads the EFFECTIVE template, not `spec.name_template`. The DEFAULT row's own column is blank on
    purpose — its title comes from the global `row.name_template`, which is what the wizard and
    Settings edit (`context_builder`) — so testing the column alone answered "no" for the one row
    every new install starts with, and the wizard offers "Because you watched {top_seed}" for
    exactly that row. It was then neither forced nightly nor rebuilt when its seed moved: the row
    kept a title naming a watch it was no longer built from, which is the whole bug this guards
    (issue #57). Worse, the editor computes the same claim from the effective name, so it HID the
    cadence control and promised "every night" for a row the engine refreshed every eight days.

    A library with no seed of its own borrows the ROW's (issue #84), and that borrowed title is
    outside this guard: the question "does this library's pool still lead with the seed the row is
    named after" is not the question being asked when the name came from another library's picks.
    Such a collection can therefore be renamed when the OTHER library's seed rotates, while its own
    contents are carried forward — the title then names a watch nothing in that collection was built
    from, which is exactly what this guard exists to prevent, one library over.

    `resolve_row_template` is the single source of truth for that precedence, and delivery renders
    the delivered title through it too — so this now asks the same question the title answers.
    """
    return names_a_seed(resolve_row_template(spec, user, config))


def has_seed_moved(
    spec: RowSpec,
    prior_valid: list[Pick],
    sub: list[Candidate],
    user: UserProfile,
    config: EngineConfig,
    lead_tmdb_id: int | None = None,
) -> bool:
    """Whether a row NAMED after its seed is now built from a different one than last run's picks.

    A `{top_seed}` title renders from the LOWEST-RANKED pick's ``seed_title`` (``render_row_name``
    takes ``min(picks, key=rank)``, never ``picks[0]`` — display order is not rank), and the
    refresh branch always carries pick #1 forward — so without this the title stays pinned to the seed
    of the very FIRST build while later refreshes quietly fill the row's tail from newer watches. The
    row then claims "Because you watched X" over contents mostly chosen for something else, which is
    exactly what a one-seed row exists to prevent (measured on a real run: history seeded only by
    Fargo still delivered "Because you watched Chernobyl").

    Keyed on the NAME making the claim, not on a seed budget, so the two-seed `media=both` named row
    is covered too. Rows that name no seed keep the cheap carry-forward — re-deriving them on every
    seed drift would turn a normal 30-seed row's refresh into a near-total rebuild.

    Note what this does NOT promise above one seed. It asks whether the POOL still leads with the
    named seed; the title renders from the best-matching DELIVERED pick (`render_row_name` takes the
    lowest `rank`). Re-ranking survivors against newcomers can hand the lead to a differently-seeded
    newcomer while the pool's own top seed never moved, and the row then renames itself to match. That
    is the title correctly following its lead rather than a stale claim — the two only diverge above
    one seed, where a `{top_seed}` row already names its strongest watch while holding others.
    """
    if not title_names_a_watch(spec, user, config) or not prior_valid or not sub:
        return False
    # Both sides skip UNSEEDED entries, as the title does (issue #133). Read as they stood, a row led by
    # a discover or web-search pick compared "no seed" with "no seed", never saw its seed move, and kept
    # carrying the old watch's picks — and its name — forward every night; and a row whose seed was
    # unchanged but had an unseeded pick on only ONE side read that as a move and rebuilt every night.
    named = named_seed_pick(prior_valid)
    if named is None:
        # No pick last run carried a seed, so the title named the watch the row was BUILT from — the lead
        # seed stamped on every pick (issue #133). Compare that with tonight's (`lead_tmdb_id`).
        was = prior_valid[0].lead_seed_tmdb_id
        if was is None:
            # Unknown: a cold-start row (the cold-start fill stamps nothing), or one written before the stamp
            # existed. It follows no watch, so it moved the night its pool first follows one — as 1.9.2 read
            # "no seed" against a seeded pool. Kept, most of it would be carried forward under a new
            # "Because you watched X" title. A pool that still follows no watch (nor a library with no watch
            # of its own) is not a move, so neither rebuilds every night; once rebuilt, the row is stamped.
            return lead_tmdb_id is not None and any(c.naming_seed for c in sub)
        return was != lead_tmdb_id
    current = next((c.naming_seed for c in sub if c.naming_seed), None)
    return named.seed_tmdb_id != (current.tmdb_id if current else None)


#: How `row_recipe` starts its season part.
_RECIPE_SEASON = "season="


#: How `row_recipe` starts its theme part.
_RECIPE_THEME = "theme="


_RECIPE_OVER_TIME = "over_time="


def _digest(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=8).hexdigest()


def _blocked_repr(blocked: set[BlockedSeed]) -> bytes:
    """One stable spelling of a block set. A set of bare ids spells as a sorted list of ints, the form stored
    recipes already hold, so it does not rebuild their rows."""
    return repr(sorted(blocked, key=lambda b: (b, "") if isinstance(b, int) else (b[0], b[1]))).encode()


def row_recipe(policy: RowPolicy, spec: RowSpec) -> str:
    """A fingerprint of the settings that decide a row's CONTENTS, for change detection.

    Freshness exists to suppress churn when nothing has changed — not to delay a change the owner
    deliberately made. Without this, editing a setting that decides which titles a row holds waits
    behind that cadence, which is indistinguishable from the setting not working. `has_seed_moved` sets the
    precedent — the row's premise changed, so rebuild it.

    Contents only. `pick_order` decides presentation and `refresh_days` is the cadence itself, so
    neither belongs here: reordering a row must not force a rebuild, and changing the cadence must
    not trigger the very rebuild the cadence is there to schedule. Row NAME, poster and placement are
    likewise excluded — they change what a row looks like, never which titles are in it.

    EFFECTIVE values, not stored ones, so raising a global invalidates every row that inherits it.

    Includes this person's BLOCKED SEEDS, which are a fact about them rather than about the row — but
    they decide contents just as squarely as the row's own dials: without it a held row (the idle hold)
    goes on being built from, and named after, the watch they explicitly rejected until they watch
    something or the ceiling expires.

    Appended only when the set is NON-EMPTY, so the fingerprint of the 99% of people who have blocked
    nothing carries no component for it. An unconditional component would mismatch every stored recipe
    and rebuild every row at once, the churn the cadence exists to prevent.

    Their EXCLUDED GENRES are in it for the same reason, and on the same terms: only when they have some.

    HASHED, not listed: `picks.recipe` is `String(128)` and a bare list passes that at about nine
    blocked seeds (60 of them measured 472 chars). SQLite doesn't truncate, so a list is harmless
    today — but on a backend that does, two different block sets would collide into one fingerprint,
    which is a settings change that silently never rebuilds. A fixed-width digest cannot.
    """
    blocked = policy.user.blocked_seeds
    excluded_genres = sorted({g.lower() for g in policy.user.excluded_genres})
    return "|".join(
        str(part)
        for part in (
            spec.media,
            ",".join(sorted(str(k) for k in spec.library_keys)),
            ",".join(policy.effective_sources(spec)),
            policy.effective_recency(spec),
            policy.effective_watched_pct(spec),
            bool(spec.rewatch),
            bool(spec.unstarted_only),
            effective_max_seeds(spec, policy.cfg.max_seeds),
            effective_seed_window(spec),
            effective_cold_start(spec, policy.cfg),
            *((_digest(_blocked_repr(blocked)),) if blocked else ()),
            *((f"nogenre={_digest(repr(excluded_genres).encode())}",) if excluded_genres else ()),
            # Rewatch rows only, for the same reason the blocked seeds are conditional: an unconditional
            # part would mismatch every other row's stored recipe and rebuild the server on the night
            # this shipped. Rewatch rows DO rebuild once, which is what they need — they were broken.
            *((f"cooldown={spec.rewatch_cooldown_days}",) if spec.rewatch else ()),
            # Seasonal rows only, again so no other row's recipe changes. The season's DAY is in it, so a
            # new season — or next year's Christmas — rebuilds the row rather than carrying last one's
            # picks forward, cadence and idle hold notwithstanding. A custom season adds its sources'
            # hash (#137), so editing them rebuilds its rows; a built-in has none, so its part is unchanged.
            *(
                (
                    f"{_RECIPE_SEASON}{spec.season.built_for}"
                    + (f"#{spec.season.content_hash}" if spec.season.content_hash else ""),
                )
                if spec.season
                else ()
            ),
            # AI web search rows with instructions only, so no other row's recipe changes (#138). Editing
            # the instructions, or the server-wide text a row inherits, rebuilds that row.
            *(
                (f"guide={policy.effective_guidance(spec).fingerprint()}",)
                if not policy.effective_guidance(spec).is_builtin
                else ()
            ),
            # Rows with a length, year or rating limit only, so no other row's recipe changes (#138).
            *((f"limits={spec.limits().fingerprint()}",) if spec.limits().active else ()),
            # AI rows only (#138): the theme's contents, so editing them rebuilds the row while renaming it
            # only renames it.
            *((f"{_RECIPE_THEME}{spec.theme.slug}#{theme_content_hash(spec.theme)}",) if spec.theme else ()),
            # Only when a control is set (#138): rows without one keep their recipe byte for byte.
            *((f"{_RECIPE_OVER_TIME}{spec.over_time.fingerprint()}",) if spec.over_time.active else ()),
        )
    )


def recipe_season(recipe: str) -> str:
    """The season a stored recipe's picks were built for, as `RowSeason.built_for` renders it.

    Args:
        recipe: A `row_recipe` fingerprint as stored with the picks.

    Returns:
        ``slug@anchor`` without the custom season's source hash, or "" when the recipe names no season (the
        row was not seasonal when it was built).
    """
    for part in recipe.split("|"):
        if part.startswith(_RECIPE_SEASON):
            return part.removeprefix(_RECIPE_SEASON).split("#", 1)[0]
    return ""
