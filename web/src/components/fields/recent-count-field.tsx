import { NumberField } from "@/components/fields/number-field";
import { MAX_RECENT_COUNT, MIN_RECENT_COUNT } from "@/lib/constants";

/** The one name this setting goes by, everywhere it appears (Settings → Finding titles and the row
 *  editor). It names the single source it affects, because it is only a slice of the list
 *  {@link MaxSeedsField} governs — `candidates.py` searches `seeds[:recent_count]` — and a name that
 *  said "watches" alone was indistinguishable from the row-wide one. Exported so every screen
 *  imports the name rather than retyping it; the row editor and Settings had already drifted apart. */
export const RECENT_COUNT_LABEL = "Recent watches for AI web search";

/**
 * Picker for how many recent watches the AI web-search source searches ({@link MIN_RECENT_COUNT}..
 * {@link MAX_RECENT_COUNT}). Used by both the row editor (per-row default) and a person's row card
 * (their per-row override).
 */
export function RecentCountField({
  value,
  onChange,
  label = RECENT_COUNT_LABEL,
}: {
  value: number;
  onChange: (count: number) => void;
  /** Caption above the input. Pass "" when the surrounding block already renders one. */
  label?: string;
}) {
  return (
    <NumberField
      value={value}
      onChange={onChange}
      min={MIN_RECENT_COUNT}
      max={MAX_RECENT_COUNT}
      unit="watches"
      label={label}
      fallbackLabel={RECENT_COUNT_LABEL}
    />
  );
}
