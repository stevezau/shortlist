import type { Settings } from "@/lib/types";

/**
 * The next thing to switch on before a title somebody adds to their Watchlist does anything, or null.
 * One at a time: Watchlist requests do nothing until Find missing titles is on.
 */
export function watchlistSetup(settings: Settings | undefined): { text: string; to: string } | null {
  if (settings?.["requests.enabled"] !== true)
    return { text: "Turn on Find missing titles first", to: "/settings/requests#requests" };
  if (String(settings["requests.watchlist_mode"] ?? "off") === "off")
    return { text: "First choose what happens under Watchlist requests", to: "/settings/ask#watchlist-requests" };
  return null;
}

/** The next thing a trailer row needs before it can show anything, or null: as above, then somewhere to put its clips. */
export function trailerSetup(settings: Settings | undefined): { text: string; to: string } | null {
  const folder = ["trailers.movie_path", "trailers.show_path"].some((key) => String(settings?.[key] ?? "") !== "");
  return watchlistSetup(settings) ?? (folder ? null : { text: "Set up the trailer folders first", to: "/settings/ask#trailers" });
}
