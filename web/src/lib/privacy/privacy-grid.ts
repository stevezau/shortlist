import { checkedAndSawNothing, nobodyChecked, rulesNotApplied } from "@/lib/privacy/privacy-attention";
import { knownState } from "@/lib/privacy/privacy-states";
import type { AccountPrivacy, PrivacyStatus } from "@/lib/types";

/** What one account can do with one row, as far as the live reading can say. */
export type GridCell =
  /** The account's own row. */
  | "own"
  /** plex.tv stores the exclude that hides this row from the account. */
  | "hidden"
  /** The account can see a row that isn't theirs. */
  | "sees"
  /** The exclude is stored, but a run looked through this account and Plex showed other people's rows. */
  | "stored_not_applied"
  /** Plex refuses the rule for this account and a run saw none of the rows: nothing hides them, nothing showed. */
  | "refused"
  /** Plex refuses the rule for this account and nobody could check what it sees. */
  | "unchecked"
  /** The owner: Plex has no share to filter. */
  | "owner"
  /** The owner chose to leave this account's sharing alone. */
  | "left_alone"
  /** No reading to base an answer on. */
  | "unknown";

const PREFIX = "shortlist_";

/** "mike" for `shortlist_mike`: the slug a per-person row label carries. */
function labelSlug(label: string): string {
  return label.toLowerCase().startsWith(PREFIX) ? label.slice(PREFIX.length) : label;
}

/** "mike's rows" — the column name for a per-person row label, using the account's display name when known. */
export function rowColumnName(label: string, accounts: AccountPrivacy[]): string {
  const slug = labelSlug(label).toLowerCase();
  const owner = accounts.find((account) => account.slug.toLowerCase() === slug);
  return `${owner?.display_name || labelSlug(label)}’s rows`;
}

/**
 * The answer for one account and one row label.
 *
 * Never more certain than the reading: "hidden" is only what plex.tv stores, and an account a run
 * measured seeing other people's rows anyway reads "stored_not_applied" instead.
 */
export function gridCell(account: AccountPrivacy, label: string, status: PrivacyStatus): GridCell {
  if (account.state === "owner") return "owner";
  if (knownState(account.state) === "unknown") return "unknown";
  if (account.state === "left_alone") return "left_alone";
  const wanted = label.toLowerCase();
  if (wanted === `${PREFIX}${account.slug}`.toLowerCase()) return "own";
  const lower = (labels: string[]) => labels.map((value) => value.toLowerCase());
  if (lower(account.missing).includes(wanted)) {
    if (checkedAndSawNothing(account, status)) return "refused";
    return nobodyChecked(account, status) ? "unchecked" : "sees";
  }
  if (lower(account.hides).includes(wanted)) {
    return rulesNotApplied(account, status) ? "stored_not_applied" : "hidden";
  }
  return "unknown";
}

/** How many rows fall in each {@link GridCell} kind for one account. */
type AccountSummary = Record<GridCell, number>;

/** One account's cells across every row on Plex, counted by kind. */
export function accountSummary(account: AccountPrivacy, status: PrivacyStatus): AccountSummary {
  const counts: AccountSummary = {
    own: 0,
    hidden: 0,
    sees: 0,
    stored_not_applied: 0,
    refused: 0,
    unchecked: 0,
    owner: 0,
    left_alone: 0,
    unknown: 0,
  };
  for (const label of status.rows_on_plex) counts[gridCell(account, label, status)] += 1;
  return counts;
}

/** Whether an account can or may see rows that aren't theirs, or has a filter Shortlist cannot work with. */
export function accountHasProblem(account: AccountPrivacy, status: PrivacyStatus): boolean {
  if (account.state === "missing" || account.state === "unreadable_filter") return true;
  const counts = accountSummary(account, status);
  return counts.sees > 0 || counts.stored_not_applied > 0 || counts.unchecked > 0;
}

/**
 * The only clean verdict: plex.tv was read, Shortlist has synced the account, and every other person's row is
 * hidden from it with nothing unknown, unchecked, stored but not applied, refused or missing. Screens may say
 * nothing about an account, or fold it away, only when this is true.
 */
export function hidesEveryRow(account: AccountPrivacy, status: PrivacyStatus): boolean {
  if (status.error || status.rows_error || account.user_id === null) return false;
  if (account.state !== "hiding" || account.missing.length > 0) return false;
  const counts = accountSummary(account, status);
  return counts.sees + counts.stored_not_applied + counts.unchecked + counts.refused + counts.unknown === 0;
}

/** Headline verdicts this build knows. Any other one is unknown, so nothing may be folded or left unsaid. */
export const KNOWN_SUMMARIES = ["clean", "missing", "filter_unreadable", "not_enforced", "unhideable"];
