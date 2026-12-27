import { people, plural } from "@/lib/format";
import { asColdStart, COLD_START_LABELS } from "@/lib/rows/cold-start";
import {
  IDLE_HOLD_DAYS_DEFAULT,
  MAX_SEEDS_DEFAULT,
  RECENT_COUNT_DEFAULT,
  REFRESH_DAYS_DEFAULT,
  RECENCY_DEFAULT,
  WATCHED_PCT_DEFAULT,
} from "@/lib/constants";
import {
  asLanguageMode,
  languageName,
  otherLanguageBar,
  type LanguageMode,
} from "@/lib/requests/request-language";
import {
  asSeasonCount,
  asSonarrMonitor,
  sonarrMonitorSummary,
  type SonarrMonitor,
} from "@/lib/requests/sonarr-monitor";
import { mixName } from "@/lib/rows/history-mix";
import type { Settings } from "@/lib/types";

/**
 * The globals a row can inherit, resolved and formatted for reading.
 *
 * A row stores `null` (or `[]`) to mean "inherit", which tells the editor nothing about what it is
 * inheriting. These turn the stored global into a phrase short enough to sit under a toggle —
 * terse on purpose: the full explanation already lives under the control itself.
 *
 * Every getter returns `null` while settings are loading, so the UI omits the line rather than
 * claiming a default that may not be this server's.
 */

export function refreshDaysGlobalValue(
  settings: Settings | undefined,
): number | null {
  return num(settings, "recommendations.refresh_days");
}

function num(settings: Settings | undefined, key: string): number | null {
  if (!settings) return null;
  const raw = settings[key];
  return typeof raw === "number" && Number.isFinite(raw) ? raw : null;
}

/** 0..1 fraction → "0%: only fresh picks". */
export function watchedPctGlobal(
  settings: Settings | undefined,
): string | null {
  const fraction = num(settings, "recommendations.watched_pct");
  if (fraction === null) return null;
  const pct = Math.round(fraction * 100);
  if (pct <= 0) return "0%: only fresh picks";
  if (pct >= 100) return "100%: no filtering";
  return `${pct}%: up to ${pct}% already watched`;
}

/** Day count → "every 8 days". The percent this replaced needed a third copy of the
 *  fraction→days curve right here just to say it. */
export function refreshDaysGlobal(
  settings: Settings | undefined,
): string | null {
  const days = num(settings, "recommendations.refresh_days");
  if (days === null) return null;
  if (days <= 0) return "never (frozen once built)";
  if (days === 1) return "every night";
  return `every ${plural(days, "day")}`;
}

/** Day count → "held up to 30 days". Off reads as off, because off is the default. */
export function idleHoldGlobal(settings: Settings | undefined): string | null {
  const days = num(settings, "recommendations.idle_hold_days");
  if (days === null) return null;
  if (days <= 0) return "off (titles refresh regardless of what they watched)";
  return `held up to ${plural(days, "day")}`;
}

/** 0..1 fraction → "50% — leans towards recent releases". */
export function recencyGlobal(settings: Settings | undefined): string | null {
  const fraction = num(settings, "recommendations.recency");
  if (fraction === null) return null;
  const pct = Math.round(fraction * 100);
  // "Any era" rather than a bare "0%": the number alone reads as a setting that is doing something
  // faint, when 0 means release date is not consulted at all.
  if (pct <= -100) return "100%: strongly prefers older releases";
  if (pct < 0) return `${-pct}%: leans towards older releases`;
  if (pct === 0) return "Any era (release date ignored)";
  if (pct >= 100) return "100%: strongly prefers new releases";
  return `${pct}%: leans towards recent releases`;
}

export function recentCountGlobal(
  settings: Settings | undefined,
): string | null {
  const count = num(settings, "recommendations.recent_count");
  if (count === null) return null;
  return plural(count, "recent watch", "recent watches");
}

