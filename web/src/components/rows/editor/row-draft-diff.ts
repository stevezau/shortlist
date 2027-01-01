import { hasUnsavedChanges, toInput } from "@/lib/rows/collections";
import { describeCron } from "@/lib/cron";
import {
  FIELD_SETTING,
  pickOrderLabel,
  POPULAR_WINDOW_LABELS,
  popularWindow,
  SETTING_LABELS,
  SORTED_BY_LABELS,
} from "@/lib/rows/row-kinds";
import { showDaysSummary } from "@/lib/rows/show-days";
import { TITLES_FROM_LABELS } from "@/lib/rows/titles-from";
import type { Collection, CollectionInput } from "@/lib/types";

/** One line of the save bar: the setting, and old → new when the value says something in a few words. */
export type DraftChange = { label: string; from?: string; to?: string };

type Key = keyof CollectionInput;

/**
 * The fields whose control says something other than its setting's name in {@link SETTING_LABELS}:
 * controls that share one setting, and labels that only read well beside the control.
 */
const LABELS: Partial<Record<Key, string>> = {
  build: "Row scope",
  rewatch: "Kind of row",
  requests_row: "Kind of row",
  watchlist_row: "Kind of row",
  trailer_row: "Kind of row",
  titles_from: "Where its titles come from",
  theme_id: "Theme",
  theme_mode: "Themes over time",
  theme_days: "Days each theme lasts",
  min_titles: "Hide the row when it has too few titles",
  explore_brief: "What kinds of lists should it pick?",
  refresh_share: "How much changes each time",
  repeat_cooldown_days: "Don’t repeat a title for a while",
  avoid_rows: "Keep out titles already in",
  schedule: "Runs on…",
  refresh_days: "Titles refresh every…",
  req_skip_library_keys: "Which libraries get requests",
  hide_watched: "Hide titles each person has watched",
  popular_days: "Count what people watched in",
  agent_prompt: "What this row should do",
  triggers: "Refresh when someone watches",
  trigger_gap_minutes: "At most once every",
  agent_scope: "Who it is for",
  agent_tools: "What it can look at",
  agent_max_steps: "Stop after",
  agent_max_tokens: "Use at most",
  agent_max_searches: "Search the web at most",
  agent_history: "How much of their watching it reads",
  agent_ask_missing: "Also ask for titles you don’t have",
};

const AI_INSTRUCTIONS_MODE: Record<CollectionInput["ai_instructions"]["mode"], string> = {
  default: "Use the default",
  add: "Add to the default",
  own: "Write your own",
};

/** The words the save bar uses for a changed field: the ones on its control. */
export function labelFor(key: Key): string {
  const setting = FIELD_SETTING[key];
  // Null is a field no editor control writes, so the form cannot differ from the saved row on it.
  return LABELS[key] ?? (setting ? SETTING_LABELS[setting] : "Other settings");
}

function days(value: number | null, zero: string, one: string): string {
  if (value === null) return "global default";
  if (value <= 0) return zero;
  return value === 1 ? one : `${value} days`;
}

function quoted(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return "empty";
  return trimmed.length > 24 ? `“${trimmed.slice(0, 23)}…”` : `“${trimmed}”`;
}

/** old → new in a few words, for the fields whose value reads well in one line; null otherwise. */
function describe(key: Key, input: CollectionInput): string | null {
  switch (key) {
    case "sorted_by":
      return SORTED_BY_LABELS[input.sorted_by];
    case "hide_watched":
      return input.hide_watched ? "On" : "Off";
    case "popular_days":
      return POPULAR_WINDOW_LABELS[popularWindow(input.popular_days)];
    case "pick_order":
      return pickOrderLabel(input);
    case "min_titles":
      return input.min_titles == null ? "Off" : `Fewer than ${input.min_titles} titles`;
    case "schedule":
      return input.schedule.trim() ? describeCron(input.schedule) || input.schedule : "Off";
    case "refresh_days":
      return days(input.refresh_days, "never", "every night");
    case "idle_hold_days":
      return days(input.idle_hold_days, "no hold", "1 day");
    case "size":
      return `${input.size} titles`;
    case "audience":
      return input.audience === "everyone" ? "Everyone" : "Chosen people";
    case "description":
      return quoted(input.description);
    case "sort_title_prefix":
      return input.sort_title_prefix.trim() ? quoted(input.sort_title_prefix) : "none";
    case "show_days":
      return showDaysSummary(input.show_days);
    case "ai_instructions":
      return AI_INSTRUCTIONS_MODE[input.ai_instructions.mode];
    case "titles_from":
      return TITLES_FROM_LABELS[input.titles_from];
    case "agent_scope":
      return input.agent_scope === "person" ? "A list for each person" : "Same list for everyone";
    default:
      return null;
  }
}

/**
 * What the form changes compared with the row as saved, one entry per setting the owner would name.
 *
 * Each field is tested with `hasUnsavedChanges` itself — the saved row with only that field swapped
 * in — so the save bar can never count a change the editor's own comparison doesn't see, or miss one
 * it does. `pendingRename` is the name a kind switch asked for: Save sends it, so it is a change.
 */
export function draftChanges(
  input: CollectionInput,
  saved: Collection | null,
  pendingRename: { name: string; from: string } | null = null,
): DraftChange[] {
  const changes = new Map<string, DraftChange>();
  if (pendingRename && pendingRename.name.trim() !== pendingRename.from.trim()) {
    changes.set("Name", { label: "Name", from: pendingRename.from, to: pendingRename.name.trim() });
  }
  if (!saved) return [...changes.values()];
  const before = toInput(saved);
  for (const key of Object.keys(input) as Key[]) {
    if (!hasUnsavedChanges({ ...before, [key]: input[key] }, saved)) continue;
    // An agent row's scope is its build, so one line says both.
    if (key === "build" && input.theme_mode === "agent" && input.agent_scope !== before.agent_scope) continue;
    const label =
      key === "theme_days" && input.theme_mode === "agent"
        ? "New list"
        : key === "agent_prompt" && input.trailer_row
          ? "What the AI looks for"
          : labelFor(key);
    if (changes.has(label)) continue;
    const from = describe(key, before);
    const to = describe(key, input);
    changes.set(label, from !== null && to !== null && from !== to ? { label, from, to } : { label });
  }
  return [...changes.values()];
}

/** "Order: Best match → Shuffled, Description" — the first change in full, then the rest by name. */
export function changesSummary(changes: DraftChange[]): string {
  return changes
    .map((change, index) =>
      index === 0 && change.from !== undefined ? `${change.label}: ${change.from} → ${change.to}` : change.label,
    )
    .join(", ");
}
