import { joinList } from "@/lib/format";
import { personName } from "@/lib/people/user-names";
import { startedLatest } from "@/lib/runs/run-format";
import { deliveredRowName, type RowDecision, type RunRowGroup } from "@/lib/runs/run-rows";
import type { RunDetail, RunLibraryBreakdown, RunLogEntry, RunUserResult } from "@/lib/types";

/** Sorts people by the name shown, ignoring capitals. */
export function byName(a: RunUserResult, b: RunUserResult): number {
  return personName(a).localeCompare(personName(b), undefined, { sensitivity: "base" });
}

/** One heading in a run's people list, and who is under it. */
export type PeopleGroup = { label: string; people: RunUserResult[] };

/**
 * A run's people under the headings the list shows, empty headings left out: failures first, because they are
 * what you opened the run to find, then whoever is being worked on, then everyone else by name.
 *
 * @param live Each started person's newest log line while the run is going; undefined once it has finished,
 *   when nobody is waiting any more.
 */
export function groupPeople(
  users: RunUserResult[],
  live: Map<string, RunLogEntry> | undefined,
): PeopleGroup[] {
  const failed: RunUserResult[] = [];
  const working: RunUserResult[] = [];
  const done: RunUserResult[] = [];
  const skipped: RunUserResult[] = [];
  const unreached: RunUserResult[] = [];
  for (const user of [...users].sort(byName)) {
    if (user.error !== null) failed.push(user);
    else if (user.status === "pending") (live?.has(user.slug) ? working : unreached).push(user);
    else if (user.status === "skipped") skipped.push(user);
    else done.push(user);
  }
  return [
    { label: "Failed", people: failed },
    { label: "Working now", people: working },
    { label: "Done", people: done },
    { label: "Skipped", people: skipped },
    { label: live ? "Waiting" : "Not reached", people: unreached },
  ].filter((group) => group.people.length > 0);
}

/** Each started person's newest log line, or undefined once the run has finished. */
export function livePeople(run: RunDetail, entries: RunLogEntry[]): Map<string, RunLogEntry> | undefined {
  return run.finished_at ? undefined : startedLatest(entries, new Set(run.users.map((user) => user.slug)));
}

/** One row a run built for one person: a part for each library it covers. */
export type PersonRow = { slug: string; name: string; entries: RunLibraryBreakdown[] };

/**
 * The rows a run built for one person, in the order it built them.
 *
 * @param libraryKey The library on screen. A row named after a title they watched has a different name in each
 *   library, so the name follows it.
 */
export function personRows(
  result: RunUserResult,
  groups: RunRowGroup[],
  libraryKey: string | null,
): PersonRow[] {
  const entries = new Map<string, RunLibraryBreakdown[]>();
  for (const entry of result.breakdown) {
    entries.set(entry.row_slug, [...(entries.get(entry.row_slug) ?? []), entry]);
  }
  return [...entries].map(([slug, own]) => {
    const shown = own.find((entry) => entry.library_key === libraryKey) ?? own[0];
    const template = groups.find((group) => group.slug === slug)?.template;
    return { slug, entries: own, name: (shown && deliveredRowName(shown, template)) || slug };
  });
}

const MISSED: Record<RowDecision, (rows: string) => string> = {
  not_in_audience: (rows) => `Not in the audience for ${rows}.`,
  muted: (rows) => `Muted for them: ${rows}.`,
  not_due: (rows) => `Not due: ${rows}.`,
  out_of_season: (rows) => `Out of season: ${rows}.`,
  due: (rows) => `Not built: ${rows}.`,
};

/** Which of the run's rows a finished person got nothing from, and why, in a sentence for each reason. */
export function missedRows(
  result: RunUserResult,
  groups: RunRowGroup[],
): { decisions: Set<RowDecision>; text: string } {
  const byReason = new Map<RowDecision, string[]>();
  for (const group of groups) {
    const person = group.people.find((one) => one.result.slug === result.slug);
    if (!person?.decision || person.result.breakdown.length > 0) continue;
    // Only a run that measured each row can say one it meant to build was not built.
    if (person.decision === "due" && !result.cost) continue;
    byReason.set(person.decision, [...(byReason.get(person.decision) ?? []), group.title]);
  }
  return {
    decisions: new Set(byReason.keys()),
    text: [...byReason].map(([reason, rows]) => MISSED[reason](joinList(rows))).join(" "),
  };
}
