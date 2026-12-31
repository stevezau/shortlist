import type { Settings } from "@/lib/types";

/** The two emails about a title someone put on their Watchlist. */
export const REQUEST_EMAILS = [
  { key: "email.on_request", label: "Email people when we get their request" },
  { key: "email.on_ready", label: "Email them when it’s ready to watch" },
] as const;

/** Both, on the one switch beside Turn on. */
export const BOTH_REQUEST_EMAILS = "Email people when we get their request, and when it’s ready to watch";

export const emailsRequests = (settings: Settings) => REQUEST_EMAILS.some(({ key }) => Boolean(settings[key]));
