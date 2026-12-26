/** The "Next:" line of a row's Schedule section, in words. */
import { describeCron } from "@/lib/cron";
import { dayAndTime } from "@/lib/when";

/** "today at 02:30", "tomorrow at 02:30", "Sun 5 Oct at 02:30": a run time in the reader's own clock. */
function runTime(iso: string, now: Date = new Date()): string {
  const parts = dayAndTime(iso, now);
  if (!parts) return "—";
  const day = /^(Today|Tomorrow|Yesterday)$/.test(parts.day) ? parts.day.toLowerCase() : parts.day;
  return `${day} at ${parts.time}`;
}

/** When the row next runs. The scheduler's own answer when the schedule on screen is the saved one;
 *  otherwise the cron in words, since nothing is scheduled for a schedule that isn't saved yet. */
export function nextRunWords(cron: string, nextRun: string | null): string {
  if (!cron.trim()) return "It only runs when you press Run now.";
  if (nextRun && !Number.isNaN(Date.parse(nextRun))) return `It runs ${runTime(nextRun)}.`;
  const words = describeCron(cron);
  return words ? `It runs ${words.charAt(0).toLowerCase()}${words.slice(1)} (server time).` : "It runs on its own schedule.";
}

/** How often the titles change, from the same cadence the engine uses (`effective_refresh_days`). */
export function titlesChangeWords({
  followsAWatch,
  hasCadence,
  cadence,
  inheriting,
}: {
  followsAWatch: boolean;
  hasCadence: boolean;
  cadence: number | null;
  inheriting: boolean;
}): string {
  if (followsAWatch) return "Its titles change every night, because it follows their latest watch.";
  if (!hasCadence) return "Its titles are picked again every time it runs.";
  const from = inheriting ? " (the global default)" : "";
  if (cadence === null) return "Its titles change as often as the global default says.";
  if (cadence <= 0) return `Its titles never change once it is built${from}.`;
  if (cadence === 1) return `Its titles change every night${from}.`;
  return `Its titles change on a cycle of ${cadence} days${from}.`;
}
