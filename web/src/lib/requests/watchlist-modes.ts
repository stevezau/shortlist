/** What adding a title to a Plex Watchlist does, by `requests.watchlist_mode`. */
export type WatchlistMode = "off" | "wait" | "send_suggested" | "send_all";

export const WATCHLIST_MODES: { value: WatchlistMode; label: string; hint?: string }[] = [
  { value: "off", label: "Do nothing" },
  { value: "wait", label: "Ask me first", hint: "It waits on the Requests page until you press Send." },
  {
    value: "send_suggested",
    label: "Request it if Shortlist suggested it",
    hint: "To them or to anyone else, in the email or the row in Plex. Anything else waits for you.",
  },
  { value: "send_all", label: "Request everything they add" },
];
