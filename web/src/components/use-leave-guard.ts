import { useCallback, useEffect, useRef } from "react";
import { useBlocker, type BlockerFunction } from "react-router";

/**
 * Holds a move to another page, or closing the tab, while there are unsaved changes. A change of hash
 * or query on the same page passes: the section menu uses them. So does the login page: by then the session
 * is over, and nothing here could be saved.
 *
 * `ownAddress` is for a page with several addresses: whether one of them is `to`. Keep its identity stable.
 */
export function useLeaveGuard(unsaved: boolean, ownAddress?: (to: string) => boolean) {
  // A ref, not state: the editor saves and navigates in one tick, before a render could clear `unsaved`.
  const allowed = useRef(false);
  const blocker = useBlocker(
    useCallback<BlockerFunction>(
      ({ currentLocation, nextLocation }) =>
        unsaved &&
        !allowed.current &&
        nextLocation.pathname !== currentLocation.pathname &&
        !ownAddress?.(nextLocation.pathname) &&
        nextLocation.pathname !== "/login",
      [ownAddress, unsaved],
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
