import type { RequestEmailKind, Settings } from "@/lib/types";

/** The switch of each email about a title someone put on their Watchlist. */
export const REQUEST_SWITCHES = {
  asked: { key: "email.on_request", label: "Email people when we get their request" },
  arrived: { key: "email.on_ready", label: "Email them when it’s ready to watch" },
} as const satisfies Record<RequestEmailKind, { key: string; label: string }>;

export const REQUEST_EMAILS = Object.values(REQUEST_SWITCHES);
export const REQUEST_KINDS = Object.keys(REQUEST_SWITCHES) as RequestEmailKind[];

/** Both, on the one switch beside Turn on. */
export const BOTH_REQUEST_EMAILS = "Email people when we get their request, and when it’s ready to watch";

export const emailsRequests = (settings: Settings) => REQUEST_EMAILS.some(({ key }) => Boolean(settings[key]));
