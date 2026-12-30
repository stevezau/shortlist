import type { Settings, TrailerStatus } from "@/lib/types";

/** `to` is where to switch it on; without one it is on the same page. */
export interface SetupStep {
  text: string;
  to?: string;
}

/** Rows look for titles the server lacks only while this is on. */
export function findMissingSetup(settings: Settings | undefined): Required<SetupStep> | null {
  return settings?.["requests.enabled"] === true
    ? null
    : { text: "Turn on Find missing titles first", to: "/settings/requests#requests" };
}

/**
 * The next thing to switch on before a title somebody adds to their Watchlist does anything, or null.
 * One at a time: Watchlist requests do nothing until Find missing titles is on.
 */
export function watchlistSetup(settings: Settings | undefined): Required<SetupStep> | null {
  const find = findMissingSetup(settings);
  if (find) return find;
  if (String(settings?.["requests.watchlist_mode"] ?? "off") === "off")
    return { text: "First choose what happens under Watchlist requests", to: "/settings/requests#watchlist-requests" };
  return null;
}

/** The next thing the email needs before the titles chosen for it can be sent, or null. */
export function emailSetup(
  settings: Settings | undefined,
  email: { ask: number; ready: number; overseerr: boolean; overseerrUrl: string },
): SetupStep | null {
  if (email.ask === 0) return email.ready === 0 ? { text: "Choose at least one title below." } : null;
  if (!email.overseerr) return watchlistSetup(settings);
  return findMissingSetup(settings) ?? (email.overseerrUrl.trim() ? null : { text: "Enter the web address of Overseerr below." });
}

/** What a trailer row needs before it can show anything, or null. Turning Row in Plex on switches on the rest. */
export function trailerSetup(status: Pick<TrailerStatus, "on"> | undefined): Required<SetupStep> | null {
  return status?.on === false ? { text: "Turn on Row in Plex first", to: "/settings/requests#trailers" } : null;
}
