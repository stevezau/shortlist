import { people } from "@/lib/format";

/** What an account's requests do on arrival in Overseerr. `null` = not known yet, so nothing is said about it. */
export type SeerrApproval = "all" | "none" | "partial" | null;

export interface StrongestRules {
  autoMinDemand: number;
  autoMinRating: number;
  minDemand: number;
  minRating: number;
  maxPerRun: number;
}

/** Which of the titles nobody asked for go out on their own: "Only the strongest: …". */
export function strongestLine(rules: StrongestRules, ratingLabel: string): string {
  const cap = `Up to ${rules.maxPerRun} a run.`;
  // A number no higher than the rule never holds a title back, so both being that low lets everything through.
  if (rules.autoMinDemand <= rules.minDemand && rules.autoMinRating <= rules.minRating) {
    return `Every title that passes your rules. ${cap}`;
  }
  const demand = Math.max(rules.autoMinDemand, rules.minDemand);
  const rating = Math.max(rules.autoMinRating, rules.minRating);
  const wanted = demand > 1 ? `wanted by ${people(demand)} or more and ` : "";
  return `Only the strongest: ${wanted}rated ${rating} or higher on ${ratingLabel}. ${cap}`;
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
      return "Overseerr asks for your OK too, so you approve a title twice. To approve once, pick another account under Download options.";
    default:
      return "";
  }
}
