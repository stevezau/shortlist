import { useEffect, useRef, useState } from "react";

import { useSaveSettings } from "@/lib/queries";
import type { Settings } from "@/lib/types";

/** The one debounce every auto-saving control shares, so text never persists mid-keystroke. */
export const AUTOSAVE_DELAY_MS = 600;

/**
 * Persist `value` shortly after it stops changing, or at once if the component unmounts first, so
 * leaving the page cannot drop an edit. Forms where a half-finished value must never be sent
 * (Settings → Connections, the row editor) have their own Save button instead.
 *
 * @param value - The edited state. Compared by content, so building it inline each render is fine.
 * @param save - Fires the mutation. Re-read on every render, so it always sees the latest state.
 * @returns A `retry` that fires the same save immediately — what a failed auto-save's "Try again"
 *   calls, since the value on screen hasn't changed and so can never re-arm the debounce itself.
 */
export function useAutosave(value: unknown, save: () => void): () => void {
  // Assigned in an effect rather than during render — see the note in lib/sse.ts. Safe because
  // saveRef is only read from the debounce timer and the returned retry callback, both of which
  // run after the commit.
  const saveRef = useRef(save);
  useEffect(() => {
    saveRef.current = save;
  });

  // Keyed on content, not identity: callers pass a fresh object each render, which as an effect
  // dependency would re-arm the timer forever.
  const key = JSON.stringify(value);
  // The last content this hook has seen, starting with what the page opened on. Compared against
  // rather than a "first render" flag: <StrictMode> runs every effect twice on mount in dev, and a
  // flag the first run flips lets the second run through, so opening a page PUT its whole form back.
  const seenKey = useRef(key);
  // Whether an edit is still waiting out the debounce.
  const pending = useRef(false);

  useEffect(() => {
    // Merely opening a page must write nothing.
    if (seenKey.current === key) return;
    seenKey.current = key;
    pending.current = true;
    const timer = setTimeout(() => {
      pending.current = false;
      saveRef.current();
    }, AUTOSAVE_DELAY_MS);
    return () => clearTimeout(timer);
  }, [key]);

  // Apart from the debounce above, whose cleanup also runs on every edit: this one runs only when the
  // component goes. React Query still sends a mutation started here, but drops its per-call callbacks.
  useEffect(
    () => () => {
      if (pending.current) saveRef.current();
    },
    [],
  );

  return () => saveRef.current();
}

/** What every auto-saving settings section needs to drive its {@link SaveStatus} readout. */
export interface AutosavedSettings {
  isPending: boolean;
  isError: boolean;
  error: unknown;
  /** True once a save has succeeded and nothing has changed since. */
  saved: boolean;
  /** Re-fires the same save immediately — for a failed auto-save's "Try again". */
  retry: () => void;
}

/**
 * The settings-section auto-save paradigm in one hook: a {@link useSaveSettings} mutation, the
 * `saved` flag that flips true on success and back to false the moment a new save starts, and the
 * {@link useAutosave} wiring — so a section only supplies its state and how to map it to a payload.
 *
 * @param value - The edited state to watch. Compared by content, so building it inline is fine.
 * @param toValues - Maps the current state to the settings the section owns. Return `null` to skip
 *   this save entirely (e.g. an invalid cron) — the `saved` flag is left untouched, not reset.
 * @param changedOnly - Send only the keys the owner has changed. A section copies the settings when it
 *   opens, so sending all of them undoes whatever another tab or an assistant has changed since.
 * @returns The pending/error/saved flags and a `retry`, ready to spread into {@link SaveStatus}.
 */
export function useAutosavedSettings<T>(
  value: T,
  toValues: () => Settings | null,
  { changedOnly = false }: { changedOnly?: boolean } = {},
): AutosavedSettings {
  const save = useSaveSettings();
  const [saved, setSaved] = useState(false);
  // What the server holds, as far as this form knows: what it opened with, then what it has saved.
  const [opened] = useState(toValues);
  const baseline = useRef<Settings>({ ...opened });
  // Sent and not yet confirmed. Resent until a save succeeds, even when edited back to the baseline:
  // the server may have stored the earlier value.
  const unconfirmed = useRef(new Set<string>());

  const retry = useAutosave(value, () => {
    const values = toValues();
    if (values === null) return;
    const changed: Settings = changedOnly
      ? Object.fromEntries(
          Object.entries(values).filter(
            ([key, next]) =>
              unconfirmed.current.has(key) || JSON.stringify(next) !== JSON.stringify(baseline.current[key]),
          ),
        )
      : values;
    if (Object.keys(changed).length === 0) return;
    Object.keys(changed).forEach((key) => unconfirmed.current.add(key));
    setSaved(false);
    // React Query calls this for the latest save only, and that one carries every unconfirmed key.
    save.mutate(changed, {
      onSuccess: () => {
        Object.assign(baseline.current, changed);
        unconfirmed.current.clear();
        setSaved(true);
      },
    });
  });

  return {
    isPending: save.isPending,
    isError: save.isError,
    error: save.error,
    saved,
    retry,
  };
}