/** The server's history mix as a preset name: "Balanced", or "Custom" when its two counts match none. */
export function historyMixGlobal(settings: Settings | undefined): string | null {
  const favourites = num(settings, "recommendations.favourite_count");
  const older = num(settings, "recommendations.older_count");
  if (favourites === null || older === null) return null;
  return mixName(favourites, older);
}

export function maxSeedsGlobal(settings: Settings | undefined): string | null {
  const count = num(settings, "recommendations.max_seeds");
  if (count === null) return null;
  return count === 1 ? "their last watch" : `their last ${count} watches`;
}

/** The global cold-start choice, phrased for the caption under a row's inherit toggle. */
export function coldStartGlobal(settings: Settings | undefined): string | null {
  if (!settings) return null;
  const raw = settings["recommendations.cold_start"];
  if (typeof raw !== "string") return null;
  return COLD_START_LABELS[asColdStart(raw)];
}

/** The value a toggle should drop to when someone turns "use the global" OFF: the global itself,
 *  so flipping the switch never silently changes the row's behaviour — it only stops tracking. */
export function watchedPctSeed(settings: Settings | undefined): number {
  return (
    num(settings, "recommendations.watched_pct") ?? WATCHED_PCT_DEFAULT / 100
  );
}

export function refreshDaysSeed(settings: Settings | undefined): number {
  return num(settings, "recommendations.refresh_days") ?? REFRESH_DAYS_DEFAULT;
}

export function idleHoldSeed(settings: Settings | undefined): number {
  return num(settings, "recommendations.idle_hold_days") ?? IDLE_HOLD_DAYS_DEFAULT;
}

export function recencySeed(settings: Settings | undefined): number {
  return num(settings, "recommendations.recency") ?? RECENCY_DEFAULT / 100;
}

export function recentCountSeed(settings: Settings | undefined): number {
  return num(settings, "recommendations.recent_count") ?? RECENT_COUNT_DEFAULT;
}

/** The server's two history-mix counts; Recent only (0/0) while settings load. */
export function historyMixSeed(settings: Settings | undefined): { favourites: number; older: number } {
  return {
    favourites: num(settings, "recommendations.favourite_count") ?? 0,
    older: num(settings, "recommendations.older_count") ?? 0,
  };
}

export function maxSeedsSeed(settings: Settings | undefined): number {
  return num(settings, "recommendations.max_seeds") ?? MAX_SEEDS_DEFAULT;
}

/** The request dials a row can override, as a toggle should first set them. The fallbacks while
 *  settings load are the server's own defaults (`settings_store.py`). */
export function requestRatingSeed(settings: Settings | undefined): number {
  return num(settings, "requests.min_rating") ?? 7;
}

export function requestDemandSeed(settings: Settings | undefined): number {
  return num(settings, "requests.min_demand") ?? 1;
}

/** 0 is "no limit at that end", for the server-wide setting and a row alike. */
export function requestYearSeed(settings: Settings | undefined): { min: number; max: number } {
  return { min: num(settings, "requests.min_year") ?? 0, max: num(settings, "requests.max_year") ?? 0 };
}

export function requestMaxPerRunSeed(settings: Settings | undefined): number {
  return num(settings, "requests.max_per_run") ?? 5;
}

export function requestAutoSendSeed(settings: Settings | undefined): boolean {
  const raw = settings?.["requests.auto_send"];
  return typeof raw === "boolean" ? raw : true;
}

export function requestAutoUserTagSeed(settings: Settings | undefined): boolean {
  const raw = settings?.["requests.auto_user_tag"];
  return typeof raw === "boolean" ? raw : false;
}

export function requestSonarrMonitorSeed(settings: Settings | undefined): { mode: SonarrMonitor; count: number } {
  return {
    mode: asSonarrMonitor(settings?.["requests.sonarr.monitor"]),
    count: asSeasonCount(settings?.["requests.season_count"]),
  };
}

