import { useLocation } from "react-router";

import { plural, timeAgo } from "@/lib/format";
import { useWatchlistStatus } from "@/lib/queries";
import { nameList } from "@/lib/runs/run-privacy";

/** How often the "checked … ago" line is read again. */
const REFRESH_MS = 10_000;

/** `timeAgo` calls the first minute "just now", and this line moves every few seconds. */
function ago(iso: string, now: number): string {
  const seconds = Math.max(0, Math.floor((now - Date.parse(iso)) / 1000));
  return seconds < 60 ? `${plural(seconds, "second")} ago` : timeAgo(iso, now);
}

/** When Plex's Watchlist feeds last answered, and who they don't show. Without a feed,
 *  how often the lists are read. */
export function WatchlistFeedStatus() {
  // Read only while this tab is showing: every tab stays mounted.
  const active = useLocation().pathname.startsWith("/settings/requests");
  const status = useWatchlistStatus({ enabled: active, refetchInterval: active ? REFRESH_MS : false });
  if (!status.data) return null;
  const checked = status.data.feed_checked_at;
  if (!checked)
    return <p className="text-sm text-muted-foreground">Watchlists are read on a schedule, every 30 minutes by default.</p>;
  const slower = status.data.on_schedule_only;
  return (
    <div className="space-y-1 text-sm text-muted-foreground [overflow-wrap:anywhere]">
      <p>Watchlists checked {ago(checked, status.dataUpdatedAt)}.</p>
      {slower.length > 0 && (
        <p>
          {nameList(slower)} {slower.length === 1 ? "is" : "are"} only checked at each scheduled read.
        </p>
      )}
    </div>
  );
}
