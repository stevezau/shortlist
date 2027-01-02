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

/** Which of the titles rows find go out on their own: "Only the strongest: …". */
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

/**
 * What becomes of a title somebody adds to their Plex Watchlist. A run still sends one its rows find too, so "waits
 * for you" has an exception while `rowsSend`.
 */
export function askedLine(mode: WatchlistMode, weekly: number, rowsSend: boolean): string {
  const unless = rowsSend ? ", unless your rows find it too and the rule below sends it" : "";
  const limit = `up to ${weekly} a week for each person`;
  switch (mode) {
    case "send_all":
      return `Anything they add, ${limit}.`;
    case "send_suggested":
      return `If Shortlist suggested it, ${limit}. Anything else they add waits for you${unless}.`;
    case "wait":
      return `It waits for you under Asked for${unless}.`;
    default:
      return "Watchlist requests are off, so adding one does nothing.";
  }
}

/**
 * How many rows send titles by their own setting while the server's is off, or null while the rows are unknown.
 * A shared row finds nothing missing, so its setting does nothing.
 */
export function rowsThatSend(
  rows: readonly Pick<Collection, "enabled" | "build" | "req_auto_send">[] | undefined,
  autoSend: boolean,
): number | null {
  if (autoSend) return 0;
  return rows?.filter((row) => row.enabled && row.build !== "shared" && row.req_auto_send === true).length ?? null;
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

/**
 * What goes out without the owner now, for the note above the Requests page. `sendingRows` is `rowsThatSend`: while it
 * is unknown this never says that nothing is sent.
 */
export function sentWithoutAsking(autoSend: boolean, mode: WatchlistMode, sendingRows: number | null): string {
  const sent = [
    autoSend && "the strongest titles your rows find",
    sendingRows !== null && sendingRows > 0 && (sendingRows === 1 ? "titles from 1 row with its own setting" : `titles from ${sendingRows} rows with their own setting`),
    mode === "send_suggested" && "suggested titles people ask for",
    mode === "send_all" && "anything people ask for",
  ].filter(Boolean);
  if (sent.length > 0) return `Sent without asking you: ${sent.join(" and ")}.`;
  return sendingRows === null ? "" : "Nothing is sent until you press Send.";
}
