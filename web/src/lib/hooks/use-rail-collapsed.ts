import { useState } from "react";

const RAIL_COLLAPSED_KEY = "shortlist.nav.rail-collapsed";

function readCollapsed(): boolean {
  try {
    return localStorage.getItem(RAIL_COLLAPSED_KEY) === "1";
  } catch {
    return false;
  }
}

/** Whether the desktop rail is folded to icons, remembered in this browser. Storage can be blocked, in
 *  which case the choice lasts for the visit. */
export function useRailCollapsed(): [boolean, (collapsed: boolean) => void] {
  const [collapsed, setCollapsedState] = useState(readCollapsed);
  const setCollapsed = (next: boolean) => {
    setCollapsedState(next);
    try {
      if (next) localStorage.setItem(RAIL_COLLAPSED_KEY, "1");
      else localStorage.removeItem(RAIL_COLLAPSED_KEY);
    } catch {
      // Nothing to remember it in.
    }
  };
  return [collapsed, setCollapsed];
}
