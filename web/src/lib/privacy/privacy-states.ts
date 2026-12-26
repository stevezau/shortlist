import type { AccountPrivacy } from "@/lib/types";

/**
 * Each account's privacy state, short enough for a column: the Users page shows all of them, the Privacy
 * page the ones that need no counting. Keyed by the server's states, so a new one fails the type check.
 */
export const PRIVACY_STATES: Record<AccountPrivacy["state"], { label: string; dot: string }> = {
  hiding: { label: "Hiding every row", dot: "bg-success" },
  missing: { label: "Missing share filters", dot: "bg-destructive" },
  unreadable_filter: { label: "Plex can’t read its share filter", dot: "bg-destructive" },
  left_alone: { label: "Left alone", dot: "bg-muted-foreground" },
  refused_by_plex: { label: "Won’t accept share filters", dot: "bg-warning" },
  owner: { label: "Sees every row", dot: "bg-muted-foreground" },
  unknown: { label: "Not checked", dot: "bg-muted-foreground" },
};

/** `state` as this build understands it: one from a newer server reads as not checked, never as hidden. */
export function knownState(state: AccountPrivacy["state"]): AccountPrivacy["state"] {
  return Object.hasOwn(PRIVACY_STATES, state) ? state : "unknown";
}
