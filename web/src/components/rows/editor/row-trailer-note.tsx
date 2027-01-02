import { Link } from "react-router";

import { useTrailerStatus } from "@/lib/queries";
import { trailerSetup } from "@/lib/requests/watchlist-setup";
import { cn } from "@/lib/utils";

/** What a trailer row is made of, and what it still needs before it can show anything. */
export function RowTrailerNote() {
  const needed = trailerSetup(useTrailerStatus(true).data);
  return (
    <div data-setting="kind" className="space-y-2">
      <p className="text-sm text-muted-foreground">
        Films and shows your server doesn’t have, each as an 8-second clip that says how to ask for it. With Plex Pass, a
        title’s page also has the real trailer when Plex has one. Adding one to their Plex Watchlist asks for it.
      </p>
      <p className="text-sm">
        <Link to={needed?.to ?? "/settings/requests#trailers"} className={cn("underline underline-offset-4", needed && "text-warning")}>
          {needed?.text ?? "Titles to ask for settings"}
        </Link>
      </p>
    </div>
  );
}
