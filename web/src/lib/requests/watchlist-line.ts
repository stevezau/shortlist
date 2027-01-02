import { formatDate, joinList } from "@/lib/format";
import type { OnWatchlist } from "@/lib/types";

const DAY_MS = 24 * 60 * 60 * 1000;
const OFFERED = { email: "was in their last email", trailer: "was in their Titles to ask for row" } as const;
/** More names than this are counted instead. */
const NAMED = 3;

function sinceWords(iso: string, now: Date): string {
  const startOfDay = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
  const days = Math.round((startOfDay(now) - startOfDay(new Date(iso))) / DAY_MS);
  if (days <= 0) return "since today";
  return days === 1 ? "since yesterday" : `since ${formatDate(iso, { dateOnly: true })}`;
}

/** "on Alex's Watchlist since yesterday", or "" when nobody has the title on theirs. */
export function watchlistLine(entries: OnWatchlist[], now: Date = new Date()): string {
  const [first] = entries;
  if (!first) return "";
  if (entries.length === 1) {
    const on = `on ${first.name}’s Watchlist`;
    if (first.offered) return `${on}, ${OFFERED[first.offered]}`;
    return first.since ? `${on} ${sinceWords(first.since, now)}` : on;
  }
  if (entries.length > NAMED) return `on ${entries.length} people’s Watchlists`;
  return `on ${joinList(entries.map((entry) => `${entry.name}’s`))} Watchlists`;
}
