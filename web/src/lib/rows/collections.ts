import { THEME, THEME_EMOJI, PLACEHOLDER_EXACT, PLACEHOLDER_SPLIT, usesTheme } from "@/lib/placeholders";
import { hasLibrary } from "@/lib/rows/placement";
import {
  GENERATED_OVER_TIME_DEFAULTS,
  generatedRowInputDefaults,
} from "@/lib/rows/row-templates.generated";
import { hasCurator, SOURCES, sourceBlockedReason, sourceName } from "@/lib/rows/sources";
import type {
  AgentStatus,
  Collection,
  CollectionInput,
  PlexLibrary,
  Settings,
  User,
} from "@/lib/types";
import { personName } from "@/lib/people/user-names";

/** A fresh row definition with sensible defaults, for the "Add a row" editor. */
export function blankInput(): CollectionInput {
  return generatedRowInputDefaults();
}

/**
 * The AI row's Explore and over-time settings at their defaults (#138): one fixed theme, no brief, and
 * every control off. A row with no theme sends these, matching what the server resets them to.
 */
export const OVER_TIME_DEFAULTS = GENERATED_OVER_TIME_DEFAULTS;

/** Project a saved collection onto the editable input shape the editor and PATCH share. */
export function toInput(collection: Collection): CollectionInput {
  return {
    name: collection.name,
    defer_rename: false,
    build: collection.build,
    audience: collection.audience,
    audience_user_ids: collection.audience_user_ids,
    enabled: collection.enabled,
    schedule: collection.schedule ?? "",
    size: collection.size,
    media: collection.media,
    sort_order: collection.sort_order,
    name_template: collection.name_template,
    fallback_name: collection.fallback_name ?? "",
    description: collection.description ?? "",
    sort_title_prefix: collection.sort_title_prefix ?? "",
    min_watchers: collection.min_watchers,
    request_tag: collection.request_tag,
    candidate_sources: collection.candidate_sources,
    library_keys: collection.library_keys,
    watched_pct: collection.watched_pct ?? null,
    rewatch: collection.rewatch ?? false,
    unstarted_only: collection.unstarted_only ?? false,
    refresh_days: collection.refresh_days ?? null,
    idle_hold_days: collection.idle_hold_days ?? null,
    rewatch_cooldown_days: collection.rewatch_cooldown_days ?? 30,
    requests_row: collection.requests_row ?? false,
    requests_window_days: collection.requests_window_days ?? 90,
    requests_tag_pattern: collection.requests_tag_pattern ?? "",
    requests_early_refresh: collection.requests_early_refresh ?? true,
    watchlist_row: collection.watchlist_row ?? false,
    trailer_row: collection.trailer_row ?? false,
    recency: collection.recency ?? null,
    recent_count: collection.recent_count ?? null,
    favourite_count: collection.favourite_count ?? null,
    older_count: collection.older_count ?? null,
    max_seeds: collection.max_seeds ?? null,
    max_runtime: collection.max_runtime ?? null,
    min_year: collection.min_year ?? null,
    max_year: collection.max_year ?? null,
    min_rating: collection.min_rating ?? null,
    cold_start: collection.cold_start ?? null,
    req_min_rating: collection.req_min_rating ?? null,
    req_min_votes: collection.req_min_votes ?? null,
    req_min_demand: collection.req_min_demand ?? null,
    req_min_year: collection.req_min_year ?? null,
    req_max_year: collection.req_max_year ?? null,
    req_auto_send: collection.req_auto_send ?? null,
    req_auto_min_demand: collection.req_auto_min_demand ?? null,
    req_auto_min_rating: collection.req_auto_min_rating ?? null,
    req_max_per_row: collection.req_max_per_row ?? null,
    req_radarr_quality_profile_id:
      collection.req_radarr_quality_profile_id ?? null,
    req_radarr_root_folder: collection.req_radarr_root_folder ?? null,
    req_sonarr_quality_profile_id:
      collection.req_sonarr_quality_profile_id ?? null,
    req_sonarr_root_folder: collection.req_sonarr_root_folder ?? null,
    req_sonarr_monitor: collection.req_sonarr_monitor ?? null,
    req_season_count: collection.req_season_count ?? null,
    req_language_mode: collection.req_language_mode ?? null,
    req_preferred_languages: collection.req_preferred_languages ?? null,
    req_min_rating_other: collection.req_min_rating_other ?? null,
    req_skip_library_keys: collection.req_skip_library_keys ?? null,
    req_auto_user_tag: collection.req_auto_user_tag,
    seed_window: collection.seed_window ?? 1,
    pick_order: collection.pick_order ?? "best",
    sorted_by: collection.sorted_by ?? "shortlist",
    hide_watched: collection.hide_watched ?? false,
    // The response says any number; the request takes the two windows the control offers.
    popular_days: (collection.popular_days ?? null) as CollectionInput["popular_days"],
    triggers: collection.triggers ?? [],
    trigger_gap_minutes: collection.trigger_gap_minutes ?? null,
    placement: collection.placement ?? "both",
    placement_friends: collection.placement_friends ?? "both",
    show_days: collection.show_days ?? [],
    seasons: collection.seasons ?? [],
    season_lead_days: collection.season_lead_days ?? 30,
    season_after_days: collection.season_after_days ?? 0,
    hub_anchor: collection.hub_anchor ?? {},
    poster: {
      mode: collection.poster?.mode ?? "",
      title: collection.poster?.title ?? "",
      subtitle: collection.poster?.subtitle ?? "",
      style: collection.poster?.style ?? "",
    },
    // Only the two fields: the response model is open, and the request model refuses any other key.
    ai_instructions: {
      mode: collection.ai_instructions?.mode ?? "default",
      text: collection.ai_instructions?.text ?? "",
    },
    // An agent row's theme is the agent's and changes without a save, so the form never holds or sends it.
    theme_id: collection.theme_mode === "agent" ? null : (collection.theme_id ?? null),
    theme_mode: collection.theme_mode ?? "fixed",
    explore_brief: collection.explore_brief ?? "",
    agent_prompt: collection.agent_prompt ?? "",
    agent_scope: collection.agent_scope ?? "everyone",
    agent_tools: collection.agent_tools ?? [],
    agent_max_steps: collection.agent_max_steps ?? 10,
    agent_max_tokens: collection.agent_max_tokens ?? 150000,
    agent_max_searches: collection.agent_max_searches ?? 6,
    agent_history: collection.agent_history ?? 50,
    agent_ask_missing: collection.agent_ask_missing ?? false,
    theme_days: collection.theme_days ?? null,
    min_titles: collection.min_titles ?? null,
    refresh_share: collection.refresh_share ?? null,
    repeat_cooldown_days: collection.repeat_cooldown_days ?? null,
    avoid_rows: collection.avoid_rows ?? null,
  };
}

