import { useCallback, useEffect, useRef } from "react";
import { useBlocker, type BlockerFunction } from "react-router";

const samePath = (from: string, to: string) => from === to;

/**
 * Holds a move to another page, or closing the tab, while there are unsaved changes. A change of hash
 * or query on the same page passes: the section menu uses them. So does the login page: by then the session
 * is over, and nothing here could be saved.
 *
 * `samePage` is for a page with several addresses; keep its identity stable.
 */
export function useLeaveGuard(unsaved: boolean, samePage: (from: string, to: string) => boolean = samePath) {
  // A ref, not state: the editor saves and navigates in one tick, before a render could clear `unsaved`.
  const allowed = useRef(false);
  const blocker = useBlocker(
    useCallback<BlockerFunction>(
      ({ currentLocation, nextLocation }) =>
        unsaved &&
        !allowed.current &&
        !samePage(currentLocation.pathname, nextLocation.pathname) &&
        nextLocation.pathname !== "/login",
      [samePage, unsaved],
    ),
  );

  useEffect(() => {
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unsaved]);

  return {
    /** For a navigation the editor makes itself, after which there is nothing left to lose. */
    allowLeave: () => {
      allowed.current = true;
    },
    held: blocker.state === "blocked",
    stay: () => blocker.reset?.(),
    leave: () => blocker.proceed?.(),
  };
}
