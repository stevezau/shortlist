import { Link } from "react-router";

import { useTrailerStatus } from "@/lib/queries";
import { watchlistSetupPrompt } from "@/lib/requests/watchlist-setup";
import type { Settings } from "@/lib/types";

/** What a trailer row is made of, and what it still needs before it can show anything. */
export function RowTrailerNote({ settings }: { settings?: Settings }) {
  const status = useTrailerStatus(true);
  return (
    <div data-setting="kind" className="space-y-2">
      <p className="text-sm text-muted-foreground">
        Films and shows your server doesn’t have, each as an 8-second clip that says how to ask for it. With Plex Pass, a
        title’s page also has the real trailer when Plex has one. Adding one to their Plex Watchlist asks for it.
      </p>
      {status.data && !status.data.watchlist_on && (
        <p className="text-sm">
          <Link to="/settings/requests#requests" className="underline underline-offset-4">
            {watchlistSetupPrompt(settings)}
          </Link>
        </p>
      )}
      <p className="text-sm">
        <Link to="/settings/requests#trailers" className="underline underline-offset-4">
          Set up the trailer libraries
        </Link>
      </p>
    </div>
  );
}
