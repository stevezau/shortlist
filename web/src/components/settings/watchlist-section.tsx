import { ANCHOR } from "@/components/settings/requests/shared";
import type { WatchlistFormState } from "@/components/settings/requests/use-watchlist-form";
import { WatchlistFeedStatus } from "@/components/settings/watchlist-feed-status";
import { Switch } from "@/components/ui/switch";
import { cn } from "@/lib/utils";

/** Whether adding a title to a Plex Watchlist asks for it. The email and the Titles to ask for row both rely on it. */
export function WatchlistSection({ watchlist }: { watchlist: WatchlistFormState }) {
  const { form, set } = watchlist;
  const on = form.mode !== "off";
  return (
    <div id="watchlist-requests" className={cn("space-y-2 p-4 sm:px-5", ANCHOR)}>
      <div className="flex items-start justify-between gap-4">
        <div className="space-y-1">
          <p className="font-medium">Watchlist requests</p>
          <p className="text-sm text-muted-foreground">
            People ask for a title you don’t have by adding it to their Plex Watchlist.
          </p>
        </div>
        <Switch
          checked={on}
          onCheckedChange={(next) => set({ mode: next ? "wait" : "off" })}
          aria-label="Watchlist requests"
        />
      </div>
      {on && <WatchlistFeedStatus />}
    </div>
  );
}
