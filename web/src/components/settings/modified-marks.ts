import { useSettingDefaults } from "@/lib/queries";

/** A setting that differs from its built-in default: what the default is, and how to go back to it. */
export type Modified = { defaultLabel: string; reset: () => void };

/**
 * Builds the changed-from-default mark for each setting a section shows.
 *
 * `current` is the value as the section holds it (in its own units); `fromDefault` turns the server's
 * default into those same units, and `reset` puts it back through the section's own state, so the
 * normal auto-save persists it. Until the defaults load nothing is marked: an unknown default is not
 * a modification.
 */
export function useModifiedMarks() {
  const defaults = useSettingDefaults().data;
  return function mark<T>(
    key: string,
    current: T,
    options: { fromDefault?: (raw: unknown) => T; label: (value: T) => string; reset: (value: T) => void },
  ): Modified | undefined {
    if (!defaults || !(key in defaults)) return undefined;
    const fallback = options.fromDefault ? options.fromDefault(defaults[key]) : (defaults[key] as T);
    if (JSON.stringify(current) === JSON.stringify(fallback)) return undefined;
    return { defaultLabel: options.label(fallback), reset: () => options.reset(fallback) };
  };
}
