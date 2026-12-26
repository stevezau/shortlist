/**
 * Row length (title count) bounds, shared by every place a row size is chosen (settings, rows,
 * wizard, per-user override). A free number in this range — the server enforces the same bounds from
 * `MIN_ROW_SIZE`/`MAX_ROW_SIZE` in shortlist/engine/models.py, which all three of its validators
 * (`row.size`, `CollectionIn.size`, `RowOverridePatch.row_size`) import rather than restate.
 *
 * These two are the authority's mirror, not a second opinion: `tests/unit/repo/test_web_constant_parity.py`
 * reads this file and fails if either side moves alone. The candidate pool (`EngineConfig.candidates_pre_rank`)
 * is twice the ceiling, not equal to it, so a row at the maximum still has candidates to spare on a refresh.
 */
export const ROW_SIZE_MIN = 5;
export const ROW_SIZE_MAX = 40;
export const ROW_SIZE_DEFAULT = 15;

/** Bounds of the number fields: the server's own, from shortlist/engine/models.py (test_web_constant_parity.py). */
export const MIN_RECENT_COUNT = 1;
export const MAX_RECENT_COUNT = 25;
export const MAX_PAST_COUNT = 10;
export const MIN_ROW_MAX_SEEDS = 1;
export const MIN_GLOBAL_MAX_SEEDS = 5;
export const MAX_MAX_SEEDS = 100;
export const MIN_MIN_HISTORY = 1;
export const MAX_MIN_HISTORY = 100;
export const MAX_RUNTIME_MINUTES = 600;
export const MIN_TITLE_YEAR = 1850;
export const MAX_TITLE_YEAR = 2200;
export const MAX_REQUESTS_PER_RUN = 100;

/** The longest row name and request tag pattern the server takes (`rows/editing.py`'s `max_length`). */
export const ROW_NAME_MAX = 255;
export const TAG_PATTERN_MAX = 128;

/**
 * What the row editor seeds a row's own counts with before settings load. MUST equal
 * `recommendations.recent_count` and `recommendations.max_seeds` in settings_store.py, pinned by
 * test_web_constant_parity_row_seeds.py.
 */
export const RECENT_COUNT_DEFAULT = 10;
export const MAX_SEEDS_DEFAULT = 30;

/** A saved secret always reads back as these dots, never the real value. */
export const REDACTED = "•••••";

/**
 * The seeded "Picked for You" row. Its name and size come from the global Settings, so the UI must
 * neither offer nor advertise per-row versions of those two on it. Its sources, libraries and
 * audience ARE its own, like any other row.
 */
export const DEFAULT_ROW_SLUG = "picked";

/**
 * The already-watched cap, as a whole percentage of the row that may be things the person has
 * already watched. 0 = all fresh (the default), 100 = no filtering. Stored as a 0..1 fraction; the
 * UI works in whole percent.
 *
 * What "already watched" means depends on where the slider sits, and the two are worth keeping
 * straight because the difference was a real bug:
 *
 *   - at 0 it means TOUCHED — a movie they've seen, or a show they've watched any of. This matches
 *     Plex's own answer, which marks a show watched from its first episode.
 *   - above 0 it is a ceiling on FINISHED titles, where a show counts once they're most of the way
 *     through it. The cap needs a definite line for "N% of the row" to mean anything.
 */
export const WATCHED_PCT_DEFAULT = 0;

/** Human sentence describing a given whole-percent cap, for helper text under the control. */
export function watchedPctDescription(pct: number): string {
  if (pct <= 0)
    return "Only fresh picks: nothing they’ve watched, including shows they’ve only started.";
  if (pct >= 100)
    return "No filtering. Watched titles can fill the whole row.";
  return `Up to ${pct}% of the row may be things they’ve finished; the rest stays fresh. Shows they’ve only started still count as fresh here.`;
}

/** Terse label for a row card's "this row overrides the watched cap" badge (fraction → percent). */
export function watchedBadgeLabel(pct: number): string {
  const whole = Math.round(pct * 100);
  if (whole <= 0) return "Watched: all fresh";
  if (whole >= 100) return "Watched: no filter";
  return `Watched: ≤${whole}%`;
}

