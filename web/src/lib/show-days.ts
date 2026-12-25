/**
 * "When it appears" — which days of the week a row is on people's Home (issue #102).
 *
 * ISO weekdays throughout (1 = Monday .. 7 = Sunday), matching the API and `engine.row_settings.row_is_shown`.
 * An EMPTY list means every day, which is what every row carries after migration 0088 — there is
 * deliberately no way to spell "never", because switching the row off already means that.
 */

import { joinList } from "@/lib/format";

export type ShowDays = number[];

export const DAY_CHIPS: { iso: number; short: string; long: string }[] = [
  { iso: 1, short: "Mon", long: "Monday" },
  { iso: 2, short: "Tue", long: "Tuesday" },
  { iso: 3, short: "Wed", long: "Wednesday" },
  { iso: 4, short: "Thu", long: "Thursday" },
  { iso: 5, short: "Fri", long: "Friday" },
  { iso: 6, short: "Sat", long: "Saturday" },
  { iso: 7, short: "Sun", long: "Sunday" },
];

/**
 * Deliberately absent: anything that reads the browser's clock.
 *
 * Days turn over on the SERVER's clock — the one the midnight job and Plex follow — so a "today"
 * computed here can disagree with what Plex is actually doing for as long as the two timezones
 * differ. Both places that wanted it are answered without it: the Rows badge uses the API's
 * `Collection.shown_today`, and switching a row to "only on these days" ticks the whole week rather
 * than guessing at today. Seen live: the browser said Wednesday while the server was on Thursday, and
 * seeding from the browser produced a row that hid itself the moment it was saved.
 */

function inWeekOrder(days: ShowDays): typeof DAY_CHIPS {
  return DAY_CHIPS.filter((chip) => days.includes(chip.iso));
}

/** "Mon, Wed, Fri", or "Every day" when the schedule does not narrow anything. */
export function showDaysSummary(days: ShowDays): string {
  const chosen = inWeekOrder(days);
  if (chosen.length === 0 || chosen.length === 7) return "Every day";
  return chosen.map((chip) => chip.short).join(", ");
}

/**
 * The line under the control, naming the days the row is HIDDEN.
 *
 * Deliberately says the hidden days out loud rather than only the shown ones: "why is my row not
 * there today" is the question this feature creates, and answering it in the editor is cheaper than
 * answering it in an issue. Empty for an always-on row — there is nothing to explain.
 */
export function showDaysSentence(days: ShowDays): string {
  const shown = inWeekOrder(days);
  if (shown.length === 0 || shown.length === 7) return "";
  const hidden = DAY_CHIPS.filter((chip) => !days.includes(chip.iso));
  return (
    `Shows on ${joinList(shown.map((c) => c.long))}. ` +
    `Hidden on ${joinList(hidden.map((c) => c.long))}. ` +
    `It keeps its titles and comes straight back.`
  );
}
