import { type ReactNode, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { type Report, SaveBarContext, type SaveState, SaveStatesContext } from "@/components/settings/save-bar-context";
import { SAVE_FAILED_MESSAGE } from "@/lib/format";

/**
 * Collects the save state of every auto-saving section inside it, so a tab can show ONE readout
 * instead of one per section. Saving itself is unchanged: each section still writes its own keys
 * a moment after a change, exactly as before.
 */
export function SaveBarProvider({ children }: { children: ReactNode }) {
  const [states, setStates] = useState<Record<string, SaveState>>({});
  const retries = useRef<Record<string, () => void>>({});
  const report = useCallback<Report>((id, state, retry) => {
    if (retry) retries.current[id] = retry;
    setStates((current) => {
      if (state === null) {
        const { [id]: _gone, ...rest } = current;
        return rest;
      }
      const previous = current[id];
      if (
        previous &&
        previous.isPending === state.isPending &&
        previous.isError === state.isError &&
        previous.error === state.error &&
        previous.saved === state.saved
      )
        return current;
      return { ...current, [id]: state };
    });
  }, []);
  const statesValue = useMemo(() => ({ states, retry: (id: string) => retries.current[id]?.() }), [states]);
  return (
    <SaveBarContext.Provider value={report}>
      <SaveStatesContext.Provider value={statesValue}>{children}</SaveStatesContext.Provider>
    </SaveBarContext.Provider>
  );
}

/** How long "Saved" stays up before it gets out of the way of the page. */
export const SAVED_SHOWN_MS = 4_000;

/** The one readout for a tab's auto-saving sections, on screen only while there is something to say. A failure
 *  stays until a save succeeds. */
export function SaveBar() {
  const context = useContext(SaveStatesContext);
  const entries = Object.entries(context?.states ?? {});
  const failed = entries.find(([, state]) => state.isError && !state.isPending);
  const pending = entries.some(([, state]) => state.isPending);
  const saved = !pending && entries.some(([, state]) => state.saved);
  const [expired, setExpired] = useState(false);

  useEffect(() => {
    if (!saved) return;
    const timer = setTimeout(() => setExpired(true), SAVED_SHOWN_MS);
    return () => {
      clearTimeout(timer);
      setExpired(false);
    };
  }, [saved]);

  const content = failed ? (
    <MutationAlert error={failed[1].error} fallback={SAVE_FAILED_MESSAGE} onRetry={() => context?.retry(failed[0])} />
  ) : pending ? (
    <span>Saving…</span>
  ) : saved && !expired ? (
    <SavedIndicator show as="span" />
  ) : null;

  return (
    // The live region is always here, so a screen reader hears what appears in it.
    <div aria-live="polite" className="pointer-events-none sticky bottom-3 z-20 flex">
      {content && (
        <div className="pointer-events-auto mt-3 max-w-full rounded-lg border bg-elevated px-4 py-2 text-sm shadow-lg">
          {content}
        </div>
      )}
    </div>
  );
}