/**
 * The REFRESH CADENCE, in days — how often a row re-picks its titles, not a nightly shuffle. 0 =
 * never refresh once built (frozen/pinned), 1 = every night, N = every N days. On a refresh the
 * strongest ~two-thirds stay and the weakest third is swapped for new picks; other nights the row is
 * reused unchanged (no re-curation, no Plex write).
 *
 * 8 rather than 7 because 8 is exactly what the former `freshness` default of 50% resolved to, and
 * migration 0065 must not shift the cadence of a server that never set it. MUST equal
 * `recommendations.refresh_days` in settings_store.py — pinned by test_web_constant_parity.py.
 */
export const REFRESH_DAYS_DEFAULT = 8;

/**
 * The IDLE CEILING, in days — how long a row may wait when the person it belongs to has watched
 * nothing since it was last built. 0 = off, which is what every install ships with and what an owner
 * comes back to set it to. Shares `MAX_REFRESH_DAYS` with the cadence above:
 * same units, same bounds, same server-side validator.
 *
 * MUST equal `recommendations.idle_hold_days` in settings_store.py — pinned by
 * test_web_constant_parity.py.
 */
export const IDLE_HOLD_DAYS_DEFAULT = 0;

/**
 * Slowest cadence the form accepts. A validation bound, not a behaviour cap — MUST equal
 * `MAX_REFRESH_DAYS` in shortlist/engine/models.py. The old percent could not express anything
 * slower than a fortnight; a monthly row is now simply "30".
 */
export const MAX_REFRESH_DAYS = 365;

/** Human sentence describing a cadence in days, for helper text under the control. */
export function refreshDaysDescription(days: number): string {
  if (days <= 0)
    return "Frozen: the row never changes after it is built.";
  if (days === 1)
    return "Titles refresh every night: the strongest two-thirds stay and the rest are swapped for new picks. Most variety, most writes to Plex.";
  return `Titles refresh every ${days} days: keeps the strongest two-thirds and swaps the rest for new picks. On other nights the row stays as it is.`;
}

/** Terse label for a row card's "this row overrides the cadence" badge. */
export function refreshDaysBadgeLabel(days: number): string {
  if (days <= 0) return "Titles refresh: never";
  if (days === 1) return "Titles refresh: nightly";
  return `Titles refresh: every ${days} days`;
}

/**
 * "Recent releases" — how much a title's RELEASE DATE counts when ranking it, as a whole
 * percentage. 0 = ignore age (how ranking worked before this existed), 100 = every
 * RECENCY_HALF_LIFE_YEARS of age halves a title's weight, -100 = older titles gain a bounded boost
 * (#174). Stored as a -1..1 fraction; UI is percent.
 *
 * Not the refresh cadence, despite living beside it in the same card. That is how OFTEN a row
 * re-picks. This is a PREFERENCE — which titles win when it does. A row can rebuild nightly and
 * still fill with 1990s titles; that combination is what this setting is for.
 *
 * Defaults to 50 to match the server (`recommendations.recency`) — the seed used only until settings
 * load. Every install gets this, existing servers included — no migration pins an older value,
 * so an upgraded server ranks exactly like a fresh one unless someone moves the slider.
 */
export const RECENCY_DEFAULT = 50;

/**
 * Years of age that halve a title's weight at full strength.
 *
 * MUST equal `RECENCY_HALF_LIFE_YEARS` in shortlist/engine/picking/ranking.py. The strip under the slider
 * tells the owner what trade the setting is making, so a drift here means the UI advertises ranking
 * the engine is not doing. `recency.test.ts` pins both curves to the engine's own numbers.
 */
export const RECENCY_HALF_LIFE_YEARS = 8;

/**
 * The older-lean boost: at -100 a title of age `a` scores `1 + OLDER_BOOST_MAX * (1 - exp(-a / OLDER_BOOST_YEARS))`.
 *
 * MUST equal `OLDER_BOOST_MAX` and `OLDER_BOOST_YEARS` in shortlist/engine/picking/ranking.py;
 * `tests/unit/repo/test_web_constant_parity.py` fails if either side moves alone.
 */
