/** What adding a title to a Plex Watchlist does: `requests.watchlist_mode`. */
export type WatchlistMode = "off" | "wait" | "send_suggested" | "send_all";

const MODES: readonly string[] = ["off", "wait", "send_suggested", "send_all"] satisfies WatchlistMode[];

export function asWatchlistMode(value: unknown): WatchlistMode {
  return MODES.includes(String(value)) ? (value as WatchlistMode) : "off";
}

/** Whether a title somebody asks for can go out without the owner. */
export function sendsAsks(mode: WatchlistMode): boolean {
  return mode === "send_suggested" || mode === "send_all";
}
