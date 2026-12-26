import { hasCurator, webSearchProvider } from "@/lib/rows/sources";
import type { Settings } from "@/lib/types";
import { MAX_PAST_COUNT } from "@/lib/constants";

/** The presets only set the two history-mix counts; `recent_count` stays its own field. */
export const MIX_PRESETS = [
  { id: "recent_only", label: "Recent only", favourites: 0, older: 0 },
  { id: "little", label: "A little older", favourites: 3, older: 3 },
  { id: "balanced", label: "Balanced", favourites: 6, older: 6 },
  { id: "deep", label: "Deep", favourites: 10, older: 10 },
] as const;

export const MIX_MAX = MAX_PAST_COUNT;

/** The preset whose two counts these are, or null when they match none (the Custom case). */
export function presetFor(favourites: number, older: number) {
  return MIX_PRESETS.find((p) => p.favourites === favourites && p.older === older) ?? null;
}

/** "Balanced", or "Custom" when the counts match no preset. */
export function mixName(favourites: number, older: number): string {
  return presetFor(favourites, older)?.label ?? "Custom";
}

/** What one favourite or older watch costs, in the words of the configured web-search setup.
 *  Null while settings are loading, so nothing is claimed. */
export function mixModeLine(settings: Settings | undefined): string | null {
  if (!settings) return null;
  const provider = webSearchProvider(settings);
  if (provider === "exa") {
    return hasCurator(settings)
      ? "Each adds one Exa search (cached a week), and the AI gives each group its share of picks."
      : "Each adds one Exa search (cached a week).";
  }
  if (provider === "searxng") return "Each adds one search on your SearXNG server.";
  if (provider === "keenable") return "Each adds one Keenable search, cached for a week.";
  return "Added to the AI's context. No extra searches.";
}
