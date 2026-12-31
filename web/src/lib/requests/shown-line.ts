import { joinList, people } from "@/lib/format";

/** More names than this are counted instead. */
const NAMED = 3;

/** "in 11 people’s rows, emailed to Sam": who a title is in front of now, or "" for nobody. */
export function shownLine(inRows: string[], emailed: string[]): string {
  const rows =
    inRows.length > NAMED
      ? `in ${people(inRows.length)}’s rows`
      : `in ${joinList(inRows.map((name) => `${name}’s`))} ${inRows.length === 1 ? "row" : "rows"}`;
  const emails = `emailed to ${emailed.length > NAMED ? people(emailed.length) : joinList(emailed)}`;
  return [inRows.length > 0 && rows, emailed.length > 0 && emails].filter(Boolean).join(", ");
}
