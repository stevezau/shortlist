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

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/**
 * The settings-section auto-save paradigm in one hook: the section's form state, a
 * {@link useSaveSettings} mutation, the `saved` flag that flips true on success and back to false the
 * moment a new save starts, and the {@link useAutosave} wiring.
 *
 * A form stays on screen while other tabs, the row editor or an assistant change the same settings.
 * So only the settings the owner has changed are sent, and a field they have not edited since the
 * last save follows the server. Sending or keeping the opening values would undo the other change.
 *
 * @param server - The form as the current settings read it. Built on every render.
 * @param toValues - Maps a form to the settings the section owns.
 * @returns The form, a `set` for the owner's edits, and the pending/error/saved flags and `retry`,
 *   ready to spread into {@link SaveStatus}.
 */
export function useSettingsForm<F extends object>(
  server: F,
  toValues: (form: F) => Settings,
): AutosavedSettings & {
  form: F;
  set: (patch: Partial<F> | ((previous: F) => Partial<F>)) => void;
} {
  const save = useSaveSettings();
  const [saved, setSaved] = useState(false);
  const [form, setForm] = useState<F>(server);
  // The payload last known to match the server. Payloads are compared, never raw settings: a section
  // rounds and clamps what it reads.
  const [opened] = useState(() => toValues(server));
  const baseline = useRef<Settings>({ ...opened });
  // Sent and not yet confirmed. Resent until a save succeeds, even when edited back to the baseline:
  // the server may have stored the earlier value.
  const unconfirmed = useRef(new Set<string>());
  // Fields the owner has edited and no save has confirmed yet: the server's value must not replace them.
  const edited = useRef(new Set<keyof F>());
  const seenServer = useRef(JSON.stringify(server));

  // `server` and `toValues` are new on every render, so the key below gates the work.
  useEffect(() => {
    const key = JSON.stringify(server);
    if (seenServer.current === key) return;
    seenServer.current = key;
    Object.assign(baseline.current, toValues(server));
    setForm((previous) => {
      const next = { ...previous };
      for (const field of Object.keys(server) as (keyof F)[]) {
        if (edited.current.has(field)) continue;
        // Two forms that send the same thing differ only on screen (a space not yet typed past).
        if (same(toValues({ ...previous, [field]: server[field] }), toValues(previous))) continue;
        next[field] = server[field];
      }
      return next;
    });
  }, [server, toValues]);

  const set = (patch: Partial<F> | ((previous: F) => Partial<F>)) =>
    setForm((previous) => {
      const changes = typeof patch === "function" ? patch(previous) : patch;
      (Object.keys(changes) as (keyof F)[]).forEach((field) => edited.current.add(field));
      return { ...previous, ...changes };
    });

  const latest = useRef(form);
  useEffect(() => {
    latest.current = form;
  });

  const retry = useAutosave(form, () => {
    const sent = latest.current;
    const changed: Settings = Object.fromEntries(
      Object.entries(toValues(sent)).filter(
        ([key, next]) => unconfirmed.current.has(key) || !same(next, baseline.current[key]),
      ),
    );
    if (Object.keys(changed).length === 0) {
      edited.current.clear();
      return;
    }
    Object.keys(changed).forEach((key) => unconfirmed.current.add(key));
    setSaved(false);
    // React Query calls this for the latest save only, and that one carries every unconfirmed key.
    save.mutate(changed, {
      onSuccess: () => {
        Object.assign(baseline.current, changed);
        unconfirmed.current.clear();
        edited.current.forEach((field) => {
          if (same(latest.current[field], sent[field])) edited.current.delete(field);
        });
        setSaved(true);
      },
    });
  });

  return {
    form,
    set,
    isPending: save.isPending,
    isError: save.isError,
    error: save.error,
    saved,
    retry,
  };
}
