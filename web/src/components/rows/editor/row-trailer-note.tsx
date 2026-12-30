import { Link } from "react-router";

import { trailerSetup } from "@/lib/requests/watchlist-setup";
import type { Settings } from "@/lib/types";
import { cn } from "@/lib/utils";

/** What a trailer row is made of, and what it still needs before it can show anything. */
export function RowTrailerNote({ settings }: { settings?: Settings }) {
  const needed = settings ? trailerSetup(settings) : null;
  return (
    <div data-setting="kind" className="space-y-2">
      <p className="text-sm text-muted-foreground">
        Films and shows your server doesn’t have, each as an 8-second clip that says how to ask for it. With Plex Pass, a
        title’s page also has the real trailer when Plex has one. Adding one to their Plex Watchlist asks for it.
      </p>
      <p className="text-sm">
        <Link to={needed?.to ?? "/settings/requests#trailers"} className={cn("underline underline-offset-4", needed && "text-warning")}>
          {needed?.text ?? "Row in Plex settings"}
        </Link>
      </p>
    </div>
  );
}