export function requestLanguageSeed(settings: Settings | undefined): { mode: LanguageMode; languages: string[] } {
  return {
    mode: asLanguageMode(settings?.["requests.language_mode"]),
    languages: languageCodes(settings?.["requests.preferred_languages"]) ?? ["en"],
  };
}

function languageCodes(raw: unknown): string[] | null {
  return Array.isArray(raw) ? raw.filter((c): c is string => typeof c === "string") : null;
}

/** The request globals a row can inherit, phrased for the caption under its inherit toggle.
 *
 * Same contract as the recommendation getters above: `null` while settings are loading, so the UI
 * omits the line rather than claiming a default that may not be this server's. */
export function requestRatingGlobal(
  settings: Settings | undefined,
): string | null {
  const rating = num(settings, "requests.min_rating");
  return rating === null ? null : `at least ${rating}`;
}

export function requestDemandGlobal(
  settings: Settings | undefined,
): string | null {
  const demand = num(settings, "requests.min_demand");
  if (demand === null) return null;
  return people(demand);
}

export function requestYearGlobal(
  settings: Settings | undefined,
): string | null {
  const from = num(settings, "requests.min_year");
  const to = num(settings, "requests.max_year");
  if (from === null && to === null) return null;
  if (!from && !to) return "any year";
  if (from && !to) return `${from} or newer`;
  if (!from && to) return `${to} or older`;
  return `${from}-${to}`;
}

export function requestAutoSendGlobal(
  settings: Settings | undefined,
): string | null {
  if (!settings) return null;
  const raw = settings["requests.auto_send"];
  if (typeof raw !== "boolean") return null;
  return raw ? "send automatically" : "wait for approval";
}

/** Whether requests are globally tagged with the wanting person's slug. */
export function requestAutoUserTagGlobal(
  settings: Settings | undefined,
): string | null {
  if (!settings) return null;
  const raw = settings["requests.auto_user_tag"];
  if (typeof raw !== "boolean") return null;
  return raw ? "tag by person" : "no person tag";
}

/** The run-wide cap, which a row may only ever restrict BELOW — never raise. */
export function requestMaxPerRunGlobal(
  settings: Settings | undefined,
): string | null {
  const cap = num(settings, "requests.max_per_run");
  if (cap === null) return null;
  return `up to ${cap} per run, shared between rows`;
}

export function requestRootFolderGlobal(
  settings: Settings | undefined,
  app: "radarr" | "sonarr",
): string | null {
  if (!settings) return null;
  const raw = settings[`requests.${app}.root_folder`];
  return typeof raw === "string" && raw ? raw : null;
}

/** How much of a show the global setting grabs — "Every season", "First seasons (2)". */
export function requestSonarrMonitorGlobal(
  settings: Settings | undefined,
): string | null {
  if (!settings) return null;
  return sonarrMonitorSummary(
    asSonarrMonitor(settings["requests.sonarr.monitor"]),
    asSeasonCount(settings["requests.season_count"]),
  );
}

/**
 * The owner's language choice, as one readable phrase — "prefer English, others need 8.5".
 *
 * All three settings collapse into a single caption because the row editor offers one toggle for the
 * lot: a row either follows the owner's language policy or sets its own, and three separate captions
 * under one toggle would be three answers to a question nobody asked separately.
 */
export function requestLanguageGlobal(
  settings: Settings | undefined,
): string | null {
  if (!settings) return null;
  const mode = asLanguageMode(settings["requests.language_mode"]);
  if (mode === "any") return "any language";

  const codes = languageCodes(settings["requests.preferred_languages"]) ?? [];
  const names = codes.map(languageName).join(", ") || "no languages";
  if (mode === "only") return `only ${names}`;

  const minRating = num(settings, "requests.min_rating");
  if (minRating === null) return null;
  const explicit = num(settings, "requests.min_rating_other");
  return `prefer ${names}, others need ${otherLanguageBar(minRating, explicit)}`;
}