/** Value equality over the JSON the editor form holds — objects, arrays and primitives. */
function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  // An array is never equal to a plain object. Without this, a one-sided array falls through to the
  // object branch below, where `Object.keys([1])` is `["0"]` — so `[]` compared equal to `{}` and
  // `[1]` to `{0: 1}`. Unreachable through `CollectionInput` today, since every field has a fixed
  // array-or-object type, but this is a general-purpose comparison and the trap costs one line.
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, i) => sameValue(item, b[i]));
  }
  if (
    typeof a === "object" &&
    typeof b === "object" &&
    a !== null &&
    b !== null
  ) {
    const left = a as Record<string, unknown>;
    const right = b as Record<string, unknown>;
    const keys = new Set([...Object.keys(left), ...Object.keys(right)]);
    return [...keys].every((key) => sameValue(left[key], right[key]));
  }
  return false;
}

/**
 * Does the editor form differ from the row as last saved?
 *
 * Compared by VALUE, not by `JSON.stringify`. Every field goes through nested objects (`poster`,
 * `hub_anchor`) that the form rebuilds wholesale as you edit, and stringify is sensitive to the key
 * order those rebuilds happen to produce — which would report a row as edited for having been
 * looked at. This drives the editor's "you have unsaved changes" note beside Run, where a false
 * positive is a warning about nothing.
 */
export function hasUnsavedChanges(
  input: CollectionInput,
  collection: Collection | null,
): boolean {
  if (!collection) return false; // an unsaved new row has nothing to differ from
  return hasDraftChanged(input, toInput(collection));
}

/** The same comparison between two drafts, for a new row against the form it opened with. */
export function hasDraftChanged(input: CollectionInput, before: CollectionInput): boolean {
  return !sameValue(asStored(input), asStored(before));
}

/**
 * The form as the server would store it, for comparison only. The draft keeps text typed under Add
 * after a switch back to the default, so choosing Add again restores it; but the server stores no
 * text for the default and trims the rest (`_stored_instructions`), so neither is a change.
 */
function asStored(input: CollectionInput): CollectionInput {
  const { mode, text } = input.ai_instructions;
  return {
    ...input,
    ai_instructions: { mode, text: mode === "default" ? "" : text.trim() },
  };
}

