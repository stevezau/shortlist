import { Link } from "react-router";

import { useTrailerStatus } from "@/lib/queries";

/** What a trailer row is made of, and what it still needs before it can show anything. */
export function RowTrailerNote() {
  const status = useTrailerStatus(true);
  return (
    <div data-setting="kind" className="space-y-2">
      <p className="text-sm text-muted-foreground">
        Trailers for films and shows that aren’t on your server. Adding one to their Plex Watchlist asks for it.
      </p>
      {status.data && !status.data.watchlist_on && (
        <p className="text-sm">
          <Link to="/settings/requests#requests" className="underline underline-offset-4">
            Turn on Send Watchlist titles first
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
