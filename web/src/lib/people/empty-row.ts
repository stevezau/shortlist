import type { components } from "@/lib/api-schema";

/** Why a row holds nothing for a person, as `services/rows/empty_rows.py` codes it. */
export type EmptyReason = NonNullable<components["schemas"]["UserRowOut"]["empty_reason"]>;

/** The kind of title they have watched none of; null where the reason is something else. */
const KINDS: Record<EmptyReason, string | null> = {
  no_movies: "films",
  no_shows: "shows",
  new_person: null,
  too_few: null,
  unknown: null,
};

const NONE_WATCHED = (name: string, kind: string) =>
  `${name} hasn’t watched any ${kind}, and this row is built from them.`;

/** The line on a row with no titles, after a finished run tried it. */
export function emptyRowText(reason: EmptyReason, name: string): string {
  const kind = KINDS[reason];
  if (kind) return `Nothing yet: ${NONE_WATCHED(name, kind)}`;
  if (reason === "new_person") return `Nothing yet: ${name} hasn’t watched enough for this row.`;
  if (reason === "too_few") return `Nothing yet: not enough titles fit ${name}, so this row isn’t shown.`;
  return "The last run found nothing to put in this row.";
}

/** The same, naming the row, where the page isn't already on it. */
export function emptyRowSentence(row: string, reason: EmptyReason, name: string): string {
  const kind = KINDS[reason];
  if (kind) return `Nothing in “${row}”: ${NONE_WATCHED(name, kind)}`;
  if (reason === "new_person") return `Nothing in “${row}”: ${name} hasn’t watched enough for this row.`;
  if (reason === "too_few") return `Nothing in “${row}”: not enough titles fit ${name}, so it isn’t shown.`;
  return `The last run found nothing to put in “${row}”.`;
}

/** The line on a row that has one kind of title and none of the other. */
export function missingMediaText(media: "movie" | "show", name: string): string {
  const kind = media === "movie" ? "films" : "shows";
  return `No ${kind} here: ${NONE_WATCHED(name, kind)}`;
}

/** The few words beside a person in a run's list, where nothing was built for them. */
export function notBuiltText(reason: EmptyReason | undefined): string {
  const kind = reason ? KINDS[reason] : null;
  if (kind) return `Not built: no ${kind} watched`;
  if (reason === "too_few") return "Not built: too few titles";
  return reason === "new_person" ? "Not built: too little watched" : "Not built";
}