type ThemedRow = Pick<Collection, "theme_name" | "theme_emoji"> & Partial<Pick<Collection, "theme_mode" | "agent_scope">>;

/** A row that is about something else for each person has no one theme to show, so `{theme}` is left out of its
 *  name. With no words of its own left, it is named for what it is. */
function perPersonName(template: string, whatItIs: string): string {
  const themeless = template.replaceAll(THEME_EMOJI, "").replaceAll(THEME, "");
  const ownWords = themeless.split(PLACEHOLDER_SPLIT).some((part) => !PLACEHOLDER_EXACT.test(part) && /[\p{L}\p{N}]/u.test(part));
  return ownWords ? themeless.replace(/\s+/g, " ").trim() : whatItIs;
}

/** A row's name template with its theme filled in. A row with none (an ordinary row, or an AI row with no list yet)
 *  keeps its template, which `rowDisplayName` then reads as "AI row". */
export function themedName(row: ThemedRow, template: string): string {
  if (usesTheme(template)) {
    if (row.theme_mode === "agent" && row.agent_scope === "person") return perPersonName(template, "AI row, a list each");
    if (row.theme_mode === "explore") return perPersonName(template, "AI row, a theme each");
  }
  if (!row.theme_name) return template;
  return template
    .replaceAll(THEME_EMOJI, row.theme_emoji ?? "")
    .replaceAll(THEME, row.theme_name)
    .replace(/\s+/g, " ")
    .trim();
}

/** What an audience with nobody in it reads as. */
export const NOBODY = "No one yet";

/** One-line "who sees this row" summary for a row card. */
export function audienceSummary(collection: Collection, users: User[]): string {
  if (collection.audience === "everyone") return "Everyone";
  const names = collection.audience_user_ids
    .map((id) => {
      const user = users.find((u) => u.id === id);
      return user && (personName(user));
    })
    .filter(Boolean);
  if (names.length === 0) return NOBODY;
  return names.length <= 2
    ? names.join(" & ")
    : `${names.slice(0, 2).join(", ")} +${names.length - 2}`;
}

/**
 * What stops this row working or showing, in words, for the Rows list. Everything else a row sets
 * for itself is on the row's own page.
 *
 * `libraries` and `settings` are null/undefined until they load; nothing is claimed about either on a guess.
 */
export function rowProblems(
  collection: Collection,
  libraries: PlexLibrary[] | null,
  settings?: Settings,
  plan?: Pick<AgentStatus, "plan_ready" | "plan_scheduled">,
): string[] {
  const parts: string[] = [];

  if (settings) {
    // A source whose global key or AI provider isn't set up can't run.
    const blocked = collection.candidate_sources.filter((id) => {
      const source = SOURCES.find((s) => s.id === id);
      return source ? sourceBlockedReason(source, settings) !== null : false;
    });
    if (blocked.length > 0) parts.push(`Needs setup: ${blocked.map(sourceName).join(", ")}`);
  }

  // Only these two go back to the AI after the row is made; a saved theme builds without one.
  const asksAi = collection.theme_mode === "agent" || collection.theme_mode === "explore";
  // A ChatGPT plan stands in for a provider only where one list goes to everyone.
  const onPlan = plan?.plan_ready && collection.theme_mode === "agent" && collection.agent_scope === "everyone";
  if (settings && asksAi && !hasCurator(settings)) {
    if (!onPlan) parts.push("Needs an AI provider (add one in Connections)");
    else if (!plan.plan_scheduled) parts.push("Can’t use your ChatGPT plan on a schedule yet (allow it in Connections)");
  }

  if (libraries !== null && collection.library_keys.some((key) => !libraries.some((l) => l.key === key))) {
    parts.push("A library it uses is gone from Plex");
  }

  if ((collection.theme_id != null || collection.theme_mode === "agent") && collection.ai_paused) {
    parts.push("AI paused");
  }

  if (collection.placement_friends === "off") {
    parts.push(
      collection.placement === "off" ? "Not on any Home screen or shelf" : "Not shown on other people’s screens",
    );
  }

  return parts;
}

/** Rows that put ONE COLLECTION PER PERSON on a library's Recommended shelf — the only kind that
 *  stacks up on the owner's shelf. A shared row is a single collection everybody is meant to see. */
export function rowsOnTheSharedShelf(collections: Collection[]): Collection[] {
  return collections.filter(
    (row) =>
      row.enabled &&
      row.build === "per_person" &&
      hasLibrary(row.placement_friends),
  );
}
