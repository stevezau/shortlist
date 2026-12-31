import { useLocation } from "react-router";

import { useWatchlistStatus } from "@/lib/queries";
import { nameList } from "@/lib/runs/run-privacy";

const SCHEDULE = "every 30 minutes by default";

/** Whose new titles wait for the scheduled read of the Watchlists: everyone's without Plex's feeds, or those of the
 *  people the feeds don't show. Nothing while every title is noticed within seconds. */
export function WatchlistFeedStatus() {
  // Read only while this tab is showing: every tab stays mounted.
  const active = useLocation().pathname.startsWith("/settings/requests");
  const status = useWatchlistStatus({ enabled: active });
  if (!status.data) return null;
  const slower = status.data.on_schedule_only;
  if (status.data.feed_checked_at && slower.length === 0) return null;
  return (
    <p className="text-sm text-muted-foreground [overflow-wrap:anywhere]">
      {status.data.feed_checked_at
        ? `Titles ${nameList(slower)} ${slower.length === 1 ? "adds" : "add"} are noticed at the next scheduled read, ${SCHEDULE}.`
        : `Watchlists are read on a schedule, ${SCHEDULE}.`}
    </p>
  );
}