export const OLDER_BOOST_MAX = 0.5;
export const OLDER_BOOST_YEARS = 40;

/** Ages, in years, that the era strip under the slider samples. */
const RECENCY_ERA_AGES = [0, 10, 20, 30, 40];

/**
 * How strongly a title of a given age ranks — the engine's `recency_factor`, in the browser.
 * At or below 1 on the newer side (0..100), above 1 on the older side (-100..0).
 *
 * Age is clamped at 0 for the same reason the engine clamps it: a negative age (an unreleased
 * title) would raise `0.5` to a negative power and produce a weight above 1.
 */
export function recencyWeight(ageYears: number, pct: number): number {
  const age = Math.max(0, ageYears);
  const clamped = Math.min(100, Math.max(-100, pct));
  if (clamped < 0) {
    const strength = -clamped / 100;
    return (
      1 +
      OLDER_BOOST_MAX * strength * (1 - Math.exp(-age / OLDER_BOOST_YEARS))
    );
  }
  const strength = clamped / 100;
  if (strength <= 0) return 1;
  return Math.pow(0.5, (age / RECENCY_HALF_LIFE_YEARS) * strength);
}

/**
 * The era strip: what each vintage is worth at this setting, for the bars under the slider.
 *
 * Years are counted back from `currentYear` rather than written down, so the labels roll forward on
 * their own — the same reason the engine derives its year from the run instead of a constant.
 */
export function recencyEras(
  pct: number,
  currentYear: number,
): { year: number; weight: number; factor: number }[] {
  const eras = RECENCY_ERA_AGES.map((age) => ({
    year: currentYear - age,
    factor: recencyWeight(age, pct),
  }));
  // `weight` is what the bar draws: relative to the largest factor, so on the older side (where
  // factors are above 1) the oldest era is the full-height bar. `factor` is the engine's multiplier.
  const largest = Math.max(...eras.map((era) => era.factor));
  return eras.map((era) => ({ ...era, weight: era.factor / largest }));
}

/**
 * Human sentence for the helper text under the control — a real year the reader can judge against
 * their own library, not an abstract multiplier.
 */
export function recencyDescription(pct: number, currentYear: number): string {
  if (pct < 0) {
    const oldestAge = Math.max(...RECENCY_ERA_AGES);
    const boost = Math.round((recencyWeight(oldestAge, pct) - 1) * 100);
    return `Leans older: a ${oldestAge}-year-old title scores ${boost}% higher than one from this year. It reorders titles your sources already found. Use the minimum and maximum year to exclude eras.`;
  }
  if (pct <= 0)
    return "Off: release date is ignored.";
  // The age at which a title is worth about half a brand-new one: half-life / strength.
  const halfAge = Math.round(
    RECENCY_HALF_LIFE_YEARS / (Math.min(100, pct) / 100),
  );
  // Below ~20% that age falls outside the era strip, and clamping it to 40 would make this
  // sentence claim "1986 ranks about half" while the bar directly above it read 84%. When the
  // half-point is off the end of the strip, state the weight the strip actually shows instead.
  const oldestAge = Math.max(...RECENCY_ERA_AGES);
  if (halfAge > oldestAge) {
    const weight = Math.round(recencyWeight(oldestAge, pct) * 100);
    return `Barely on: a ${currentYear - oldestAge} title still ranks at ${weight}% of one from this year.`;
  }
  const halfYear = currentYear - halfAge;
  return `A ${halfYear} title ranks about half as strongly as one from this year. Older titles still appear if they match better.`;
}

/** Terse label for a row card's "this row overrides the release-date weight" badge. */
export function recencyBadgeLabel(pct: number): string {
  const whole = Math.round(pct * 100);
  if (whole <= -100) return "Recent: strongly older";
  if (whole < 0) return `Recent: older ${-whole}%`;
  if (whole === 0) return "Recent: any era";
  if (whole >= 100) return "Recent: strongly new";
  return `Recent: ${whole}%`;
}
