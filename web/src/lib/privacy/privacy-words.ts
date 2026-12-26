import { plural } from "@/lib/format";

/** Phrases the Users and Privacy pages both say about an account. Each page words the rest of its sentence. */

export const NOBODY_CHECKED = "Nobody could check";

export function storedNotApplied(count: number): string {
  return `${plural(count, "rule")} stored, not applied`;
}

export function seesRows(count: number): string {
  return `Sees ${plural(count, "row")}`;
}
