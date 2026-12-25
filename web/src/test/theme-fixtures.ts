import type { ThemePreview } from "@/lib/types";

/** The counts a list preview comes back with, for a whole list whose running times needed no check. */
export function themeStats(patch: Partial<ThemePreview["stats"]> = {}): ThemePreview["stats"] {
  return {
    named: 60,
    resolved: 40,
    in_library: 30,
    after_rules: 25,
    truncated: false,
    runtime_total: 0,
    runtime_checked: 0,
    ai_kept: 12,
    unwatched_median: null,
    ...patch,
  };
}
