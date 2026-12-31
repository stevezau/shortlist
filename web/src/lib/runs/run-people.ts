import { joinList } from "@/lib/format";
import { byName } from "@/lib/people/user-names";
import { peopleProgress, startedLatest } from "@/lib/runs/run-format";
import { DECISION_TEXT, deliveredRowName, newTitles, type RowDecision, type RunRowGroup } from "@/lib/runs/run-rows";
import type { RunDetail, RunLibraryBreakdown, RunLogEntry, RunUserResult } from "@/lib/types";

type PeopleGroupKey = "failed" | "working" | "done" | "skipped" | "waiting";

/** One heading in a run's people list, and who is under it. `key` says which group it is; `label` is only shown. */
export type PeopleGroup = { key: PeopleGroupKey; label: string; people: RunUserResult[] };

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
  const groups: PeopleGroup[] = [
    { key: "failed", label: "Failed", people: failed },
    { key: "working", label: "Working now", people: working },
    { key: "done", label: "Done", people: done },
    { key: "skipped", label: "Skipped", people: skipped },
    { key: "waiting", label: live ? "Waiting" : "Not reached", people: unreached },
  ];
  return groups.filter((group) => group.people.length > 0);
}

/** Each started person's newest log line, or undefined once the run has finished. */
export function livePeople(run: RunDetail, entries: RunLogEntry[]): Map<string, RunLogEntry> | undefined {
  return run.finished_at ? undefined : startedLatest(entries, new Set(run.users.map((user) => user.slug)));
}

/** The run's people under the list's own headings, counted, and the titles added so far. Null when
 *  `peopleProgress` is. */
export function liveCounts(run: RunDetail, entries: RunLogEntry[]) {
  if (!peopleProgress(run, entries)) return null;
  const groups = groupPeople(run.users, livePeople(run, entries));
  const count = (key: PeopleGroup["key"]) => groups.find((group) => group.key === key)?.people.length ?? 0;
  return {
    done: count("done"),
    working: count("working"),
    waiting: count("waiting"),
    failed: count("failed"),
    skipped: count("skipped"),
    total: groups.reduce((sum, group) => sum + group.people.length, 0),
    added: run.users.reduce((sum, user) => sum + newTitles(user.breakdown), 0),
  };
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
    text: [...byReason].map(([reason, rows]) => DECISION_TEXT[reason].forPerson(joinList(rows))).join(" "),
  };
}
