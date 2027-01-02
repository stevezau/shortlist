import { people } from "@/lib/format";
import type { LanguageMode } from "@/lib/requests/request-language";
import type { WatchlistMode } from "@/lib/requests/watchlist-modes";
import type { Collection } from "@/lib/types";

/** What an account's requests do on arrival in Overseerr. `null` = not known yet, so nothing is said about it. */
export type SeerrApproval = "all" | "none" | "partial" | null;

export interface StrongestRules {
  autoMinDemand: number;
  autoMinRating: number;
  minDemand: number;
  minRating: number;
  maxPerRun: number;
  languageMode: LanguageMode;
}

/** Which of the titles nobody asked for go out on their own: "Only the strongest: …". */
export function strongestLine(rules: StrongestRules, ratingLabel: string): string {
  const others = rules.languageMode === "prefer" ? "Other languages need a higher rating. " : "";
  const cap = `${others}Up to ${rules.maxPerRun} a run.`;
  // A number no higher than the rule never holds a title back, so both being that low lets everything through.
  if (rules.autoMinDemand <= rules.minDemand && rules.autoMinRating <= rules.minRating) {
    return `Every title that passes your rules. ${cap}`;
  }
  const demand = Math.max(rules.autoMinDemand, rules.minDemand);
  const rating = Math.max(rules.autoMinRating, rules.minRating);
  const wanted = demand > 1 ? `wanted by ${people(demand)} or more and ` : "";
  return `Only the strongest: ${wanted}rated ${rating} or higher on ${ratingLabel}. ${cap}`;
}

/** What becomes of a title somebody adds to their Plex Watchlist. */
export function askedLine(mode: WatchlistMode, weekly: number): string {
  const limit = `p to ${weekly} a week for each person`;
  switch (mode) {
    case "send_all":
      return `U${limit}.`;
    case "send_suggested":
      return `If Shortlist suggested it, u${limit}. Anything else they add waits for you.`;
    case "wait":
      return "It waits for you under Asked for.";
    default:
      return "Watchlist requests are off, so adding one does nothing.";
  }
}

/** How many rows send titles by their own setting while the server's is off. */
export function rowsThatSend(rows: readonly Pick<Collection, "enabled" | "req_auto_send">[], autoSend: boolean): number {
  return autoSend ? 0 : rows.filter((row) => row.enabled && row.req_auto_send === true).length;
}

export function sendingRowsLine(count: number): string {
  return `${count === 1 ? "1 row has its own setting and sends" : `${count} rows have their own setting and send`} titles without asking you.`;
}

/** What happens to every other title. */
export function restLine(anythingGoes: boolean): string {
  return anythingGoes
    ? "Everything else waits for you on the Requests page."
    : "Nothing downloads until you press Send on the Requests page.";
}

/** What Overseerr does with a request after Shortlist passes it on, or "" when that isn't known. */
export function overseerrLine(approval: SeerrApproval): string {
  switch (approval) {
    case "all":
      return "Overseerr approves each request on its own.";
    case "partial":
      return "Overseerr approves some requests on its own. The rest wait there for your OK too.";
    case "none":
      return "Overseerr asks for your OK as well. To approve only here, pick another account under Download options.";
    default:
      return "";
  }
}

/** What goes out without the owner now, for the note above the Requests page. */
export function sentWithoutAsking(autoSend: boolean, mode: WatchlistMode): string {
  const sent = [
    autoSend && "the strongest titles nobody asked for",
    mode === "send_suggested" && "suggested titles people ask for",
    mode === "send_all" && "anything people ask for",
  ].filter(Boolean);
  return sent.length > 0 ? `Sent without asking you: ${sent.join(" and ")}.` : "Nothing is sent until you press Send.";
}
